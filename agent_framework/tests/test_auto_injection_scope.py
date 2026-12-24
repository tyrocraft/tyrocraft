"""Auto-injection only uses a model recommender upstream of the node."""

import json
from typing import Any, Dict, List
from unittest.mock import Mock

from openai import OpenAI

from agent_framework.core import WorkflowEngine, get_workflow_builder_definition
from agent_framework.core.data_router import DataRouter
from agent_framework.tests.test_workflow_build import (
    CLARIFIER_OUTPUT,
    MODELS,
    builder_responder,
    scripted_llm,
)

RECOMMENDED = "recommended-model"


def _recommendation(model_id: str = RECOMMENDED) -> Dict[str, Any]:
    return {
        "recommendation": {
            "selected_model": {"model_id": model_id},
            "execution_parameters": {"temperature": 0.11},
        }
    }


class TestRouter:
    def test_only_upstream_outputs_count(self) -> None:
        router = DataRouter({})
        router.store_output("recommend_model", _recommendation())
        config: Dict[str, Any] = {}
        router.inject_execution_parameters("unrelated", config, upstream=["other"])
        assert config == {}

    def test_nearest_recommender_wins(self) -> None:
        router = DataRouter({})
        router.store_output("far", _recommendation("far-model"))
        router.store_output("near", _recommendation("near-model"))
        config: Dict[str, Any] = {}
        router.inject_execution_parameters("task", config, upstream=["near", "far"])
        assert config["model_requirements"]["selected_model"] == "near-model"


# ------------------------------------------------------------------ engine runs


def _node(
    node_id: str, dependencies: List[str], recommender: bool = False, **extra: Any
) -> Dict[str, Any]:
    if recommender:
        output = {
            "type": "object",
            "required": ["recommendation"],
            "properties": {"recommendation": {"type": "object"}},
        }
    else:
        output = {"type": "object", "properties": {"answer": {"type": "string"}}}
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": dependencies,
        "agent_component": {
            "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "output_schema": {"source_type": "inline", "inline": output},
            "system_prompt": {
                "source_type": "inline",
                "inline": f"You are the {node_id} step. Answer with a JSON object.",
            },
            "model_requirements": {
                "required_capabilities": ["json_output"],
                "reasoning_depth": "basic",
            },
        },
        "input_mapping": {},
        **extra,
    }


def _workflow(*nodes: Dict[str, Any], strategy: str = "dag") -> Dict[str, Any]:
    return {
        "workflow_id": "injection_scope",
        "workflow_name": "Injection Scope",
        "version": "1.0.0",
        "execution_strategy": strategy,
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "nodes": list(nodes),
    }


class Recorder:
    """Mock LLM: the 'recommend*' steps recommend a model; records the model each step ran on."""

    def __init__(self, recommendation: Dict[str, Any] | None = None) -> None:
        self.recommendation = recommendation or _recommendation()
        self.models: Dict[str, List[str]] = {}
        self.calls: Dict[str, List[Dict[str, Any]]] = {}
        self.client = Mock(spec=OpenAI)
        self.client.chat.completions.create.side_effect = self._create

    def _create(self, **kwargs: Any) -> Any:
        text = "\n".join(m["content"] for m in kwargs["messages"])
        step = text.split("You are the ", 1)[1].split(" step", 1)[0]
        self.models.setdefault(step, []).append(kwargs["model"])
        self.calls.setdefault(step, []).append(kwargs)
        answer = self.recommendation if step.startswith("recommend") else {"answer": "ok"}
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(answer)
        response.usage = Mock(total_tokens=1)
        return response


def _run(workflow: Dict[str, Any], recorder: Recorder | None = None) -> Recorder:
    recorder = recorder or Recorder()
    result = WorkflowEngine(default_model="gpt-4", llm_client=recorder.client).execute(workflow, {})
    assert result.success, result.error
    return recorder


class TestEngine:
    def test_dependents_get_the_recommendation_parallel_branches_do_not(self) -> None:
        recorder = _run(
            _workflow(
                _node("recommend", [], recommender=True),
                _node("downstream", ["recommend"]),
                _node("transitive", ["downstream"]),
                _node("parallel", []),
            )
        )
        assert recorder.models["downstream"] == [RECOMMENDED]
        assert recorder.models["transitive"] == [RECOMMENDED]
        assert recorder.models["parallel"] != [RECOMMENDED]

    def test_unsupported_recommended_parameters_are_not_injected(self) -> None:
        recommendation = _recommendation()
        recommendation["recommendation"]["execution_parameters"].update(
            {"max_tokens": 321, "additional_params": {"top_k": 1}}
        )
        recorder = _run(
            _workflow(_node("recommend", [], recommender=True), _node("downstream", ["recommend"])),
            Recorder(recommendation),
        )
        [call] = recorder.calls["downstream"]
        assert (call["model"], call["temperature"], call["max_tokens"]) == (RECOMMENDED, 0.11, 321)
        assert "additional_params" not in call and "top_k" not in call

    def test_input_mapping_makes_a_node_downstream(self) -> None:
        reader = _node("reader", [])
        reader["input_mapping"] = {"hint": {"from": "recommend.output.recommendation"}}
        reader["dependencies"] = ["recommend"]
        recorder = _run(_workflow(_node("recommend", [], recommender=True), reader))
        assert recorder.models["reader"] == [RECOMMENDED]

    def test_loop_body_inherits_from_the_loop_upstream(self) -> None:
        loop = {
            "node_id": "repeat",
            "node_type": "loop",
            "dependencies": ["recommend"],
            "loop_config": {
                "condition_type": "count",
                "max_iterations": 2,
                "loop_body": ["body_step"],
            },
        }
        recorder = _run(
            _workflow(_node("recommend", [], recommender=True), loop, _node("body_step", []))
        )
        assert recorder.models["body_step"] == [RECOMMENDED, RECOMMENDED]

    def test_later_loop_sibling_is_not_upstream(self) -> None:
        loop = {
            "node_id": "repeat",
            "node_type": "loop",
            "dependencies": [],
            "loop_config": {
                "condition_type": "count",
                "max_iterations": 2,
                # recommend_late runs after first_step in each iteration
                "loop_body": ["first_step", "recommend_late"],
            },
        }
        recorder = _run(
            _workflow(loop, _node("first_step", []), _node("recommend_late", [], recommender=True))
        )
        # Before the fix, iteration 2 of first_step ran on the recommended model
        assert RECOMMENDED not in recorder.models["first_step"]


class TestBuilder:
    def test_builder_steps_keep_their_own_models(self) -> None:
        """The model recommended for the built workflow is not used by the builder itself."""
        client = scripted_llm(
            get_workflow_builder_definition(), builder_responder(["RICE", "Chain-of-Thought"])
        )
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert result.success, result.error
        recommended = "gpt-4o"  # what builder_responder's model recommender picks
        models = [call.kwargs["model"] for call in client.chat.completions.create.call_args_list]
        assert len(models) >= 8  # two iterations of the loop
        assert recommended not in models


class TestInjectRecommendationSwitch:
    def _downstream(self, **component: Any) -> Dict[str, Any]:
        node = _node("downstream", ["recommend"])
        node["agent_component"].update(component)
        return node

    def test_node_false_injects_nothing(self) -> None:
        recorder = _run(
            _workflow(
                _node("recommend", [], recommender=True),
                self._downstream(inject_recommendation=False),
            )
        )
        [call] = recorder.calls["downstream"]
        assert call["model"] == "gpt-4"
        assert call.get("temperature") != 0.11

    def test_node_true_overrides_global_false(self) -> None:
        workflow = _workflow(
            _node("recommend", [], recommender=True),
            self._downstream(inject_recommendation=True),
            _node("other", ["recommend"]),
        )
        workflow["global_config"] = {"default_inject_recommendation": False}
        recorder = _run(workflow)
        [call] = recorder.calls["downstream"]
        assert (call["model"], call["temperature"]) == (RECOMMENDED, 0.11)
        assert recorder.models["other"] == ["gpt-4"]

    def test_templates_still_resolve_when_false(self) -> None:
        source = "${recommend.output.recommendation."
        node = self._downstream(
            inject_recommendation=False,
            execution_config={"temperature": source + "execution_parameters.temperature}"},
        )
        node["agent_component"]["model_requirements"]["selected_model"] = (
            source + "selected_model.model_id}"
        )
        recorder = _run(_workflow(_node("recommend", [], recommender=True), node))
        [call] = recorder.calls["downstream"]
        assert (call["model"], call["temperature"]) == (RECOMMENDED, 0.11)

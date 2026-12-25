"""End-to-end tests of WorkflowEngine.build() and the deterministic workflow assembly.

The LLM is mocked: the decomposer and the data contract designer return a
scripted two-subtask plan, every other component (method recommender, prompt
builders, model recommender) answers with a complete instance generated from
its output schema. The generated workflow is then executed as well.
"""

import copy
import json
import re
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, Sequence
from unittest.mock import Mock

import pytest
from jsonschema import Draft7Validator
from openai import OpenAI

from agent_framework.core import (
    ModelRegistry,
    SchemaLoader,
    WorkflowEngine,
    WorkflowExecutionResult,
    get_workflow_builder_definition,
)
from agent_framework.core.functions import FunctionError
from agent_framework.core.llm_client import openai_client
from agent_framework.core.model_discovery import ModelDiscoveryError, assumed_model
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.core.workflow_assembly import (
    WorkflowAssemblyError,
    assemble_workflow,
    render_system_prompt,
)
from agent_framework.core.workflow_exceptions import WorkflowError

CLARIFIER_OUTPUT = SchemaLoader().load_schema("task_clarifier_output_schema")["examples"][0]

# Values tried for string patterns, in order
#: The models build() may choose from (ModelRecommender available_models format)
MODELS = [
    {
        "model_id": model_id,
        "model_name": model_id,
        "provider": provider,
        "capabilities": ["reasoning", "json_output"],
        "context_window": 128000,
        "max_tokens_limit": 16000,
    }
    for model_id, provider in [("gpt-4o", "openai"), ("local/qwen-32b", "local")]
]

_PATTERN_CANDIDATES = ["1.0.0", "subtask_1", "2024-01-01T00:00:00Z", "handlers.escalate", "x"]


def full_instance(schema: Any) -> Any:
    """Build a value for every property of a (resolved) schema, honouring common keywords."""
    if not isinstance(schema, dict):
        return None
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return full_instance(schema[key][0])
    if "allOf" in schema:
        merged: Dict[str, Any] = {}
        for part in schema["allOf"]:
            value = full_instance(part)
            if isinstance(value, dict):
                merged.update(value)
        return merged
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = schema_type[0]
    if schema_type == "object" or (schema_type is None and "properties" in schema):
        value = {name: full_instance(sub) for name, sub in schema.get("properties", {}).items()}
        if len(value) < schema.get("minProperties", 0):
            extra = schema.get("additionalProperties")
            value["field_1"] = full_instance(extra) if isinstance(extra, dict) else "x"
        return value
    if schema_type == "array":
        count = max(schema.get("minItems", 0), 1)
        return [full_instance(schema.get("items", {})) for _ in range(count)]
    if schema_type == "string":
        min_length = schema.get("minLength", 1)
        if "pattern" in schema:
            for candidate in _PATTERN_CANDIDATES:
                if re.search(schema["pattern"], candidate) and len(candidate) >= min_length:
                    return candidate
        return "x" * max(min_length, 1)
    if schema_type in ("integer", "number"):
        return schema.get("minimum", 0)
    if schema_type == "boolean":
        return False
    return None


#: The request scripted_llm answers now: the builder handles subtasks side by side
_request: ContextVar[str] = ContextVar("request", default="")


def subtask_index(request: str) -> int:
    """Which of ``SUBTASKS`` a builder node's request is about."""
    data = json.loads(request.rsplit("## Input Data\n\n```json", 1)[1].split("```", 1)[0])
    subtask = data.get("subtask_specification") or data.get("subtask") or data
    return [s["subtask_id"] for s in SUBTASKS].index(subtask["subtask_id"])


def by_subtask(answers: Sequence[Any]) -> Callable[[], Any]:
    """Gives the answered request's subtask its next answer: the second one the last of
    ``answers``, the first one the others in turn. The last one of each is repeated."""
    left = [list(answers[:-1]), [answers[-1]]]

    def answer() -> Any:
        own = left[subtask_index(_request.get())]
        return own.pop(0) if len(own) > 1 else own[0]

    return answer


def scripted_llm(workflow: Dict[str, Any], respond: Callable[[str, Any], Any]) -> Mock:
    """Mock OpenAI client: finds the calling node by its system prompt.

    ``respond(node_id, generated)`` returns the answer; ``generated`` is a full
    instance of the node's output schema.
    """
    resolver = SchemaResolver(SchemaLoader())
    nodes = []
    for node in workflow["nodes"]:
        if "agent_component" in node:
            config = resolver.resolve_agent_component_config(
                node["agent_component"], node["node_id"]
            )
            nodes.append((node["node_id"], config["system_prompt"], config["output_schema"]))

    def create(**kwargs: Any) -> Mock:
        content = "\n".join(m["content"] for m in kwargs["messages"])
        matches = [(nid, schema) for nid, prompt, schema in nodes if prompt in content]
        assert len(matches) == 1, f"expected one node prompt in the call, found {len(matches)}"
        node_id, schema = matches[0]
        _request.set(content)
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(respond(node_id, full_instance(schema)))
        response.usage = Mock(total_tokens=1)
        return response

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client


SUBTASKS = [
    {
        "subtask_id": "extract_pain_points",
        "description": "Extract and rank customer pain points from the survey comments",
        "operation_type": "extraction",
        "estimated_complexity": "moderate",
        "dependencies": [],
        "inputs_description": "Survey comments from the workflow input",
        "outputs_description": "Ranked list of pain points",
    },
    {
        "subtask_id": "write_presentation",
        "description": "Write an executive presentation about the top pain points",
        "operation_type": "generation",
        "estimated_complexity": "moderate",
        "dependencies": ["extract_pain_points"],
        "inputs_description": "Ranked pain points",
        "outputs_description": "Presentation slides",
    },
]

PAIN_POINTS_SCHEMA = {
    "type": "object",
    "required": ["pain_points"],
    "properties": {"pain_points": {"type": "array", "items": {"type": "string"}}},
}
SLIDES_SCHEMA = {
    "type": "object",
    "required": ["slides"],
    "properties": {"slides": {"type": "array", "items": {"type": "string"}}},
}


def _enriched(index: int) -> Dict[str, Any]:
    subtask = copy.deepcopy(SUBTASKS[index])
    first = index == 0
    subtask.update(
        {
            "position_in_workflow": {
                "step_number": index + 1,
                "total_steps": 2,
                "is_final_step": not first,
            },
            "data_flow": {
                "input_from": "user" if first else "extract_pain_points",
                "expected_input_format": "JSON",
                "output_to": "write_presentation" if first else "final",
                "required_output_format": "JSON",
            },
            "orchestration_hints": {
                "can_fail_gracefully": False,
                "critical_for_success": True,
                "parallel_candidate": False,
            },
            "input_contract": {
                "sources": (
                    {
                        "comments": {
                            "from": "workflow_input.comments",
                            "description": "Survey comments",
                        }
                    }
                    if first
                    else {
                        "pain_points": {
                            "from": "extract_pain_points.output.pain_points",
                            "description": "Ranked pain points",
                        }
                    }
                ),
                "schema": (
                    {
                        "type": "object",
                        "required": ["comments"],
                        "properties": {"comments": {"type": "array", "items": {"type": "string"}}},
                    }
                    if first
                    else PAIN_POINTS_SCHEMA
                ),
            },
            "output_contract": {
                "schema": PAIN_POINTS_SCHEMA if first else SLIDES_SCHEMA,
                "consumed_by": ["write_presentation"] if first else [],
                "is_final_output": not first,
            },
        }
    )
    return subtask


def builder_responder(methods: List[str]) -> Callable[[str, Any], Any]:
    """Answers for the workflow builder: scripted plan, one method per subtask."""
    method = by_subtask(methods)

    def respond(node_id: str, generated: Any) -> Any:
        if node_id == "decompose_task":
            generated["execution_plan"] = {"type": "sequential", "subtasks": SUBTASKS}
        elif node_id == "design_contracts":
            generated["enriched_subtasks"] = [_enriched(0), _enriched(1)]
        elif node_id == "method_recommender":
            generated["recommendation"]["primary_method"] = method()
        elif node_id.endswith("_prompt_builder"):
            generated["orchestration"]["quality_requirements"]["error_handling"] = {
                "strategy": "retry",
                "max_retries": 2,
            }
        elif node_id == "model_recommender":
            generated["recommendation"]["selected_model"]["model_id"] = "gpt-4o"
            generated["metadata"]["alternative_models"] = [
                {"model_id": "local/qwen-32b", "reason_not_selected": "Weaker reasoning"}
            ]
            generated["recommendation"]["execution_parameters"].update(
                {"temperature": 0.2, "max_tokens": 2000, "top_p": 0.9}
            )
        return generated

    return respond


@pytest.fixture
def built() -> Any:
    client = scripted_llm(
        get_workflow_builder_definition(), builder_responder(["RICE", "Chain-of-Thought"])
    )
    return WorkflowEngine(default_model="gpt-4", llm_client=client).build(
        CLARIFIER_OUTPUT, available_models=MODELS
    )


class TestBuild:
    def test_build_succeeds_with_valid_definition(self, built: Any) -> None:
        assert built.success, built.error
        assert built.output["validation"] == {"is_valid": True, "errors": [], "warnings": []}
        steps = built.metadata["intermediate_outputs"]
        assert {"decompose_task", "design_contracts", "subtask_processing"} <= set(steps)

    def test_nodes_follow_the_contracts(self, built: Any) -> None:
        definition = built.output["workflow_definition"]
        assert definition["workflow_id"] == "q4_customer_feedback_analysis"
        assert definition["execution_strategy"] == "dag"
        nodes = {n["node_id"]: n for n in definition["nodes"]}
        assert list(nodes) == ["extract_pain_points", "write_presentation"]

        first, second = nodes["extract_pain_points"], nodes["write_presentation"]
        assert first["dependencies"] == []
        assert second["dependencies"] == ["extract_pain_points"]
        assert first["input_mapping"] == {"comments": {"from": "workflow_input.comments"}}
        assert second["input_mapping"] == {
            "pain_points": {"from": "extract_pain_points.output.pain_points"}
        }
        assert first["output_mapping"] == {
            "consumed_by": ["write_presentation"],
            "is_workflow_output": False,
        }
        assert second["output_mapping"]["is_workflow_output"] is True
        assert second["agent_component"]["output_schema"]["inline"] == SLIDES_SCHEMA
        assert definition["workflow_output"]["source_nodes"] == ["write_presentation"]
        assert definition["workflow_input"]["schema"]["inline"]["required"] == ["comments"]

    def test_model_and_parameters_come_from_the_recommender(self, built: Any) -> None:
        node = built.output["workflow_definition"]["nodes"][0]
        component = node["agent_component"]
        assert component["model_requirements"]["selected_model"] == "gpt-4o"
        assert component["execution_config"]["temperature"] == 0.2
        assert component["execution_config"]["max_tokens"] == 2000
        assert component["execution_config"]["top_p"] == 0.9

    def test_each_subtask_used_its_methods_prompt_builder(self, built: Any) -> None:
        results = built.metadata["intermediate_outputs"]["subtask_processing"]["results"]
        branches = [r["route_to_prompt_builder"]["branch_executed"] for r in results]
        assert branches == ["rice_prompt_builder", "chain_of_thought_prompt_builder"]
        prompts = [
            n["agent_component"]["system_prompt"]["inline"]
            for n in built.output["workflow_definition"]["nodes"]
        ]
        assert "## Role" in prompts[0]  # RICE
        assert "## Reasoning framework" in prompts[1]  # Chain-of-Thought

    def test_generated_workflow_executes(self, built: Any) -> None:
        definition = built.output["workflow_definition"]

        def respond(node_id: str, generated: Any) -> Any:
            if node_id == "extract_pain_points":
                return {"pain_points": ["slow support", "pricing"]}
            return {"slides": ["Top pain points: slow support, pricing"]}

        engine = WorkflowEngine(default_model="gpt-4", llm_client=scripted_llm(definition, respond))
        result = engine.execute(definition, {"comments": ["Support is slow", "Too pricey"]})
        assert result.success, result.error
        assert result.output == {"slides": ["Top pain points: slow support, pricing"]}

    @pytest.mark.parametrize(
        "method,builder",
        [
            ("RICE", "rice_prompt_builder"),
            ("CREATE", "create_prompt_builder"),
            ("Chain-of-Thought", "chain_of_thought_prompt_builder"),
            ("Few-Shot", "few_shot_prompt_builder"),
            ("RTF", "rtf_prompt_builder"),
            ("Zero-Shot Direct", "zero_shot_prompt_builder"),
            ("ReAct", "react_prompt_builder"),
        ],
    )
    def test_every_prompt_builder_produces_a_valid_workflow(
        self, method: str, builder: str
    ) -> None:
        client = scripted_llm(
            get_workflow_builder_definition(), builder_responder([method, method])
        )
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert result.success, result.error
        results = result.metadata["intermediate_outputs"]["subtask_processing"]["results"]
        assert results[0]["route_to_prompt_builder"]["branch_executed"] == builder

    def test_meta_workflow_failure_is_returned_unchanged(self) -> None:
        def respond(node_id: str, generated: Any) -> Any:
            return (
                {}
                if node_id == "design_contracts"
                else builder_responder(["RICE", "RICE"])(node_id, generated)
            )

        client = scripted_llm(get_workflow_builder_definition(), respond)
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert not result.success
        assert "design_contracts" in result.error
        assert "workflow_definition" not in result.output


def _builder_output() -> Dict[str, Any]:
    respond = builder_responder(["RICE", "RICE"])
    loader = SchemaLoader()

    def generated(component: str) -> Any:
        return full_instance(loader.get_resolved_schema(f"{component}_output_schema"))

    iterations = []
    for _ in SUBTASKS:
        iterations.append(
            {
                "method_recommender": generated("method_recommender"),
                "route_to_prompt_builder": {
                    "switch_value": "RICE",
                    "matched_case": "RICE",
                    "branch_executed": "rice_prompt_builder",
                    "branch_output": generated("rice_prompt_builder"),
                },
                "model_recommender": respond("model_recommender", generated("model_recommender")),
            }
        )
    return {
        "decomposition": respond("decompose_task", generated("task_decomposer")),
        "contracts": respond("design_contracts", generated("data_contract_designer")),
        "subtask_results": {"iterations": len(iterations), "results": iterations},
    }


class TestAssembleWorkflow:
    def test_missing_building_block(self) -> None:
        output = _builder_output()
        del output["contracts"]
        with pytest.raises(WorkflowAssemblyError, match="contracts"):
            assemble_workflow(CLARIFIER_OUTPUT, output)

    def test_result_count_must_match_subtasks(self) -> None:
        output = _builder_output()
        output["subtask_results"]["results"].pop()
        with pytest.raises(WorkflowAssemblyError, match="1 subtask results for 2"):
            assemble_workflow(CLARIFIER_OUTPUT, output)

    def test_reserved_subtask_id(self) -> None:
        output = _builder_output()
        output["contracts"]["enriched_subtasks"][0]["subtask_id"] = "workflow_input"
        with pytest.raises(WorkflowAssemblyError, match="reserved"):
            assemble_workflow(CLARIFIER_OUTPUT, output)

    def test_unknown_and_self_dependencies_are_dropped(self) -> None:
        output = _builder_output()
        output["contracts"]["enriched_subtasks"][1]["dependencies"] = [
            "write_presentation",
            "no_such_subtask",
            "extract_pain_points",
        ]
        definition = assemble_workflow(CLARIFIER_OUTPUT, output)
        assert definition["nodes"][1]["dependencies"] == ["extract_pain_points"]

    def test_critical_subtask_does_not_fail_gracefully(self) -> None:
        output = _builder_output()
        hints = output["contracts"]["enriched_subtasks"][0]["orchestration_hints"]
        hints["can_fail_gracefully"] = True
        definition = assemble_workflow(CLARIFIER_OUTPUT, output)
        assert definition["nodes"][0]["orchestration_hints"]["can_fail_gracefully"] is False
        assert hints["can_fail_gracefully"] is True

    def test_mapped_nodes_become_dependencies(self) -> None:
        output = _builder_output()
        output["contracts"]["enriched_subtasks"][1]["dependencies"] = []
        definition = assemble_workflow(CLARIFIER_OUTPUT, output)
        assert definition["nodes"][1]["dependencies"] == ["extract_pain_points"]

    def test_out_of_range_parameters_fall_back_to_the_prompt_builder(self) -> None:
        output = _builder_output()
        params = output["subtask_results"]["results"][0]["model_recommender"]["recommendation"]
        params["execution_parameters"]["max_tokens"] = 1  # below the node minimum of 100
        builder_config = output["subtask_results"]["results"][0]["route_to_prompt_builder"][
            "branch_output"
        ]["orchestration"]["execution_config"]
        builder_config["max_tokens"] = 1500
        definition = assemble_workflow(CLARIFIER_OUTPUT, output)
        assert definition["nodes"][0]["agent_component"]["execution_config"]["max_tokens"] == 1500

    def test_several_final_nodes_are_keyed_by_node_id(self) -> None:
        output = _builder_output()
        for subtask in output["contracts"]["enriched_subtasks"]:
            subtask["output_contract"]["is_final_output"] = True
        definition = assemble_workflow(CLARIFIER_OUTPUT, output)
        assert definition["workflow_output"]["source_nodes"] == [
            "extract_pain_points",
            "write_presentation",
        ]
        fields = [n["output_mapping"]["workflow_output_field"] for n in definition["nodes"]]
        assert fields == ["extract_pain_points", "write_presentation"]
        assert definition["workflow_output"]["schema"]["inline"]["required"] == fields

    def test_whole_workflow_input_source(self) -> None:
        output = _builder_output()
        contract = output["contracts"]["enriched_subtasks"][0]["input_contract"]
        contract["sources"] = {"comments": {"from": "workflow_input", "description": "All"}}
        definition = assemble_workflow(CLARIFIER_OUTPUT, output)
        schema = definition["workflow_input"]["schema"]["inline"]
        assert schema == {"type": "array", "items": {"type": "string"}}


class TestRenderSystemPrompt:
    def test_sections_bullets_and_fenced_json(self) -> None:
        text = render_system_prompt(
            {
                "role": "You are an analyst.",
                "instructions": ["Read the input", "Answer in JSON"],
                "context": {"business_purpose": "Find issues"},
                "output_specification": {"schema": {"type": "object"}},
                "unused": None,
            },
            "Analyze feedback",
        )
        assert text.startswith("# Analyze feedback\n\n## Role\n\nYou are an analyst.")
        assert "## Instructions\n\n- Read the input\n- Answer in JSON" in text
        assert "### Business purpose\n\nFind issues" in text
        assert '```json\n{\n  "type": "object"\n}\n```' in text
        assert "Unused" not in text

    def test_plain_string_is_kept(self) -> None:
        message = "# Analyst\n\nYou analyze customer feedback and report the top issues."
        assert render_system_prompt(message, "ignored") == message


class TestBuilderDefinition:
    """The bundled builder definition and build() error reporting."""

    def test_designer_writes_each_contract_once(self):
        schema = SchemaLoader().get_resolved_schema("data_contract_designer_output_schema")
        assert "data_contracts" not in schema["properties"]
        for example in schema["examples"]:
            Draft7Validator(schema).validate(example)

    def test_get_workflow_builder_definition(self) -> None:
        """The builder definition is a workflow with an id and nodes."""
        definition = get_workflow_builder_definition()
        assert isinstance(definition, dict)
        assert definition["workflow_id"] == "workflow_builder"
        assert definition["nodes"]

    def test_the_constant_is_deprecated(self) -> None:
        """``WORKFLOW_BUILDER_DEFINITION`` still works, with a warning that names the function."""
        with pytest.warns(DeprecationWarning, match=r"get_workflow_builder_definition\(\)"):
            from agent_framework.core import WORKFLOW_BUILDER_DEFINITION

        assert WORKFLOW_BUILDER_DEFINITION == get_workflow_builder_definition()

    def test_workflow_builder_definition_is_valid(self) -> None:
        """build() executes this definition, so it must validate against the workflow schema."""
        engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
        is_valid, errors = engine.validate(get_workflow_builder_definition())
        assert is_valid, errors

    def test_nodes_that_answer_for_the_whole_task_have_room_and_time(self) -> None:
        """Their answers grow with the task; all tokens fit in the timeout at 40 tokens/s."""
        nodes = {n["node_id"]: n for n in get_workflow_builder_definition()["nodes"]}
        for node_id in ("decompose_task", "design_contracts"):
            node = nodes[node_id]
            max_tokens = node["agent_component"]["execution_config"]["max_tokens"]
            assert max_tokens == 16000  # more is rejected by models with a 16k output limit
            assert node["timeout"]["unit"] == "seconds"
            assert node["timeout"]["value"] >= max_tokens / 40

    def test_build_returns_execution_result(self) -> None:
        """build() runs the builder workflow and reports failures as a result."""
        client = Mock(spec=OpenAI)
        client.chat.completions.create.side_effect = Exception("LLM unavailable")

        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, timeout_seconds=30, available_models=MODELS
        )

        assert isinstance(result, WorkflowExecutionResult)
        assert result.workflow_id == "workflow_builder"
        assert not result.success
        assert result.error


def _registry_model(model_id: str) -> Dict[str, Any]:
    """Model metadata as the model metadata curator stores it in the registry."""
    return {
        "model_id": model_id,
        "basic_info": {"context_window": 128000, "parameter_count": "32B"},
        # Strong everywhere, so the builder's own nodes can run on it as well
        "capability_scores": {
            capability: 0.95
            for capability in SchemaLoader().load_schema("common/enums")["$defs"][
                "model_capability"
            ]["enum"]
        },
        "domain_tags": ["general"],
        "performance_characteristics": {"inference_speed": "fast"},
        "constraints": {"max_tokens_limit": 8000},
    }


class TestAvailableModels:
    """The model recommender only chooses from real, available models."""

    @staticmethod
    def _recommending(*model_ids: str) -> Callable[[str, Any], Any]:
        """A builder responder whose model recommender answers the given ids (by_subtask)."""
        model_id = by_subtask(model_ids)
        base = builder_responder(["RICE", "Chain-of-Thought"])

        def respond(node_id: str, generated: Any) -> Any:
            generated = base(node_id, generated)
            if node_id == "model_recommender":
                generated["recommendation"]["selected_model"]["model_id"] = model_id()
            return generated

        return respond

    def test_without_models_build_refuses_before_any_llm_call(self) -> None:
        client = Mock(spec=OpenAI)
        with pytest.raises(WorkflowError, match="No models available"):
            WorkflowEngine(llm_client=client).build(CLARIFIER_OUTPUT)
        client.chat.completions.create.assert_not_called()

    def test_an_empty_registry_is_no_models(self, tmp_path: Any) -> None:
        engine = WorkflowEngine(
            llm_client=Mock(spec=OpenAI), model_registry_path=str(tmp_path / "models.db")
        )
        with pytest.raises(WorkflowError, match="No models available"):
            engine.build(CLARIFIER_OUTPUT)

    @staticmethod
    def _offered(engine: WorkflowEngine, monkeypatch: pytest.MonkeyPatch) -> List[Any]:
        """The available_models build() passes to the meta-workflow."""
        seen: List[Any] = []

        def execute(**kwargs: Any) -> Any:
            seen.append(kwargs["available"]["models"])
            return Mock(success=False, node_results={})

        monkeypatch.setattr(engine, "execute", execute)
        engine.build(CLARIFIER_OUTPUT)
        return seen[0]  # type: ignore[no-any-return]

    def test_without_registry_or_discovery_the_default_model_is_assumed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
        assert self._offered(engine, monkeypatch) == [assumed_model("gpt-4")]

    def test_registry_and_discovered_models_are_merged(
        self, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        db_path = str(tmp_path / "models.db")
        with ModelRegistry(db_path=db_path) as registry:
            registry.add_models([_registry_model("gpt-4o")])
        asked: List[Any] = []

        def discover(base_url: str, api_key: Any = None) -> List[Any]:
            asked.append((base_url, api_key))
            return [{"model_id": "gpt-4o"}, {"model_id": "served"}]

        monkeypatch.setattr("agent_framework.core.availability.discover_models", discover)
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=openai_client("http://localhost:1234/v1", "key"),
            model_registry_path=db_path,
        )
        offered = self._offered(engine, monkeypatch)
        assert asked == [("http://localhost:1234/v1/", "key")]
        # The registry's entry wins; the default model is not listed by either
        assert [m["model_id"] for m in offered] == ["gpt-4o", "served"]
        assert offered[0]["capabilities"]

    def test_a_server_that_cannot_list_models_falls_back(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def discover(base_url: str, api_key: Any = None) -> List[Any]:
            raise ModelDiscoveryError("down")

        monkeypatch.setattr("agent_framework.core.availability.discover_models", discover)
        engine = WorkflowEngine(
            default_model="m", llm_client=openai_client("http://localhost:1234/v1", "key")
        )
        assert self._offered(engine, monkeypatch) == [assumed_model("m")]

    def test_recommender_sees_the_models_and_is_restricted_to_them(self) -> None:
        client = scripted_llm(
            get_workflow_builder_definition(), builder_responder(["RICE", "Chain-of-Thought"])
        )
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert result.success, result.error
        recommender_prompts = [
            str(call.kwargs["messages"])
            for call in client.chat.completions.create.call_args_list
            if "Model Selection Specialist" in str(call.kwargs["messages"])
        ]
        assert len(recommender_prompts) == 2  # one per subtask
        assert all("local/qwen-32b" in prompt for prompt in recommender_prompts)

    def test_models_come_from_the_registry_by_default(self, tmp_path: Any) -> None:
        db_path = str(tmp_path / "models.db")
        with ModelRegistry(db_path=db_path) as registry:
            registry.add_models([_registry_model("local/qwen-32b"), _registry_model("gpt-4o")])
        client = scripted_llm(
            get_workflow_builder_definition(), builder_responder(["RICE", "Chain-of-Thought"])
        )
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=client, model_registry_path=db_path
        ).build(CLARIFIER_OUTPUT)
        assert result.success, result.error
        nodes = result.output["workflow_definition"]["nodes"]
        selected = {n["agent_component"]["model_requirements"]["selected_model"] for n in nodes}
        assert selected == {"gpt-4o"}

    def test_an_invented_model_is_corrected(self) -> None:
        # The first answer names a model that does not exist; the correction retry fixes it
        client = scripted_llm(
            get_workflow_builder_definition(),
            self._recommending("gpt-imaginary", "gpt-4o", "local/qwen-32b"),
        )
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert result.success, result.error
        nodes = result.output["workflow_definition"]["nodes"]
        selected = [n["agent_component"]["model_requirements"]["selected_model"] for n in nodes]
        assert selected == ["gpt-4o", "local/qwen-32b"]

    def test_a_model_that_never_becomes_available_fails_the_build(self) -> None:
        client = scripted_llm(
            get_workflow_builder_definition(), self._recommending("gpt-imaginary", "gpt-imaginary")
        )
        result = WorkflowEngine(default_model="gpt-4", llm_client=client).build(
            CLARIFIER_OUTPUT, available_models=MODELS
        )
        assert not result.success
        assert "model_recommender" in result.error
        assert "workflow_definition" not in result.output

    def test_the_builder_marks_model_ids_as_available(self) -> None:
        recommender = next(
            n
            for n in get_workflow_builder_definition()["nodes"]
            if n["node_id"] == "model_recommender"
        )
        assert recommender["input_mapping"]["available_models"] == {"from": "available.models"}
        schema = SchemaLoader().get_resolved_schema("model_recommender_output_schema")
        selected = schema["properties"]["recommendation"]["properties"]["selected_model"]
        assert selected["properties"]["model_id"]["x-available"] == "models"

    def test_an_invalid_built_workflow_keeps_its_definition(self) -> None:
        # An assembled workflow that is invalid fails the build; its output shows why
        client = scripted_llm(
            get_workflow_builder_definition(), builder_responder(["RICE", "Chain-of-Thought"])
        )
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client)
        engine.register_function(
            "assemble_workflow",
            lambda data, context: (_ for _ in ()).throw(
                FunctionError(
                    "invalid",
                    {"workflow_definition": {}, "validation": {"is_valid": False, "errors": ["x"]}},
                )
            ),
        )
        result = engine.build(CLARIFIER_OUTPUT, available_models=MODELS)
        assert not result.success
        assert result.output["validation"] == {"is_valid": False, "errors": ["x"]}

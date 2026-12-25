"""The available models and tools: x-available markers and available.* sources (#256)."""

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from agent_framework.core.availability import (
    apply_available,
    available_ids,
    uses_available,
)
from agent_framework.core.checkpoints import CheckpointStore
from agent_framework.core.data_router import DataRouter
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.workflow_engine import WorkflowEngine
from agent_framework.core.workflow_validator import WorkflowValidator
from agent_framework.dry_run import DryRunClient

MODELS = [
    {"model_id": "small", "capabilities": ["json_output"]},
    {"model_id": "tooled", "capabilities": ["json_output", "function_calling"]},
]
TOOLS = [
    {"tool_id": "fs/read", "side_effects": False},
    {"tool_id": "fs/write", "side_effects": True},
]
AVAILABLE = {"models": MODELS, "tools": TOOLS}


class TestIds:
    def test_a_kind_gives_all_its_ids(self) -> None:
        assert available_ids("models", AVAILABLE) == ["small", "tooled"]
        assert available_ids({"source": "tools"}, AVAILABLE) == ["fs/read", "fs/write"]

    def test_filters_narrow_the_records(self) -> None:
        tooled = {"source": "models", "capabilities": ["function_calling"]}
        assert available_ids(tooled, AVAILABLE) == ["tooled"]
        assert available_ids({"source": "tools", "side_effects": False}, AVAILABLE) == ["fs/read"]

    def test_an_unknown_kind_is_an_error(self) -> None:
        with pytest.raises(ValueError, match="x-available"):
            available_ids("prompts", AVAILABLE)


class TestApply:
    def test_a_string_becomes_one_of_the_ids(self) -> None:
        schema = {"type": "string", "x-available": "models"}
        assert apply_available(schema, AVAILABLE) == {**schema, "enum": ["small", "tooled"]}
        assert "enum" not in schema  # the given schema is not changed

    def test_array_items_and_their_properties(self) -> None:
        schema = {
            "type": "object",
            "properties": {
                "ids": {"type": "array", "items": {"type": "string", "x-available": "tools"}},
                "picked": {
                    "type": "array",
                    "maxItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {"tool_id": {"type": "string", "x-available": "tools"}},
                    },
                },
            },
        }
        applied = apply_available(schema, AVAILABLE)
        assert applied["properties"]["ids"]["items"]["enum"] == ["fs/read", "fs/write"]
        picked = applied["properties"]["picked"]
        assert picked["maxItems"] == 1  # how many may be chosen stays the schema's
        assert picked["items"]["properties"]["tool_id"]["enum"] == ["fs/read", "fs/write"]

    def test_an_existing_enum_is_narrowed(self) -> None:
        schema = {"type": "string", "enum": ["tooled", "gone"], "x-available": "models"}
        assert apply_available(schema, AVAILABLE)["enum"] == ["tooled"]

    def test_an_optional_field_without_a_choice_is_left_out(self) -> None:
        field = {"type": "string", "x-available": "tools"}
        schema = {"type": "object", "properties": {"tool": field, "name": {"type": "string"}}}
        assert list(apply_available(schema, {"tools": []})["properties"]) == ["name"]
        assert list(apply_available(schema, AVAILABLE)["properties"]) == ["tool", "name"]
        required = apply_available({**schema, "required": ["tool"]}, {"tools": []})
        assert required["properties"]["tool"]["enum"] == []

    def test_without_available_nothing_changes(self) -> None:
        schema = {"type": "string", "x-available": "models"}
        assert apply_available(schema, None) is schema


def _schema(schema: Dict[str, Any]) -> Dict[str, Any]:
    return {"source_type": "inline", "inline": schema}


def _task(node_id: str, output: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": [],
        "agent_component": {
            "system_prompt": {
                "source_type": "inline",
                "inline": f"You are the {node_id} node. Answer with JSON for the output schema.",
            },
            "input_schema": _schema({"type": "object"}),
            "output_schema": _schema(output),
            "model_requirements": {
                "required_capabilities": ["json_output"],
                "reasoning_depth": "basic",
            },
        },
        **extra,
    }


PICK = {
    "type": "object",
    "required": ["model"],
    "properties": {"model": {"type": "string", "x-available": "models"}},
}


def _workflow(*nodes: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "workflow_id": "pick_a_model",
        "workflow_name": "Pick a model",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": _schema({"type": "object"})},
        "workflow_output": {
            "schema": _schema({"type": "object"}),
            "source_nodes": [nodes[-1]["node_id"]],
        },
        "nodes": list(nodes),
    }


class TestUses:
    def resolve(self, source: Dict[str, Any]) -> Dict[str, Any]:
        result: Dict[str, Any] = source["inline"]
        return result

    def test_markers_sources_and_conditions(self) -> None:
        assert uses_available(_workflow(_task("pick", PICK)), self.resolve) == {"models"}
        mapped = _task("t", {}, input_mapping={"tools": {"from": "available.tools"}})
        assert uses_available(_workflow(mapped), self.resolve) == {"tools"}
        branch = {
            "node_id": "if_tools",
            "node_type": "conditional",
            "conditional_config": {"condition": "available.tools", "if_true": "t"},
        }
        assert uses_available({"nodes": [branch]}, self.resolve) == {"tools"}
        assert uses_available(_workflow(_task("plain", {"type": "object"})), self.resolve) == set()

    def test_sources_are_valid(self) -> None:
        node = _task(
            "pick",
            PICK,
            input_mapping={
                "models": {"from": "available.models"},
                "first": {"from": "available.tools.0"},
            },
        )
        valid, errors = WorkflowValidator().validate(_workflow(node))
        assert valid, errors


def test_the_router_gives_the_available_records() -> None:
    router = DataRouter({}, available=AVAILABLE)
    mapping = {"models": {"from": "available.models"}, "tools": {"from": "available.tools"}}
    assert router.route_input(mapping, "n") == {"models": MODELS, "tools": TOOLS}


class Scripted(DryRunClient):
    """Answers each request with the next scripted JSON and keeps its messages."""

    def __init__(self, *answers: Any) -> None:
        super().__init__()
        self.answers = list(answers)
        self.requests: List[str] = []
        base = self.chat.completions.create

        def create(**request: Any) -> Any:
            self.requests.append(json.dumps(request["messages"]))
            response = base(**request)
            response.choices[0].message.content = json.dumps(self.answers.pop(0))
            return response

        self.chat.completions.create = create


class TestRun:
    def test_a_marked_field_only_accepts_an_available_id(self) -> None:
        client = Scripted({"model": "gpt-9"}, {"model": "tooled"})
        engine = WorkflowEngine(llm_client=client, default_model="m")
        result = engine.execute(_workflow(_task("pick", PICK)), {}, available=AVAILABLE)
        assert result.success, result.error
        assert result.output["model"] == "tooled"
        assert len(client.requests) == 2  # the unknown model was corrected
        assert "one of ['small', 'tooled']" in client.requests[0]  # the enum is in the prompt

    def test_a_node_gets_the_records(self) -> None:
        node = _task(
            "pick",
            PICK,
            input_mapping={"models": {"from": "available.models"}},
        )
        client = Scripted({"model": "small"})
        engine = WorkflowEngine(llm_client=client, default_model="m")
        assert engine.execute(_workflow(node), {}, available=AVAILABLE).success
        assert '\\"function_calling\\"' in client.requests[0]

    def test_without_given_models_the_default_model_is_assumed(self) -> None:
        engine = WorkflowEngine(llm_client=Scripted({"model": "m"}), default_model="m")
        result = engine.execute(_workflow(_task("pick", PICK)), {})
        assert result.success, result.error

    def test_a_run_without_models_fails_at_its_start(self) -> None:
        client = Scripted()
        result = WorkflowEngine(llm_client=client).execute(
            _workflow(_task("pick", PICK)), {}, available={"tools": TOOLS}
        )
        assert not result.success and "No models available" in (result.error or "")
        assert client.requests == []

    def test_a_run_keeps_what_it_chose_from(self, tmp_path: Path) -> None:
        class Kept(CheckpointStore):
            def clear(self, run_id: str) -> int:
                return 0  # the worker died: the run's records outlive it

        checkpoints = Kept(TinyDBEngine(str(tmp_path / "status.json")))
        workflow = _workflow(_task("pick", PICK))
        first = WorkflowEngine(
            llm_client=Scripted({"model": "small"}), default_model="m", checkpoints=checkpoints
        )
        assert first.execute(workflow, {}, run_id="r1", available=AVAILABLE).success
        assert checkpoints.available("r1") == AVAILABLE

    def test_a_resumed_run_chooses_from_what_it_kept(self, tmp_path: Path) -> None:
        checkpoints = CheckpointStore(TinyDBEngine(str(tmp_path / "status.json")))
        checkpoints.save_available("r1", AVAILABLE)
        client = Scripted({"model": "small"})
        engine = WorkflowEngine(llm_client=client, default_model="m", checkpoints=checkpoints)
        other = {"models": [{"model_id": "other", "capabilities": []}]}
        result = engine.execute(_workflow(_task("pick", PICK)), {}, run_id="r1", available=other)
        assert result.success, result.error
        assert len(client.requests) == 1  # "small" is one of the kept models

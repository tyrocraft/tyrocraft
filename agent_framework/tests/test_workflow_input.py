"""workflow_input.validation: converting input given as strings (#434), and settings
that no longer exist (#435, #437)."""

import copy
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from agent_framework.core.checkpoints import CheckpointStore
from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.schema_validator import SchemaValidator
from agent_framework.core.workflow_engine import WorkflowEngine

INPUT_SCHEMA = {
    "type": "object",
    "required": ["n"],
    "properties": {"n": {"type": "integer"}, "rows": {"$ref": "#/definitions/rows"}},
    "definitions": {
        "rows": {"type": "array", "items": {"properties": {"ok": {"type": "boolean"}}}}
    },
}


def _workflow(validation: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    workflow: Dict[str, Any] = {
        "workflow_id": "typed",
        "workflow_name": "Typed",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": INPUT_SCHEMA}},
        "workflow_output": {
            "schema": {"source_type": "inline", "inline": {"type": "object"}},
            "source_nodes": ["keep"],
        },
        "nodes": [
            {
                "node_id": "keep",
                "node_type": "function",
                "dependencies": [],
                "input_mapping": {"given": {"from": "workflow_input"}},
                "function_config": {"function": "keep"},
            }
        ],
    }
    if validation is not None:
        workflow["workflow_input"]["validation"] = validation
    return workflow


def _engine(seen: List[Any], **options: Any) -> WorkflowEngine:
    engine = WorkflowEngine(llm_client=MagicMock(), default_model="m", **options)

    def keep(data: Dict[str, Any], context: Any) -> Dict[str, Any]:
        seen.append(data["given"])
        return {}

    engine.register_function("keep", keep)
    engine.register_hook("start", lambda context: seen.append(context["workflow_input"]))
    return engine


def test_nodes_and_the_start_hook_get_the_converted_input() -> None:
    seen: List[Any] = []
    engine = _engine(seen)
    workflow = {**_workflow({"coerce_types": True}), "hooks": {"on_start": "start"}}
    given = {"n": "5", "rows": [{"ok": "true"}]}
    before = copy.deepcopy(given)

    assert engine.preflight(workflow, given) == []
    result = engine.execute(workflow, given)

    assert result.success, result.error
    assert seen == [{"n": 5, "rows": [{"ok": True}]}] * 2
    assert given == before


@pytest.mark.parametrize(
    "validation, value",
    [(None, "5"), ({}, "5"), ({"coerce_types": False}, "5"), ({"coerce_types": True}, "abc")],
)
def test_a_string_is_refused_if_not_converted(validation: Any, value: str) -> None:
    seen: List[Any] = []
    engine = _engine(seen)
    workflow, given = _workflow(validation), {"n": value}

    errors = engine.preflight(workflow, given)

    assert len(errors) == 1
    assert errors[0].startswith(f"Input validation: At 'n': '{value}' is not of type 'integer'")
    assert errors[0] in str(engine.execute(workflow, given).error)
    assert seen == []


def test_the_checkpoint_keeps_the_input_as_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A resumed parent finds its child run by the input it gave it."""
    kept: List[Any] = []
    checkpoints = CheckpointStore(TinyDBEngine(str(tmp_path / "runs.json")))
    monkeypatch.setattr(checkpoints, "mark_started", lambda *args: kept.append(args[2]))

    _engine([], checkpoints=checkpoints).execute(_workflow({"coerce_types": True}), {"n": "5"})

    assert kept == [{"n": "5"}]


def _definitions(schema: Dict[str, Any]) -> Dict[str, Any]:
    return {"definitions": schema.get("definitions", {})}


@pytest.mark.parametrize(
    "schema, value, expected",
    [
        ({"type": "integer"}, "-5", -5),
        ({"type": "number"}, "5", 5),
        ({"type": "number"}, "0.5", 0.5),
        ({"type": "boolean"}, "false", False),
        ({"type": ["integer", "null"]}, "5", 5),
        ({"allOf": [{"type": "integer"}, {"minimum": 1}]}, "5", 5),
        ({"anyOf": [{"type": "integer"}, {"type": "number"}]}, "0.5", 0.5),
        ({"oneOf": [{"type": "null"}, {"type": "boolean"}]}, "true", True),
        (
            {"anyOf": [{"$ref": "#/definitions/n"}], "definitions": {"n": {"type": "integer"}}},
            "5",
            5,
        ),
        # Already valid
        ({"type": ["integer", "string"]}, "5", "5"),
        ({"anyOf": [{"type": "integer"}, {"type": "string"}]}, "5", "5"),
        ({"type": "string"}, "5", "5"),
        # Would lose something, or is no such value
        ({"type": "integer"}, "5.0", "5.0"),
        ({"type": "integer"}, "007", "007"),
        ({"type": "integer"}, "true", "true"),
        ({"type": "integer"}, "", ""),
        ({"type": "integer"}, "9" * 5000, "9" * 5000),
        ({"type": "number"}, "NaN", "NaN"),
        ({"type": "number"}, "1e999", "1e999"),
        ({"type": "number"}, "[" * 200_000, "[" * 200_000),
        ({"type": "boolean"}, "1", "1"),
        ({"type": "boolean"}, "True", "True"),
        # Only strings are converted, and only to these types
        ({"type": "string"}, 5, 5),
        ({"type": "boolean"}, 1, 1),
        ({"type": "null"}, "null", "null"),
        ({"type": "array"}, "[1]", "[1]"),
    ],
)
def test_coerce_types(schema: Dict[str, Any], value: Any, expected: Any) -> None:
    """At the root, in an object and in an array; converting twice changes nothing."""
    nested = {"properties": {"list": {"items": schema}}, **_definitions(schema)}
    for data, by, result in (
        (value, schema, expected),
        ({"list": [value]}, nested, {"list": [expected]}),
    ):
        once = SchemaValidator.coerce_types(data, by)
        assert once == result
        assert type(once) is type(result)
        assert SchemaValidator.coerce_types(once, by) == once


def test_coerce_types_chooses_the_alternative_that_fits() -> None:
    def kind(name: str, value_type: str) -> Dict[str, Any]:
        return {"properties": {"kind": {"const": name}, "value": {"type": value_type}}}

    schema = {
        "properties": {"count": {"type": "integer"}},
        "oneOf": [kind("flag", "boolean"), kind("size", "number")],
    }
    data = {"kind": "size", "value": "2", "count": "3"}
    assert SchemaValidator.coerce_types(data, schema) == {"kind": "size", "value": 2, "count": 3}
    # No alternative fits: left for validation to report
    data = {"kind": "other", "value": "2", "count": "3"}
    assert SchemaValidator.coerce_types(data, schema) == {**data, "count": 3}


@pytest.mark.parametrize("value", [True, False])
@pytest.mark.parametrize(
    "setting", ["workflow_input.validation.strict", "global_config.retry_failed_workflow"]
)
def test_a_removed_setting_is_refused_with_what_to_do(setting: str, value: bool) -> None:
    section, name = setting.rsplit(".", 1)
    workflow = _workflow({name: value} if name == "strict" else None)
    if section == "global_config":
        workflow[section] = {name: value}

    valid, errors = _engine([]).validate(workflow)

    assert not valid
    assert [e for e in errors if "no longer exists" in e] == [
        f"'{setting}' no longer exists. It never had an effect: "
        "delete it from the workflow, which then runs as before"
    ]


def test_the_assembler_may_only_write_input_settings_the_engine_knows() -> None:
    """Otherwise its workflow is refused later, when the model can no longer correct it."""
    loader = SchemaLoader()
    settings = [
        loader.load_schema("workflow_definition_schema.json")["properties"],
        loader.load_schema("workflow_assembler_output_schema.json")["properties"][
            "workflow_definition"
        ]["properties"],
    ]
    for properties in settings:
        validation = properties["workflow_input"]["properties"]["validation"]
        assert list(validation["properties"]) == ["coerce_types"]
        assert validation["additionalProperties"] is False

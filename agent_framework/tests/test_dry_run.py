"""Tests for the dry-run stand-in (agent_framework.dry_run)."""

import json
from pathlib import Path

import pytest

from agent_framework.basic_tools_server import build_server
from agent_framework.core import WorkflowEngine
from agent_framework.dry_run import DryRunClient, full_instance, minimal_instance
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR


def test_answers_with_the_smallest_valid_output() -> None:
    schema = {
        "type": "object",
        "required": ["label", "score", "tags"],
        "properties": {
            "label": {"enum": ["bug", "feature"]},
            "score": {"type": "number", "minimum": 1},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "note": {"type": "string"},
        },
    }
    response = DryRunClient().chat.completions.create(
        model="dry-run", messages=[], response_format={"json_schema": {"schema": schema}}
    )

    assert json.loads(response.choices[0].message.content) == {
        "label": "bug",
        "score": 1,
        "tags": ["x"],
    }
    assert (
        minimal_instance(
            {"$ref": "#/$defs/a", "$defs": {"a": {"const": 3}}}, {"$defs": {"a": {"const": 3}}}
        )
        == 3
    )


def test_needs_an_output_schema() -> None:
    with pytest.raises(RuntimeError, match="nodes that call tools"):
        DryRunClient().chat.completions.create(model="dry-run", messages=[])


def _with_example_input(path: Path) -> bool:
    return bool(json.loads(path.read_text(encoding="utf-8"))["workflow_input"].get("examples"))


@pytest.mark.parametrize(
    "path",
    [p for p in sorted(EXAMPLES_DIR.glob("*.json")) if _with_example_input(p)],
    ids=lambda p: p.stem,
)
def test_dry_runs_every_bundled_example_with_an_example_input(path: Path) -> None:
    workflow = json.loads(path.read_text(encoding="utf-8"))
    engine = WorkflowEngine(
        llm_client=DryRunClient(),
        default_model="dry-run",
        mcp_servers={"basic-tools": build_server()},
    )

    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])

    assert result.success, result.error


def test_full_instance_fills_every_property_and_common_patterns() -> None:
    schema = {
        "type": "object",
        "properties": {
            "version": {"type": "string", "pattern": r"^\d+\.\d+\.\d+$"},
            "items": {"type": "array", "items": {"type": "integer", "minimum": 2}},
        },
    }
    assert full_instance(schema) == {"version": "1.0.0", "items": [2]}


def test_minimal_instances_honour_min_properties_and_pattern_examples() -> None:
    schema = {
        "type": "object",
        "minProperties": 2,
        "properties": {"a": {"type": "integer"}},
        "additionalProperties": {
            "type": "string",
            "pattern": "^workflow_input(\\.\\w+)*$",
            "examples": ["workflow_input.text"],
        },
    }

    assert minimal_instance(schema, schema) == {"a": 0, "field_2": "workflow_input.text"}
    assert minimal_instance({"type": "object", "minProperties": 1}, {}) == {"field_1": "x"}

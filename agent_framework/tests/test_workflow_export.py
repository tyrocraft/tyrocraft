"""Tests for inline_references: self-contained workflow definitions."""

import json
from pathlib import Path
from typing import Any, Dict, Tuple

import pytest

from agent_framework.application.workflow_export import UnresolvedReferences, inline_references
from agent_framework.core import PREBUILT_WORKFLOWS_DIR, WorkflowEngine, WorkflowValidator
from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.dry_run import DryRunClient
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR

PROMPT = "You summarize a text into a short headline. Answer with JSON that fits the schema."
#: A schema of yours, with a $ref into the bundled common/ schemas
SUMMARY = {
    "type": "object",
    "required": ["headline"],
    "properties": {"headline": {"$ref": "common/fields.json#/$defs/short_description"}},
}


def _project(tmp_path: Path) -> Tuple[Path, Path]:
    """Your schema and prompt directories: a schema, a prompt, and a shadowed bundled schema."""
    schemas, prompts = tmp_path / "schemas", tmp_path / "prompts"
    schemas.mkdir()
    (schemas / "summary_output.json").write_text(json.dumps(SUMMARY))
    shadow = {"title": "mine", "type": "object"}
    (schemas / "task_clarifier_input_schema.json").write_text(json.dumps(shadow))
    (prompts / "summarizer").mkdir(parents=True)
    (prompts / "summarizer" / "system.md").write_text(PROMPT)
    return schemas, prompts


def _workflow() -> Dict[str, Any]:
    """single_task_summary, with file references to your files and to bundled ones."""
    workflow = json.loads((EXAMPLES_DIR / "single_task_summary.json").read_text())
    summary = {"source_type": "file", "file_path": "summary_output.json"}
    workflow["workflow_output"]["schema"] = summary
    component = workflow["nodes"][0]["agent_component"]
    component["output_schema"] = summary
    component["system_prompt"] = {"source_type": "file", "file_path": "summarizer/system.md"}
    component["correction_prompt"] = {"source_type": "component", "component": "task_clarifier"}
    return workflow


def _sources(definition: Dict[str, Any]) -> set[str]:
    """The source types of every schema and prompt source in the definition."""
    found = set()

    def visit(value: Any) -> None:
        if isinstance(value, dict):
            if "source_type" in value:
                found.add(value["source_type"])
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit({k: v for k, v in definition.items() if k != "metadata"})
    return found


def test_self_contained_validates_and_dry_runs_without_your_directories(tmp_path: Path) -> None:
    schemas, prompts = _project(tmp_path)
    workflow = _workflow()

    exported = inline_references(workflow, SchemaLoader(schemas), PromptLoader(prompts))

    assert _sources(exported) == {"inline"}
    node = exported["nodes"][0]["agent_component"]
    assert node["system_prompt"]["inline"] == PROMPT
    assert node["correction_prompt"]["inline"].startswith("#")  # the bundled prompt's text
    headline = node["output_schema"]["inline"]["properties"]["headline"]
    assert "$ref" not in json.dumps(node) and headline["type"] == "string"
    assert workflow["nodes"][0]["agent_component"]["output_schema"]["source_type"] == "file"
    assert WorkflowValidator().validate(exported) == (True, [])
    engine = WorkflowEngine(llm_client=DryRunClient(), default_model="dry-run")
    result = engine.execute(exported, exported["workflow_input"]["examples"][0])
    assert result.success, result.error


def test_what_was_inlined_is_recorded(tmp_path: Path) -> None:
    schemas, prompts = _project(tmp_path)

    exported = inline_references(_workflow(), SchemaLoader(schemas), PromptLoader(prompts))

    record = exported["metadata"]["exported"]
    assert record["exported_at"]
    assert {(e["where"], e["file"], e["origin"]) for e in record["inlined"]} == {
        ("workflow_output.schema", "summary_output.json", "yours"),
        ("summarize.agent_component.output_schema", "summary_output.json", "yours"),
        ("summarize.agent_component.system_prompt", "summarizer/system.md", "yours"),
        ("summarize.agent_component.correction_prompt", "task_clarifier/system.md", "bundled"),
    }


def test_your_file_shadowing_a_bundled_one_is_inlined(tmp_path: Path) -> None:
    schemas, prompts = _project(tmp_path)
    workflow = _workflow()
    source = {"source_type": "file", "file_path": "task_clarifier_input_schema.json"}
    workflow["workflow_output"]["schema"] = source
    workflow["nodes"][0]["agent_component"]["output_schema"] = source

    exported = inline_references(workflow, SchemaLoader(schemas), PromptLoader(prompts))
    bundled = inline_references(workflow, SchemaLoader([tmp_path / "e"]), PromptLoader(prompts))

    assert exported["workflow_output"]["schema"]["inline"]["title"] == "mine"
    assert exported["metadata"]["exported"]["inlined"][0]["origin"] == "yours"
    assert bundled["workflow_output"]["schema"]["inline"].get("title") != "mine"


def test_unresolvable_references_name_every_one(tmp_path: Path) -> None:
    workflow = _workflow()  # your files, but only the bundled directories

    with pytest.raises(UnresolvedReferences) as caught:
        inline_references(workflow, SchemaLoader([tmp_path / "empty"]), PromptLoader())

    missing = caught.value.missing
    assert len(missing) == 3
    assert any(m.startswith("workflow_output.schema: summary_output.json") for m in missing)
    assert any("summarizer/system.md" in m for m in missing)


@pytest.mark.parametrize(
    "source",
    [
        {"source_type": "file", "file_path": "../outside.json"},
        {"source_type": "reference", "reference": "../outside.json#/x"},
    ],
)
def test_paths_cannot_leave_the_schema_directories(tmp_path: Path, source: Dict[str, Any]) -> None:
    schemas, _ = _project(tmp_path)
    (tmp_path / "outside.json").write_text(json.dumps({"type": "object", "x": {}}))
    workflow = _workflow()
    workflow["workflow_output"]["schema"] = source

    with pytest.raises(UnresolvedReferences, match="outside"):
        inline_references(workflow, SchemaLoader(schemas), PromptLoader())


def test_human_action_response_schemas_are_inlined(tmp_path: Path) -> None:
    schemas, _ = _project(tmp_path)
    workflow = {
        "workflow_id": "w",
        "nodes": [
            {
                "node_id": "ask",
                "node_type": "human",
                "human_config": {
                    "actions": [
                        {
                            "id": "ok",
                            "response_schema": {
                                "source_type": "file",
                                "file_path": "summary_output.json",
                            },
                        }
                    ]
                },
            }
        ],
    }

    exported = inline_references(workflow, SchemaLoader(schemas))

    action = exported["nodes"][0]["human_config"]["actions"][0]
    assert action["response_schema"]["inline"]["required"] == ["headline"]


def test_a_prebuilt_workflow_exports_self_contained() -> None:
    workflow = json.loads((PREBUILT_WORKFLOWS_DIR / "clarify_task.json").read_text())

    exported = inline_references(workflow)

    assert _sources({k: v for k, v in exported.items() if k != "workflow_input"}) == {"inline"}
    assert WorkflowValidator().validate(exported) == (True, [])
    assert all(e["origin"] == "bundled" for e in exported["metadata"]["exported"]["inlined"])

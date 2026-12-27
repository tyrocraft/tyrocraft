"""WorkflowAssembler end to end with a mock LLM.

The canned LLM answers wrap the bundled example workflows in the assembler's
output envelope, so the test checks that the assembler output schema accepts
real workflows and that the assembled definition passes ``engine.validate()``.
"""

import copy
import json
from pathlib import Path
from typing import Any, Dict
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.components import WorkflowAssembler
from agent_framework.core import OutputValidationError, WorkflowEngine

PACKAGE_DIR = Path(__file__).resolve().parent.parent
EXAMPLE_WORKFLOWS = [
    *sorted((PACKAGE_DIR / "workflows" / "templates").glob("*.json")),
    *sorted((PACKAGE_DIR / "examples" / "workflows").glob("*.json")),
]


def _schema_example(name: str) -> Dict[str, Any]:
    with open(PACKAGE_DIR / "schemas" / f"workflow_assembler_{name}_schema.json") as f:
        return json.load(f)["examples"][0]


def _assembler(answer: Dict[str, Any]) -> WorkflowAssembler:
    client = Mock(spec=OpenAI)
    response = Mock()
    response.choices = [Mock()]
    response.choices[0].message.content = json.dumps(answer)
    response.usage.total_tokens = 1
    client.chat.completions.create.return_value = response
    return WorkflowAssembler(client, llm_parameters={"model": "gpt-4"}, max_retries=1)


def _answer(workflow: Dict[str, Any]) -> Dict[str, Any]:
    """The assembler output envelope (report and metadata) around ``workflow``."""
    answer = _schema_example("output")
    answer["workflow_definition"] = workflow
    answer["assembly_report"]["nodes_created"] = len(workflow["nodes"])
    return answer


@pytest.mark.parametrize("path", EXAMPLE_WORKFLOWS, ids=lambda path: path.name)
def test_assembled_workflow_passes_engine_validate(path: Path) -> None:
    with open(path) as f:
        workflow = json.load(f)
    for node in workflow["nodes"]:  # the builder has to say what the model needs, people needn't
        if node["node_type"] == "task":
            needs = {"required_capabilities": ["json_output"], "reasoning_depth": "basic"}
            node["agent_component"].setdefault("model_requirements", needs)

    result = _assembler(_answer(workflow)).execute(_schema_example("input"))

    assert result["workflow_definition"] == workflow
    engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
    assert engine.validate(result["workflow_definition"]) == (True, [])


def test_output_schema_rejects_keys_the_definition_schema_rejects() -> None:
    workflow = copy.deepcopy(_schema_example("output")["workflow_definition"])
    workflow["workflow_output"]["unknown"] = True
    engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
    assert not engine.validate(workflow)[0]

    with pytest.raises(OutputValidationError):
        _assembler(_answer(workflow)).execute(_schema_example("input"))


@pytest.mark.parametrize("change", [{"model_requirements": None}, {"inline": "Too short"}])
def test_a_generated_task_node_is_checked_more_strictly_than_a_written_one(change: Any) -> None:
    workflow = copy.deepcopy(_schema_example("output")["workflow_definition"])
    component = next(n["agent_component"] for n in workflow["nodes"] if n["node_type"] == "task")
    if "inline" in change:
        component["system_prompt"] = {"source_type": "inline", **change}
    else:
        del component["model_requirements"]
    engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock(spec=OpenAI))
    assert engine.validate(workflow) == (True, [])
    with pytest.raises(OutputValidationError):
        _assembler(_answer(workflow)).execute(_schema_example("input"))

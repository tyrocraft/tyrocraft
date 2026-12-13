"""Tests for agent_framework.visualization (Mermaid diagrams of workflows)."""

import json
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.tests.test_example_workflows import (
    ALL_WORKFLOWS,
    EXAMPLES_DIR,
    schema_driven_llm,
)
from agent_framework.visualization import node_status, to_mermaid


def _load(path: Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def _subgraph(diagram: str, node_id: str) -> List[str]:
    """The lines between a subgraph's header and its end."""
    lines = diagram.splitlines()
    start = next(
        i for i, line in enumerate(lines) if line.strip().startswith(f"subgraph {node_id}[")
    )
    indent = lines[start].index("subgraph")
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == " " * indent + "end")
    return [line.strip() for line in lines[start + 1 : end]]


def _task(node_id: str, **fields: Any) -> Dict[str, Any]:
    return {"node_id": node_id, "node_type": "task", **fields}


@pytest.mark.parametrize("path", ALL_WORKFLOWS, ids=lambda p: p.name)
def test_every_example_renders_nodes_and_dependencies(path: Path) -> None:
    workflow = _load(path)
    diagram = to_mermaid(workflow)

    assert diagram.startswith("flowchart TD\n")
    for node in workflow["nodes"]:
        node_id = node["node_id"]
        defined = rf"^\s*(subgraph )?{node_id}[\[{{]"
        assert len(re.findall(defined, diagram, re.MULTILINE)) == 1, node_id
        for dependency in node.get("dependencies", []):
            assert f"    {dependency} --> {node_id}\n" in diagram
    assert "classDef not_run" in diagram


def test_triage_shapes_branches_containers_and_outputs() -> None:
    diagram = to_mermaid(_load(EXAMPLES_DIR / "support_ticket_triage.json"))

    assert '    classify_ticket["classify_ticket"]\n' in diagram
    assert '    route_by_category{{"route_by_category"}}\n' in diagram
    assert '    check_urgency{"check_urgency"}\n' in diagram
    assert '    assemble_context[/"assemble_context"\\]\n' in diagram
    assert '    route_by_category -->|"billing"| handle_billing\n' in diagram
    assert '    route_by_category -->|"technical"| handle_technical\n' in diagram
    assert '    route_by_category -->|"default"| handle_general\n' in diagram
    assert '    check_urgency -->|"true"| escalate\n' in diagram
    assert '    check_urgency -->|"false"| standard_sla\n' in diagram
    assert _subgraph(diagram, "gather_context") == [
        'find_articles["find_articles"]',
        'account_hints["account_hints"]',
    ]
    assert _subgraph(diagram, "summarize_history") == ['summarize_message["summarize_message"]']
    assert '    subgraph gather_context["gather_context (group)"]\n' in diagram
    assert "    gather_context --> assemble_context\n" in diagram
    assert "    class compose_reply output\n" in diagram


def test_nested_containers_fallbacks_and_reserved_ids() -> None:
    workflow = {
        "nodes": [
            {"node_id": "outer", "node_type": "group", "group_nodes": ["inner", "first"]},
            {"node_id": "inner", "node_type": "loop", "loop_config": {"loop_body": ["body"]}},
            _task("first", error_handling={"strategy": "fallback", "fallback_node": "end"}),
            _task("body"),
            _task("end"),
            {
                "node_id": "pick",
                "node_type": "switch",
                "dependencies": ["outer"],
                "switch_config": {"switch_field": "x", "cases": {'say "hi"': "first"}},
            },
        ]
    }
    diagram = to_mermaid(workflow)

    assert _subgraph(diagram, "outer") == [
        'subgraph inner["inner (loop)"]',
        'body["body"]',
        "end",
        'first["first"]',
    ]
    assert '    end_["end"]\n' in diagram
    assert '    first -.->|"fallback"| end_\n' in diagram
    assert '    pick -->|"say #quot;hi#quot;"| first\n' in diagram
    assert "    outer --> pick\n" in diagram


def test_node_status_takes_the_worst_execution() -> None:
    runs = [
        {"node_id": "loop_body", "status": "succeeded"},
        {"node_id": "loop_body", "status": "failed"},
        {"node_id": "loop_body", "status": "succeeded"},
        {"node_id": "flaky", "status": "succeeded"},
        {"node_id": "flaky", "status": "skipped"},
        {"node_id": "busy", "status": "succeeded"},
        {"node_id": "busy", "status": "running"},
        {"node_id": "done", "status": "succeeded"},
        {"node_id": "odd", "status": "unknown"},
        {"status": "failed"},
    ]

    assert node_status(runs) == {
        "loop_body": "failed",
        "flaky": "skipped",
        "busy": "running",
        "done": "succeeded",
    }


def test_status_colours_a_recorded_run() -> None:
    workflow = _load(EXAMPLES_DIR / "support_ticket_triage.json")
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        default_model="gpt-4", llm_client=schema_driven_llm(workflow), status_logger=status
    )
    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
    assert result.success, result.error

    statuses = node_status(status.get_node_runs(result.metadata["run_id"]))
    diagram = to_mermaid(workflow, statuses)
    classes = {
        name: set(ids.split(","))
        for ids, name in re.findall(r"^    class (\S+) (\S+)$", diagram, re.MULTILINE)
    }

    assert {"classify_ticket", "summarize_message", "gather_context", "find_articles"} <= (
        classes["succeeded"]
    )
    assert classes["output"] == {"compose_reply"}
    ran = set(statuses)
    not_run = {node["node_id"] for node in workflow["nodes"]} - ran
    assert not_run and classes["not_run"] == not_run
    assert "handle_technical" in not_run


def test_no_status_classes_without_node_status() -> None:
    diagram = to_mermaid({"nodes": [_task("only")]})

    assert "class only output" in diagram
    assert not re.search(r"^    class \S+ (succeeded|not_run)$", diagram, re.MULTILINE)

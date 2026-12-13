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


def _classes(diagram: str) -> Dict[str, set[str]]:
    """Mermaid class name -> the IDs given that class."""
    classes: Dict[str, set[str]] = {}
    for ids, name in re.findall(r"^    class (\S+) (\S+)$", diagram, re.MULTILINE):
        classes.setdefault(name, set()).update(ids.split(","))
    return classes


@pytest.mark.parametrize("path", ALL_WORKFLOWS, ids=lambda p: p.name)
def test_every_example_renders_nodes_events_and_dependencies(path: Path) -> None:
    workflow = _load(path)
    diagram = to_mermaid(workflow)

    assert diagram.startswith('flowchart TD\n    START((" "))\n')
    for node in workflow["nodes"]:
        node_id = node["node_id"]
        defined = rf"^\s*(subgraph )?{node_id}[\[({{]"
        assert len(re.findall(defined, diagram, re.MULTILINE)) == 1, node_id
        if node.get("dependencies"):
            assert f" --> {node_id}\n" in diagram, node_id
    assert "    START --> " in diagram
    assert re.search(r"^    END_\w+\(\(\(", diagram, re.MULTILINE)
    assert "classDef not_run" in diagram


def test_triage_is_drawn_as_bpmn() -> None:
    diagram = to_mermaid(_load(EXAMPLES_DIR / "support_ticket_triage.json"))

    # Start event before the top-level nodes without dependencies
    assert "    START --> classify_ticket\n" in diagram
    assert "    START --> summarize_history\n" in diagram
    # Rounded tasks, aggregator marker
    assert '    classify_ticket("classify_ticket")\n' in diagram
    assert '    assemble_context("Σ assemble_context")\n' in diagram
    # Exclusive gateways with labelled branches
    assert '    route_by_category{"×<br/>route_by_category"}\n' in diagram
    assert '    check_urgency{"×<br/>check_urgency"}\n' in diagram
    assert '    route_by_category -->|"billing"| handle_billing\n' in diagram
    assert '    route_by_category -->|"default"| handle_general\n' in diagram
    assert '    check_urgency -->|"false"| standard_sla\n' in diagram
    # Parallel group: split and join gateways, no box
    assert '    gather_context{"+<br/>gather_context"}\n' in diagram
    assert '    JOIN_gather_context{"+"}\n' in diagram
    assert "subgraph gather_context" not in diagram
    for member in ("find_articles", "account_hints"):
        assert f"    gather_context --> {member}\n" in diagram
        assert f"    {member} --> JOIN_gather_context\n" in diagram
    assert "    classify_ticket --> gather_context\n" in diagram
    assert "    JOIN_gather_context --> assemble_context\n" in diagram
    # Loop: a dashed box marked ↻
    assert _subgraph(diagram, "summarize_history") == ['summarize_message("summarize_message")']
    assert '    subgraph summarize_history["↻ summarize_history"]\n' in diagram
    assert "    style summarize_history stroke-dasharray:5 4\n" in diagram
    # An end event after the output node, no output border
    assert '    END_compose_reply((("&nbsp;")))\n' in diagram
    assert "    compose_reply --> END_compose_reply\n" in diagram
    classes = _classes(diagram)
    assert classes["end_event"] == {"END_compose_reply"}
    assert classes["event"] == {"START"}
    assert classes["box"] == {"summarize_history"}
    assert {"route_by_category", "check_urgency", "gather_context", "JOIN_gather_context"} == (
        classes["gateway"]
    )
    assert "output" not in classes


def test_sequential_groups_nesting_fallbacks_and_reserved_ids() -> None:
    workflow = {
        "nodes": [
            {"node_id": "outer", "node_type": "group", "group_nodes": ["inner", "first"]},
            {"node_id": "inner", "node_type": "loop", "loop_config": {"loop_body": ["fan"]}},
            {
                "node_id": "fan",
                "node_type": "group",
                "group_execution": "parallel",
                "group_nodes": ["body", "other"],
            },
            _task("first", error_handling={"strategy": "fallback", "fallback_node": "end"}),
            _task("body"),
            _task("other"),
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

    # A sequential group is a box with its members chained in order
    assert _subgraph(diagram, "outer") == [
        'subgraph inner["↻ inner"]',
        'fan{"+<br/>fan"}',
        'body("body")',
        'other("other")',
        'JOIN_fan{"+"}',
        "end",
        'first("first")',
    ]
    assert '    subgraph outer["outer"]\n' in diagram
    assert "    inner --> first\n" in diagram
    assert "    fan --> body\n" in diagram and "    other --> JOIN_fan\n" in diagram
    assert _classes(diagram)["box"] == {"outer", "inner"}
    # Reserved Mermaid word, fallback, quotes in labels
    assert '    end_("end")\n' in diagram
    assert '    first -.->|"fallback"| end_\n' in diagram
    assert '    pick -->|"say #quot;hi#quot;"| first\n' in diagram
    assert "    outer --> pick\n" in diagram
    assert "    START --> outer\n" in diagram


def test_a_loop_without_a_body_is_a_task_with_a_loop_marker() -> None:
    workflow = _load(EXAMPLES_DIR / "workflow_builder_template.json")
    diagram = to_mermaid(workflow)

    assert '    method_recommender_parallel("↻ method_recommender_parallel")\n' in diagram
    assert "subgraph method_recommender_parallel" not in diagram
    assert "method_recommender_parallel" not in _classes(diagram).get("box", set())
    # Inside its parallel group: between the split and the join gateways
    assert "    recommend_methods --> method_recommender_parallel\n" in diagram
    assert "    method_recommender_parallel --> JOIN_recommend_methods\n" in diagram


def test_parallel_group_as_output_ends_after_its_join() -> None:
    workflow = {
        "nodes": [
            _task("start_step"),
            {
                "node_id": "fan",
                "node_type": "group",
                "group_execution": "parallel",
                "dependencies": ["start_step"],
                "group_nodes": ["left", "right"],
            },
            _task("left"),
            _task("right"),
        ]
    }
    diagram = to_mermaid(workflow)

    assert "    start_step --> fan\n" in diagram
    assert "    JOIN_fan --> END_fan\n" in diagram
    assert not re.search(r"^    fan --> END_fan$", diagram, re.MULTILINE)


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
    classes = _classes(to_mermaid(workflow, statuses))

    assert {
        "classify_ticket",
        "summarize_message",
        "gather_context",
        "JOIN_gather_context",
        "find_articles",
        "compose_reply",
        "END_compose_reply",
    } <= classes["succeeded"]
    # A box shows its status in its border only
    assert classes["box_succeeded"] == {"summarize_history"}
    assert "summarize_history" not in classes["succeeded"]
    not_run = {node["node_id"] for node in workflow["nodes"]} - set(statuses)
    assert not_run and classes["not_run"] == not_run
    assert "handle_technical" in not_run
    assert classes["event"] == {"START"}  # the start event keeps its look


def test_no_status_classes_without_node_status() -> None:
    diagram = to_mermaid({"nodes": [_task("only")]})

    assert "    START --> only\n" in diagram
    assert "    only --> END_only\n" in diagram
    assert not re.search(r"^    class \S+ (succeeded|not_run|box_\w+)$", diagram, re.MULTILINE)

"""Tests for agent_framework.visualization (workflow graphs and Mermaid diagrams)."""

import json
import re
from pathlib import Path
from typing import Any, Dict, List

import pytest
from jsonschema import Draft7Validator

from agent_framework.core import (
    WorkflowEngine,
    WorkflowStatusLogger,
    get_workflow_builder_definition,
)
from agent_framework.tests.test_example_workflows import (
    ALL_WORKFLOWS,
    EXAMPLES_DIR,
    FEATURE_EXAMPLES_DIR,
    schema_driven_llm,
)
from agent_framework.visualization import input_rejected, node_status, to_graph, to_mermaid

GRAPH_SCHEMA = json.loads(
    (Path(__file__).parents[1] / "schemas" / "workflow_graph_schema.json").read_text()
)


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
            assert re.search(rf" -->(\|.*\|)? {node_id}\n", diagram), node_id
    assert "    START --> " in diagram
    assert re.search(r"^    END_\w+\(\(\(", diagram, re.MULTILINE)
    assert "classDef not_run" in diagram


def test_triage_is_drawn_as_bpmn() -> None:
    diagram = to_mermaid(_load(EXAMPLES_DIR / "support_ticket_triage.json"))

    # Start event before the top-level nodes without dependencies
    assert "    START --> classify_ticket\n" in diagram
    assert "    START --> summarize_history\n" in diagram
    # Rounded tasks, aggregator marker
    assert '    classify_ticket("💬 classify_ticket")\n' in diagram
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
    assert _subgraph(diagram, "summarize_history") == ['summarize_message("💬 summarize_message")']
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
        'body("💬 body")',
        'other("💬 other")',
        'JOIN_fan{"+"}',
        "end",
        'first("💬 first")',
    ]
    assert '    subgraph outer["outer"]\n' in diagram
    assert "    inner --> first\n" in diagram
    assert "    fan --> body\n" in diagram and "    other --> JOIN_fan\n" in diagram
    assert _classes(diagram)["box"] == {"outer", "inner"}
    # Reserved Mermaid word, fallback, quotes in labels
    assert '    end_("💬 end")\n' in diagram
    assert '    first -.->|"fallback"| end_\n' in diagram
    assert '    pick -->|"say #quot;hi#quot;"| first\n' in diagram
    assert "    outer --> pick\n" in diagram
    assert "    START --> outer\n" in diagram


def test_a_loop_without_a_body_is_a_task_with_a_loop_marker() -> None:
    workflow = _load(FEATURE_EXAMPLES_DIR / "workflow_builder_template.json")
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


def test_node_status_ignores_executions_lost_with_their_worker_once_run_again() -> None:
    lost = {"status": "failed", "error_cause": "WorkerStopped"}
    runs = [
        {"node_id": "review", **lost},
        {"node_id": "review", **lost},
        {"node_id": "review", "status": "waiting"},
        {"node_id": "loop_body", "status": "failed", "error_cause": "ValueError"},
        {"node_id": "loop_body", **lost},
        {"node_id": "loop_body", "status": "succeeded"},
        {"node_id": "last", "status": "succeeded"},
        {"node_id": "last", **lost},
    ]

    assert node_status(runs) == {
        "review": "waiting",
        "loop_body": "failed",  # a real failure stays
        "last": "failed",  # not run again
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


# --- to_graph: the neutral graph model ---------------------------------------


def _graph(workflow: Dict[str, Any], statuses: Any = None, rejected: Any = ()) -> Dict[str, Any]:
    """to_graph's graph, checked against the schema and for consistency."""
    graph = to_graph(workflow, statuses, rejected)
    assert list(Draft7Validator(GRAPH_SCHEMA).iter_errors(graph)) == []
    elements = {element["id"]: element for element in graph["nodes"]}
    assert len(elements) == len(graph["nodes"]), "element IDs are unique"
    for element in graph["nodes"]:
        if element["parent"] is not None:
            assert elements[element["parent"]]["kind"] == "box"
    for edge in graph["edges"]:
        assert edge["source"] in elements and edge["target"] in elements, edge
    edge_keys = [tuple(edge.values()) for edge in graph["edges"]]
    assert len(set(edge_keys)) == len(edge_keys), "edges are unique"
    return graph


def _elements(graph: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {element["id"]: element for element in graph["nodes"]}


def _edges(graph: Dict[str, Any], kind: str = "sequence") -> set[tuple[str, str]]:
    return {(e["source"], e["target"]) for e in graph["edges"] if e["kind"] == kind}


@pytest.mark.parametrize("path", ALL_WORKFLOWS, ids=lambda p: p.name)
def test_every_example_has_a_valid_graph(path: Path) -> None:
    workflow = _load(path)
    graph = _graph(workflow)

    assert graph["nodes"][0] == {
        "id": "START",
        "kind": "start",
        "label": "",
        "marker": None,
        "node_id": None,
        "parent": None,
        "status": None,
    }
    assert {n["node_id"] for n in workflow["nodes"]} <= set(_elements(graph))
    assert any(element["kind"] == "end" for element in graph["nodes"])


def test_triage_graph() -> None:
    graph = _graph(_load(EXAMPLES_DIR / "support_ticket_triage.json"))
    elements = _elements(graph)

    assert {("START", "classify_ticket"), ("START", "summarize_history")} <= _edges(graph)
    assert elements["classify_ticket"]["kind"] == "task"
    assert elements["assemble_context"]["marker"] == "Σ"
    assert elements["assemble_context"]["label"] == "assemble_context"
    # Exclusive gateways and their labelled branches
    for gateway in ("route_by_category", "check_urgency"):
        assert elements[gateway]["kind"] == "exclusive_gateway"
        assert elements[gateway]["marker"] == "×"
    branches = {
        (e["source"], e["label"], e["target"]) for e in graph["edges"] if e["kind"] == "branch"
    }
    assert ("route_by_category", "billing", "handle_billing") in branches
    assert ("route_by_category", "default", "handle_general") in branches
    assert ("check_urgency", "false", "standard_sla") in branches
    # Parallel group: split (the group's ID) and join, edges routed through them
    assert elements["gather_context"]["kind"] == "parallel_split"
    join = elements["JOIN_gather_context"]
    assert (join["kind"], join["marker"], join["node_id"]) == (
        "parallel_join",
        "+",
        "gather_context",
    )
    for member in ("find_articles", "account_hints"):
        assert ("gather_context", member) in _edges(graph)
        assert (member, "JOIN_gather_context") in _edges(graph)
    assert ("classify_ticket", "gather_context") in _edges(graph)
    assert ("JOIN_gather_context", "assemble_context") in _edges(graph)
    # Loop with a body: a box marked ↻ containing it
    assert (elements["summarize_history"]["kind"], elements["summarize_history"]["marker"]) == (
        "box",
        "↻",
    )
    assert elements["summarize_message"]["parent"] == "summarize_history"
    # End event after the output node
    end = elements["END_compose_reply"]
    assert (end["kind"], end["node_id"]) == ("end", "compose_reply")
    assert ("compose_reply", "END_compose_reply") in _edges(graph)
    assert [e["id"] for e in graph["nodes"] if e["kind"] == "end"] == ["END_compose_reply"]


def test_graph_of_nested_boxes_fallbacks_and_reserved_ids() -> None:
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
    graph = _graph(workflow)
    elements = _elements(graph)

    # Drawing order: each box before its contents
    assert [e["id"] for e in graph["nodes"][1:8]] == [
        "outer",
        "inner",
        "fan",
        "body",
        "other",
        "JOIN_fan",
        "first",
    ]
    parents = {e["id"]: e["parent"] for e in graph["nodes"]}
    assert parents["outer"] is None and parents["inner"] == "outer"
    assert parents["first"] == "outer"
    # A parallel group draws no box: its gateways and members sit in the enclosing box
    assert parents["fan"] == parents["body"] == parents["JOIN_fan"] == "inner"
    assert (elements["outer"]["kind"], elements["outer"]["marker"]) == ("box", None)
    assert ("inner", "first") in _edges(graph)  # members of a sequential group in order
    # Node IDs that are Mermaid keywords keep their ID; labels keep their text
    assert elements["end"]["label"] == "end"
    assert _edges(graph, "fallback") == {("first", "end")}
    assert [e["label"] for e in graph["edges"] if e["kind"] == "fallback"] == ["fallback"]
    assert {(e["label"], e["target"]) for e in graph["edges"] if e["kind"] == "branch"} == {
        ('say "hi"', "first")
    }
    assert ("outer", "pick") in _edges(graph)


def test_graph_of_a_loop_without_a_body_is_a_task_with_a_loop_marker() -> None:
    graph = _graph(_load(FEATURE_EXAMPLES_DIR / "workflow_builder_template.json"))
    element = _elements(graph)["method_recommender_parallel"]

    assert (element["kind"], element["marker"]) == ("task", "↻")
    assert ("recommend_methods", "method_recommender_parallel") in _edges(graph)
    assert ("method_recommender_parallel", "JOIN_recommend_methods") in _edges(graph)


def test_graph_draws_a_conditional_without_if_false_continuing_as_its_false_branch() -> None:
    workflow = {
        "nodes": [
            {
                "node_id": "gate",
                "node_type": "conditional",
                "conditional_config": {"condition": "workflow_input.x", "if_true": "maybe"},
            },
            _task("maybe"),
            _task("after", dependencies=["gate"]),
        ]
    }
    graph = _graph(workflow)
    branches = {
        (e["source"], e["target"], e["label"]) for e in graph["edges"] if e["kind"] == "branch"
    }

    assert branches == {("gate", "maybe", "true"), ("gate", "after", "false")}
    assert ("gate", "after") not in _edges(graph)


def test_graph_of_the_workflow_builder_skips_the_tool_selector_on_false() -> None:
    graph = _graph(get_workflow_builder_definition())
    branches = {
        (e["source"], e["target"], e["label"]) for e in graph["edges"] if e["kind"] == "branch"
    }

    assert ("select_tools_if_available", "tool_selector", "true") in branches
    assert ("select_tools_if_available", "route_to_prompt_builder", "false") in branches


def test_graph_of_a_parallel_group_as_output_ends_after_its_join() -> None:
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
    graph = _graph(workflow)

    assert ("JOIN_fan", "END_fan") in _edges(graph)
    assert ("fan", "END_fan") not in _edges(graph)
    assert _elements(graph)["END_fan"]["node_id"] == "fan"


def test_graph_of_a_containment_cycle_draws_every_node() -> None:
    workflow = {
        "nodes": [
            {"node_id": "a", "node_type": "group", "group_nodes": ["b"]},
            {"node_id": "b", "node_type": "group", "group_nodes": ["a", "c"]},
            _task("c"),
        ]
    }
    elements = _elements(_graph(workflow))

    assert {"a", "b", "c"} <= set(elements)


def test_graph_without_node_status_has_no_status() -> None:
    graph = _graph(_load(EXAMPLES_DIR / "support_ticket_triage.json"))

    assert {element["status"] for element in graph["nodes"]} == {None}


def test_graph_status_of_a_recorded_run() -> None:
    workflow = _load(EXAMPLES_DIR / "support_ticket_triage.json")
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        default_model="gpt-4", llm_client=schema_driven_llm(workflow), status_logger=status
    )
    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
    assert result.success, result.error

    statuses = node_status(status.get_node_runs(result.metadata["run_id"]))
    elements = _elements(_graph(workflow, statuses))

    assert elements["START"]["status"] is None
    for element_id in (
        "classify_ticket",
        "summarize_history",
        "JOIN_gather_context",
        "END_compose_reply",
    ):
        assert elements[element_id]["status"] == "succeeded", element_id
    not_run = {node["node_id"] for node in workflow["nodes"]} - set(statuses)
    assert not_run and {elements[n]["status"] for n in not_run} == {"not_run"}


def test_graph_status_falls_back_to_not_run() -> None:
    workflow = {
        "nodes": [_task("a"), _task("b", dependencies=["a"]), _task("c", dependencies=["b"])]
    }
    elements = _elements(_graph(workflow, {"a": "failed", "b": "bogus"}))

    assert elements["a"]["status"] == "failed"
    assert elements["b"]["status"] == elements["c"]["status"] == "not_run"
    assert elements["END_c"]["status"] == "not_run"


# --- edge status: data passed (green) or input rejected (red) -----------------


def _rejecting_run(strategy: str = "fail") -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """simple_sequential_workflow with analyze_patterns rejecting its input; its node runs."""
    workflow = _load(EXAMPLES_DIR / "simple_sequential_workflow.json")
    llm = schema_driven_llm(workflow)
    schema = workflow["nodes"][1]["agent_component"]["input_schema"]["inline"]
    schema["required"].append("never_provided")
    schema["properties"]["never_provided"] = {"type": "string"}
    workflow["nodes"][1]["error_handling"] = {"strategy": strategy}
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(default_model="gpt-4", llm_client=llm, status_logger=status)
    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
    return workflow, status.get_node_runs(result.metadata["run_id"])


def _edge_status(graph: Dict[str, Any]) -> Dict[tuple[str, str], Any]:
    return {(e["source"], e["target"]): e["status"] for e in graph["edges"]}


def test_input_rejected_lists_nodes_whose_input_failed() -> None:
    runs = [
        {"node_id": "schema", "status": "failed", "error_cause": "InputValidationError"},
        {"node_id": "mapping", "status": "skipped", "error_cause": "DataRoutingError"},
        {"node_id": "model", "status": "failed", "error_cause": "LLMError"},
        {"node_id": "retried", "status": "succeeded", "error_cause": None},
        {"node_id": "loop_body", "status": "succeeded"},
        {"node_id": "loop_body", "status": "failed", "error_cause": "InputValidationError"},
        {"status": "failed", "error_cause": "InputValidationError"},
    ]

    assert input_rejected(runs) == {"schema", "mapping", "loop_body"}


@pytest.mark.parametrize("strategy", ["fail", "skip"])
def test_edges_show_where_data_passed_and_where_input_was_rejected(strategy: str) -> None:
    workflow, runs = _rejecting_run(strategy)
    graph = _graph(workflow, node_status(runs), input_rejected(runs))
    edges = _edge_status(graph)

    assert edges[("START", "extract_insights")] == "succeeded"
    assert edges[("extract_insights", "analyze_patterns")] == "rejected"
    # Neither end succeeded: default (with skip, generate_report fails on routing in turn)
    assert edges[("analyze_patterns", "generate_report")] is None
    assert edges[("generate_report", "END_generate_report")] is None


def test_edges_have_no_status_without_a_run() -> None:
    workflow, runs = _rejecting_run()

    assert set(_edge_status(_graph(workflow)).values()) == {None}
    # Without input_rejected a failed target is not marked as rejecting its input
    assert "rejected" not in _edge_status(_graph(workflow, node_status(runs))).values()


def test_taken_branches_are_green_and_others_default() -> None:
    workflow = _load(EXAMPLES_DIR / "support_ticket_triage.json")
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        default_model="gpt-4", llm_client=schema_driven_llm(workflow), status_logger=status
    )
    result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
    runs = status.get_node_runs(result.metadata["run_id"])
    edges = _edge_status(_graph(workflow, node_status(runs), input_rejected(runs)))

    assert edges[("route_by_category", "handle_billing")] == "succeeded"
    assert edges[("route_by_category", "handle_technical")] is None  # not run
    assert edges[("gather_context", "find_articles")] == "succeeded"
    assert edges[("JOIN_gather_context", "assemble_context")] == "succeeded"
    assert edges[("compose_reply", "END_compose_reply")] == "succeeded"
    assert "rejected" not in edges.values()


def test_mermaid_colours_edges_with_link_styles() -> None:
    workflow, runs = _rejecting_run()
    diagram = to_mermaid(workflow, node_status(runs), input_rejected(runs))
    links = [line.strip() for line in diagram.splitlines() if "-->" in line or "-.->" in line]
    styles = dict(
        (style, [links[int(i)] for i in indices.split(",")])
        for indices, style in re.findall(r"^    linkStyle (\S+) (\S+)$", diagram, re.MULTILINE)
    )

    assert styles == {
        "stroke:#2b8a3e,stroke-width:2.5px": ["START --> extract_insights"],
        "stroke:#c92a2a,stroke-width:2.5px": ["extract_insights --> analyze_patterns"],
    }
    assert "linkStyle" not in to_mermaid(workflow)

"""Tests for the Workflow Studio (agent_framework.studio) and its CLI."""

import json
import logging
import os
import re
import shutil
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple
from unittest.mock import Mock

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework import cli  # noqa: E402
from agent_framework.application.context import MCP_URL_VARIABLE  # noqa: E402
from agent_framework.core import (  # noqa: E402
    PREBUILT_WORKFLOWS_DIR,
    WorkflowEngine,
    WorkflowStatusLogger,
    WorkflowValidator,
    get_workflow_builder_definition,
)
from agent_framework.core.agent_memory import NodeMemory  # noqa: E402
from agent_framework.core.escalations import EscalationStore  # noqa: E402
from agent_framework.core.model_registry import ModelRegistry  # noqa: E402
from agent_framework.core.nodes.base import RunClock  # noqa: E402
from agent_framework.core.nosql_engine import TinyDBEngine  # noqa: E402
from agent_framework.runtime.scheduler import local_timezone  # noqa: E402
from agent_framework.studio import create_app, load_workflows  # noqa: E402
from agent_framework.tests import test_bpmn
from agent_framework.tests.test_agent_memory_engine import (  # noqa: E402
    HEADER,
    LESSON,
    FlakyClient,
    without_control_group,
)
from agent_framework.tests.test_example_workflows import (  # noqa: E402
    EXAMPLES_DIR,
    FEATURE_EXAMPLES_DIR,
    schema_driven_llm,
)
from agent_framework.tests.test_status_logger import _two_step_workflow  # noqa: E402
from agent_framework.tests.test_visualization import GRAPH_SCHEMA  # noqa: E402
from agent_framework.tests.test_workflow_build import (  # noqa: E402
    _registry_model,
    builder_responder,
    scripted_llm,
)


def _graph_status(graph: Dict[str, Any]) -> Dict[str, Any]:
    """Element ID -> status of a graph the API returned, checked against the schema."""
    from jsonschema import Draft7Validator

    assert list(Draft7Validator(GRAPH_SCHEMA).iter_errors(graph)) == []
    return {element["id"]: element["status"] for element in graph["nodes"]}


def _load(name: str) -> Dict[str, Any]:
    with open(EXAMPLES_DIR / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def _record(store_path: Path, name: str, llm_client: Any = None, capture: bool = False) -> str:
    """Run a bundled workflow, recording it in the store; returns the run ID."""
    workflow = _load(name)
    with TinyDBEngine(str(store_path)) as store:
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=llm_client or schema_driven_llm(workflow),
            status_logger=WorkflowStatusLogger(store=store, capture_payloads=capture),
        )
        result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
    return str(result.metadata["run_id"])


def _classes(diagram: str) -> Dict[str, set[str]]:
    """Mermaid class name -> the node IDs given that class in the diagram."""
    return {
        name: set(ids.split(","))
        for ids, name in re.findall(r"^    class (\S+) (\S+)$", diagram, re.MULTILINE)
    }


@pytest.fixture
def store_path(tmp_path: Path) -> Path:
    return tmp_path / "status.json"


@pytest.fixture
def runs(store_path: Path) -> Dict[str, str]:
    broken = Mock()
    broken.chat.completions.create.side_effect = ConnectionError("LLM endpoint unreachable")
    return {
        "triage": _record(store_path, "support_ticket_triage"),
        "failed": _record(store_path, "simple_sequential_workflow", llm_client=broken),
    }


@pytest.fixture
def client(store_path: Path, runs: Dict[str, str]) -> Iterator[TestClient]:
    with TestClient(create_app(store_path, EXAMPLES_DIR)) as test_client:
        yield test_client


def test_lists_runs_with_filters(client: TestClient, runs: Dict[str, str]) -> None:
    data = client.get("/api/runs").json()
    assert [run["run_id"] for run in data["runs"]] == [runs["failed"], runs["triage"]]
    assert data["workflow_ids"] == ["customer_feedback_pipeline", "support_ticket_triage"]

    failed = client.get("/api/runs", params={"status": "failed"}).json()["runs"]
    assert [run["run_id"] for run in failed] == [runs["failed"]]
    triage = client.get("/api/runs", params={"workflow_id": "support_ticket_triage"}).json()
    assert [run["run_id"] for run in triage["runs"]] == [runs["triage"]]
    assert triage["workflow_ids"] == data["workflow_ids"]  # filters keep all workflow IDs
    assert len(client.get("/api/runs", params={"limit": "1"}).json()["runs"]) == 1
    assert client.get("/api/runs", params={"status": "", "limit": "x"}).status_code == 200
    assert "route" not in data["runs"][0]


def test_run_list_with_routes(client: TestClient, runs: Dict[str, str]) -> None:
    """``route=true``: each run's nodes in the order they first ran, once each."""
    listed = client.get("/api/runs", params={"route": "true"}).json()["runs"]
    routes = {run["run_id"]: run["route"] for run in listed}
    detail = client.get(f"/api/runs/{runs['triage']}").json()
    route = routes[runs["triage"]]
    assert [stop["node_id"] for stop in route] == list(
        dict.fromkeys(
            node["node_id"] for node in sorted(detail["nodes"], key=lambda n: n["started_at"])
        )
    )
    types = {stop["node_id"]: stop["node_type"] for stop in route}
    assert types["route_by_category"] == "switch" and types["classify_ticket"] == "task"
    # The mini nodes of the run list and the run page's graph agree
    drawn = {node["node_id"]: node["status"] for node in detail["graph"]["nodes"]}
    assert all(drawn[stop["node_id"]] == stop["status"] for stop in route)
    assert "failed" in {stop["status"] for stop in routes[runs["failed"]]}


def test_run_detail_has_nodes_tool_calls_and_coloured_diagram(
    client: TestClient, runs: Dict[str, str]
) -> None:
    run = client.get(f"/api/runs/{runs['triage']}").json()

    assert run["status"] == "succeeded"
    assert run["workflow_file"] == "support_ticket_triage.json"
    iterations = [n["loop_iteration"] for n in run["nodes"] if n["node_id"] == "summarize_message"]
    assert sorted(iterations) == [0, 1]
    assert run["tool_calls"] == []
    classes = _classes(run["diagram"])
    assert {"handle_billing", "find_articles", "summarize_message"} <= classes["succeeded"]
    assert {"handle_technical", "handle_general"} <= classes["not_run"]
    statuses = _graph_status(run["graph"])
    assert {statuses[n] for n in ("handle_billing", "find_articles", "summarize_message")} == {
        "succeeded"
    }
    assert statuses["handle_technical"] == statuses["handle_general"] == "not_run"


def test_run_graph_marks_the_edge_whose_input_was_rejected(tmp_path: Path) -> None:
    from agent_framework.tests.test_visualization import _rejecting_run

    workflow, _ = _rejecting_run()
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "rejecting.json").write_text(json.dumps(workflow))
    store_path = tmp_path / "status.json"
    with TinyDBEngine(str(store_path)) as store:
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=schema_driven_llm(_load("simple_sequential_workflow")),
            status_logger=WorkflowStatusLogger(store=store),
        )
        run_id = engine.execute(workflow, workflow["workflow_input"]["examples"][0]).metadata[
            "run_id"
        ]

    with TestClient(create_app(store_path, workflows)) as test_client:
        run = test_client.get(f"/api/runs/{run_id}").json()

    _graph_status(run["graph"])  # valid
    edges = {(e["source"], e["target"]): e["status"] for e in run["graph"]["edges"]}
    assert edges[("START", "extract_insights")] == "succeeded"
    assert edges[("extract_insights", "analyze_patterns")] == "rejected"
    assert "linkStyle" in run["diagram"]


def test_failed_run_shows_the_failed_node(client: TestClient, runs: Dict[str, str]) -> None:
    run = client.get(f"/api/runs/{runs['failed']}").json()

    assert run["status"] == "failed"
    assert "LLM endpoint unreachable" in run["error"]
    assert "    class extract_insights failed\n" in run["diagram"]
    assert (
        "    class analyze_patterns,generate_report,END_generate_report not_run\n" in run["diagram"]
    )


def test_no_diagram_without_a_matching_definition(tmp_path: Path) -> None:
    other = _load("support_ticket_triage") | {"version": "9.9.9"}  # in neither directory
    store_path = tmp_path / "status.json"
    with TinyDBEngine(str(store_path)) as store:
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=schema_driven_llm(other),
            status_logger=WorkflowStatusLogger(store=store),
        )
        run_id = engine.execute(other, other["workflow_input"]["examples"][0]).metadata["run_id"]

    for workflows_dir in (None, EXAMPLES_DIR):
        with TestClient(create_app(store_path, workflows_dir)) as test_client:
            run = test_client.get(f"/api/runs/{run_id}").json()
        assert run["diagram"] is None and run["graph"] is None
        assert run["nodes"]


def test_unknown_run_and_workflow_are_404(client: TestClient) -> None:
    assert client.get("/api/runs/nope").status_code == 404
    # Encoded, ".." and "/" reach the handler as a path outside the directory
    for file in ("nope.json", "%2e%2e%2fREADME.md", "%2e%2e%2f%2e%2e%2fpyproject.toml"):
        response = client.get(f"/api/workflows/{file}")
        assert response.status_code == 404, file
        assert response.json()["error"].startswith("No workflow file '"), file
    assert client.get("/api/workflows/%2e%2e%2fREADME.md").json()["error"] == (
        "No workflow file '../README.md'"
    )


def test_shows_runs_recorded_after_start(
    client: TestClient, store_path: Path, runs: Dict[str, str]
) -> None:
    assert len(client.get("/api/runs").json()["runs"]) == 2
    new_run = _record(store_path, "single_task_summary")

    assert client.get("/api/runs").json()["runs"][0]["run_id"] == new_run
    assert client.get(f"/api/runs/{new_run}").status_code == 200


def test_serves_the_ui(client: TestClient) -> None:
    index = client.get("/")
    assert index.status_code == 200
    assert "<title>Workflow Studio</title>" in index.text
    assert client.get("/app.js").status_code == 200
    assert client.get("/graph.js").status_code == 200
    assert client.get("/icons.js").status_code == 200
    assert client.get("/edit.js").status_code == 200
    assert client.get("/style.css").status_code == 200
    assert client.get("/theme.js").status_code == 200
    assert client.get("/settings.js").status_code == 200
    assert client.get("/analytics.js").status_code == 200
    assert client.get("/schedules.js").status_code == 200
    assert client.get("/logs.js").status_code == 200
    assert client.get("/help.js").status_code == 200
    assert client.get("/guide/getting-started.md").status_code == 200
    # Graphs are drawn by graph.js: no third-party script; theme.js runs before the first paint
    assert re.findall(r"<script\b[^>]*>", index.text) == [
        '<script src="theme.js">',
        '<script src="icons.js" defer>',
        '<script src="lib.js" defer>',
        '<script src="graph.js" defer>',
        '<script src="edit.js" defer>',
        '<script src="settings.js" defer>',
        '<script src="analytics.js" defer>',
        '<script src="schedules.js" defer>',
        '<script src="lessons.js" defer>',
        '<script src="logs.js" defer>',
        '<script src="help.js" defer>',
        '<script src="app.js" defer>',
    ]
    assert client.get("/vendor/mermaid.min.js").status_code == 404


def test_ui_loads_nothing_from_elsewhere() -> None:
    # Works offline: icons are inline SVG, the fonts are its own, no CDNs or remote images. The only
    # URL is the SVG namespace, an identifier that is never fetched.
    for path in STATIC_DIR.glob("*.*"):
        if path.suffix not in {".html", ".css", ".js"}:
            continue
        text = path.read_text(encoding="utf-8")
        urls = set(re.findall(r"https?://[^\s\"'`)]+", text))
        assert urls <= {"http://www.w3.org/2000/svg"}, (path.name, urls)
        assert "@import" not in text, path.name
        for target in re.findall(r"url\(\s*[\"']?([^\"')]*)", text):
            # inline, in the page, or a font it ships
            own = target.startswith("fonts/") and (STATIC_DIR / target).is_file()
            assert own or target.startswith(("data:", "#")), (path.name, target)


def test_app_bar_has_tab_icons_and_a_theme_switch(client: TestClient) -> None:
    index = client.get("/").text
    for section in ["runs", "workflows", "schedules", "analytics", "logs", "schemas", "inbox"]:
        tab = re.search(rf'<a [^>]*data-section="{section}">(.*?)</a>', index, re.S)
        assert tab is not None and "<svg" in tab.group(1) and 'aria-hidden="true"' in tab.group(1)
    switch = re.search(r'<button id="theme" type="button"[^>]*>(.*?)</button>', index, re.S)
    assert switch is not None
    # one icon per choice; theme.js shows the current one and names it (title, aria-label)
    assert re.findall(r'class="i (system|light|dark)"', switch.group(1)) == [
        "system",
        "light",
        "dark",
    ]
    theme = client.get("/theme.js").text
    assert "localStorage" in theme and '"system", "light", "dark"' in theme


def test_load_workflows_skips_files_that_are_not_definitions(tmp_path: Path) -> None:
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "a.json").write_text(json.dumps({"workflow_id": "a", "version": "1"}))
    (tmp_path / "broken.json").write_text("{")
    (tmp_path / "list.json").write_text("[]")
    (tmp_path / "no_id.json").write_text("{}")

    assert load_workflows(tmp_path) == {("a", "1"): {"workflow_id": "a", "version": "1"}}
    assert load_workflows(None) == {}


def test_cli_serves_on_localhost(
    store_path: Path, runs: Dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Mock()
    monkeypatch.setattr("uvicorn.run", run)

    cli.main(["studio", "--store", str(store_path), "--workflows", str(EXAMPLES_DIR)])

    assert run.call_args.kwargs == {"host": "127.0.0.1", "port": 8765}


@pytest.mark.parametrize(
    ("args", "url"),
    [
        ([], "http://127.0.0.1:8765/mcp"),
        (["--host", "0.0.0.0", "--port", "9000"], "http://127.0.0.1:9000/mcp"),
        (["--host", "::"], "http://[::1]:8765/mcp"),
    ],
)
def test_cli_tells_runs_where_its_mcp_server_is(
    store_path: Path,
    runs: Dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    url: str,
) -> None:
    monkeypatch.setattr("uvicorn.run", Mock())
    monkeypatch.setattr(os, "environ", {**os.environ})
    os.environ.pop(MCP_URL_VARIABLE, None)
    cli.main(["studio", "--store", str(store_path), *args])
    assert os.environ[MCP_URL_VARIABLE] == url


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--store", "missing.txt"], "no status store at missing.txt"),
        (["--store", "missing_dir/s.json"], "status store: no directory at missing_dir"),
        (["--workflows", "missing_dir"], "no workflows directory at missing_dir"),
    ],
)
def test_cli_rejects_missing_paths(
    store_path: Path,
    runs: Dict[str, str],
    args: list[str],
    message: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = ["studio", "--store", str(store_path), *args]
    with pytest.raises(SystemExit) as exit_info:
        cli.main(argv)

    assert exit_info.value.code == 2
    assert message in capsys.readouterr().err


def test_shows_a_run_in_progress_and_its_final_state(store_path: Path) -> None:
    """The API serves a run while it is recorded, so the UI can refresh it live."""
    workflow = _load("support_ticket_triage")
    llm = schema_driven_llm(workflow)
    answer = llm.chat.completions.create.side_effect
    started, release = threading.Event(), threading.Event()

    def first_call_waits(**kwargs: Any) -> Any:
        started.set()
        assert release.wait(timeout=30)
        return answer(**kwargs)

    llm.chat.completions.create.side_effect = first_call_waits
    with TinyDBEngine(str(store_path)) as store:
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=llm, status_logger=WorkflowStatusLogger(store=store)
        )
        runner = threading.Thread(
            target=engine.execute, args=(workflow, workflow["workflow_input"]["examples"][0])
        )
        runner.start()
        try:
            assert started.wait(timeout=30)
            # Parallel nodes may still be recording their start: the app's own
            # TinyDB instance must not read the file while this one writes it
            seen, steady = -1, 0
            while steady < 5:
                count = store.count("events")
                seen, steady = count, steady + 1 if count == seen else 0
                time.sleep(0.02)
            with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
                [listed] = client.get("/api/runs").json()["runs"]
                assert listed["status"] == "running"
                run = client.get(f"/api/runs/{listed['run_id']}").json()
                assert run["status"] == "running"
                statuses = {n["node_id"]: n["status"] for n in run["nodes"]}
                assert statuses["classify_ticket"] == "running"
                assert set(statuses.values()) == {"running"}  # every LLM call waits
                classes = _classes(run["diagram"])
                # a running loop shows its status in its box border (box_running)
                assert classes["running"] | classes.get("box_running", set()) == set(statuses)
                assert "compose_reply" in classes["not_run"]
        finally:
            release.set()
            runner.join(timeout=30)

    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        run = client.get(f"/api/runs/{listed['run_id']}").json()
    assert run["status"] == "succeeded"
    assert {n["status"] for n in run["nodes"]} == {"succeeded"}
    assert {"classify_ticket", "compose_reply"} <= _classes(run["diagram"])["succeeded"]
    assert "running" not in _classes(run["diagram"])


# ---------------------------------------------------------------- workflows


PREBUILT = "prebuilt:workflow_builder.json"
#: Every prebuilt workflow, as the studio lists them (after your own files)
PREBUILT_FILES = [
    f"prebuilt:{p.relative_to(PREBUILT_WORKFLOWS_DIR).as_posix()}"
    for p in sorted(PREBUILT_WORKFLOWS_DIR.rglob("*.json"))
]


def _own(workflows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The listed workflows without the package's prebuilt ones."""
    return [w for w in workflows if not w["prebuilt"]]


def _workflows_client(store_path: Path, workflows_dir: Path) -> TestClient:
    store_path.write_text("{}")
    return TestClient(create_app(store_path, workflows_dir))


def test_lists_every_bundled_example_as_valid(client: TestClient) -> None:
    data = client.get("/api/workflows").json()

    assert data["directory"] == str(EXAMPLES_DIR)
    files = {w["file"]: w for w in _own(data["workflows"])}
    assert set(files) == {p.name for p in EXAMPLES_DIR.glob("*.json")}
    triage = files["support_ticket_triage.json"]
    assert triage == {
        "file": "support_ticket_triage.json",
        "prebuilt": False,
        "revision": None,
        "workflow_id": "support_ticket_triage",
        "workflow_name": "Support Ticket Triage",
        "description": json.loads((EXAMPLES_DIR / "support_ticket_triage.json").read_text())[
            "description"
        ],
        "version": "1.0.0",
        "node_count": 15,
        "valid": True,
        "error_count": 0,
    }
    assert all(w["valid"] for w in data["workflows"])


@pytest.mark.parametrize("path", sorted(EXAMPLES_DIR.glob("*.json")), ids=lambda p: p.name)
def test_workflow_detail_of_every_example(client: TestClient, path: Path) -> None:
    detail = client.get(f"/api/workflows/{path.name}").json()

    assert detail["valid"] and detail["errors"] == []
    assert detail["definition"] == _load(path.stem)
    assert detail["diagram"].startswith("flowchart TD\n")
    assert set(_graph_status(detail["graph"]).values()) == {None}
    assert detail["plan"]["total_nodes"] == len(detail["definition"]["nodes"])


def test_workflow_detail_has_the_execution_plan(client: TestClient) -> None:
    plan = client.get("/api/workflows/support_ticket_triage.json").json()["plan"]

    assert plan["execution_order"][0] == "classify_ticket"
    assert plan["contained_nodes"]["gather_context"] == ["find_articles", "account_hints"]
    assert plan["output_nodes"] == ["compose_reply"]
    assert "handle_billing" not in plan["execution_order"]  # runs inside its switch


def test_invalid_and_unreadable_files_are_listed_with_the_reason(
    store_path: Path, tmp_path: Path
) -> None:
    workflows = tmp_path / "workflows"
    (workflows / "nested").mkdir(parents=True)
    broken_refs = _load("simple_sequential_workflow")
    broken_refs["nodes"][1]["dependencies"] = ["no_such_node"]
    (workflows / "nested" / "bad_refs.json").write_text(json.dumps(broken_refs))
    (workflows / "broken.json").write_text("{")
    (workflows / "list.json").write_text("[]")
    (workflows / "no_id.json").write_text(json.dumps({"nodes": []}))

    with _workflows_client(store_path, workflows) as client:
        listed = {w["file"]: w for w in _own(client.get("/api/workflows").json()["workflows"])}
        details = {f: client.get(f"/api/workflows/{f}").json() for f in listed}

    assert set(listed) == {"nested/bad_refs.json", "broken.json", "list.json", "no_id.json"}
    assert not any(w["valid"] for w in listed.values())
    bad = details["nested/bad_refs.json"]
    assert any("no_such_node" in error for error in bad["errors"])
    assert bad["plan"] is None
    assert bad["diagram"].startswith("flowchart TD\n")  # still drawn
    assert "no_such_node" not in _graph_status(bad["graph"])
    assert details["broken.json"]["errors"][0].startswith("Not readable as JSON")
    assert details["broken.json"]["definition"] is None
    assert details["list.json"]["errors"] == ["Not a JSON object"]
    assert details["no_id.json"]["errors"] == ["No workflow_id"]
    assert listed["no_id.json"]["node_count"] == 0


def test_hook_and_handler_names_are_reported_as_unchecked(store_path: Path, tmp_path: Path) -> None:
    workflow = _load("simple_sequential_workflow")
    workflow["hooks"] = {"on_start": "notify_team"}
    workflow["global_config"] = {"default_error_handling": {"escalation_handler": "page_oncall"}}
    workflow["nodes"][0]["error_handling"] = {"strategy": "escalate", "escalation_handler": "ask"}
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "hooked.json").write_text(json.dumps(workflow))

    with _workflows_client(store_path, tmp_path / "workflows") as client:
        detail = client.get("/api/workflows/hooked.json").json()

    assert detail["valid"], detail["errors"]  # unlike WorkflowEngine.validate without them
    assert detail["unchecked_references"] == [
        {"where": "hooks.on_start", "name": "notify_team"},
        {"where": "global_config.default_error_handling.escalation_handler", "name": "page_oncall"},
        {"where": "extract_insights.error_handling.escalation_handler", "name": "ask"},
    ]


def test_a_dependency_cycle_with_checks_off_is_invalid(store_path: Path, tmp_path: Path) -> None:
    """The engine can't run it, so the studio doesn't call it valid (#153)."""
    workflow = _load("simple_sequential_workflow")
    workflow["validation"] = {"validate_dependencies": False}
    workflow["nodes"][0]["dependencies"] = ["generate_report"]
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "cycle.json").write_text(json.dumps(workflow))

    with _workflows_client(store_path, tmp_path / "workflows") as client:
        detail = client.get("/api/workflows/cycle.json").json()

    assert not detail["valid"] and detail["plan"] is None
    assert any("Circular dependency detected" in error for error in detail["errors"])


def test_files_added_after_start_show_up(store_path: Path, tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    with _workflows_client(store_path, workflows) as client:
        assert _own(client.get("/api/workflows").json()["workflows"]) == []
        (workflows / "late.json").write_text(json.dumps(_load("single_task_summary")))

        assert [w["file"] for w in client.get("/api/workflows").json()["workflows"]] == [
            "late.json",
            *PREBUILT_FILES,
        ]
        assert client.get("/api/workflows/late.json").json()["valid"]


def test_no_workflows_directory_lists_only_prebuilt_ones(store_path: Path) -> None:
    with _workflows_client(store_path, None) as client:  # type: ignore[arg-type]
        data = client.get("/api/workflows").json()

    assert data["directory"] is None
    assert [w["file"] for w in data["workflows"]] == PREBUILT_FILES


# ---------------------------------------------------------------- prebuilt workflows


def test_prebuilt_workflows_are_listed_and_described(client: TestClient) -> None:
    listed = {w["file"]: w for w in client.get("/api/workflows").json()["workflows"]}
    detail = client.get(f"/api/workflows/{PREBUILT}").json()

    assert listed[PREBUILT] == {
        "file": PREBUILT,
        "prebuilt": True,
        "revision": None,
        "workflow_id": "workflow_builder",
        "workflow_name": "Workflow Builder",
        "description": get_workflow_builder_definition()["description"],
        "version": get_workflow_builder_definition()["version"],
        "node_count": len(get_workflow_builder_definition()["nodes"]),
        "valid": True,
        "error_count": 0,
    }
    assert detail["prebuilt"] is True and detail["valid"]
    assert detail["definition"] == get_workflow_builder_definition()
    assert detail["graph"] is not None and detail["plan"] is not None
    assert client.get("/api/workflows/support_ticket_triage.json").json()["prebuilt"] is False


def test_your_file_with_the_same_id_and_version_wins_for_run_graphs(
    store_path: Path, tmp_path: Path
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "mine.json").write_text(json.dumps(get_workflow_builder_definition()))
    with _workflows_client(store_path, workflows) as client:
        files = [w["file"] for w in client.get("/api/workflows").json()["workflows"]]
        example = client.get(f"/api/workflows/{PREBUILT}").json()["run"]["input"]
        run_id = _start(client, PREBUILT, input=example, dry_run=True).json()["run_id"]
        run = _finished(client, run_id, timeout=30)

    assert files == ["mine.json", *PREBUILT_FILES]
    assert run["workflow_file"] == "mine.json"


def test_a_prebuilt_workflow_runs_as_a_dry_run(store_path: Path) -> None:
    with _workflows_client(store_path, None) as client:  # type: ignore[arg-type]
        example = client.get(f"/api/workflows/{PREBUILT}").json()["run"]["input"]
        started = _start(client, PREBUILT, input=example, dry_run=True)
        run = _finished(client, started.json()["run_id"], timeout=30)

    assert started.status_code == 202
    assert run["workflow_id"] == "workflow_builder" and run["workflow_file"] == PREBUILT
    assert "dry-run" in run["tags"]


def test_prebuilt_workflows_are_never_written(store_path: Path, tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    before = (PREBUILT_WORKFLOWS_DIR / "workflow_builder.json").read_bytes()
    with _workflows_client(store_path, workflows) as client:
        response = client.post(f"/api/workflows/{PREBUILT}", json=_load("single_task_summary"))
        own_subfolder = client.post(
            "/api/workflows/prebuilt/summary.json", json=_load("single_task_summary")
        )

    assert response.status_code == 400
    assert own_subfolder.status_code == 201  # your own folder named "prebuilt" is fine
    assert (workflows / "prebuilt" / "summary.json").is_file()
    assert (PREBUILT_WORKFLOWS_DIR / "workflow_builder.json").read_bytes() == before


# ------------------------------------------------------------ POST /api/validate


def _post(client: TestClient, document: Any) -> Any:
    return client.post("/api/validate", json=document)


def test_validate_endpoint_matches_the_file_endpoint(client: TestClient) -> None:
    posted = _post(client, _load("support_ticket_triage"))

    assert posted.status_code == 200
    from_file = client.get("/api/workflows/support_ticket_triage.json").json()
    assert posted.json() == {
        k: v
        for k, v in from_file.items()
        if k not in ("file", "prebuilt", "revision", "input_schema", "output_schema")
    }
    assert posted.json()["valid"] and posted.json()["plan"]["output_nodes"] == ["compose_reply"]


def test_validate_endpoint_has_no_graph_for_what_cannot_be_drawn(client: TestClient) -> None:
    malformed = {"workflow_id": "x", "nodes": [{"node_id": "a", "dependencies": None}]}
    detail = _post(client, malformed).json()

    assert detail["valid"] is False
    assert detail["diagram"] is None and detail["graph"] is None


def test_validate_endpoint_uses_the_engines_validation(client: TestClient) -> None:
    from agent_framework.tests.test_workflow_validator import TestRunCycles

    cases = TestRunCycles()._cases()
    engine = WorkflowEngine(default_model="gpt-4", llm_client=Mock())
    for name, workflow in cases.items():
        detail = _post(client, workflow).json()
        assert detail["valid"] is False and detail["plan"] is None, name
        assert detail["errors"] == engine.validate(workflow)[1], name
        assert any("Nodes run each other in a cycle" in e for e in detail["errors"]), name


def test_validate_endpoint_reports_what_is_not_a_workflow(client: TestClient) -> None:
    assert _post(client, []).json()["errors"] == ["Not a JSON object"]
    assert _post(client, {"nodes": []}).json()["errors"] == ["No workflow_id"]
    broken = client.post(
        "/api/validate", content=b"{", headers={"content-type": "application/json"}
    )
    assert broken.status_code == 400
    assert broken.json()["error"].startswith("Not valid JSON")


def test_validate_endpoint_needs_json_and_a_size_limit(client: TestClient) -> None:
    from agent_framework.studio import MAX_VALIDATE_BYTES

    as_form = client.post("/api/validate", data={"workflow": "{}"})
    assert as_form.status_code == 415
    as_text = client.post("/api/validate", content=b"{}", headers={"content-type": "text/plain"})
    assert as_text.status_code == 415
    too_big = client.post(
        "/api/validate",
        content=b'{"x": "' + b"a" * MAX_VALIDATE_BYTES + b'"}',
        headers={"content-type": "application/json; charset=utf-8"},
    )
    assert too_big.status_code == 413
    assert client.get("/api/validate").status_code == 404  # POST only (falls to static files)


def test_validate_endpoint_stores_nothing(store_path: Path, tmp_path: Path) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    with _workflows_client(store_path, workflows) as client:
        assert _post(client, _load("single_task_summary")).json()["valid"]
        assert _own(client.get("/api/workflows").json()["workflows"]) == []
    assert list(workflows.iterdir()) == []


# ------------------------------------------------------------ captured payloads


def test_run_detail_has_no_payloads_without_capture(
    client: TestClient, runs: Dict[str, str]
) -> None:
    assert client.get(f"/api/runs/{runs['triage']}").json()["payloads"] == []


def test_run_detail_has_captured_payloads(store_path: Path) -> None:
    """The run has its own payloads; a node's come from its node execution."""
    run_id = _record(store_path, "single_task_summary", capture=True)
    workflow_input = _load("single_task_summary")["workflow_input"]["examples"][0]

    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        run = client.get(f"/api/runs/{run_id}").json()
        [node] = run["nodes"]
        detail = client.get(f"/api/runs/{run_id}/nodes/{node['node_run_id']}").json()

    run_payloads = {p["kind"]: p for p in run["payloads"]}
    assert set(run_payloads) == {"input", "output"}
    assert all(p["node_run_id"] is None for p in run["payloads"])
    assert run_payloads["input"]["data"] == workflow_input
    # The run lists what a node captured, without the data
    assert {p["kind"] for p in node["payloads"]} == {"input", "output"}
    assert all(set(p) == {"kind", "size_bytes", "truncated"} for p in node["payloads"])

    node_payloads = {p["kind"]: p for p in detail["payloads"]}
    assert set(node_payloads) == {"input", "output"}
    assert node_payloads["input"]["data"]["text"] == workflow_input["text"]
    assert node_payloads["output"]["data"] == run_payloads["output"]["data"]
    assert node_payloads["input"]["size_bytes"] == next(
        p["size_bytes"] for p in node["payloads"] if p["kind"] == "input"
    )
    # With the schemas that name their fields
    assert "text" in run["input_schema"]["properties"]
    assert run["output_schema"] == {"type": "object"}  # as the workflow declares it
    assert "text" in detail["input_schema"]["properties"]
    assert set(node_payloads["output"]["data"]) == set(detail["output_schema"]["properties"])


def test_payloads_without_a_definition_have_no_schemas(
    store_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_framework.application import runs as runs_uc

    run_id = _record(store_path, "single_task_summary", capture=True)
    monkeypatch.setattr(runs_uc, "by_id_and_version", lambda entries: {})
    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        run = client.get(f"/api/runs/{run_id}").json()
        node_run_id = run["nodes"][0]["node_run_id"]
        detail = client.get(f"/api/runs/{run_id}/nodes/{node_run_id}").json()
    for shown in (run, detail):
        assert shown["payloads"]
        assert "input_schema" not in shown and "output_schema" not in shown


def test_payload_schemas_that_cannot_be_resolved_are_left_out(tmp_path: Path) -> None:
    from agent_framework.application.context import AppContext
    from agent_framework.application.project_settings import StudioSettings
    from agent_framework.application.runs import _payload_schemas

    definition = _load("single_task_summary")
    definition["workflow_input"]["schema"] = {"source_type": "file", "file_path": "gone.json"}
    ctx = AppContext(tmp_path, StudioSettings(), str(tmp_path / "s.json"))
    assert set(_payload_schemas(ctx, definition)) == {"output_schema"}
    assert _payload_schemas(ctx, definition, "no_such_node") == {}


def test_a_node_execution_of_a_run(client: TestClient, runs: Dict[str, str]) -> None:
    run = client.get(f"/api/runs/{runs['triage']}").json()
    node = run["nodes"][0]
    detail = client.get(f"/api/runs/{runs['triage']}/nodes/{node['node_run_id']}").json()

    assert {k: detail[k] for k in node} == node
    assert detail["payloads"] == [] and node["payloads"] == []  # not captured
    assert detail["tool_call_records"] == []
    assert detail["lessons"] is None  # no agent memory
    assert "input_schema" not in detail  # nothing to show with it


def test_unknown_node_executions_are_404(client: TestClient, runs: Dict[str, str]) -> None:
    other = client.get(f"/api/runs/{runs['failed']}").json()["nodes"][0]["node_run_id"]
    for url in (
        f"/api/runs/{runs['triage']}/nodes/nope",
        f"/api/runs/nope/nodes/{other}",
        f"/api/runs/{runs['triage']}/nodes/{other}",  # a node execution of another run
    ):
        response = client.get(url)
        assert response.status_code == 404, url
        assert "error" in response.json()


# ------------------------------------------------------- POST /api/workflows/{file}


@pytest.fixture
def workflows_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "workflows"
    directory.mkdir()
    return directory


@pytest.fixture
def save_client(store_path: Path, workflows_dir: Path) -> Iterator[TestClient]:
    with _workflows_client(store_path, workflows_dir) as client:
        yield client


def _save(
    client: TestClient, file: str, body: bytes, content_type: str = "application/json"
) -> Any:
    return client.post(
        f"/api/workflows/{file}", content=body, headers={"content-type": content_type}
    )


def test_save_writes_a_valid_new_file_as_sent(save_client: TestClient, workflows_dir: Path) -> None:
    body = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()

    response = _save(save_client, "drafts/summary.json", body)

    assert response.status_code == 201
    assert response.json()["file"] == "drafts/summary.json"
    assert response.json()["valid"] is True
    assert (workflows_dir / "drafts" / "summary.json").read_bytes() == body
    listed = [w["file"] for w in _own(save_client.get("/api/workflows").json()["workflows"])]
    assert listed == ["drafts/summary.json"]
    assert save_client.get("/api/workflows/drafts/summary.json").json()["valid"]


def test_save_refuses_an_invalid_workflow(save_client: TestClient, workflows_dir: Path) -> None:
    from agent_framework.tests.test_workflow_validator import TestRunCycles

    cyclic = json.dumps(TestRunCycles()._cases()["mutual_fallback"]).encode()
    for body in (cyclic, b"[]", b'{"nodes": []}'):
        response = _save(save_client, "bad.json", body)
        assert response.status_code == 422, body
        assert response.json()["errors"], body
    assert list(workflows_dir.iterdir()) == []


def test_save_never_overwrites(save_client: TestClient, workflows_dir: Path) -> None:
    existing = workflows_dir / "summary.json"
    existing.write_text("keep me")
    body = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()

    response = _save(save_client, "summary.json", body)

    assert response.status_code == 409
    assert existing.read_text() == "keep me"


@pytest.mark.parametrize(
    "file",
    [
        "%2e%2e%2fescape.json",  # ../escape.json
        "drafts/%2e%2e/%2e%2e/escape.json",
        "%2fabs.json",  # /abs.json
        "notes.txt",
        "noext",
        ".hidden.json",
        "drafts/.git/x.json",
        "back%5cslash.json",
        ".json",
    ],
)
def test_save_refuses_names_outside_the_folder(
    save_client: TestClient, workflows_dir: Path, file: str
) -> None:
    body = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()

    response = _save(save_client, file, body)

    assert response.status_code == 400, response.json()
    assert list(workflows_dir.rglob("*")) == []
    assert not (workflows_dir.parent / "escape.json").exists()


def test_save_refuses_a_symlinked_folder_leading_outside(
    save_client: TestClient, workflows_dir: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (workflows_dir / "linked").symlink_to(outside, target_is_directory=True)
    body = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()

    assert _save(save_client, "linked/escape.json", body).status_code == 400
    assert list(outside.iterdir()) == []


def test_save_needs_json_a_size_limit_and_a_folder(
    save_client: TestClient, tmp_path: Path, workflows_dir: Path
) -> None:
    from agent_framework.studio import MAX_VALIDATE_BYTES

    body = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()
    assert _save(save_client, "a.json", body, content_type="text/plain").status_code == 415
    too_big = b'{"x": "' + b"a" * MAX_VALIDATE_BYTES + b'"}'
    assert _save(save_client, "a.json", too_big).status_code == 413
    assert _save(save_client, "a.json", b"{").status_code == 400
    assert list(workflows_dir.iterdir()) == []
    # A store of its own: the first app still writes its TinyDB file
    with TestClient(create_app(tmp_path / "other.sqlite", None)) as client:
        assert _save(client, "a.json", body).status_code == 404


def test_cli_passes_schema_directories(
    store_path: Path, runs: Dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--schemas DIR (repeatable) is searched before the bundled schemas (#163)."""
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    create_app_spy = Mock(wraps=create_app)
    monkeypatch.setattr("agent_framework.studio.create_app", create_app_spy)
    monkeypatch.setattr("uvicorn.run", Mock())

    cli.main(
        ["studio", "--store", str(store_path), "--schemas", str(first), "--schemas", str(second)]
    )

    assert create_app_spy.call_args.args[2] == [first, second]
    with pytest.raises(SystemExit):
        cli.main(["studio", "--store", str(store_path), "--schemas", str(tmp_path / "missing")])


# ------------------------------------------------------------ prompt templates


def test_task_nodes_have_their_prompt_templates(client: TestClient) -> None:
    from agent_framework.core.nodes.task import INPUT_PLACEHOLDER

    workflow = _load("support_ticket_triage")
    prompts = client.get("/api/workflows/support_ticket_triage.json").json()["prompts"]

    tasks = {n["node_id"] for n in workflow["nodes"] if n["node_type"] == "task"}
    assert set(prompts) == tasks
    template = prompts["classify_ticket"]["template"]
    assert template.startswith(workflow["nodes"][0]["agent_component"]["system_prompt"]["inline"])
    assert "## Output Schema Requirements" in template
    assert INPUT_PLACEHOLDER in template


def test_prompt_templates_use_your_prompt_directories(store_path: Path, tmp_path: Path) -> None:
    workflows, prompts_dir = tmp_path / "workflows", tmp_path / "my_prompts"
    workflows.mkdir()
    (prompts_dir / "support").mkdir(parents=True)
    prompt_file = prompts_dir / "support" / "system.md"
    prompt_file.write_text("First version of my own support prompt.")
    workflow = _load("single_task_summary")
    component = workflow["nodes"][0]["agent_component"]
    component["system_prompt"] = {"source_type": "file", "file_path": "support/system.md"}
    (workflows / "mine.json").write_text(json.dumps(workflow))
    store_path.write_text("{}")

    with TestClient(create_app(store_path, workflows, prompt_dirs=[prompts_dir])) as client:
        first = client.get("/api/workflows/mine.json").json()["prompts"]["summarize"]
        prompt_file.write_text("Second version, edited while the studio runs.")
        second = client.get("/api/workflows/mine.json").json()["prompts"]["summarize"]

    assert first["template"].startswith("First version of my own support prompt.")
    assert second["template"].startswith("Second version, edited while the studio runs.")


@pytest.mark.parametrize(
    ("file_path", "message"),
    [
        ("nope/system.md", "not found"),
        ("../../../../etc/system.md", "outside the prompt directory"),
    ],
)
def test_a_prompt_that_cannot_be_built_shows_why(
    store_path: Path, tmp_path: Path, file_path: str, message: str
) -> None:
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    workflow = _load("single_task_summary")
    workflow["nodes"][0]["agent_component"]["system_prompt"] = {
        "source_type": "file",
        "file_path": file_path,
    }
    (workflows / "broken.json").write_text(json.dumps(workflow))

    with _workflows_client(store_path, workflows) as client:
        entry = client.get("/api/workflows/broken.json").json()["prompts"]["summarize"]

    assert "template" not in entry
    assert "summarize" in entry["error"] and message in entry["error"]


def test_cli_passes_prompt_directories(
    store_path: Path, runs: Dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = tmp_path / "my_prompts"
    mine.mkdir()
    create_app_spy = Mock(wraps=create_app)
    monkeypatch.setattr("agent_framework.studio.create_app", create_app_spy)
    monkeypatch.setattr("uvicorn.run", Mock())

    cli.main(["studio", "--store", str(store_path), "--prompts", str(mine)])

    assert create_app_spy.call_args.args[3] == [mine]


# ------------------------------------------------------------ starting runs (#169)


def _start(client: TestClient, file: str, **body: Any) -> Any:
    return client.post("/api/runs", json={"file": file, **body})


def _finished(client: TestClient, run_id: str, timeout: float = 60) -> Dict[str, Any]:
    """The run once it is no longer queued, running or suspended; every read on the way must succeed.

    A suspended run resumes in its own thread a moment after an escalation is
    resolved, so it is waited for too.
    """
    deadline = time.monotonic() + timeout
    while True:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        run: Dict[str, Any] = response.json()
        if run["status"] not in ("queued", "running", "suspended"):
            return run
        assert time.monotonic() < deadline, "the run did not finish"
        time.sleep(0.01)


@pytest.fixture
def run_store_path(tmp_path: Path) -> Path:
    path = tmp_path / "runs.json"
    TinyDBEngine(str(path)).close()
    return path


def test_dry_run_of_a_bundled_workflow(run_store_path: Path) -> None:
    workflow = _load("support_ticket_triage")
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        response = _start(
            client,
            "support_ticket_triage.json",
            input=workflow["workflow_input"]["examples"][0],
            dry_run=True,
        )
        assert response.status_code == 202, response.text
        run = _finished(client, response.json()["run_id"])

    assert run["status"] == "succeeded", run["error"]
    assert run["workflow_file"] == "support_ticket_triage.json"
    assert "dry-run" in run["tags"]
    kinds = {payload["kind"] for payload in run["payloads"]}
    assert {"input", "output"} <= kinds  # captured for studio runs


def test_reads_stay_consistent_while_runs_write(run_store_path: Path) -> None:
    """Polling during parallel runs never reads a half-written store."""
    workflow = _load("parallel_analysis_workflow")
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        run_ids = [
            _start(
                client,
                "parallel_analysis_workflow.json",
                input=workflow["workflow_input"]["examples"][0],
                dry_run=True,
            ).json()["run_id"]
            for _ in range(3)
        ]
        for run_id in run_ids:
            assert _finished(client, run_id)["status"] == "succeeded"
        assert client.get("/api/runs").status_code == 200


def test_real_run_uses_the_configured_client_and_model(run_store_path: Path) -> None:
    workflow = _load("simple_sequential_workflow")
    llm = schema_driven_llm(workflow)
    app = create_app(run_store_path, EXAMPLES_DIR, llm_client=llm, default_model="my-model")
    with TestClient(app) as client:
        assert client.get("/api/workflows/simple_sequential_workflow.json").json()["run"] == {
            "available": True,
            "needs_model": True,
            "model": "my-model",
            "input": workflow["workflow_input"]["examples"][0],
            "warnings": [],
        }
        response = _start(
            client,
            "simple_sequential_workflow.json",
            input=workflow["workflow_input"]["examples"][0],
        )
        assert response.status_code == 202, response.text
        run = _finished(client, response.json()["run_id"])

    assert run["status"] == "succeeded", run["error"]
    assert "dry-run" not in run["tags"]
    assert {call.kwargs["model"] for call in llm.chat.completions.create.call_args_list} == {
        "my-model"
    }


def test_real_runs_refresh_the_recommendations(
    monkeypatch: pytest.MonkeyPatch, run_store_path: Path
) -> None:
    """The engine does so only if asked to, and the Studio asks, without any setting."""
    from agent_framework.core import recommendations

    refreshed: List[str] = []
    monkeypatch.setattr(
        recommendations,
        "refresh_recommendations",
        lambda status, flow, definition: refreshed.append(flow),
    )
    workflow = _load("simple_sequential_workflow")
    app = create_app(
        run_store_path, EXAMPLES_DIR, llm_client=schema_driven_llm(workflow), default_model="m"
    )
    with TestClient(app) as client:
        example = workflow["workflow_input"]["examples"][0]
        response = _start(client, "simple_sequential_workflow.json", input=example)
        assert response.status_code == 202, response.text
        _finished(client, response.json()["run_id"])
        deadline = time.time() + 10  # refreshed after the run is recorded as finished
        while not refreshed and time.time() < deadline:
            time.sleep(0.02)
    assert refreshed == [workflow["workflow_id"]]


def test_real_run_needs_a_model(run_store_path: Path) -> None:
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        detail = client.get("/api/workflows/simple_sequential_workflow.json").json()
        response = _start(client, "simple_sequential_workflow.json", input={})

    assert detail["run"]["available"] is False
    assert detail["run"]["model"] is None
    assert response.status_code == 409
    assert "--base-url" in response.json()["error"]


def _memory_runs(
    store_path: Path, tmp_path: Path, workflow: Dict[str, Any], *dry_runs: bool
) -> Tuple[FlakyClient, List[Dict[str, Any]]]:
    """Studio runs of a workflow, one per dry_runs flag; the LLM and the first node's lessons."""
    (tmp_path / "flow.json").write_text(json.dumps(without_control_group(workflow)))
    llm = FlakyClient()
    app = create_app(store_path, tmp_path, llm_client=llm.client, default_model="my-model")
    with TestClient(app) as client:
        for dry_run in dry_runs:
            llm.new_run()
            response = _start(client, "flow.json", input={}, dry_run=dry_run)
            assert response.status_code == 202, response.text
            run = _finished(client, response.json()["run_id"])
            assert run["status"] == "succeeded", run["error"]
    with TinyDBEngine(str(store_path)) as store:
        return llm, NodeMemory(store=store).recall("two_steps", "first")


def test_real_runs_learn_and_get_lessons_from_the_run_store(
    run_store_path: Path, tmp_path: Path
) -> None:
    llm, lessons = _memory_runs(run_store_path, tmp_path, _two_step_workflow(), False, False)
    with TestClient(create_app(run_store_path, tmp_path)) as client:
        _, second_run = sorted(
            client.get("/api/runs").json()["runs"], key=lambda r: r["started_at"]
        )
        nodes = client.get(f"/api/runs/{second_run['run_id']}").json()["nodes"]
        node = next(n for n in nodes if n["node_id"] == "first")
        detail = client.get(f"/api/runs/{second_run['run_id']}/nodes/{node['node_run_id']}")

    assert node["memory"] == {"used": 1, "learned": 1, "group": "lessons"}
    assert detail.json()["lessons"] == {
        "used": [{"lesson": LESSON, "node_id": "first", "count": 1, "attempt": 1}],
        "learned": [LESSON],
        "group": "lessons",
        "attempts": 1,
    }

    assert [(lesson["lesson"], lesson["count"]) for lesson in lessons] == [(LESSON, 2)]
    first_prompts = llm.prompts_of("first")
    assert HEADER not in first_prompts[0]
    assert HEADER in first_prompts[2] and LESSON in first_prompts[2]  # second run's first try


def test_dry_runs_record_no_lessons(run_store_path: Path, tmp_path: Path) -> None:
    _, lessons = _memory_runs(run_store_path, tmp_path, _two_step_workflow(), True)
    assert lessons == []


def test_memory_switched_off_in_the_workflow(run_store_path: Path, tmp_path: Path) -> None:
    workflow = _two_step_workflow()
    workflow["global_config"] = {"memory": {"enabled": False}}
    llm, lessons = _memory_runs(run_store_path, tmp_path, workflow, False, False)

    assert lessons == []
    assert not any(HEADER in prompt for prompt in llm.prompts)


def _runs(store_path: Path) -> list[Any]:
    with TinyDBEngine(str(store_path)) as store:
        return WorkflowStatusLogger(store=store).query()


def test_nothing_starts_with_bad_input_or_an_unknown_file(run_store_path: Path) -> None:
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        bad_input = _start(client, "simple_sequential_workflow.json", input={}, dry_run=True)
        unknown = _start(client, "missing.json", input={}, dry_run=True)
        outside = _start(client, "../runs.json", input={}, dry_run=True)

    assert bad_input.status_code == 422
    assert any(error.startswith("Input validation") for error in bad_input.json()["errors"])
    assert unknown.status_code == 404
    assert outside.status_code == 404
    assert _runs(run_store_path) == []


def test_runs_get_no_tools_and_no_imported_hooks(run_store_path: Path, tmp_path: Path) -> None:
    tools = _load("simple_sequential_workflow")
    tools["nodes"][0]["agent_component"]["tools"] = [{"server": "calc", "tool": "add"}]
    hooked = _load("simple_sequential_workflow")
    hooked["hooks"] = {"on_start": "os.system"}
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "tools.json").write_text(json.dumps(tools))
    (workflows / "hooked.json").write_text(json.dumps(hooked))
    example = tools["workflow_input"]["examples"][0]

    with TestClient(create_app(run_store_path, workflows)) as client:
        with_tools = _start(client, "tools.json", input=example, dry_run=True)
        with_hooks = _start(client, "hooked.json", input=example, dry_run=True)

    assert with_tools.status_code == 422
    assert "MCP server 'calc'" in with_tools.json()["errors"][0]
    assert with_hooks.status_code == 422
    assert "unknown function 'os.system'" in with_hooks.json()["errors"][0]
    assert _runs(run_store_path) == []


@pytest.mark.parametrize(
    "body",
    [[], {"input": {}}, {"file": "a.json", "input": []}, {"file": "a.json", "dry_run": "yes"}],
)
def test_start_needs_a_file_an_object_input_and_a_boolean(run_store_path: Path, body: Any) -> None:
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        response = client.post("/api/runs", json=body)
        not_json = client.post("/api/runs", content=b"{}", headers={"content-type": "text/plain"})

    assert response.status_code == 400
    assert not_json.status_code == 415


def test_cli_configures_the_model(
    store_path: Path, runs: Dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    create_app_spy = Mock(wraps=create_app)
    monkeypatch.setattr("agent_framework.studio.create_app", create_app_spy)
    monkeypatch.setattr("uvicorn.run", serve := Mock())
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")

    cli.main(
        ["studio", "--store", str(store_path), "--base-url", "http://llm:8000/v1", "--model", "m"]
    )

    assert create_app_spy.call_args.args[5] == "m"
    assert create_app_spy.call_args.kwargs["base_url"] == "http://llm:8000/v1"
    settings = TestClient(serve.call_args.args[0]).get("/api/settings").json()
    assert (settings["settings"]["base_url"], settings["settings"]["model"]) == (
        "http://llm:8000/v1",
        "m",
    )
    assert settings["api_key_set"] and settings["overridden"] == ["base_url", "model"]
    cli.main(["studio", "--store", str(store_path)])
    assert create_app_spy.call_args.args[4:] == (None, None, None, None)
    with pytest.raises(SystemExit):
        cli.main(["studio", "--store", str(store_path), "--model", "m"])


def test_input_to_start_from_without_an_example(run_store_path: Path) -> None:
    with TestClient(create_app(run_store_path, FEATURE_EXAMPLES_DIR)) as client:
        run = client.get("/api/workflows/workflow_builder_template.json").json()["run"]

    assert set(run["input"]) >= {"task_description"}  # every input property, placeholders


# ------------------------------------------------------------ creating and editing (#171)

STATIC_DIR = Path(__file__).resolve().parents[1] / "studio" / "static"


def _static(name: str) -> Any:
    return json.loads((STATIC_DIR / name).read_text(encoding="utf-8"))


def test_new_workflow_skeleton_is_valid_and_runs() -> None:
    from agent_framework.dry_run import DryRunClient

    skeleton = _static("new_workflow.json")
    engine = WorkflowEngine(llm_client=DryRunClient(), default_model="dry-run")

    assert engine.validate(skeleton) == (True, [])
    assert engine.execute(skeleton, skeleton["workflow_input"]["examples"][0]).success


def _with_template(node_type: str) -> Dict[str, Any]:
    """The skeleton plus a node from the template, its members and branches filled in."""
    templates = _static("node_templates.json")
    workflow = _static("new_workflow.json")
    added = {"node_id": "added", "name": "Added", **templates[node_type]}
    member = {"node_id": "member", "name": "Member", **templates["task"]}
    workflow["nodes"] += [added, member]
    workflow["workflow_input"]["schema"]["inline"]["properties"]["items"] = {"type": "array"}
    filled: Dict[str, Any] = {
        "group": {"group_nodes": ["member"]},
        "loop": {"loop_config": {**added.get("loop_config", {}), "loop_body": ["member"]}},
        "conditional": {
            "dependencies": ["first_task"],
            "conditional_config": {
                "condition": "first_task.output.result == 'x'",
                "if_true": "member",
                "if_false": "member",
            },
        },
        "switch": {
            "dependencies": ["first_task"],
            "switch_config": {
                "switch_field": "first_task.output.result",
                "cases": {"x": "member"},
                "default": "member",
            },
        },
        "aggregator": {
            "dependencies": ["first_task", "member"],
            "aggregation_config": {"strategy": "merge", "source_nodes": ["first_task", "member"]},
        },
    }
    added.update(filled.get(node_type, {}))
    return workflow


@pytest.mark.parametrize(
    "node_type",
    [
        "task",
        "group",
        "loop",
        "conditional",
        "switch",
        "aggregator",
        "human",
        "function",
        "workflow",
    ],
)
def test_node_templates_are_valid_once_members_are_chosen(node_type: str) -> None:
    from agent_framework.dry_run import DryRunClient

    engine = WorkflowEngine(llm_client=DryRunClient())  # human nodes need no store in a dry run
    engine.register_function("my_function", lambda data, context: data)
    assert engine.validate(_with_template(node_type)) == (True, [])


def test_serves_the_skeleton_and_node_templates(client: TestClient) -> None:
    assert client.get("/new_workflow.json").json() == _static("new_workflow.json")
    assert set(client.get("/node_templates.json").json()) == {
        "task",
        "group",
        "loop",
        "conditional",
        "switch",
        "aggregator",
        "human",
        "function",
        "tool",
        "workflow",
    }


# ------------------------------------------------------------ graph layout (graph.js, #174)

_LAYOUT_SCRIPT = """
const { layout } = require(process.argv[1]);
const graphs = JSON.parse(require("fs").readFileSync(0, "utf8"));
const placed = {};
for (const [name, graph] of Object.entries(graphs)) {
  const result = layout(graph);
  placed[name] = {
    width: result.width,
    height: result.height,
    nodes: Object.fromEntries([...result.nodes].map(([id, b]) => [id, [b.x, b.y, b.w, b.h]])),
    edges: result.edges.map((e) => ({ source: e.edge.source, target: e.edge.target, back: e.back, points: e.points })),
  };
}
process.stdout.write(JSON.stringify(placed));
"""


def _layouts(graphs: Dict[str, Any]) -> Dict[str, Any]:
    """graph.js's layout() of each graph, run in Node."""
    import subprocess

    done = subprocess.run(
        ["node", "-e", _LAYOUT_SCRIPT, str(STATIC_DIR / "graph.js")],
        input=json.dumps(graphs),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)  # type: ignore[no-any-return]


def _inside(inner: List[float], outer: List[float]) -> bool:
    x, y, w, h = inner
    ox, oy, ow, oh = outer
    return ox <= x and oy <= y and x + w <= ox + ow + 1e-6 and y + h <= oy + oh + 1e-6


def _overlap(a: List[float], b: List[float]) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


@pytest.mark.skipif(
    shutil.which("node") is None, reason="needs Node.js to run the studio's graph.js"
)
def test_graph_layout_places_every_element_clear_of_the_others() -> None:
    from agent_framework.tests.test_example_workflows import ALL_WORKFLOWS
    from agent_framework.visualization import to_graph

    def task(node_id: str, **fields: Any) -> Dict[str, Any]:
        return {"node_id": node_id, "node_type": "task", **fields}

    definitions = {path.name: json.loads(path.read_text()) for path in ALL_WORKFLOWS}
    definitions["nested boxes"] = {
        "nodes": [
            {"node_id": "outer", "node_type": "group", "group_nodes": ["inner", "first"]},
            {"node_id": "inner", "node_type": "loop", "loop_config": {"loop_body": ["fan"]}},
            {
                "node_id": "fan",
                "node_type": "group",
                "group_execution": "parallel",
                "group_nodes": ["body", "other"],
            },
            task("first", error_handling={"strategy": "fallback", "fallback_node": "end"}),
            task("body"),
            task("other"),
            task("end"),
            task("after", dependencies=["outer"]),
        ]
    }
    # Invalid definitions are drawn too: a dependency cycle, a containment cycle, an empty box
    definitions["dependency cycle"] = {
        "nodes": [
            task("a", dependencies=["c"]),
            task("b", dependencies=["a"]),
            task("c", dependencies=["b"]),
        ]
    }
    definitions["containment cycle"] = {
        "nodes": [
            {"node_id": "a", "node_type": "group", "group_nodes": ["b"]},
            {"node_id": "b", "node_type": "group", "group_nodes": ["a", "c"]},
            task("c"),
        ]
    }
    definitions["empty"] = {"nodes": []}
    graphs = {name: to_graph(definition) for name, definition in definitions.items()}

    for name, placed in _layouts(graphs).items():
        elements = {element["id"]: element for element in graphs[name]["nodes"]}
        boxes = placed["nodes"]
        assert set(boxes) == set(elements), name
        canvas = [0, 0, placed["width"], placed["height"]]
        ids = list(boxes)
        for i, a in enumerate(ids):
            assert boxes[a][2] > 0 and boxes[a][3] > 0 and _inside(boxes[a], canvas), (name, a)
            parent = elements[a]["parent"]
            if parent is not None:
                assert _inside(boxes[a], boxes[parent]), (name, a, parent)
            for b in ids[i + 1 :]:
                if elements[a]["parent"] == elements[b]["parent"]:
                    assert not _overlap(boxes[a], boxes[b]), (name, a, b)
        assert len(placed["edges"]) == len(graphs[name]["edges"]), name
        for edge in placed["edges"]:
            assert len(edge["points"]) >= 2, (name, edge)
        if name in {path.name for path in ALL_WORKFLOWS}:
            # Valid workflows flow downwards: every edge but a fallback leaves below its source
            kinds = {(e["source"], e["target"]): e["kind"] for e in graphs[name]["edges"]}
            for edge in placed["edges"]:
                if kinds[(edge["source"], edge["target"])] == "fallback":
                    continue
                source, target = boxes[edge["source"]], boxes[edge["target"]]
                assert not edge["back"] and target[1] >= source[1] + source[3], (name, edge)
    assert any(edge["back"] for edge in _layouts({"c": graphs["dependency cycle"]})["c"]["edges"])


_RELATED_SCRIPT = """
const { related, sameShape } = require(process.argv[1]);
const { graph, other, ids } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const out = { same: sameShape(graph, other), related: {} };
for (const id of ids) {
  const found = related(graph, id);
  out.related[id] = { ids: [...found.ids].sort(), edges: [...found.edges].map((i) => graph.edges[i]) };
}
process.stdout.write(JSON.stringify(out));
"""


@pytest.mark.skipif(
    shutil.which("node") is None, reason="needs Node.js to run the studio's graph.js"
)
def test_graph_traces_upstream_and_downstream_and_spots_status_only_changes() -> None:
    import subprocess

    from agent_framework.visualization import node_status, to_graph

    workflow = _load("support_ticket_triage")
    graph = to_graph(workflow)
    run = to_graph(workflow, node_status([{"node_id": "classify_ticket", "status": "succeeded"}]))
    done = subprocess.run(
        ["node", "-e", _RELATED_SCRIPT, str(STATIC_DIR / "graph.js")],
        input=json.dumps(
            {
                "graph": graph,
                "other": run,
                "ids": ["handle_billing", "classify_ticket", "summarize_history"],
            }
        ),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)

    # The same workflow with statuses has the same shape (a drawing of it can be updated)
    assert result["same"] is True
    # A branch target: its gateway and what led there (compose_reply depends on the gateway)
    assert set(result["related"]["handle_billing"]["ids"]) == {
        "START",
        "classify_ticket",
        "route_by_category",
        "handle_billing",
    }
    assert {(e["source"], e["target"]) for e in result["related"]["handle_billing"]["edges"]} == {
        ("START", "classify_ticket"),
        ("classify_ticket", "route_by_category"),
        ("route_by_category", "handle_billing"),
    }
    # Downstream, through gateways, a parallel group and its join, to the end
    classify = set(result["related"]["classify_ticket"]["ids"])
    assert {"handle_billing", "escalate", "find_articles", "JOIN_gather_context"} <= classify
    assert {"compose_reply", "END_compose_reply"} <= classify
    assert classify.isdisjoint({"summarize_history", "summarize_message"})
    # A box takes its members along: edges into and out of them count
    loop = set(result["related"]["summarize_history"]["ids"])
    assert {"summarize_history", "summarize_message", "START", "assemble_context"} <= loop
    assert "classify_ticket" not in loop


@pytest.mark.skipif(
    shutil.which("node") is None, reason="needs Node.js to run the studio's graph.js"
)
def test_graph_shape_changes_when_the_structure_does() -> None:
    import subprocess

    from agent_framework.visualization import to_graph

    workflow = _load("simple_sequential_workflow")
    changed = json.loads(json.dumps(workflow))
    changed["nodes"][2]["dependencies"] = ["extract_insights"]
    done = subprocess.run(
        ["node", "-e", _RELATED_SCRIPT, str(STATIC_DIR / "graph.js")],
        input=json.dumps({"graph": to_graph(workflow), "other": to_graph(changed), "ids": []}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["same"] is False


# ------------------------------------------------------------ inbox and cancel (#173)


class _SchemaClient:
    """Answers task nodes with minimal valid outputs, as a real (not dry-run) client."""

    def __init__(self) -> None:
        from agent_framework.dry_run import DryRunClient

        self.chat = DryRunClient().chat


def _inbox_app(run_store_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            run_store_path, EXAMPLES_DIR, llm_client=_SchemaClient(), default_model="m", **kwargs
        )
    )


def _start_approval(client: TestClient) -> str:
    workflow = _load("reply_approval")
    response = _start(
        client, "reply_approval.json", input=workflow["workflow_input"]["examples"][0]
    )
    assert response.status_code == 202, response.text
    return str(response.json()["run_id"])


def _wait_for(check: Any, timeout: float = 60) -> Any:
    deadline = time.monotonic() + timeout
    while not (value := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)
    return value


def test_a_run_waits_in_the_inbox_until_someone_resolves_it(run_store_path: Path) -> None:
    with _inbox_app(run_store_path) as client:
        run_id = _start_approval(client)
        inbox = _wait_for(
            lambda: (
                (data := client.get("/api/escalations?status=open,claimed").json())["escalations"]
                and data
            )
        )
        [escalation] = inbox["escalations"]
        escalation_id = escalation["escalation_id"]
        assert inbox["open_count"] == 1
        assert (escalation["run_id"], escalation["node_id"]) == (run_id, "review_reply")

        run = client.get(f"/api/runs/{run_id}").json()
        assert run["status"] == "suspended"
        assert [e["escalation_id"] for e in run["escalations"]] == [escalation_id]
        detail = client.get(f"/api/escalations/{escalation_id}").json()
        assert detail["run"]["status"] == "suspended"
        assert detail["workflow_file"] == "reply_approval.json"
        assert [e["event"] for e in detail["events"]] == ["created"]
        waiting = next(n for n in detail["graph"]["nodes"] if n["id"] == "review_reply")
        assert waiting["status"] == "waiting"

        act = f"/api/escalations/{escalation_id}"
        assert client.post(f"{act}/claim", json={"responder": "alex"}).status_code == 200
        assert client.post(f"{act}/claim", json={"responder": "kim"}).status_code == 409
        assert (
            client.post(
                f"{act}/resolve", json={"responder": "kim", "action": "approve"}
            ).status_code
            == 409
        )
        invalid = client.post(
            f"{act}/resolve", json={"responder": "alex", "action": "edit", "response": {}}
        )
        assert invalid.status_code == 422 and invalid.json()["errors"]
        resolved = client.post(
            f"{act}/resolve",
            json={"responder": "alex", "action": "edit", "response": {"reply": "Sorry!"}},
        )
        assert resolved.status_code == 200, resolved.text
        assert resolved.json()["status"] == "resolved"

        finished = _finished(client, run_id)

    assert finished["status"] == "succeeded", finished["error"]
    output = next(p for p in finished["payloads"] if p["kind"] == "output" and not p["node_id"])
    assert output["data"]["response"] == {"reply": "Sorry!"}


def test_cancel_a_suspended_run(run_store_path: Path) -> None:
    with _inbox_app(run_store_path) as client:
        run_id = _start_approval(client)
        _wait_for(lambda: client.get("/api/escalations?status=open").json()["escalations"])

        assert client.post(f"/api/runs/{run_id}/cancel", json={}).status_code == 422
        response = client.post(f"/api/runs/{run_id}/cancel", json={"responder": "kim"})
        assert response.status_code == 202
        assert response.json()["escalations_cancelled"] == 1
        run = _wait_for(
            lambda: (r := client.get(f"/api/runs/{run_id}").json())["status"] == "cancelled" and r
        )
        assert (
            client.post(f"/api/runs/{run_id}/cancel", json={"responder": "kim"}).status_code == 409
        )
        assert client.post("/api/runs/nope/cancel", json={"responder": "kim"}).status_code == 404

    assert run["error"] == "Cancelled by kim"
    assert run["escalations"][0]["status"] == "cancelled"


def test_escalation_requests_are_checked(run_store_path: Path) -> None:
    with _inbox_app(run_store_path) as client:
        assert client.get("/api/escalations/nope").status_code == 404
        assert (
            client.post("/api/escalations/nope/claim", json={"responder": "a"}).status_code == 404
        )
        assert client.post("/api/escalations/nope/delete", json={}).status_code == 404
        not_json = client.post(
            "/api/escalations/nope/claim", content=b"{}", headers={"content-type": "text/plain"}
        )
        assert not_json.status_code == 415
        assert client.post("/api/escalations/nope/claim", json=[]).status_code == 400


def test_the_inbox_marks_runs_of_stopped_processes_abandoned(run_store_path: Path) -> None:
    with TinyDBEngine(str(run_store_path)) as store:
        status = WorkflowStatusLogger(store=store)
        status.workflow_started("gone", {"workflow_id": "w"})
        status.run_suspended("gone")
        store.update(status.runs_collection, {"run_id": "gone"}, {"heartbeat_at": "2020-01-01"})
        EscalationStore(store).create(
            "human_task", "t", [{"id": "ok", "label": "OK", "outcome": "continue"}], run_id="gone"
        )

    with _inbox_app(run_store_path) as client:
        inbox = client.get("/api/escalations").json()
        run = client.get("/api/runs/gone").json()

    assert inbox["open_count"] == 0
    assert inbox["escalations"][0]["status"] == "cancelled"
    assert run["status"] == "abandoned"


def test_studio_runs_get_the_mcp_servers(run_store_path: Path, tmp_path: Path) -> None:
    from agent_framework.tests.mcp_test_server import build_server

    workflow = _load("simple_sequential_workflow")
    workflow["nodes"][0]["agent_component"]["tools"] = [{"server": "calc", "tool": "add"}]
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "tools.json").write_text(json.dumps(workflow))
    example = workflow["workflow_input"]["examples"][0]

    with TestClient(create_app(run_store_path, workflows)) as client:
        refused = _start(client, "tools.json", input=example, dry_run=True)
    app = create_app(run_store_path, workflows, mcp_servers={"calc": build_server([])})
    with TestClient(app) as client:
        started = _start(client, "tools.json", input=example, dry_run=True)

    assert refused.status_code == 422
    assert started.status_code == 202, started.text


def test_cli_passes_the_mcp_configuration(
    store_path: Path, runs: Dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "mcp.json"
    config.write_text('{"mcpServers": {}}')
    create_app_spy = Mock(wraps=create_app)
    monkeypatch.setattr("agent_framework.studio.create_app", create_app_spy)
    monkeypatch.setattr("uvicorn.run", Mock())

    cli.main(["studio", "--store", str(store_path), "--mcp", str(config)])

    assert create_app_spy.call_args.args[6] == config
    with pytest.raises(SystemExit):
        cli.main(["studio", "--store", str(store_path), "--mcp", str(tmp_path / "missing.json")])


# --------------------------------------------------------- Clarify a task (#180)

#: Clarify a task, then build a workflow for it (#256): two linked child runs
BUILD = "prebuilt:clarify_and_build.json"
CLARIFY = "prebuilt:clarify_task.json"


def _clarify_task_llm(questions: List[str]) -> Any:
    """Scripted LLM: the clarifier asks ``questions`` in turn, then is complete; the
    builder's nodes answer as in test_workflow_build. Records each clarifier request."""
    definition = json.loads((PREBUILT_WORKFLOWS_DIR / "clarify_task.json").read_text())
    nodes = {"nodes": definition["nodes"] + get_workflow_builder_definition()["nodes"]}
    build = builder_responder(["RICE", "Chain-of-Thought"])
    turns: List[str] = list(questions)

    def respond(node_id: str, generated: Any) -> Any:
        if node_id == "model_recommender":  # only the studio's model is available
            answer = build(node_id, generated)
            answer["metadata"]["alternative_models"] = []
            return answer
        if node_id != "clarifier":
            return build(node_id, generated)
        spec = generated["task_specification"]
        spec["clarification_history"] = [{"question": "What should it do?", "answer": "Summaries"}]
        asked = bool(turns)  # a turn that asks is not complete; one that proposes is
        question = turns.pop(0) if asked else "Does this capture your task?"
        spec["clarification_history"].append({"question": question, "answer": ""})
        generated["readiness_assessment"]["is_complete"] = not asked
        return generated

    client = scripted_llm(nodes, respond)
    client.clarifier_requests = []  # type: ignore[attr-defined]
    create = client.chat.completions.create.side_effect

    def recording(**kwargs: Any) -> Any:
        content = "\n".join(m["content"] for m in kwargs["messages"])
        if '"user": ' in content:  # the clarifier's input
            client.clarifier_requests.append(content)  # type: ignore[attr-defined]
        return create(**kwargs)

    client.chat.completions.create.side_effect = recording
    return client


def _open_escalation(client: TestClient, run_id: str) -> Dict[str, Any]:
    """The open question the run page shows: the run's own or a child run's."""
    return _wait_for(
        lambda: next(
            (
                e
                for e in client.get(f"/api/runs/{run_id}").json()["escalations"]
                if e["status"] == "open"
            ),
            None,
        )
    )


def _say(
    client: TestClient, run_id: str, action: str, answer: Optional[str] = None
) -> Dict[str, Any]:
    """Answer the run's open escalation as the run page does (no claim); returns it as
    the run page saw it."""
    escalation = _open_escalation(client, run_id)
    seen = next(
        e
        for e in client.get(f"/api/runs/{run_id}").json()["escalations"]
        if e["escalation_id"] == escalation["escalation_id"]
    )
    response = client.post(
        f"/api/escalations/{escalation['escalation_id']}/resolve",
        json={
            "responder": "alex",
            "action": action,
            "response": {"answer": answer} if answer is not None else None,
        },
    )
    assert response.status_code == 200, response.text
    _wait_for(
        lambda: (
            client.get(f"/api/escalations/{escalation['escalation_id']}").json()["status"]
            == "resolved"
        )
    )
    return seen


def _built(client: TestClient, run_id: str) -> Dict[str, Any]:
    """The run once it has finished (its build, if any, with it)."""
    return _wait_for(
        lambda: (
            (run := client.get(f"/api/runs/{run_id}").json())["status"]
            not in ("queued", "running", "suspended")
            and run
        ),
        timeout=60,  # a dry build takes some 20 s, more on a busy machine
    )


@pytest.mark.parametrize("file", [BUILD, CLARIFY])
def test_clarify_and_build_are_valid_prebuilt_workflows(client: TestClient, file: str) -> None:
    detail = client.get(f"/api/workflows/{file}").json()

    assert detail["prebuilt"] and detail["valid"], detail["errors"]
    assert detail["run"]["input"] == {}


def test_a_conversation_then_build_creates_a_valid_workflow(run_store_path: Path) -> None:
    llm = _clarify_task_llm(["Who reads the summary?"])
    app = create_app(run_store_path, llm_client=llm, default_model="gpt-4o")
    with TestClient(app) as client:
        run_id = _start(client, BUILD).json()["run_id"]
        greeting = _say(client, run_id, "answer", "Summarize support tickets")
        question = _say(client, run_id, "answer", "The team lead")
        proposal = _say(client, run_id, "build")
        run = _built(client, run_id)
        build_run = client.get(f"/api/runs/{run['build']['build_run_id']}").json()

    assert run["status"] == "succeeded", run["error"]
    clarify, builder = run["children"]
    assert (clarify["workflow_id"], clarify["parent_node_id"]) == ("clarify_task", "clarify")
    assert (builder["workflow_id"], builder["parent_node_id"]) == ("workflow_builder", "build")
    assert {e["run_id"] for e in run["escalations"]} == {clarify["run_id"]}
    first, second = llm.clarifier_requests
    assert "Summarize support tickets" in first and "The team lead" in second
    assert "Who reads the summary?" in second  # the clarifier sees its own history
    # The prompt tells the model how to ask: the last history entry, answer empty (the
    # only place the chat reads its message from)
    assert 'append exactly one new entry with `"answer": ""`' in first
    build = run["build"]
    assert build["status"] == "succeeded", build["error"]
    assert build["validation"] == {"is_valid": True, "errors": [], "warnings": []}
    assert WorkflowValidator().validate(build["workflow_definition"])[0]
    assert build_run["workflow_id"] == "workflow_builder" and build_run["status"] == "succeeded"
    assert build["build_run_id"] == builder["run_id"]
    assert build["graph"]["nodes"]  # drawn for the run page
    assert run["build"]["workflow_definition"] == build_run["build"]["workflow_definition"]
    # The run page shows each message as a chat, from the context's history, progress,
    # ready and proposal (none before the clarifier's first turn)
    assert [e["presentation"] for e in (greeting, question, proposal)] == ["chat"] * 3
    assert greeting["context"] == {}
    assert question["context"]["history"][-1]["question"] == "Who reads the summary?"
    assert question["context"]["ready"] is False
    assert proposal["context"]["ready"] is True
    assert proposal["context"]["proposal"]["task_name"]
    assert isinstance(proposal["context"]["progress"], (int, float))


def test_a_bpmn_file_is_clarified_then_built_with_its_steps(run_store_path: Path) -> None:
    xml = test_bpmn.process(
        test_bpmn.element("task", "a", "Extract pain points"),
        test_bpmn.element("user", "b", "Check"),
        test_bpmn.element("task", "c", "Write presentation"),
        test_bpmn.flows("a > b > c"),
    )
    llm = _clarify_task_llm(["Anything else?"])
    app = create_app(run_store_path, llm_client=llm, default_model="gpt-4o")
    with TestClient(app) as client:

        def start() -> str:
            body = {"xml": xml, "clarify": True}
            run_id: str = client.post("/api/bpmn/builds", json=body).json()["run_id"]
            return run_id

        questions = client.post("/api/bpmn", json={"xml": xml}).json()["questions"]
        opening = _say(client, answered := start(), "answer", "The limit is five points")
        _say(client, answered, "build")
        run = _built(client, answered)
        _say(client, hurried := start(), "build")  # without an answer
        unanswered = _built(client, hurried)

    message = opening["context"]["history"][-1]["question"]
    assert message.startswith("I read 'Imported process': 3 steps")
    assert len(questions) == 2 and all(question in message for question in questions)
    assert opening["context"]["ready"] is False
    [request] = llm.clarifier_requests
    assert "check (input): A person does this: Check." in request
    assert "The limit is five points" in request
    for result in (run, unanswered):
        assert result["build"]["status"] == "succeeded", result["error"]
        nodes = {n["node_id"] for n in result["build"]["workflow_definition"]["nodes"]}
        assert {"extract_pain_points", "check", "write_presentation"} <= nodes
    warnings = " ".join(unanswered["build"]["validation"]["warnings"])
    assert all(question in warnings for question in questions)


def test_clarify_task_works_with_a_server_that_rejects_schema_keywords(
    run_store_path: Path,
) -> None:
    """A server whose output grammar cannot enforce uniqueItems answers HTTP 400 to such
    a strict response format: each request is sent again without it and the build
    still succeeds (the outputs are validated locally)."""
    llm = _clarify_task_llm([])
    create = llm.chat.completions.create.side_effect
    rejected: List[str] = []

    def strict_grammar(**kwargs: Any) -> Any:
        if "uniqueItems" in json.dumps(kwargs.get("response_format")):
            rejected.append(kwargs["response_format"]["json_schema"]["name"])
            error = Exception("unsupported output schema: uniqueItems is not enforced")
            error.status_code = 400  # type: ignore[attr-defined]
            raise error
        return create(**kwargs)

    llm.chat.completions.create.side_effect = strict_grammar
    app = create_app(run_store_path, llm_client=llm, default_model="gpt-4o")
    with TestClient(app) as client:
        run_id = _start(client, BUILD).json()["run_id"]
        _say(client, run_id, "answer", "Triage incoming mails and answer them")
        _say(client, run_id, "build")
        run = _built(client, run_id)

    assert rejected  # the decomposer's schema has uniqueItems
    assert run["build"]["status"] == "succeeded", run["build"]["error"]


def test_a_conversation_that_timed_out_continues_with_its_history(
    run_store_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _clarify_task_llm(["Who reads the summary?"])
    answer = llm.chat.completions.create.side_effect
    slow = [False]
    now, late = RunClock.now, [0]
    monkeypatch.setattr(RunClock, "now", lambda clock: now(clock) + late[0])

    def create(**kwargs: Any) -> Any:
        if slow[0]:
            late[0] = 3600  # past the workflow's timeout, without an answer
            raise RuntimeError("no answer")
        return answer(**kwargs)

    llm.chat.completions.create.side_effect = create
    app = create_app(run_store_path, llm_client=llm, default_model="gpt-4o")
    ctx = app.state.ctx
    with TestClient(app) as client:
        ctx.settings = replace(ctx.settings, workflow_timeout_override_seconds=600)
        run_id = _start(client, BUILD).json()["run_id"]
        _say(client, run_id, "answer", "Summarize support tickets")
        question = _open_escalation(client, run_id)
        slow[0] = True
        _say(client, run_id, "answer", "The team lead")
        failed = _wait_for(
            lambda: (r := client.get(f"/api/runs/{run_id}").json())["status"] == "failed" and r
        )
        slow[0], late[0] = False, 0
        llm.clarifier_requests.clear()

        resumed = client.post(f"/api/runs/{run_id}/resume", json={}).json()
        proposal = _open_escalation(client, resumed["run_id"])
        page = client.get(f"/api/runs/{resumed['run_id']}").json()
        _say(client, resumed["run_id"], "build")
        run = _built(client, resumed["run_id"])

    assert "timed out" in failed["error"] and failed["resumable"]
    # Only the turn that timed out ran again, with the conversation so far
    [request] = llm.clarifier_requests
    assert "The team lead" in request and "Who reads the summary?" in request
    assert proposal["context"]["ready"] is True
    # The chat still shows the messages of the first run
    assert question["escalation_id"] in {e["escalation_id"] for e in page["escalations"]}
    assert {e["presentation"] for e in page["escalations"]} == {"chat"}
    assert run["status"] == "succeeded" and run["build"]["status"] == "succeeded", run["error"]


def test_a_dry_run_of_clarify_and_build_builds_end_to_end(run_store_path: Path) -> None:
    with TestClient(create_app(run_store_path)) as client:
        run = _built(client, _start(client, BUILD, dry_run=True).json()["run_id"])

    assert run["status"] == "succeeded", run["error"]
    assert run["build"]["status"] == "succeeded", run["build"]["error"]
    assert run["build"]["validation"]["is_valid"]


#: A clarified task, as POST /api/builds takes it
TASK = json.loads((PREBUILT_WORKFLOWS_DIR / "workflow_builder.json").read_text())["workflow_input"][
    "examples"
][0]["task_clarifier_output"]


def test_workflow_detail_has_its_resolved_input_and_output_schemas(client: TestClient) -> None:
    detail = client.get("/api/workflows/prebuilt:workflow_builder.json").json()

    assert "$ref" not in json.dumps(detail["input_schema"])
    assert "task_specification" in json.dumps(detail["input_schema"])
    assert detail["output_schema"]["type"] == "object"


def test_a_build_from_a_clarified_task_is_a_run_of_its_own(run_store_path: Path) -> None:
    with TestClient(create_app(run_store_path)) as client:
        response = client.post("/api/builds", json={"task": TASK, "dry_run": True})
        assert response.status_code == 202, response.text
        run = _built(client, response.json()["run_id"])

    assert run["workflow_id"] == "workflow_builder" and run["status"] == "succeeded"
    build = run["build"]
    assert build["status"] == "succeeded", build["error"]
    assert build["build_run_id"] == run["run_id"]
    assert WorkflowValidator().validate(build["workflow_definition"])[0]


@pytest.mark.parametrize(
    "body, kwargs, status",
    [
        ({"task": "summarize"}, {}, 400),
        ({"task": {"task_specification": {}}, "dry_run": True}, {}, 422),
        ({"task": TASK}, {}, 409),  # no LLM
        ({"task": TASK}, {"llm_client": Mock()}, 409),  # no model, no model registry
    ],
)
def test_a_build_is_refused_before_it_starts(
    run_store_path: Path, body: Dict[str, Any], kwargs: Dict[str, Any], status: int
) -> None:
    with TestClient(create_app(run_store_path, **kwargs)) as client:
        response = client.post("/api/builds", json=body)

    assert response.status_code == status, response.text
    assert response.json()["error"]


def test_build_before_any_message_fails_without_building(run_store_path: Path) -> None:
    app = create_app(run_store_path, llm_client=_clarify_task_llm([]), default_model="gpt-4o")
    with TestClient(app) as client:
        run_id = _start(client, BUILD).json()["run_id"]
        _say(client, run_id, "build")
        run = _built(client, run_id)

    assert run["status"] == "failed" and run["build"] is None
    assert "Workflow 'prebuilt:clarify_task.json'" in run["error"]
    assert [child["workflow_id"] for child in run["children"]] == ["clarify_task"]


def test_cancelling_the_conversation_builds_nothing(run_store_path: Path) -> None:
    app = create_app(run_store_path, llm_client=_clarify_task_llm(["Why?"]), default_model="m")
    with TestClient(app) as client:
        run_id = _start(client, BUILD).json()["run_id"]
        _open_escalation(client, run_id)
        cancelled = client.post(f"/api/runs/{run_id}/cancel", json={"responder": "alex"})
        run = _built(client, run_id)

    assert cancelled.status_code == 202
    assert run["status"] == "cancelled" and run["build"] is None
    assert [child["status"] for child in run["children"]] == ["cancelled"]


def test_clarifying_a_task_alone_builds_nothing(run_store_path: Path) -> None:
    with TestClient(create_app(run_store_path)) as client:
        run = _built(client, _start(client, CLARIFY, dry_run=True).json()["run_id"])

    assert run["status"] == "succeeded" and run["build"] is None
    assert run["children"] == []


def test_cli_passes_the_model_registry(
    store_path: Path, runs: Dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "models.db"
    registry.write_bytes(b"")
    create_app_spy = Mock(wraps=create_app)
    monkeypatch.setattr("agent_framework.studio.create_app", create_app_spy)
    monkeypatch.setattr("uvicorn.run", Mock())

    cli.main(["studio", "--store", str(store_path), "--model-registry", str(registry)])

    assert create_app_spy.call_args.args[7] == str(registry)
    with pytest.raises(SystemExit):
        cli.main(["studio", "--store", str(store_path), "--model-registry", str(tmp_path / "no")])


# ------------------------------------------------------------------ schemas (#189)

#: A bundled schema whose $ref (into common/) the engine resolves
REF_SCHEMA = "chain_of_thought_prompt_builder_input_schema"


@pytest.fixture
def schema_client(store_path: Path, tmp_path: Path) -> Iterator[TestClient]:
    """Your schemas (one new, one shadowing a bundled one, one malformed) and a workflow using them."""
    schemas, workflows = tmp_path / "my_schemas", tmp_path / "workflows"
    (schemas / "nested").mkdir(parents=True)
    workflows.mkdir()
    (schemas / "nested" / "ticket.json").write_text(
        json.dumps(
            {"title": "Ticket", "type": "object", "properties": {"text": {"type": "string"}}}
        )
    )
    (schemas / "task_clarifier_output_schema.json").write_text(
        json.dumps({"title": "Mine", "type": "object"})
    )
    (schemas / "broken.json").write_text("{")
    workflow = _load("single_task_summary")
    workflow["workflow_input"]["schema"] = {
        "source_type": "file",
        "file_path": "nested/ticket.json",
    }
    workflow["nodes"][0]["agent_component"]["output_schema"] = {
        "source_type": "reference",
        "reference": f"{REF_SCHEMA}#/properties",
    }
    (workflows / "mine.json").write_text(json.dumps(workflow))
    store_path.write_text("{}")
    with TestClient(create_app(store_path, workflows, schema_dirs=[schemas])) as client:
        yield client


def test_schemas_lists_yours_first_then_the_bundled_ones(schema_client: TestClient) -> None:
    from agent_framework.core.schema_loader import DEFAULT_SCHEMA_DIRECTORY

    data = schema_client.get("/api/schemas").json()
    by_name = {schema["name"]: schema for schema in data["schemas"]}

    assert [d["source"] for d in data["directories"]] == ["yours", "bundled"]
    assert data["directories"][1]["path"] == str(DEFAULT_SCHEMA_DIRECTORY.resolve())
    assert by_name["nested/ticket"]["source"] == "yours"
    assert by_name["nested/ticket"]["title"] == "Ticket"
    assert by_name["nested/ticket"]["used_by"] == 1
    # yours wins over the bundled schema of the same name, as in the engine
    assert by_name["task_clarifier_output_schema"]["source"] == "yours"
    assert by_name["task_clarifier_output_schema"]["shadows"] is True
    assert by_name["task_clarifier_output_schema"]["title"] == "Mine"
    assert by_name[REF_SCHEMA]["source"] == "bundled"
    assert by_name[REF_SCHEMA]["shadows"] is False
    assert "common/workflow" in by_name
    assert by_name["broken"]["error"].startswith("Can't be read")


def test_a_schema_comes_as_written_and_resolved(schema_client: TestClient) -> None:
    detail = schema_client.get(f"/api/schemas/{REF_SCHEMA}").json()

    assert detail["error"] is None
    assert "$ref" in json.dumps(detail["raw"])
    assert "$ref" not in json.dumps(detail["resolved"])
    assert detail["resolved"]["allOf"][0]["properties"]
    assert (
        schema_client.get("/api/schemas/common/workflow.json").json()["name"] == "common/workflow"
    )


def test_an_unknown_or_malformed_schema(schema_client: TestClient) -> None:
    assert schema_client.get("/api/schemas/nope").status_code == 404
    broken = schema_client.get("/api/schemas/broken")

    assert broken.status_code == 200
    assert broken.json()["error"].startswith("Can't be read")
    assert broken.json()["raw"] is None


def test_used_by_names_the_workflows_and_nodes(schema_client: TestClient) -> None:
    ticket = schema_client.get("/api/schemas/nested/ticket").json()["used_by"]
    referenced = schema_client.get(f"/api/schemas/{REF_SCHEMA}").json()["used_by"]
    clarifier = schema_client.get("/api/schemas/task_clarifier_output_schema").json()["used_by"]

    assert ticket == [
        {
            "file": "mine.json",
            "prebuilt": False,
            "workflow_id": "single_task_summary",
            "workflow_name": _load("single_task_summary")["workflow_name"],
            "where": "workflow_input.schema",
        }
    ]
    assert {(u["file"], u["where"]) for u in referenced} == {
        ("mine.json", "summarize.agent_component.output_schema"),
        (
            "prebuilt:workflow_builder.json",
            "chain_of_thought_prompt_builder.agent_component.input_schema",
        ),
    }
    assert {(u["file"], u["where"]) for u in clarifier} == {
        ("prebuilt:clarify_task.json", "workflow_output.schema"),
        ("prebuilt:clarify_task.json", "clarifier.agent_component.output_schema"),
    }


def test_a_workflow_lists_its_schema_files(schema_client: TestClient) -> None:
    schemas = schema_client.get("/api/workflows/mine.json").json()["schemas"]

    # prompt files are not schemas; inline schemas have no file
    assert schemas == [
        {"where": "workflow_input.schema", "name": "nested/ticket"},
        {"where": "summarize.agent_component.output_schema", "name": REF_SCHEMA},
    ]
    builder = schema_client.get("/api/workflows/prebuilt:workflow_builder.json").json()
    assert {"where": "workflow_input.schema", "name": "workflow_builder_input_schema"} in builder[
        "schemas"
    ]


def test_schemas_stay_inside_their_directories(store_path: Path, tmp_path: Path) -> None:
    schemas, outside = tmp_path / "my_schemas", tmp_path / "outside"
    schemas.mkdir()
    outside.mkdir()
    (outside / "secret.json").write_text(json.dumps({"title": "secret"}))
    (schemas / "linked.json").symlink_to(outside / "secret.json")
    (schemas / "folder").symlink_to(outside, target_is_directory=True)
    store_path.write_text("{}")

    with TestClient(create_app(store_path, None, schema_dirs=[schemas])) as client:
        names = {schema["name"] for schema in client.get("/api/schemas").json()["schemas"]}
        assert not {"linked", "folder/secret", "secret"} & names
        for name in ("linked", "folder/secret", "..%2Foutside%2Fsecret", "%2E%2E/outside/secret"):
            assert client.get(f"/api/schemas/{name}").status_code == 404


# ------------------------------------------------------------ canvas edits (#190)

_EDIT_SCRIPT = """
const edit = require(process.argv[1]);
const { definition, steps } = JSON.parse(require("fs").readFileSync(0, "utf8"));
const results = steps.map(([name, ...args]) => {
  if (name === "dependencyOf") return args[0].edges.map((e) => edit.dependencyOf(args[0], definition, e));
  if (name === "problems") {
    const { nodes, pairs } = edit.problems(...args);
    return { nodes: Object.fromEntries(nodes), pairs: [...pairs].sort() };
  }
  return edit[name](definition, ...args);
});
process.stdout.write(JSON.stringify({ definition, results }));
"""

needs_node = pytest.mark.skipif(
    shutil.which("node") is None, reason="needs Node.js to run the studio's edit.js"
)


X_SCHEMA = {"type": "object", "properties": {"x": {"type": "number"}}}


def _edit(definition: Dict[str, Any], *steps: List[Any]) -> Tuple[Dict[str, Any], List[Any]]:
    """Applies edit.js's edits (["name", args...]) to a definition in Node."""
    import subprocess

    done = subprocess.run(
        ["node", "-e", _EDIT_SCRIPT, str(STATIC_DIR / "edit.js")],
        input=json.dumps({"definition": definition, "steps": steps}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    return out["definition"], out["results"]


@pytest.fixture
def edit_client(store_path: Path) -> Iterator[TestClient]:
    with TestClient(create_app(store_path)) as test_client:
        yield test_client


def _new_workflow() -> Dict[str, Any]:
    return json.loads((STATIC_DIR / "new_workflow.json").read_text())


def _template(node_type: str) -> Dict[str, Any]:
    return json.loads((STATIC_DIR / "node_templates.json").read_text())[node_type]  # type: ignore[no-any-return]


@needs_node
def test_adding_nodes_after_one_builds_a_valid_branching_workflow(edit_client: TestClient) -> None:
    task = _template("task")
    definition, results = _edit(
        _new_workflow(),
        ["addNode", "task", task, "first_task"],
        ["addNode", "task", task, "first_task"],
    )
    assert results == ["task_1", "task_2"]
    assert [n["dependencies"] for n in definition["nodes"][1:]] == [["first_task"]] * 2
    body = edit_client.post("/api/validate", json=definition).json()
    assert body["valid"], body["errors"]
    sequence = {(e["source"], e["target"]) for e in body["graph"]["edges"]}
    assert {("first_task", "task_1"), ("first_task", "task_2")} <= sequence
    # Without a node to follow, a new node starts on its own
    definition, _ = _edit(definition, ["addNode", "group", _template("group")])
    assert definition["nodes"][-1]["node_id"] == "group_1"
    assert definition["nodes"][-1]["dependencies"] == []


@needs_node
def test_connect_and_disconnect_edit_dependencies(edit_client: TestClient) -> None:
    task = _template("task")
    definition, _ = _edit(_new_workflow(), ["addNode", "task", task], ["addNode", "task", task])
    definition, results = _edit(
        definition,
        ["connect", "first_task", "task_1"],
        ["connect", "task_1", "task_2"],
        ["connect", "first_task", "task_1"],
        ["connect", "task_1", "task_1"],
        ["connect", "task_1", "ghost"],
    )
    assert results == [
        None,
        None,
        "'task_1' already depends on 'first_task'",
        "A node can't depend on itself",
        "No such node",
    ]
    assert edit_client.post("/api/validate", json=definition).json()["valid"]

    # A cycle is left for validation to report, and its edges and nodes are pointed at
    cyclic, [error] = _edit(definition, ["connect", "task_2", "first_task"])
    assert error is None
    errors = edit_client.post("/api/validate", json=cyclic).json()["errors"]
    assert any("Circular dependency" in e for e in errors)
    ids = [n["node_id"] for n in cyclic["nodes"]]
    _, [found] = _edit(cyclic, ["problems", errors, ids])
    assert set(found["nodes"]) == {"first_task", "task_1", "task_2"}
    assert "first_task task_1" in found["pairs"] and "task_1 first_task" in found["pairs"]

    restored, results = _edit(
        cyclic, ["disconnect", "task_2", "first_task"], ["disconnect", "task_2", "first_task"]
    )
    assert results == [True, False]
    assert restored == definition


@needs_node
def test_only_dependency_edges_map_to_a_dependency(edit_client: TestClient) -> None:
    definition = _load("support_ticket_triage")
    graph = edit_client.post("/api/validate", json=definition).json()["graph"]
    _, [found] = _edit(definition, ["dependencyOf", graph])
    kinds = {(e["source"], e["target"]): e["kind"] for e in graph["edges"]}
    pairs = {(e["source"], e["target"]): f for e, f in zip(graph["edges"], found, strict=True)}
    # A dependency on a parallel group leaves from its join
    assert pairs[("JOIN_gather_context", "assemble_context")] == {
        "from": "gather_context",
        "to": "assemble_context",
    }
    assert pairs[("classify_ticket", "route_by_category")] == {
        "from": "classify_ticket",
        "to": "route_by_category",
    }
    # From the start, to an end, branches and the split into a group's members are no dependencies
    for (source, target), dependency in pairs.items():
        if source == "START" or target.startswith("END_") or kinds[(source, target)] == "branch":
            assert dependency is None, (source, target)
    assert pairs[("gather_context", "find_articles")] is None


@needs_node
def test_mappings_with_fixed_values_are_renamed_shown_and_edited() -> None:
    import subprocess

    literal = r"\${load.output.x}"
    nodes = [
        {"node_id": "load", "agent_component": {"output_schema": {"inline": X_SCHEMA}}},
        {"node_id": "each", "node_type": "loop", "loop_config": {"loop_body": ["add"]}},
        {
            "node_id": "add",
            "input_mapping": {
                "a": {"from": "load.output.x"},
                "b": {"value": ["${load.output.x} load.output", {"c": "${reload.output.x}"}]},
                "d": {"value": literal},
            },
        },
    ]
    definition = {"workflow_input": {"schema": {"inline": X_SCHEMA}}, "nodes": nodes}
    renamed, _ = _edit(definition, ["renameNode", "load", "fetch"])
    assert renamed["nodes"][2]["input_mapping"] == {
        "a": {"from": "fetch.output.x"},
        "b": {"value": ["${fetch.output.x} load.output", {"c": "${reload.output.x}"}]},
        "d": {"value": literal},
    }
    _, [paths] = _edit(definition, ["sourcePaths", "add"])
    assert paths == [
        *("workflow_input", "workflow_input.x", "each_current_item.output"),
        *("load.output", "load.output.x", "each.output"),
    ]
    script = """
    const edit = require(process.argv[1]);
    const { values, mappings } = JSON.parse(process.argv[2]);
    const texts = values.map(edit.valueText);
    process.stdout.write(JSON.stringify({ texts, back: texts.map(edit.parseValue),
      lines: mappings.map(edit.mappingText), switched: mappings.map(edit.switchMapping) }));"""
    values = ["km", "5", 5, "", None, "null", ["a"], "[draft", '"quoted"', {"a": 1}]
    mappings = [
        {"from": "each.output.results", "transform": "*.add.n"},
        {"value": "km", "optional": True},
        {"value": "${load.output.x}"},
        {"value": None},
    ]
    done = subprocess.run(
        [
            "node",
            "-e",
            script,
            str(STATIC_DIR / "edit.js"),
            json.dumps({"values": values, "mappings": mappings}),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    out = json.loads(done.stdout)
    assert out["back"] == values
    assert out["texts"][:6] == ["km", '"5"', "5", "", "null", '"null"']
    assert out["lines"] == [
        "each.output.results (*.add.n)",
        '"km"',
        '"${load.output.x}"',
        "null",
    ]
    assert out["switched"] == [
        {"value": "${each.output.results}", "transform": "*.add.n"},
        {"from": "workflow_input", "optional": True},
        {"from": "load.output.x"},
        {"from": "workflow_input"},
    ]


@needs_node
def test_reading_a_node_makes_it_a_dependency() -> None:
    def added(entry: Dict[str, Any], node_id: str) -> Tuple[Any, bool]:
        nodes = [
            {"node_id": "load"},
            {"node_id": "each", "node_type": "loop", "loop_config": {"loop_body": ["one", "all"]}},
            {"node_id": "one"},
            {"node_id": "all", "node_type": "group", "group_nodes": ["two", "three"]},
            {"node_id": "two"},
            {"node_id": "three"},
            {"node_id": "end", "dependencies": ["each"]},
        ]
        definition, [changed] = _edit({"nodes": nodes}, ["connectReads", entry, node_id])
        found = {n["node_id"]: n.get("dependencies", []) for n in definition["nodes"]}
        return found[node_id], changed

    assert added({"from": "load.output.x"}, "end") == (["each", "load"], True)
    text = {"value": [r"\${one.output} ${load.output.x} ${load.output.y}"]}
    assert added(text, "end") == (["each", "load"], True)
    assert added({"from": "each.output"}, "end") == (["each"], False)
    for path in ("workflow_input.load", "end.output", "ghost.output", "load", ""):
        expected = (["each", "load"], True) if path == "load" else (["each"], False)
        assert added({"from": path}, "end") == expected
    # In a loop, its item and steps are there anyway, but not a step of the same group
    for path in ("each_current_item.output", "one.output"):
        assert added({"from": path}, "two") == ([], False)
    assert added({"from": "three.output"}, "two") == (["three"], True)
    assert added({"from": "load.output"}, "two") == (["load"], True)


@needs_node
def test_a_node_offers_the_names_of_its_inputs() -> None:
    script = """
    const edit = require(process.argv[1]);
    const [nodes, tools] = JSON.parse(process.argv[2]);
    process.stdout.write(JSON.stringify(nodes.map((node) => edit.inputNames(node, tools))));"""
    schema = {"properties": {"a": {}, "b": {}}, "required": ["b", "undeclared"]}
    tool = {"tool_id": "s/t", "parameters": ["x", "y"], "required_parameters": ["y"]}
    nodes = [
        {"node_type": "task", "agent_component": {"input_schema": {"inline": schema}}},
        {"node_type": "task", "agent_component": {"input_schema": {"file_path": "x.json"}}},
        {"node_type": "tool", "tool_config": {"server": "s", "tool": "t"}},
        {"node_type": "tool", "tool_config": {"server": "s", "tool": "other"}},
        {"node_type": "human"},
    ]
    import subprocess

    done = subprocess.run(
        ["node", "-e", script, str(STATIC_DIR / "edit.js"), json.dumps([nodes, [tool]])],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert json.loads(done.stdout) == [["b", "a"], [], ["y", "x"], [], []]


@needs_node
def test_delete_and_duplicate_keep_a_workflow_valid(edit_client: TestClient) -> None:
    task = _template("task")
    definition, _ = _edit(
        _new_workflow(),
        ["addNode", "task", task, "first_task"],
        ["addNode", "task", task, "task_1"],
    )
    copied, [copy_id] = _edit(definition, ["duplicateNode", "task_1"])
    assert copy_id == "task_1_copy"
    assert [n["node_id"] for n in copied["nodes"]] == [
        "first_task",
        "task_1",
        "task_1_copy",
        "task_2",
    ]
    assert copied["nodes"][2]["dependencies"] == ["first_task"]
    assert copied["nodes"][2]["name"] == "task_1 (copy)"
    _, [again] = _edit(copied, ["duplicateNode", "task_1"])
    assert again == "task_1_copy_2"
    assert edit_client.post("/api/validate", json=copied).json()["valid"]

    removed, _ = _edit(copied, ["removeNode", "task_1"])
    assert [n["node_id"] for n in removed["nodes"]] == ["first_task", "task_1_copy", "task_2"]
    assert removed["nodes"][2]["dependencies"] == []
    assert edit_client.post("/api/validate", json=removed).json()["valid"]


@needs_node
def test_problems_point_at_the_nodes_an_error_names(edit_client: TestClient) -> None:
    definition = _new_workflow()
    definition["nodes"][0]["dependencies"] = ["ghost"]
    errors = edit_client.post("/api/validate", json=definition).json()["errors"]
    _, [found] = _edit(definition, ["problems", errors, ["first_task", "first"]])
    assert list(found["nodes"]) == ["first_task"]  # a whole ID, not part of one
    assert found["pairs"] == []


@needs_node
@pytest.mark.parametrize("container", ["group", "loop"])
def test_moving_nodes_into_and_out_of_containers(edit_client: TestClient, container: str) -> None:
    task = _template("task")
    definition, _ = _edit(
        _new_workflow(),
        ["addNode", container, _template(container), "first_task"],
        ["addNode", "task", task],
        ["addNode", "task", task],
    )
    box = f"{container}_1"
    # A member no longer waits for its container (nor the container for it)
    waiting, _ = _edit(
        definition,
        ["connect", box, "task_1"],
        ["connect", "task_2", box],
        ["moveInto", "task_1", box],
    )
    nodes = {n["node_id"]: n for n in waiting["nodes"]}
    assert nodes["task_1"]["dependencies"] == []
    assert nodes[box]["dependencies"] == ["first_task", "task_2"]
    _, [none] = _edit(waiting, ["moveInto", "task_2", box])
    assert none is None

    moved, results = _edit(
        definition,
        ["moveInto", "task_1", box],
        ["moveInto", "task_2", box],
        ["moveInto", "task_1", box],
        ["moveInto", box, box],
        ["moveInto", "task_2", "first_task"],
        ["containerOf", "task_2"],
        ["containerOf", "first_task"],
    )
    assert results == [
        None,
        None,
        f"'task_1' is already in '{box}'",
        "A node can't contain itself",
        "'first_task' is not a group or loop",
        box,
        None,
    ]
    body = edit_client.post("/api/validate", json=moved).json()
    assert body["valid"], body["errors"]
    parents = {e["id"]: e["parent"] for e in body["graph"]["nodes"]}
    if container == "loop":  # a group starts parallel: its members sit between split and join
        assert parents["task_1"] == parents["task_2"] == box

    # Out again: back to the definition before
    out, results = _edit(moved, ["moveOut", "task_1"], ["moveOut", "task_2"], ["moveOut", "task_2"])
    assert results == [True, True, False]
    assert out == definition


@needs_node
def test_moving_into_another_container_leaves_the_first(edit_client: TestClient) -> None:
    definition, _ = _edit(
        _new_workflow(),
        ["addNode", "group", _template("group")],
        ["addNode", "loop", _template("loop")],
        ["moveInto", "first_task", "group_1"],
        ["moveInto", "first_task", "loop_1"],
    )
    nodes = {n["node_id"]: n for n in definition["nodes"]}
    assert nodes["group_1"]["group_nodes"] == []
    assert nodes["loop_1"]["loop_config"]["loop_body"] == ["first_task"]

    # A container inside its own member: a cycle, reported and pointed at
    nested, _ = _edit(
        definition, ["moveInto", "group_1", "loop_1"], ["moveInto", "loop_1", "group_1"]
    )
    errors = edit_client.post("/api/validate", json=nested).json()["errors"]
    assert any("cycle" in e for e in errors), errors
    _, [found] = _edit(nested, ["problems", errors, list(nodes)])
    assert {"group_1", "loop_1"} <= set(found["nodes"])
    assert "group_1 loop_1" in found["pairs"]


# ------------------------------------------------ copy a node from another workflow (#195)

PREBUILT_DIR = Path(__file__).parent.parent / "workflows"


@needs_node
def test_memory_settings_are_written_into_global_config(edit_client: TestClient) -> None:
    definition, results = _edit(
        _new_workflow(),
        ["memoryOf"],
        ["setMemory", {"enabled": False}],
        ["setMemory", {"max_injected": 3, "workflow_scope": True}],
        ["memoryOf"],
    )
    assert results[0] == {
        "enabled": True,
        "max_injected": 5,
        "workflow_scope": False,
        "retire_after": 30,
        "control_share": 0.1,
        "learn_from_people": False,
        "improve": True,
    }
    expected = {"enabled": False, "max_injected": 3, "workflow_scope": True}
    assert definition["global_config"]["memory"] == expected  # no defaults written
    assert results[-1] == {**results[0], **expected}
    body = edit_client.post("/api/validate", json=definition).json()
    assert body["valid"], body["errors"]


def _prebuilt_node(workflow: str, node_id: str) -> Dict[str, Any]:
    definition = json.loads((PREBUILT_DIR / f"{workflow}.json").read_text())
    return next(n for n in definition["nodes"] if n["node_id"] == node_id)  # type: ignore[no-any-return]


@needs_node
def test_approved_nodes_are_renamed_and_removed() -> None:
    actions = [{"id": "yes", "approves": ["book", "mail"]}, {"id": "no"}]
    human = {"node_id": "ask", "node_type": "human", "human_config": {"actions": actions}}
    definition = {"nodes": [human, {"node_id": "book"}, {"node_id": "mail"}]}

    def approved(*steps: Any) -> Any:
        edited, _ = _edit(definition, *steps)
        return [a.get("approves") for a in edited["nodes"][0]["human_config"]["actions"]]

    assert approved(["renameNode", "book", "pay"]) == [["pay", "mail"], None]
    assert approved(["removeNode", "book"]) == [["mail"], None]
    assert approved(["removeNode", "book"], ["removeNode", "mail"]) == [None, None]


@needs_node
def test_a_copied_node_from_a_prebuilt_workflow_keeps_a_workflow_valid(
    edit_client: TestClient,
) -> None:
    source = _prebuilt_node("workflow_builder", "decompose_task")
    assert source["output_mapping"]["consumed_by"] == ["plan"]
    definition, [copied] = _edit(_new_workflow(), ["copyNode", source, "first_task"])
    assert copied == "decompose_task"
    node = definition["nodes"][-1]
    assert node["dependencies"] == ["first_task"]
    assert node["output_mapping"]["consumed_by"] == []  # not in this workflow
    # Schema and prompt sources are copied as they are: shared files stay shared
    assert node["agent_component"] == source["agent_component"]
    # The input mapping is copied as it was: what it reads from other nodes is to be checked
    body = edit_client.post("/api/validate", json=definition).json()
    assert (
        len(body["errors"]) == 1 and "non-existent node 'relevant_workflows'" in body["errors"][0]
    )
    del node["input_mapping"]["available_workflows"]
    body = edit_client.post("/api/validate", json=definition).json()
    assert body["valid"], body["errors"]


@needs_node
def test_a_copy_gets_a_free_id_and_no_dangling_references(edit_client: TestClient) -> None:
    start = _new_workflow()
    clash = dict(start["nodes"][0], dependencies=["somewhere_else"])
    loop = _prebuilt_node("workflow_builder", "subtask_processing")
    switch = _prebuilt_node("workflow_builder", "route_to_prompt_builder")
    conditional = _prebuilt_node("clarify_task", "route_message")
    assert loop["loop_config"]["loop_body"] and switch["switch_config"]["cases"]
    definition, results = _edit(
        start,
        ["copyNode", clash],
        ["copyNode", clash, "no_such_node"],
        ["copyNode", loop],
        ["copyNode", switch],
        ["copyNode", conditional],
    )
    assert results == [
        "first_task_2",
        "first_task_3",
        "subtask_processing",
        "route_to_prompt_builder",
        "route_message",
    ]
    nodes = {n["node_id"]: n for n in definition["nodes"]}
    assert nodes["first_task_2"]["dependencies"] == nodes["first_task_3"]["dependencies"] == []
    assert nodes["subtask_processing"]["loop_config"]["loop_body"] == []
    assert nodes["route_to_prompt_builder"]["switch_config"]["cases"] == {}
    assert nodes["route_to_prompt_builder"]["switch_config"]["default"] == ""
    config = nodes["route_message"]["conditional_config"]
    assert config["if_true"] == ""  # was clarifier
    # What is left to connect shows up in validation, not as references to missing nodes
    errors = edit_client.post("/api/validate", json=definition).json()["errors"]
    assert not any("non-existent node" in e and "input mapping" not in e for e in errors), errors


# ------------------------------------------------- assets kept in the store (phase 4)


@pytest.fixture
def project_files(tmp_path: Path) -> Path:
    """Directories with a workflow, the schemas it references and its prompt."""
    root = tmp_path / "project"
    (root / "schemas" / "common").mkdir(parents=True)
    (root / "schemas" / "common" / "list.json").write_text(
        '{"type": "array", "items": {"type": "string"}}'
    )
    (root / "schemas" / "common" / "summary.json").write_text(
        json.dumps(
            {
                "title": "Summary",
                "type": "object",
                "required": ["headline", "points"],
                "properties": {"headline": {"type": "string"}, "points": {"$ref": "list.json"}},
            }
        )
    )
    (root / "prompts" / "summary").mkdir(parents=True)
    (root / "prompts" / "summary" / "system.md").write_text("STORE PROMPT: summarize as JSON.")
    workflow = _load("single_task_summary")
    component = workflow["nodes"][0]["agent_component"]
    component["output_schema"] = {"source_type": "file", "file_path": "common/summary.json"}
    component["system_prompt"] = {"source_type": "file", "file_path": "summary/system.md"}
    (root / "workflows").mkdir()
    (root / "workflows" / "summary.json").write_text(json.dumps(workflow))
    return root


@pytest.fixture
def stored_project(tmp_path: Path, project_files: Path, capsys: pytest.CaptureFixture) -> str:
    """A SQLite store the project's files were imported into with the CLI."""
    store = f"sqlite:///{tmp_path / 'project.sqlite'}"
    folders = [f"--{kind}={project_files / kind}" for kind in ("workflows", "schemas", "prompts")]
    cli.main(["assets", "import", store, *folders])
    assert capsys.readouterr().out.strip() == "Imported 1 workflows, 2 schemas, 1 prompts"
    return store


def test_studio_lists_and_runs_workflows_from_the_store(stored_project: str) -> None:
    with TestClient(create_app(stored_project, assets="store")) as client:
        data = client.get("/api/workflows").json()
        assert data["store"] is True and data["directory"] is None
        summary = next(w for w in data["workflows"] if w["file"] == "summary.json")
        assert summary["revision"] == 1 and summary["valid"], summary

        detail = client.get("/api/workflows/summary.json").json()
        assert detail["revision"] == 1 and detail["valid"], detail["errors"]
        assert "STORE PROMPT" in json.dumps(detail["prompts"])

        schemas = {s["name"]: s for s in client.get("/api/schemas").json()["schemas"]}
        assert schemas["common/summary"]["source"] == "yours"
        assert schemas["common/summary"]["title"] == "Summary"
        assert schemas["workflow_definition_schema"]["source"] == "bundled"
        resolved = client.get("/api/schemas/common/summary").json()["resolved"]
        assert resolved["properties"]["points"]["items"] == {"type": "string"}

        response = _start(client, "summary.json", input={"text": "Hello."}, dry_run=True)
        assert response.status_code == 202, response.text
        run = _finished(client, response.json()["run_id"])
    assert run["status"] == "succeeded", run["error"]
    used = {(a["kind"], a["path"]): a for a in run["assets"]}
    assert used[("prompt", "summary/system.md")]["source"] == "store"


def test_saving_to_the_store_adds_revisions(stored_project: str) -> None:
    with TestClient(create_app(stored_project, assets="store")) as client:
        workflow = client.get("/api/workflows/summary.json").json()["definition"]
        workflow["workflow_name"] = "Summary, edited"

        saved = _save(client, "summary.json", json.dumps(workflow).encode())
        assert saved.status_code == 201, saved.text
        assert saved.json()["revision"] == 2
        assert client.get("/api/workflows/summary.json").json()["revision"] == 2

        history = client.get("/api/assets/workflow/history/summary.json").json()
        assert [v["revision"] for v in history["versions"]] == [1, 2]
        assert json.loads(history["versions"][0]["content"])["workflow_name"] != ("Summary, edited")
        assert client.get("/api/assets/workflow/history/nothing.json").status_code == 404
        assert client.get("/api/assets/nonsense/history/summary.json").status_code == 400

        invalid = _save(client, "broken.json", b'{"workflow_id": "x"}')
        assert invalid.status_code == 422
        prebuilt = _save(client, "prebuilt:x.json", json.dumps(workflow).encode())
        assert prebuilt.status_code == 400
        for name in ("%2e%2e%2fescape.json", ".hidden.json", "summary.txt"):
            assert _save(client, name, json.dumps(workflow).encode()).status_code == 400, name


def test_history_needs_stored_assets(store_path: Path) -> None:
    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        assert client.get("/api/assets/workflow/history/x.json").status_code == 404


def test_assets_export_writes_the_latest_versions(
    stored_project: str, project_files: Path, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    cli.main(["assets", "export", stored_project, str(tmp_path / "out")])

    assert capsys.readouterr().out.strip() == "Exported 1 workflows, 2 schemas, 1 prompts"
    for file in project_files.rglob("*.*"):
        exported = tmp_path / "out" / file.relative_to(project_files)
        assert exported.read_bytes() == file.read_bytes(), file


def test_assets_cli_checks_its_arguments(tmp_path: Path) -> None:
    store = str(tmp_path / "s.sqlite")
    with pytest.raises(SystemExit):
        cli.main(["assets", "import", store])  # no directory
    with pytest.raises(SystemExit):
        cli.main(["assets", "import", store, "--schemas", str(tmp_path / "missing")])
    with pytest.raises(SystemExit):
        cli.main(["assets", "export", str(tmp_path / "missing.sqlite"), str(tmp_path)])


def test_store_copy_moves_the_project_to_a_new_store(
    stored_project: str, tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    target = str(tmp_path / "moved.json")  # SQLite to TinyDB
    cli.main(["store", "copy", stored_project, target])

    assert capsys.readouterr().out.strip() == f"Copied 4 documents to {target}: 4 assets"
    with TestClient(create_app(target, assets="store")) as client:
        assert "summary.json" in {
            w["file"] for w in client.get("/api/workflows").json()["workflows"]
        }
    with pytest.raises(SystemExit):  # not into a store that holds documents
        cli.main(["store", "copy", stored_project, target])
    with pytest.raises(SystemExit):
        cli.main(["store", "copy", stored_project, stored_project])
    with pytest.raises(SystemExit):
        cli.main(["store", "copy", str(tmp_path / "missing.sqlite"), str(tmp_path / "n.json")])
    assert "not empty: assets" in capsys.readouterr().err


def test_run_detail_shows_its_stored_log_records(store_path: Path) -> None:
    from agent_framework.core import StoreLogHandler

    run_id = _record(store_path, "support_ticket_triage")
    with TinyDBEngine(str(store_path)) as store:
        handler = StoreLogHandler(store)
        record = logging.LogRecord("app", logging.WARNING, __file__, 1, "linked", None, None)
        record.status_event = {"run_id": run_id}
        handler.emit(record)
        handler.emit(logging.LogRecord("app", logging.INFO, __file__, 1, "other", None, None))

    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        logs = client.get(f"/api/runs/{run_id}").json()["logs"]
    assert [(r["level"], r["message"]) for r in logs] == [("WARNING", "linked")]


def test_workflow_analytics_endpoint(client: TestClient, runs: Dict[str, str]) -> None:
    kpis = client.get("/api/analytics/workflows/support_ticket_triage").json()
    assert kpis["workflow_id"] == "support_ticket_triage"
    assert kpis["last"] == 50  # the default, without a setting
    assert kpis["runs"] == 1
    assert kpis["nodes"]["classify_ticket"]["executions"] == 1
    assert kpis["run"] is None

    # The run compared is left out of its baseline
    compared = client.get(
        "/api/analytics/workflows/support_ticket_triage",
        params={"run_id": runs["triage"], "last": "10"},
    ).json()
    assert (compared["runs"], compared["last"]) == (0, 10)
    assert compared["run"]["run_id"] == runs["triage"]

    assert client.get("/api/analytics/workflows/unknown").json()["runs"] == 0
    for last in ("0", "x"):
        response = client.get("/api/analytics/workflows/x", params={"last": last})
        assert response.status_code == 400


def test_run_detail_has_the_workflows_analytics(client: TestClient, runs: Dict[str, str]) -> None:
    run = client.get(f"/api/runs/{runs['failed']}").json()
    assert run["analytics"]["workflow_id"] == "customer_feedback_pipeline"
    assert run["analytics"]["run"]["run_id"] == runs["failed"]


def test_analytics_overview_history_and_node_endpoints(
    client: TestClient, runs: Dict[str, str]
) -> None:
    rows = client.get("/api/analytics/workflows").json()["workflows"]
    assert {r["workflow_id"] for r in rows} == {
        "support_ticket_triage",
        "customer_feedback_pipeline",
    }
    assert all(r["last"] == 50 for r in rows)

    history = client.get("/api/analytics/workflows/support_ticket_triage/history").json()
    assert (history["runs"], history["last"], history["window"]) == (1, 200, 10)
    assert history["workflow"] == []  # one run: not enough for a point
    every = client.get(
        "/api/analytics/workflows/support_ticket_triage/history", params={"last": "all"}
    ).json()
    assert every["last"] is None

    node = client.get(
        "/api/analytics/workflows/support_ticket_triage/nodes/classify_ticket",
        params={"last": "50"},
    ).json()
    assert (node["node_id"], node["executions"], node["last"]) == ("classify_ticket", 1, 50)
    assert set(node["segments"]) == {"model", "system_prompt", "capped", "lessons"}

    for url in (
        "/api/analytics/workflows/x/history",
        "/api/analytics/workflows/x/nodes/y",
    ):
        assert client.get(url, params={"last": "0"}).status_code == 400


def _recommendation_item(store_path: Path) -> None:
    """Store a recommendations Inbox item for the triage workflow."""
    from agent_framework.core.recommendations import RECOMMENDATIONS_COLLECTION

    with TinyDBEngine(str(store_path)) as store:
        store.insert(
            RECOMMENDATIONS_COLLECTION,
            {
                "workflow_id": "support_ticket_triage",
                "status": "open",
                "recommendations": [
                    {
                        "id": "model:x:a->b",
                        "kind": "model",
                        "node_id": "x",
                        "title": "Switch",
                        "detail": "",
                        "value": 0.3,
                        "evidence": {},
                        "action": None,
                    }
                ],
                "dismissed": {},
                "acknowledged_ids": [],
                "updated_at": "2026-12-15T10:00:00+00:00",
            },
        )


def test_recommendation_items_acknowledge_and_dismiss(
    store_path: Path, runs: Dict[str, str]
) -> None:
    _recommendation_item(store_path)
    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        listed = client.get("/api/recommendations", params={"status": "open"}).json()
        assert listed["open_count"] == 1
        assert [i["workflow_id"] for i in listed["items"]] == ["support_ticket_triage"]
        rows = client.get("/api/analytics/workflows").json()["workflows"]
        triage = next(r for r in rows if r["workflow_id"] == "support_ticket_triage")
        assert triage["recommendations"] == 1

        url = "/api/recommendations/support_ticket_triage"
        assert client.post(f"{url}/delete", json={"responder": "ada"}).status_code == 404
        assert client.post(f"{url}/acknowledge", json={}).status_code == 422
        assert (
            client.post(
                "/api/recommendations/nope/acknowledge", json={"responder": "ada"}
            ).status_code
            == 404
        )
        acknowledged = client.post(f"{url}/acknowledge", json={"responder": "ada"}).json()
        assert (acknowledged["status"], acknowledged["acknowledged_by"]) == ("acknowledged", "ada")
        assert (
            client.get("/api/recommendations", params={"status": "open"}).json()["open_count"] == 0
        )

        missing = client.post(f"{url}/dismiss", json={"responder": "ada", "id": "nope"})
        assert missing.status_code == 404
        dismissed = client.post(
            f"{url}/dismiss", json={"responder": "ada", "id": "model:x:a->b"}
        ).json()
        assert (dismissed["status"], dismissed["recommendations"]) == ("closed", [])


def test_workflow_recommendations_are_computed_for_the_page(
    client: TestClient, runs: Dict[str, str]
) -> None:
    page = client.get(
        "/api/analytics/workflows/support_ticket_triage/recommendations", params={"last": "all"}
    ).json()
    assert page == {
        "workflow_id": "support_ticket_triage",
        "last": None,
        "recommendations": [],
        "dismissed": 0,
        "item": None,
    }


# ------------------------------------------------------------ scheduled runs (#215)

LATER = datetime(2100, 1, 1, tzinfo=UTC)


def _schedule_app(store: Path, **kwargs: Any) -> Any:
    return create_app(store, EXAMPLES_DIR, schedule_interval_seconds=None, **kwargs)


def _triage_input() -> Dict[str, Any]:
    return _load("support_ticket_triage")["workflow_input"]["examples"][0]  # type: ignore[no-any-return]


def test_schedules_are_created_listed_changed_and_deleted(run_store_path: Path) -> None:
    with TestClient(_schedule_app(run_store_path)) as client:
        body = {"workflow_file": "support_ticket_triage.json", "cron": "0 9 * * 1-5"}
        created = client.post("/api/schedules", json={**body, "input": _triage_input()})
        assert created.status_code == 201, created.text
        schedule = created.json()
        assert schedule["workflow_id"] == _load("support_ticket_triage")["workflow_id"]
        assert schedule["timezone"] == local_timezone() and schedule["overlap"] == "skip"
        assert schedule["next_run_at"] and schedule["check"]["too_often"] is False

        listed = client.get("/api/schedules").json()
        assert [s["schedule_id"] for s in listed["schedules"]] == [schedule["schedule_id"]]
        assert listed["timezone"] == local_timezone()

        url = f"/api/schedules/{schedule['schedule_id']}"
        changed = client.put(url, json={"enabled": False, "timezone": "Europe/Berlin"})
        assert changed.status_code == 200, changed.text
        assert changed.json()["next_run_at"] is None
        assert client.get(url).json()["timezone"] == "Europe/Berlin"

        assert client.delete(url).status_code == 200
        assert client.get(url).status_code == 404
        assert client.delete(url).status_code == 404
        assert client.put(url, json={"enabled": True}).status_code == 404


@pytest.mark.parametrize(
    "body, status, message",
    [
        ({"workflow_file": "nope.json"}, 404, "No workflow file"),
        ({"input": {}}, 422, "can't start"),  # the input schema's required fields
        ({"cron": "every day"}, 422, "cron"),
        ({"timezone": "Mars/Base"}, 422, "timezone"),
        ({"overlap": "queue"}, 422, "overlap"),
        ({"dry_run": True}, 400, "Send a JSON object"),
    ],
)
def test_invalid_schedules_are_refused(
    run_store_path: Path, body: Dict[str, Any], status: int, message: str
) -> None:
    valid = {
        "workflow_file": "support_ticket_triage.json",
        "cron": "0 9 * * *",
        "input": _triage_input(),
    }
    with TestClient(_schedule_app(run_store_path)) as client:
        response = client.post("/api/schedules", json={**valid, **body})
        assert response.status_code == status, response.text
        assert message in response.json()["error"]
        assert client.get("/api/schedules").json()["schedules"] == []


def test_a_schedule_running_more_often_than_its_p95_needs_overlap_allowed(
    run_store_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_framework.application import schedules

    def slow(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        return {"workflow": {"duration_ms": {"p50": 1000, "p95": 600_000}}}  # 10 minutes

    monkeypatch.setattr(schedules, "workflow_analytics", slow)
    body = {
        "workflow_file": "support_ticket_triage.json",
        "cron": "*/5 * * * *",
        "input": _triage_input(),
    }
    with TestClient(_schedule_app(run_store_path)) as client:
        check = client.get(
            "/api/schedules/check",
            params={"file": "support_ticket_triage.json", "cron": "*/5 * * * *"},
        ).json()
        assert check == {"interval_seconds": 300, "p95_seconds": 600, "too_often": True}

        refused = client.post("/api/schedules", json=body)
        assert refused.status_code == 422 and "p95" in refused.json()["error"]
        assert refused.json()["check"]["too_often"] is True

        allowed = client.post("/api/schedules", json={**body, "overlap": "allow"})
        assert allowed.status_code == 201, allowed.text
        hourly = client.post("/api/schedules", json={**body, "cron": "0 * * * *"})
        assert hourly.status_code == 201, hourly.text
        # Changing an allowed one back to skip is refused too
        url = f"/api/schedules/{allowed.json()['schedule_id']}"
        assert client.put(url, json={"overlap": "skip"}).status_code == 422


def test_the_scheduler_starts_tagged_runs(run_store_path: Path) -> None:
    llm = schema_driven_llm(_load("support_ticket_triage"))
    app = _schedule_app(run_store_path, llm_client=llm, default_model="my-model")
    with TestClient(app) as client:
        body = {
            "workflow_file": "support_ticket_triage.json",
            "cron": "* * * * *",
            "input": _triage_input(),
        }
        schedule = client.post("/api/schedules", json=body).json()
        [fired] = app.state.scheduler.tick(LATER)
        assert fired["last_outcome"] == "started", fired
        run = _finished(client, fired["last_run_id"])
        stored = client.get(f"/api/schedules/{schedule['schedule_id']}").json()

    assert run["status"] == "succeeded", run["error"]
    assert "scheduled" in run["tags"] and "dry-run" not in run["tags"]
    assert stored["last_run_id"] == run["run_id"] and stored["last_outcome"] == "started"


def test_a_scheduled_run_without_a_model_is_recorded_as_failed(run_store_path: Path) -> None:
    app = _schedule_app(run_store_path)
    with TestClient(app) as client:
        body = {
            "workflow_file": "support_ticket_triage.json",
            "cron": "* * * * *",
            "input": _triage_input(),
        }
        schedule = client.post("/api/schedules", json=body).json()
        [fired] = app.state.scheduler.tick(LATER)
        stored = client.get(f"/api/schedules/{schedule['schedule_id']}").json()

    assert fired["last_outcome"] == "failed" and "No model configured" in fired["last_error"]
    assert stored["last_outcome"] == "failed"


_JSON_ACTIONS_SCRIPT = r"""
const fs = require("fs");
const { chromium } = require("playwright");
const [url, runId, file, definition] = process.argv.slice(1);
(async () => {
  const browser = await chromium.launch();
  const context = await browser.newContext({ permissions: ["clipboard-read", "clipboard-write"] });
  const page = await context.newPage();
  const out = {};
  const clipboard = () => page.evaluate(() => navigator.clipboard.readText());
  const download = async (button) => {
    const [d] = await Promise.all([page.waitForEvent("download"), button.click()]);
    return { name: d.suggestedFilename(), text: fs.readFileSync(await d.path(), "utf8") };
  };
  const button = (scope, name) => scope.getByRole("button", { name, exact: true });

  // A run's captured workflow output: Copy and Download
  await page.goto(`${url}/#/runs/${runId}`);
  await page.getByRole("tab", { name: "Input & output" }).click();
  const output = page.locator(".payload", { has: page.locator("h4", { hasText: "Workflow output" }) });
  await button(output, "Copy").click();
  await button(output, "Copied").waitFor();
  out.copied = await clipboard();
  out.output = await download(button(output, "Download"));
  out.outputPaste = await button(output, "Paste").count();

  // A workflow's run input: Paste, Upload, drop, Download
  await page.goto(`${url}/#/workflows/${file}`);
  const workflowDownloads = page.getByRole("group", { name: "Download the workflow" });
  out.stored = await download(button(workflowDownloads, "Download"));
  out.selfContained = await download(button(workflowDownloads, "Self-contained"));
  const form = page.locator(".run-panel");
  await form.getByText("JSON", { exact: true }).click(); // the input as JSON instead of a form
  const input = page.getByLabel("Workflow input (JSON)");
  const valueIs = (text) => page.waitForFunction((t) => document.querySelector(".run-input").value === t, text);
  await page.evaluate(() => navigator.clipboard.writeText('{"text": "pasted"}'));
  await button(form, "Paste").click();
  await valueIs('{"text": "pasted"}');
  const [chooser] = await Promise.all([page.waitForEvent("filechooser"), button(form, "Upload").click()]);
  await chooser.setFiles({ name: "in.json", mimeType: "application/json", buffer: Buffer.from('{"text": "opened"}') });
  await valueIs('{"text": "opened"}');
  const dropped = await page.evaluateHandle(() => {
    const data = new DataTransfer();
    data.items.add(new File(['{"text": "dropped"}'], "d.json", { type: "application/json" }));
    return data;
  });
  await input.dispatchEvent("drop", { dataTransfer: dropped });
  await valueIs('{"text": "dropped"}');
  out.input = await download(button(form, "Download"));

  // The Create page's draft: Paste, then Download named after its workflow_id
  await page.goto(`${url}/#/create?start`);
  await page.getByText("Blank canvas").click();
  const draft = page.getByLabel("Workflow definition (JSON)");
  await page.locator(".editor-bar").getByRole("button", { name: "JSON", exact: true }).click();
  const drawer = page.locator(".json-drawer");
  await page.evaluate((text) => navigator.clipboard.writeText(text), definition);
  await button(drawer, "Paste").click();
  out.draft = await download(button(drawer, "Download"));
  out.draftValue = await draft.inputValue();
  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((error) => { console.error(error); process.exit(1); });
"""


def _has_playwright() -> bool:
    import subprocess

    if shutil.which("node") is None:
        return False
    found = subprocess.run(
        ["node", "-e", "require('playwright')"], capture_output=True, check=False
    )
    return found.returncode == 0


@pytest.mark.skipif(not _has_playwright(), reason="needs Node.js with Playwright and a Chromium")
def test_json_actions_copy_paste_open_and_download(store_path: Path) -> None:
    """Run outputs copy and download; the run input and the Create draft also paste and upload.

    A workflow downloads from its page and its runs' pages, as stored and self-contained.
    """
    import socket
    import subprocess

    import uvicorn

    run_id = _record(store_path, "single_task_summary", capture=True)
    definition = _load("single_task_summary")
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(create_app(store_path, EXAMPLES_DIR), log_level="warning")
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.05)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        done = subprocess.run(
            [
                "node",
                "-e",
                _JSON_ACTIONS_SCRIPT,
                url,
                run_id,
                "single_task_summary.json",
                json.dumps(definition),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        server.should_exit = True
        thread.join(10)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)

    with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
        [captured] = [
            p for p in client.get(f"/api/runs/{run_id}").json()["payloads"] if p["kind"] == "output"
        ]
    assert json.loads(out["copied"]) == captured["data"]
    assert out["output"] == {"name": f"{run_id}_output.json", "text": out["copied"]}
    assert out["outputPaste"] == 0  # a recorded payload is read-only
    assert out["input"] == {
        "name": f"{definition['workflow_id']}_input.json",
        "text": '{"text": "dropped"}',
    }
    stored = (EXAMPLES_DIR / "single_task_summary.json").read_text(encoding="utf-8")
    assert out["stored"] == {"name": "single_task_summary.json", "text": stored}
    assert out["selfContained"]["name"] == "single_task_summary_self_contained.json"
    assert json.loads(out["selfContained"]["text"])["metadata"]["exported"]["inlined"] == []
    assert out["draftValue"] == json.dumps(definition)
    assert out["draft"] == {
        "name": f"{definition['workflow_id']}.json",
        "text": json.dumps(definition),
    }


def _export_project(tmp_path: Path) -> Tuple[Path, Path, Path]:
    """A workflows directory with export.json, which uses your schema and prompt files."""
    from agent_framework.tests.test_workflow_export import _project, _workflow

    schemas, prompts = _project(tmp_path)
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    workflow = _workflow()
    workflow["hooks"] = {"on_start": "audit"}
    (workflows / "export.json").write_text(json.dumps(workflow, indent=4) + "\n\n")
    return workflows, schemas, prompts


def test_export_as_stored_is_the_file_byte_for_byte(store_path: Path, tmp_path: Path) -> None:
    workflows, schemas, prompts = _export_project(tmp_path)
    with TestClient(create_app(store_path, workflows, [schemas], [prompts])) as client:
        response = client.get("/api/workflows/export.json/export")
        prebuilt = client.get("/api/workflows/prebuilt:clarify_task.json/export?mode=stored")

    assert response.status_code == 200
    assert response.content == (workflows / "export.json").read_bytes()
    assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''export.json"
    assert prebuilt.content == (PREBUILT_WORKFLOWS_DIR / "clarify_task.json").read_bytes()


def test_export_self_contained_runs_without_your_directories(
    store_path: Path, tmp_path: Path
) -> None:
    from agent_framework.dry_run import DryRunClient
    from agent_framework.tests.test_workflow_export import PROMPT

    workflows, schemas, prompts = _export_project(tmp_path)
    (schemas / "summary_output.json").write_text(  # yours wins over the first version
        json.dumps({"type": "object", "title": "edited", "required": ["headline"]})
    )
    with TestClient(create_app(store_path, workflows, [schemas], [prompts])) as client:
        response = client.get("/api/workflows/export.json/export?mode=self_contained")

    assert response.status_code == 200, response.text
    assert "export_self_contained.json" in response.headers["content-disposition"]
    exported = response.json()
    assert '"file"' not in json.dumps({k: v for k, v in exported.items() if k != "metadata"})
    node = exported["nodes"][0]["agent_component"]
    assert node["system_prompt"]["inline"] == PROMPT
    assert node["output_schema"]["inline"]["title"] == "edited"
    record = exported["metadata"]["exported"]
    assert {e["origin"] for e in record["inlined"]} == {"yours", "bundled"}
    assert record["unchecked_references"] == [{"where": "hooks.on_start", "name": "audit"}]
    assert WorkflowValidator().validate(exported) == (True, [])
    del exported["hooks"]  # code: an engine elsewhere registers its own
    engine = WorkflowEngine(llm_client=DryRunClient(), default_model="dry-run")
    result = engine.execute(exported, exported["workflow_input"]["examples"][0])
    assert result.success, result.error


def test_a_bpmn_export_can_be_imported_in_another_project(store_path: Path, tmp_path: Path) -> None:
    from agent_framework.tests.test_workflow_export import PROMPT

    workflows, schemas, prompts = _export_project(tmp_path)
    with TestClient(create_app(store_path, workflows, [schemas], [prompts])) as client:
        response = client.get("/api/workflows/export.json/export?mode=bpmn")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/xml")
    # Another project has neither the workflow nor its schemas and prompts
    with TestClient(create_app(tmp_path / "other.sqlite", tmp_path / "none")) as client:
        workflow = client.post("/api/bpmn", json={"xml": response.text}).json()["workflow"]
    assert workflow["nodes"][0]["agent_component"]["system_prompt"]["inline"] == PROMPT
    assert WorkflowValidator().validate(workflow) == (True, [])
    # Without its files, the workflow can't be shared
    with TestClient(create_app(store_path, workflows)) as client:
        response = client.get("/api/workflows/export.json/export?mode=bpmn")
        diagram = client.get("/api/workflows/export.json/export?mode=bpmn_diagram")
    assert response.status_code == 422 and len(response.json()["errors"]) == 3
    assert diagram.status_code == 200


def test_export_of_unresolvable_references_is_422_with_the_names(
    store_path: Path, tmp_path: Path
) -> None:
    workflows, _, _ = _export_project(tmp_path)  # without your schema and prompt directories
    with TestClient(create_app(store_path, workflows)) as client:
        response = client.get("/api/workflows/export.json/export?mode=self_contained")

    assert response.status_code == 422
    body = response.json()
    assert body["error"] == "Some references can't be resolved"
    assert len(body["errors"]) == 3
    assert any(
        e.startswith("summarize.agent_component.system_prompt: summarizer/system.md")
        for e in body["errors"]
    )


def test_a_prebuilt_workflow_exports_self_contained(store_path: Path) -> None:
    with TestClient(create_app(store_path)) as client:
        response = client.get(
            "/api/workflows/prebuilt:clarify_task.json/export?mode=self_contained"
        )

    assert response.status_code == 200
    exported = response.json()
    assert WorkflowValidator().validate(exported) == (True, [])
    assert "clarify_task_self_contained.json" in response.headers["content-disposition"]


@pytest.mark.parametrize(
    "file",
    ["../status.json", "%2e%2e/status.json", "prebuilt:../workflows/export.json", "/etc/passwd"],
)
def test_export_reads_only_listed_workflow_files(
    store_path: Path, tmp_path: Path, file: str
) -> None:
    workflows, _, _ = _export_project(tmp_path)
    (tmp_path / "status.json").write_text("{}")
    with TestClient(create_app(store_path, workflows)) as client:
        assert client.get(f"/api/workflows/{file}/export").status_code == 404
        bad = client.get("/api/workflows/export.json/export?mode=zip")
    assert bad.status_code == 400


# ------------------------------------------------------------ dry runs of the draft (#291)


def test_dry_run_of_an_unsaved_definition(run_store_path: Path) -> None:
    workflow = _load("simple_sequential_workflow")
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        response = client.post(
            "/api/runs",
            json={
                "definition": workflow,
                "input": workflow["workflow_input"]["examples"][0],
                "dry_run": True,
            },
        )
        assert response.status_code == 202, response.text
        run = _finished(client, response.json()["run_id"])

    assert run["status"] == "succeeded", run["error"]
    assert {"dry-run", "draft"} <= set(run["tags"])


def test_an_unsaved_definition_runs_only_as_a_checked_dry_run(run_store_path: Path) -> None:
    workflow = _load("simple_sequential_workflow")
    example = workflow["workflow_input"]["examples"][0]
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        real = client.post("/api/runs", json={"definition": workflow, "input": example})
        both = client.post(
            "/api/runs",
            json={
                "file": "simple_sequential_workflow.json",
                "definition": workflow,
                "dry_run": True,
            },
        )
        bad_input = client.post(
            "/api/runs", json={"definition": workflow, "input": {}, "dry_run": True}
        )
        invalid = client.post(
            "/api/runs", json={"definition": {"nodes": []}, "input": {}, "dry_run": True}
        )

    assert real.status_code == 400
    assert "only as a dry run" in real.json()["error"]
    assert both.status_code == 400
    assert bad_input.status_code == 422
    assert invalid.status_code == 422
    assert _runs(run_store_path) == []


def test_validate_says_how_to_run_the_draft(run_store_path: Path) -> None:
    workflow = _load("simple_sequential_workflow")
    with TestClient(create_app(run_store_path, EXAMPLES_DIR)) as client:
        valid = client.post("/api/validate", json=workflow).json()
        invalid = client.post("/api/validate", json={"nodes": []}).json()

    assert valid["run"]["input"] == workflow["workflow_input"]["examples"][0]
    assert valid["run"]["available"] is False  # no model configured
    assert invalid["run"]["input"] is None


# ------------------------------------------------------------ GET /api/models


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> List[Any]:
    """The models the base URL lists (discover_models stands in); set ``[0]`` to an
    exception to make it fail."""
    answer: List[Any] = [
        [
            {"model_id": "gpt-4o", "capabilities": ["reasoning"], "metadata": {"loaded": True}},
            {
                "model_id": "served",
                "capabilities": ["reasoning", "function_calling"],
                "context_window": 32768,
                "metadata": {"loaded": False},
            },
        ]
    ]

    def discover(base_url: str, api_key: Any = None, refresh: bool = False) -> Any:
        if isinstance(answer[0], Exception):
            raise answer[0]
        return answer[0]

    monkeypatch.setattr("agent_framework.application.settings.discover_models", discover)
    return answer


def _models_app(store_path: Path, tmp_path: Path, registry: bool = True) -> TestClient:
    from agent_framework.core.llm_client import openai_client

    path = tmp_path / "models.db" if registry else None
    if path:
        with ModelRegistry(db_path=str(path)) as models:
            models.add_models([_registry_model("gpt-4o"), _registry_model("curated")])
    return TestClient(
        create_app(
            store_path,
            EXAMPLES_DIR,
            llm_client=openai_client("http://localhost:1234/v1", "key"),
            default_model="served",
            model_registry_path=path,
        )
    )


def test_models_lists_the_registry_and_the_server(
    store_path: Path, tmp_path: Path, served: List[Any]
) -> None:
    with _models_app(store_path, tmp_path) as client:
        body = client.get("/api/models").json()

    assert [(m["model_id"], m["source"], m["loaded"]) for m in body["models"]] == [
        ("gpt-4o", "both", True),
        ("curated", "registry", None),
        ("served", "discovered", False),
    ]
    assert body["models"][2]["context_window"] == 32768
    assert body["default_model"] == "served"
    assert body["discovered_from"] == "http://localhost:1234/v1/"
    assert body["discovery_error"] is None


def test_models_reports_a_server_that_cannot_be_asked(
    store_path: Path, tmp_path: Path, served: List[Any]
) -> None:
    from agent_framework.core.model_discovery import ModelDiscoveryError

    served[0] = ModelDiscoveryError("connection refused")
    with _models_app(store_path, tmp_path) as client:
        body = client.get("/api/models").json()

    assert [m["source"] for m in body["models"]] == ["registry", "registry"]
    assert body["discovery_error"] == "connection refused"


def test_models_without_a_server(client: TestClient) -> None:
    assert client.get("/api/models").json() == {
        "models": [],
        "default_model": None,
        "discovered_from": None,
        "discovery_error": None,
    }


def _with_models(*models: str) -> Dict[str, Any]:
    definition = _load("support_ticket_triage")
    tasks = [n for n in definition["nodes"] if n.get("node_type") == "task"]
    for node, model in zip(tasks, models, strict=False):
        node["agent_component"].setdefault("model_requirements", {})["selected_model"] = model
    return definition


def test_run_warns_about_models_nothing_lists(
    store_path: Path, tmp_path: Path, served: List[Any]
) -> None:
    with _models_app(store_path, tmp_path) as client:
        body = _post(
            client, _with_models("served", "invented", "${classify_ticket.output.model}")
        ).json()
    run = body["run"]

    assert body["valid"], body["errors"]
    [warning] = run["warnings"]
    assert "'invented'" in warning


def test_run_does_not_warn_when_nothing_lists_models(
    store_path: Path, tmp_path: Path, served: List[Any]
) -> None:
    from agent_framework.core.model_discovery import ModelDiscoveryError

    served[0] = ModelDiscoveryError("down")
    with _models_app(store_path, tmp_path, registry=False) as client:
        run = _post(client, _with_models("invented")).json()["run"]

    assert run["warnings"] == []

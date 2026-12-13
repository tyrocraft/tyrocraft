"""Tests for the Workflow Studio (agent_framework.studio) and its CLI."""

import json
import re
import threading
from pathlib import Path
from typing import Any, Dict, Iterator
from unittest.mock import Mock

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient  # noqa: E402

from agent_framework import cli  # noqa: E402
from agent_framework.core import WorkflowEngine, WorkflowStatusLogger  # noqa: E402
from agent_framework.core.nosql_engine import TinyDBEngine  # noqa: E402
from agent_framework.studio import create_app, load_workflows  # noqa: E402
from agent_framework.tests.test_example_workflows import (  # noqa: E402
    EXAMPLES_DIR,
    schema_driven_llm,
)


def _load(name: str) -> Dict[str, Any]:
    with open(EXAMPLES_DIR / f"{name}.json", encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def _record(store_path: Path, name: str, llm_client: Any = None) -> str:
    """Run a bundled workflow, recording it in the store; returns the run ID."""
    workflow = _load(name)
    with TinyDBEngine(str(store_path)) as store:
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=llm_client or schema_driven_llm(workflow),
            status_logger=WorkflowStatusLogger(store=store),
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


def test_run_detail_has_nodes_tool_calls_and_coloured_diagram(
    client: TestClient, runs: Dict[str, str]
) -> None:
    run = client.get(f"/api/runs/{runs['triage']}").json()

    assert run["status"] == "succeeded"
    iterations = [n["loop_iteration"] for n in run["nodes"] if n["node_id"] == "summarize_message"]
    assert sorted(iterations) == [0, 1]
    assert run["tool_calls"] == []
    classes = _classes(run["diagram"])
    assert {"handle_billing", "find_articles", "summarize_message"} <= classes["succeeded"]
    assert {"handle_technical", "handle_general"} <= classes["not_run"]


def test_failed_run_shows_the_failed_node(client: TestClient, runs: Dict[str, str]) -> None:
    run = client.get(f"/api/runs/{runs['failed']}").json()

    assert run["status"] == "failed"
    assert "LLM endpoint unreachable" in run["error"]
    assert "    class extract_insights failed\n" in run["diagram"]
    assert "    class analyze_patterns,generate_report not_run\n" in run["diagram"]


def test_no_diagram_without_a_matching_definition(
    store_path: Path, runs: Dict[str, str], tmp_path: Path
) -> None:
    other = _load("support_ticket_triage") | {"version": "9.9.9"}
    (tmp_path / "workflows").mkdir()
    (tmp_path / "workflows" / "triage.json").write_text(json.dumps(other))
    for workflows_dir in (None, tmp_path / "workflows"):
        with TestClient(create_app(store_path, workflows_dir)) as test_client:
            run = test_client.get(f"/api/runs/{runs['triage']}").json()
        assert run["diagram"] is None
        assert run["nodes"]


def test_unknown_run_and_workflow_are_404(client: TestClient) -> None:
    assert client.get("/api/runs/nope").status_code == 404
    assert client.get("/api/workflows/support_ticket_triage/9.9.9").status_code == 404
    workflow = client.get("/api/workflows/support_ticket_triage/1.0.0")
    assert workflow.status_code == 200
    assert workflow.json() == _load("support_ticket_triage")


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
    assert client.get("/style.css").status_code == 200
    assert client.get("/vendor/mermaid.min.js").status_code == 200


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
    ("args", "message"),
    [
        (["--store", "missing.json"], "no status store at missing.json"),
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
            with TestClient(create_app(store_path, EXAMPLES_DIR)) as client:
                [listed] = client.get("/api/runs").json()["runs"]
                assert listed["status"] == "running"
                run = client.get(f"/api/runs/{listed['run_id']}").json()
                assert run["status"] == "running"
                statuses = {n["node_id"]: n["status"] for n in run["nodes"]}
                assert statuses["classify_ticket"] == "running"
                assert set(statuses.values()) == {"running"}  # every LLM call waits
                classes = _classes(run["diagram"])
                assert classes["running"] == set(statuses)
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

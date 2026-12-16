"""The event log (core.events) and its Server-Sent Events streams."""

import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from agent_framework.core.escalations import EscalationStore
from agent_framework.core.events import events_after, last_seq, record_event
from agent_framework.core.nosql_engine import SQLiteEngine, TinyDBEngine
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.tests.test_escalations import ACTIONS

EXAMPLE = Path(__file__).resolve().parent.parent / "examples" / "workflows"
FILE = "single_task_summary.json"


@pytest.fixture(params=["sqlite", "tinydb"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Any]:
    engine = (
        SQLiteEngine(str(tmp_path / "s.sqlite"))
        if request.param == "sqlite"
        else TinyDBEngine(str(tmp_path / "s.json"))
    )
    yield engine
    engine.close()


def _changes(events: List[Dict[str, Any]]) -> List[str]:
    return [
        f"{e['kind']}:{e.get('event') or e.get('node_id') or ''}:{e['status']}".replace("::", ":")
        for e in events
    ]


def test_every_change_of_a_run_is_logged_in_order(store: Any) -> None:
    status = WorkflowStatusLogger(store=store)
    escalations = EscalationStore(store)
    status.workflow_queued("r1", {"workflow_id": "wf"})
    status.workflow_started("r1", {"workflow_id": "wf"})
    node = status.node_started("r1", "wf", {"node_id": "ask", "node_type": "human"})
    escalation = escalations.create("human_task", "Approve?", ACTIONS, run_id="r1")
    status.node_waiting(node, escalation["escalation_id"])
    status.run_suspended("r1")
    escalations.claim(escalation["escalation_id"], "kim")
    escalations.resolve(escalation["escalation_id"], "approve", None, "kim")
    status.run_resumed("r1")
    status.node_resumed(node)
    status.node_finished(node, error=RuntimeError("boom"))
    status.workflow_finished("r1", success=False, error="boom")
    status.workflow_started("r2", {"workflow_id": "wf"})

    events = events_after(store, 0, "r1")
    assert _changes(events) == [
        "run:queued",
        "run:running",
        "node:ask:running",
        "escalation:created:open",
        "node:ask:waiting",
        "run:suspended",
        "escalation:claimed:claimed",
        "escalation:resolved:resolved",
        "run:running",
        "node:ask:running",
        "node:ask:failed",
        "run:failed",
    ]
    assert [e["seq"] for e in events] == list(range(1, 13))
    assert events[2]["node_run_id"] == node and events[3]["run_id"] == "r1"
    assert events[3]["escalation_id"] == escalation["escalation_id"]
    assert last_seq(store) == 13 and _changes(events_after(store, 12)) == ["run:running"]
    assert _changes(events_after(store, 10, "r1")) == ["node:ask:failed", "run:failed"]


def test_an_event_is_only_kept_with_its_change(tmp_path: Path) -> None:
    store = SQLiteEngine(str(tmp_path / "s.sqlite"))
    with pytest.raises(RuntimeError), store.transaction():
        WorkflowStatusLogger(store=store).workflow_started("r1", {"workflow_id": "wf"})
        raise RuntimeError("rolled back")
    assert store.find("workflow_runs") == [] and last_seq(store) == 0
    assert record_event(store, "run", "r1", "running")["seq"] == 1
    store.close()


def test_cancelling_a_run_logs_its_escalations(store: Any) -> None:
    escalations = EscalationStore(store)
    escalations.create("human_task", "Approve?", ACTIONS, run_id="r1")
    escalations.cancel_run("r1", "kim")
    assert _changes(events_after(store, 0)) == [
        "escalation:created:open",
        "escalation:cancelled:cancelled",
    ]


# ------------------------------------------------------------------ the API


def _parse(text: str) -> List[Dict[str, Any]]:
    """The events of an event stream (comments and ``retry`` left out)."""
    events = []
    for block in text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "data" in fields:
            event = json.loads(fields["data"])
            assert fields["id"] == str(event["seq"]) and fields["event"] == event["kind"]
            events.append(event)
    return events


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    from starlette.testclient import TestClient

    from agent_framework.interfaces.api import events as events_api
    from agent_framework.studio import create_app

    monkeypatch.setattr(events_api, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 0.3)
    (tmp_path / "workflows").mkdir()
    shutil.copy(EXAMPLE / FILE, tmp_path / "workflows" / FILE)
    app = create_app(
        tmp_path / "store.sqlite",
        workflows_dir=tmp_path / "workflows",
        schedule_interval_seconds=None,
    )
    with TestClient(app) as client:
        yield client


def _run(client: Any) -> str:
    example = client.get(f"/api/workflows/{FILE}").json()["run"]["input"]
    run_id: str = client.post(
        "/api/runs", json={"file": FILE, "input": example, "dry_run": True}
    ).json()["run_id"]
    return run_id


def test_a_run_stream_has_every_change_and_resumes_after_the_last_event_id(client: Any) -> None:
    run_id = _run(client)
    response = client.get(f"/api/runs/{run_id}/events")  # ends when the run has finished
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text.startswith("retry: ")
    events = _parse(response.text)
    nodes = client.get(f"/api/runs/{run_id}").json()["nodes"]
    assert _changes(events) == [
        "run:queued",
        "run:running",
        *[
            c
            for n in nodes
            for c in (f"node:{n['node_id']}:running", f"node:{n['node_id']}:succeeded")
        ],
        "run:succeeded",
    ]
    seqs = [e["seq"] for e in events]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert {e["run_id"] for e in events} == {run_id}

    resumed = client.get(f"/api/runs/{run_id}/events", headers={"Last-Event-ID": str(seqs[1])})
    assert _parse(resumed.text) == events[2:]
    assert _parse(client.get(f"/api/runs/{run_id}/events?after={seqs[-2]}").text) == events[-1:]
    assert _parse(client.get(f"/api/runs/{run_id}/events?after={seqs[-1]}").text) == []


def test_the_stream_of_all_runs_starts_now_unless_told_otherwise(client: Any) -> None:
    first = _run(client)
    while client.get(f"/api/runs/{first}").json()["status"] != "succeeded":
        time.sleep(0.01)
    assert _parse(client.get("/api/events").text) == []  # nothing new within STREAM_SECONDS
    everything = _parse(client.get("/api/events", headers={"Last-Event-ID": "0"}).text)
    assert everything[0]["seq"] == 1 and everything[-1]["status"] == "succeeded"
    assert everything == _parse(client.get(f"/api/runs/{first}/events").text)


def test_a_missing_run_has_no_stream(client: Any) -> None:
    response = client.get("/api/runs/nope/events")
    assert response.status_code == 404 and response.json() == {"error": "No run 'nope'"}


def test_the_ui_follows_the_streams(client: Any) -> None:
    script = client.get("/app.js").text
    assert "new EventSource(url)" in script and 'events: "api/events"' in script

"""The event log (core.events) and its Server-Sent Events streams."""

import hashlib
import json
import shutil
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List

import pytest

from agent_framework.application.runs import BUILDS_COLLECTION, _update_build
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.events import (
    EVENTS_COLLECTION,
    events_after,
    last_seq,
    prune_events,
    record_event,
)
from agent_framework.core.nosql_engine import SQLiteEngine, TinyDBEngine
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.tests.records import plain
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
    escalation = plain(escalations.create("human_task", "Approve?", ACTIONS, run_id="r1"))
    status.node_waiting(node, escalation["escalation_id"])
    status.run_suspended("r1")
    plain(escalations.claim(escalation["escalation_id"], "kim"))
    plain(escalations.resolve(escalation["escalation_id"], "approve", None, "kim"))
    status.run_resumed("r1")
    status.node_resumed(node)
    status.node_finished(node, error=RuntimeError("boom"))
    status.workflow_finished("r1", success=False, error="boom")
    status.workflow_started("r2", {"workflow_id": "wf"})

    events = plain(events_after(store, 0, "r1"))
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
    assert last_seq(store) == 13 and _changes(plain(events_after(store, 12))) == ["run:running"]
    assert _changes(plain(events_after(store, 10, "r1"))) == ["node:ask:failed", "run:failed"]


def test_an_event_is_only_kept_with_its_change(tmp_path: Path) -> None:
    store = SQLiteEngine(str(tmp_path / "s.sqlite"))
    with pytest.raises(RuntimeError), store.transaction():
        WorkflowStatusLogger(store=store).workflow_started("r1", {"workflow_id": "wf"})
        raise RuntimeError("rolled back")
    assert store.find("workflow_runs") == [] and last_seq(store) == 0
    assert plain(record_event(store, "run", "r1", "running"))["seq"] == 1
    store.close()


def test_cancelling_a_run_logs_the_request_and_its_escalations(store: Any) -> None:
    WorkflowStatusLogger(store=store).workflow_started("r1", {"workflow_id": "wf"})
    escalations = EscalationStore(store)
    plain(escalations.create("human_task", "Approve?", ACTIONS, run_id="r1"))
    escalations.cancel_run("r1", "kim")
    events = plain(events_after(store, 0))
    assert _changes(events) == [
        "run:running",
        "escalation:created:open",
        "run:cancel_requested:running",
        "escalation:cancelled:cancelled",
    ]
    assert events[2]["cancelled_by"] == "kim" and events[2]["run_id"] == "r1"


def test_build_record_changes_are_logged(store: Any) -> None:
    store.insert(BUILDS_COLLECTION, {"run_id": "r1", "status": "waiting"})
    _update_build(store, "r1", {"status": "building", "task": {}})
    _update_build(store, "r1", {"build_run_id": "r2"})
    _update_build(store, "r1", {"status": "succeeded"})
    events = plain(events_after(store, 0, "r1"))
    assert _changes(events) == ["build:building", "build:building", "build:succeeded"]
    assert [e.get("build_run_id") for e in events] == [None, "r2", "r2"]


def test_the_limit_is_part_of_the_store_query(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for run_id in ("r1", "r2", "r1", "r1"):
        plain(record_event(store, "run", run_id, "running"))
    limits: List[Any] = []
    find = store.find
    monkeypatch.setattr(
        store, "find", lambda *a, **k: limits.append(k.get("limit")) or find(*a, **k)
    )
    assert [e["seq"] for e in plain(events_after(store, 0, limit=2))] == [1, 2]
    assert [e["seq"] for e in plain(events_after(store, 1, "r1", limit=2))] == [3, 4]
    assert [e["seq"] for e in plain(events_after(store, 3))] == [4]
    assert limits == [2, 2, None]


# ------------------------------------------------------------------ the API


OLD = "2000-01-01T00:00:00+00:00"


def test_pruning_keeps_recent_events_and_kept_runs_and_numbering_goes_on(store: Any) -> None:
    for run_id in ("done", "going", "done", None, "recent"):
        plain(record_event(store, "run", run_id, "running"))
    store.update(EVENTS_COLLECTION, {"seq": {"$lte": 4}}, {"at": OLD})

    assert prune_events(store, "2001-01-01", keep=lambda run_id: run_id == "going") == 3
    assert [(e["seq"], e["run_id"]) for e in plain(events_after(store))] == [
        (2, "going"),
        (5, "recent"),
    ]
    assert plain(record_event(store, "run", "new", "queued"))["seq"] == 6  # numbering goes on
    assert [e["seq"] for e in plain(events_after(store, 1))] == [2, 5, 6]  # cursors still work
    assert [e["seq"] for e in plain(events_after(store, 3))] == [5, 6]  # also into the pruned part
    assert prune_events(store, "2001-01-01", keep=lambda run_id: run_id == "going") == 0


def test_the_global_query_uses_an_index_on_sqlite(tmp_path: Path) -> None:
    with SQLiteEngine(str(tmp_path / "s.sqlite")) as store:
        plain(events_after(store, 0))  # the first query asks for the index ...
        plain(record_event(store, "run", "r1", "running"))  # ... the next write creates it
        where, params = store._where(EVENTS_COLLECTION, {"seq": {"$gt": 0}})
        plan = store._conn.execute(
            f"EXPLAIN QUERY PLAN SELECT id FROM documents WHERE {where} ORDER BY id", params
        ).fetchall()
        index = "documents_" + hashlib.sha1(b"seq").hexdigest()[:16]  # the seq index
        assert f"USING INDEX {index} (collection=? AND <expr>>?)" in plan[0][-1]
        assert [e["seq"] for e in plain(events_after(store, 0))] == [1]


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


def test_the_scheduler_leader_prunes_old_events_of_finished_runs(client: Any) -> None:
    ctx = client.app.state.ctx
    first = _run(client)
    while client.get(f"/api/runs/{first}").json()["status"] != "succeeded":
        time.sleep(0.01)
    store = ctx.run_store()
    WorkflowStatusLogger(store=store).workflow_started("going", {"workflow_id": "wf"})
    store.update(EVENTS_COLLECTION, {}, {"at": OLD})
    latest = last_seq(store)

    client.app.state.scheduler.tick()  # the leader's maintenance prunes

    remaining = client.get("/api/event-log").json()
    assert {e["run_id"] for e in remaining["events"]} == {"going"}
    assert remaining["next_after"] == latest
    second = _run(client)
    while client.get(f"/api/runs/{second}").json()["status"] != "succeeded":
        time.sleep(0.01)
    stream = _parse(client.get(f"/api/runs/{second}/events").text)
    assert stream[0]["seq"] == latest + 1 and stream[-1]["status"] == "succeeded"
    assert _parse(client.get(f"/api/runs/{first}/events").text) == []  # pruned, run still there


def _finished_run_with_build(ctx: Any, run_id: str, status: str = "waiting") -> None:
    store = ctx.run_store()
    logger = WorkflowStatusLogger(store=store)
    logger.workflow_started(run_id, {"workflow_id": "wf"})
    store.insert(BUILDS_COLLECTION, {"run_id": run_id, "status": status})
    logger.workflow_finished(run_id, success=True)


def test_a_run_with_a_chained_build_finishes_with_its_build(client: Any) -> None:
    import threading

    ctx = client.app.state.ctx
    _finished_run_with_build(ctx, "b1")
    page = client.get("/api/runs/b1/event-log").json()
    assert page["finished"] is False and _changes(page["events"])[-1] == "run:succeeded"

    streamed: List[Dict[str, Any]] = []
    reader = threading.Thread(
        target=lambda: streamed.extend(_parse(client.get("/api/runs/b1/events").text))
    )
    reader.start()
    time.sleep(0.05)  # the stream has sent the run's end and goes on
    _update_build(ctx.run_store(), "b1", {"status": "building"})
    _update_build(ctx.run_store(), "b1", {"status": "succeeded"})
    reader.join(5)
    assert _changes(streamed)[-3:] == ["run:succeeded", "build:building", "build:succeeded"]
    page = client.get("/api/runs/b1/event-log", params={"after": page["next_after"]}).json()
    assert page["finished"] is True and _changes(page["events"]) == [
        "build:building",
        "build:succeeded",
    ]


def test_an_abandoned_run_builds_nothing_more(client: Any) -> None:
    ctx = client.app.state.ctx
    store = ctx.run_store()
    WorkflowStatusLogger(store=store).workflow_started("b2", {"workflow_id": "wf"})
    store.insert(BUILDS_COLLECTION, {"run_id": "b2", "status": "waiting"})
    store.update("workflow_runs", {"run_id": "b2"}, {"status": "abandoned"})
    assert client.get("/api/runs/b2/event-log").json()["finished"] is True


def test_pruning_is_due_once_per_interval_for_all_processes(client: Any) -> None:
    from agent_framework.application import events as events_uc

    ctx = client.app.state.ctx
    _finished_run_with_build(ctx, "old", status="skipped")
    ctx.run_store().update(EVENTS_COLLECTION, {}, {"at": OLD})
    assert events_uc.prune_events_due(ctx) == 2  # started, succeeded
    plain(record_event(ctx.run_store(), "run", "old", "succeeded"))
    ctx.run_store().update(EVENTS_COLLECTION, {}, {"at": OLD})
    assert events_uc.prune_events_due(ctx) is None  # pruned within the hour
    client.app.state.scheduler.tick()  # the leader's maintenance: not due either
    assert len(plain(events_after(ctx.run_store()))) == 1
    assert events_uc.prune_events_due(ctx, every=0) is None  # the hour's lease still holds
    ctx.run_store().update("leases", {"name": events_uc.PRUNE_LEASE}, {"expires_at": OLD})
    assert events_uc.prune_events_due(ctx) == 1

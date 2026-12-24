"""#302: the core stores read and write the record models of ``core/records.py``.

Documents stored before the stores returned models (``fixtures/store_documents.json``,
current and older shapes, extra keys included) load unchanged: each model dumps
back to exactly the stored document.
"""

import json
from pathlib import Path
from typing import Any, Dict, List

import pytest

from agent_framework.core import recommendations as recs
from agent_framework.core.escalations import EscalationStore
from agent_framework.core.events import events_after, record_event
from agent_framework.core.log_handler import log_records
from agent_framework.core.nosql_engine import SQLiteEngine, TinyDBEngine
from agent_framework.core.records import (
    Escalation,
    EscalationEvent,
    Event,
    LogRecord,
    NodeMemory,
    Payload,
    RecommendationItem,
    RunNode,
    RunRecord,
    RunSummary,
    Schedule,
    ToolCall,
    dump,
)
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.runtime.scheduler import ScheduleStore

FIXTURE = Path(__file__).parent / "fixtures" / "store_documents.json"
DOCUMENTS: Dict[str, Dict[str, Dict[str, Any]]] = json.loads(FIXTURE.read_text())


def docs(collection: str) -> List[Dict[str, Any]]:
    return list(DOCUMENTS[collection].values())


def stored(document: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in document.items() if not k.startswith("_")}


@pytest.fixture(params=["tinydb", "sqlite"])
def store(request, tmp_path):
    engine = (
        TinyDBEngine(str(tmp_path / "store.json"))
        if request.param == "tinydb"
        else SQLiteEngine(str(tmp_path / "store.db"))
    )
    for collection, documents in DOCUMENTS.items():
        for document in documents.values():
            engine.insert(collection, document)
    yield engine
    engine.close()


def test_run_records_load_unchanged(store):
    status = WorkflowStatusLogger(store=store)
    new, old = docs("workflow_runs")

    runs = status.query()
    assert all(isinstance(r, RunSummary) for r in runs)
    assert [dump(r) for r in runs] == [stored(new), stored(old)]  # most recent first
    assert runs[1].duration_ms == 1.5 and runs[0].duration_ms == 2000
    assert isinstance(runs[0].duration_ms, int)
    assert runs[1].model_extra == {"legacy_note": "kept"}

    run = status.get_run("r1")
    assert isinstance(run, RunRecord) and isinstance(run.nodes[0], RunNode)
    assert dump(run) == {**stored(new), "nodes": docs("workflow_node_runs")}
    assert dump(status.get_run("r0", include_nodes=False)) == stored(old)
    assert status.get_run("missing") is None

    node = status.get_node_run("r1", "n1")
    assert isinstance(node, RunNode) and dump(node) == docs("workflow_node_runs")[0]
    assert [dump(n) for n in status.get_node_runs("r1")] == docs("workflow_node_runs")


def test_node_records_load_unchanged(store):
    status = WorkflowStatusLogger(store=store)

    payloads = status.get_payloads("r1")
    assert all(isinstance(p, Payload) for p in payloads)
    assert [dump(p) for p in payloads] == docs("workflow_payloads")
    calls = status.get_tool_calls("r1", "n1")
    assert isinstance(calls[0], ToolCall) and [dump(c) for c in calls] == docs(
        "workflow_tool_calls"
    )
    memory = status.get_node_memory("r1", "n1")
    assert isinstance(memory, NodeMemory) and dump(memory) == docs("workflow_node_memory")[0]
    logs = log_records(store, "r1")
    assert isinstance(logs[0], LogRecord)
    assert [stored(dump(r)) for r in logs] == docs("log_records")


def test_escalation_records_load_unchanged(store):
    escalations = EscalationStore(store)
    new, old = docs("workflow_escalations")

    found = escalations.query()
    assert all(isinstance(e, Escalation) for e in found)
    assert [dump(e) for e in found] == [new, old]
    assert found[1].actions[0].id == "ok" and found[1].severity is None
    assert found[0].actions[0].model_extra == {"description": "Go on"}
    assert found[0].resolution is not None and found[0].resolution.responder == "alex"
    assert dump(escalations.get("e1")) == new
    events = escalations.events("e1")
    assert all(isinstance(e, EscalationEvent) for e in events)
    assert [dump(e) for e in events] == docs("workflow_escalation_events")


def test_schedule_event_and_recommendation_records_load_unchanged(store):
    schedules = ScheduleStore(store)
    (schedule,) = schedules.list()
    assert isinstance(schedule, Schedule) and dump(schedule) == docs("schedules")[0]
    assert dump(schedules.get("s1")) == docs("schedules")[0]

    events = events_after(store, 0)
    assert all(isinstance(e, Event) for e in events)
    assert [dump(e) for e in events] == docs("events")

    status = WorkflowStatusLogger(store=store)
    item = recs.recommendation_item(status, "w")
    assert isinstance(item, RecommendationItem)
    assert dump(item) == docs("workflow_recommendations")[0]
    assert [dump(i) for i in recs.recommendation_items(status)] == docs("workflow_recommendations")


def test_writes_return_the_models_they_store(store):
    """What a store method returns is what a later read gives back."""
    escalations = EscalationStore(store)
    created = escalations.create("human_task", "Check", [{"id": "ok"}], run_id="r1")
    assert isinstance(created, Escalation) and created.status == "open"
    claimed = escalations.claim(created.escalation_id, "alex")
    assert claimed.claimed_by == "alex"
    assert dump(escalations.get(created.escalation_id)) == dump(claimed)
    resolved = escalations.resolve(created.escalation_id, "ok", responder="alex")
    assert resolved.status == "resolved" and resolved.resolution.action == "ok"
    assert escalations.wait(created.escalation_id).action == "ok"

    schedules = ScheduleStore(store)
    schedule = schedules.create("w.json", "0 9 * * *", timezone="UTC")
    assert isinstance(schedule, Schedule)
    assert dump(schedules.get(schedule.schedule_id)) == dump(schedule)
    changed = schedules.update(schedule.schedule_id, {"enabled": False})
    assert changed.enabled is False and changed.next_run_at is None

    event = record_event(store, "run", "r9", "queued")
    assert isinstance(event, Event) and event.seq > 2
    assert [dump(e) for e in events_after(store, event.seq - 1)] == [dump(event)]

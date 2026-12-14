"""Tests for the escalation store (agent_framework.core.escalations, #173)."""

import threading
import time
from typing import Any, Dict, List

import pytest

from agent_framework.core import WorkflowCancelledError, WorkflowStatusLogger
from agent_framework.core.escalations import (
    CANCELLED,
    CLAIMED,
    EXPIRED,
    OPEN,
    RESOLVED,
    EscalationConflict,
    EscalationNotFound,
    EscalationStore,
    EscalationValidationError,
)
from agent_framework.core.nosql_engine import TinyDBEngine

ACTIONS: List[Dict[str, Any]] = [
    {"id": "approve", "label": "Approve", "outcome": "continue"},
    {
        "id": "edit",
        "label": "Edit",
        "outcome": "continue",
        "response_schema": {
            "type": "object",
            "required": ["reply"],
            "properties": {"reply": {"type": "string", "minLength": 1}},
        },
    },
    {"id": "reject", "label": "Reject", "outcome": "fail"},
]


@pytest.fixture
def store() -> TinyDBEngine:
    return TinyDBEngine(":memory:")


@pytest.fixture
def escalations(store: TinyDBEngine) -> EscalationStore:
    return EscalationStore(store, poll_seconds=0.05)


def _open(escalations: EscalationStore, run_id: str = "run1", **kwargs: Any) -> str:
    escalation = escalations.create(
        "human_task", "Approve the reply", ACTIONS, run_id=run_id, **kwargs
    )
    return str(escalation["escalation_id"])


def _start_run(store: TinyDBEngine, run_id: str = "run1") -> WorkflowStatusLogger:
    status = WorkflowStatusLogger(store=store)
    status.store.insert(
        status.runs_collection,
        {"run_id": run_id, "workflow_id": "w", "status": "running", "started_at": "2026-01-01"},
    )
    return status


class TestCreateAndRead:
    def test_create_stores_an_open_escalation_with_a_redacted_context(
        self, escalations: EscalationStore
    ) -> None:
        escalation_id = _open(
            escalations, context={"reply": "hi", "api_key": "sk-1"}, node_id="approve"
        )

        escalation = escalations.get(escalation_id)
        assert escalation is not None
        assert escalation["status"] == OPEN
        assert escalation["context"] == {"reply": "hi", "api_key": "[redacted]"}
        assert [e["event"] for e in escalations.events(escalation_id)] == ["created"]
        assert escalations.query(status=OPEN) == [escalation]
        assert escalations.query(status=[RESOLVED]) == []

    @pytest.mark.parametrize(
        ("actions", "kwargs"),
        [
            ([], {}),
            ([ACTIONS[0], ACTIONS[0]], {}),
            (ACTIONS, {"timeout_seconds": 5}),
            (ACTIONS, {"timeout_seconds": 5, "on_timeout": "nope"}),
        ],
    )
    def test_create_needs_unique_actions_and_a_valid_timeout_action(
        self, escalations: EscalationStore, actions: List[Dict[str, Any]], kwargs: Dict[str, Any]
    ) -> None:
        with pytest.raises(ValueError):
            escalations.create("human_task", "t", actions, run_id="r", **kwargs)

    def test_unknown_escalation(self, escalations: EscalationStore) -> None:
        assert escalations.get("nope") is None
        with pytest.raises(EscalationNotFound):
            escalations.claim("nope", "alex")


class TestClaimAndResolve:
    def test_claim_keeps_others_out_until_released(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)

        assert escalations.claim(escalation_id, "alex")["status"] == CLAIMED
        assert escalations.claim(escalation_id, "alex")["claimed_by"] == "alex"  # no-op
        with pytest.raises(EscalationConflict, match="claimed by alex"):
            escalations.claim(escalation_id, "kim")
        with pytest.raises(EscalationConflict):
            escalations.resolve(escalation_id, "approve", responder="kim")
        with pytest.raises(EscalationConflict):
            escalations.release(escalation_id, "kim")

        assert escalations.release(escalation_id, "alex")["status"] == OPEN
        assert escalations.claim(escalation_id, "kim")["claimed_by"] == "kim"
        assert escalations.query(claimed_by="kim")[0]["escalation_id"] == escalation_id
        assert escalations.query(unclaimed=True) == []

    def test_resolve_checks_the_action_response_and_responder(
        self, escalations: EscalationStore
    ) -> None:
        escalation_id = _open(escalations)

        with pytest.raises(EscalationValidationError, match="Unknown action"):
            escalations.resolve(escalation_id, "maybe", responder="alex")
        with pytest.raises(EscalationValidationError, match="responder"):
            escalations.resolve(escalation_id, "approve", responder=" ")
        with pytest.raises(EscalationValidationError) as invalid:
            escalations.resolve(escalation_id, "edit", {"reply": ""}, responder="alex")
        assert invalid.value.errors and "reply" in invalid.value.errors[0]

        resolved = escalations.resolve(escalation_id, "edit", {"reply": "Hi"}, responder="alex")

        assert resolved["status"] == RESOLVED
        assert resolved["resolution"]["response"] == {"reply": "Hi"}
        assert resolved["resolution"]["outcome"] == "continue"
        assert escalations.get(escalation_id) == resolved

    def test_an_action_without_schema_stores_no_response(
        self, escalations: EscalationStore
    ) -> None:
        escalation_id = _open(escalations)
        resolved = escalations.resolve(escalation_id, "approve", {"x": 1}, responder="alex")
        assert resolved["resolution"]["response"] is None

    def test_resolution_is_idempotent_and_happens_once(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)
        first = escalations.resolve(
            escalation_id, "approve", responder="alex", idempotency_key="k1"
        )

        again = escalations.resolve(
            escalation_id, "approve", responder="alex", idempotency_key="k1"
        )
        assert again["resolution"] == first["resolution"]
        with pytest.raises(EscalationConflict, match="resolved"):
            escalations.resolve(escalation_id, "reject", responder="kim", idempotency_key="k2")
        assert [e["event"] for e in escalations.events(escalation_id)] == ["created", "resolved"]

    def test_one_of_two_concurrent_resolutions_wins(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)
        outcomes: List[str] = []
        barrier = threading.Barrier(2)

        def resolve(responder: str, action: str) -> None:
            barrier.wait()
            try:
                escalations.resolve(escalation_id, action, responder=responder)
                outcomes.append("won")
            except EscalationConflict:
                outcomes.append("conflict")

        threads = [
            threading.Thread(target=resolve, args=("alex", "approve")),
            threading.Thread(target=resolve, args=("kim", "reject")),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(outcomes) == ["conflict", "won"]
        assert [e["event"] for e in escalations.events(escalation_id)].count("resolved") == 1


class TestWait:
    def test_wakes_when_another_thread_resolves(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)
        timer = threading.Timer(
            0.1, lambda: escalations.resolve(escalation_id, "approve", responder="alex")
        )
        timer.start()

        resolution = escalations.wait(escalation_id)

        assert (resolution["action"], resolution["responder"]) == ("approve", "alex")

    def test_timeout_takes_the_on_timeout_action(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations, timeout_seconds=0.1, on_timeout="reject")

        resolution = escalations.wait(escalation_id)

        assert (resolution["action"], resolution["responder"]) == ("reject", "timeout")
        assert escalations.get(escalation_id)["status"] == EXPIRED  # type: ignore[index]

    def test_cancelling_the_run_stops_the_wait(
        self, store: TinyDBEngine, escalations: EscalationStore
    ) -> None:
        _start_run(store)
        escalation_id = _open(escalations)
        threading.Timer(0.1, lambda: escalations.cancel_run("run1", "alex")).start()

        with pytest.raises(WorkflowCancelledError, match="alex"):
            escalations.wait(escalation_id)
        assert escalations.get(escalation_id)["status"] == CANCELLED  # type: ignore[index]
        assert escalations.cancel_requested("run1") == "alex"

    def test_heartbeat_while_waiting(
        self, store: TinyDBEngine, escalations: EscalationStore
    ) -> None:
        status = _start_run(store)
        escalation_id = _open(escalations)
        beats: List[float] = []
        threading.Timer(
            0.3, lambda: escalations.resolve(escalation_id, "approve", responder="alex")
        ).start()

        escalations.wait(
            escalation_id,
            heartbeat_seconds=0.05,
            on_heartbeat=lambda: (beats.append(time.time()), escalations.heartbeat("run1")),
        )

        assert len(beats) >= 2
        assert status.get_run("run1")["heartbeat_at"]  # type: ignore[index]


def test_mark_abandoned_cancels_the_escalations_of_stale_suspended_runs(
    store: TinyDBEngine, escalations: EscalationStore
) -> None:
    status = _start_run(store, "stale")
    _start_run(store, "alive")
    status.run_suspended("stale")
    status.run_suspended("alive")
    store.update(status.runs_collection, {"run_id": "stale"}, {"heartbeat_at": "2020-01-01"})
    stale = _open(escalations, run_id="stale")
    alive = _open(escalations, run_id="alive")

    assert escalations.mark_abandoned(max_heartbeat_age_seconds=60) == ["stale"]

    assert status.get_run("stale")["status"] == "abandoned"  # type: ignore[index]
    assert status.get_run("alive")["status"] == "suspended"  # type: ignore[index]
    assert escalations.get(stale)["status"] == CANCELLED  # type: ignore[index]
    assert escalations.get(alive)["status"] == OPEN  # type: ignore[index]

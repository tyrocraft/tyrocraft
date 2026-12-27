"""Tests for the escalation store (tyrocraft.core.escalations, #173)."""

import asyncio
import threading
import time
from typing import Any, Dict, List

import pytest

from tyrocraft.core import WorkflowCancelledError, WorkflowStatusLogger
from tyrocraft.core.escalations import (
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
from tyrocraft.core.nosql_engine import TinyDBEngine
from tyrocraft.tests.records import plain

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
    escalation = plain(
        escalations.create("human_task", "Approve the reply", ACTIONS, run_id=run_id, **kwargs)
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

        escalation = plain(escalations.get(escalation_id))
        assert escalation is not None
        assert escalation["status"] == OPEN
        assert escalation["context"] == {"reply": "hi", "api_key": "[redacted]"}
        assert [e["event"] for e in plain(escalations.events(escalation_id))] == ["created"]
        assert plain(escalations.query(status=OPEN)) == [escalation]
        assert plain(escalations.query(status=[RESOLVED])) == []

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
            plain(escalations.create("human_task", "t", actions, run_id="r", **kwargs))

    def test_unknown_escalation(self, escalations: EscalationStore) -> None:
        assert plain(escalations.get("nope")) is None
        with pytest.raises(EscalationNotFound):
            plain(escalations.claim("nope", "alex"))


class TestClaimAndResolve:
    def test_claim_keeps_others_out_until_released(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)

        assert plain(escalations.claim(escalation_id, "alex"))["status"] == CLAIMED
        assert plain(escalations.claim(escalation_id, "alex"))["claimed_by"] == "alex"  # no-op
        with pytest.raises(EscalationConflict, match="claimed by alex"):
            plain(escalations.claim(escalation_id, "kim"))
        with pytest.raises(EscalationConflict):
            plain(escalations.resolve(escalation_id, "approve", responder="kim"))
        with pytest.raises(EscalationConflict):
            plain(escalations.release(escalation_id, "kim"))

        assert plain(escalations.release(escalation_id, "alex"))["status"] == OPEN
        assert plain(escalations.claim(escalation_id, "kim"))["claimed_by"] == "kim"
        assert plain(escalations.query(claimed_by="kim"))[0]["escalation_id"] == escalation_id
        assert plain(escalations.query(unclaimed=True)) == []

    def test_resolve_checks_the_action_response_and_responder(
        self, escalations: EscalationStore
    ) -> None:
        escalation_id = _open(escalations)

        with pytest.raises(EscalationValidationError, match="Unknown action"):
            plain(escalations.resolve(escalation_id, "maybe", responder="alex"))
        with pytest.raises(EscalationValidationError, match="responder"):
            plain(escalations.resolve(escalation_id, "approve", responder=" "))
        with pytest.raises(EscalationValidationError) as invalid:
            plain(escalations.resolve(escalation_id, "edit", {"reply": ""}, responder="alex"))
        assert invalid.value.errors and "reply" in invalid.value.errors[0]

        resolved = plain(
            escalations.resolve(escalation_id, "edit", {"reply": "Hi"}, responder="alex")
        )

        assert resolved["status"] == RESOLVED
        assert resolved["resolution"]["response"] == {"reply": "Hi"}
        assert resolved["resolution"]["outcome"] == "continue"
        assert plain(escalations.get(escalation_id)) == resolved

    def test_an_action_without_schema_stores_no_response(
        self, escalations: EscalationStore
    ) -> None:
        escalation_id = _open(escalations)
        resolved = plain(escalations.resolve(escalation_id, "approve", {"x": 1}, responder="alex"))
        assert resolved["resolution"]["response"] is None

    def test_resolution_is_idempotent_and_happens_once(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)
        first = plain(
            escalations.resolve(escalation_id, "approve", responder="alex", idempotency_key="k1")
        )

        again = plain(
            escalations.resolve(escalation_id, "approve", responder="alex", idempotency_key="k1")
        )
        assert again["resolution"] == first["resolution"]
        with pytest.raises(EscalationConflict, match="resolved"):
            plain(
                escalations.resolve(escalation_id, "reject", responder="kim", idempotency_key="k2")
            )
        assert [e["event"] for e in plain(escalations.events(escalation_id))] == [
            "created",
            "resolved",
        ]

    def test_one_of_two_concurrent_resolutions_wins(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)
        outcomes: List[str] = []
        barrier = threading.Barrier(2)

        def resolve(responder: str, action: str) -> None:
            barrier.wait()
            try:
                plain(escalations.resolve(escalation_id, action, responder=responder))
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
        assert [e["event"] for e in plain(escalations.events(escalation_id))].count("resolved") == 1


class TestWait:
    def test_wakes_when_another_thread_resolves(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)
        timer = threading.Timer(
            0.1, lambda: plain(escalations.resolve(escalation_id, "approve", responder="alex"))
        )
        timer.start()

        resolution = escalations.wait(escalation_id)

        assert (resolution.action, resolution.responder) == ("approve", "alex")

    def test_timeout_takes_the_on_timeout_action(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations, timeout_seconds=0.1, on_timeout="reject")

        resolution = plain(escalations.wait(escalation_id))

        assert (resolution["action"], resolution["responder"]) == ("reject", "timeout")
        assert plain(escalations.get(escalation_id))["status"] == EXPIRED  # type: ignore[index]

    def test_cancelling_the_run_stops_the_wait(
        self, store: TinyDBEngine, escalations: EscalationStore
    ) -> None:
        _start_run(store)
        escalation_id = _open(escalations)
        threading.Timer(0.1, lambda: escalations.cancel_run("run1", "alex")).start()

        with pytest.raises(WorkflowCancelledError, match="alex"):
            plain(escalations.wait(escalation_id))
        assert plain(escalations.get(escalation_id))["status"] == CANCELLED  # type: ignore[index]
        assert escalations.cancel_requested("run1") == "alex"

    def test_a_cancelled_waiter_stops_waiting_and_keeps_the_escalation(
        self, store: TinyDBEngine, escalations: EscalationStore
    ) -> None:
        _start_run(store)
        escalation_id = _open(escalations)
        cancelled: List[str] = []
        threading.Timer(0.1, lambda: cancelled.append("task cancelled")).start()

        with pytest.raises(WorkflowCancelledError, match="task cancelled"):
            plain(
                escalations.wait(
                    escalation_id, cancelled=lambda: cancelled[0] if cancelled else None
                )
            )
        # e.g. kept for the attempt that resumes the run
        assert plain(escalations.get(escalation_id))["status"] != CANCELLED  # type: ignore[index]

    def test_wait_async_wakes_at_once_when_another_thread_resolves(
        self, store: TinyDBEngine
    ) -> None:
        escalations = EscalationStore(store, poll_seconds=30)  # only the wakeup can end it
        escalation_id = _open(escalations)
        threading.Timer(
            0.1, lambda: plain(escalations.resolve(escalation_id, "approve", responder="alex"))
        ).start()
        start = time.monotonic()

        resolution = asyncio.run(escalations.wait_async(escalation_id))

        assert (resolution.action, resolution.responder) == ("approve", "alex")
        assert time.monotonic() - start < 5

    def test_a_timeout_needs_no_response(self, escalations: EscalationStore) -> None:
        """Nobody filled in the form: without this, the run would wait forever."""
        form = {"type": "object", "required": ["reason"]}
        actions = [{"id": "reject", "outcome": "fail", "response_schema": form}]
        asked = escalations.create(
            "human_task", "Ask", actions, run_id="r", timeout_seconds=0.05, on_timeout="reject"
        )
        found: List[Any] = []
        waiting = threading.Thread(
            target=lambda: found.append(escalations.wait(asked.escalation_id)), daemon=True
        )
        waiting.start()
        waiting.join(5)
        assert [(r.action, r.response) for r in found] == [("reject", None)]

    def test_wait_async_takes_timeouts_and_cancels(
        self, store: TinyDBEngine, escalations: EscalationStore
    ) -> None:
        expiring = _open(escalations, timeout_seconds=0.1, on_timeout="reject")
        resolution = asyncio.run(escalations.wait_async(expiring))
        assert resolution.responder == "timeout"

        _start_run(store)
        escalation_id = _open(escalations)
        threading.Timer(0.1, lambda: escalations.cancel_run("run1", "alex")).start()
        with pytest.raises(WorkflowCancelledError, match="alex"):
            asyncio.run(escalations.wait_async(escalation_id))

    def test_cancelling_the_task_stops_wait_async(self, escalations: EscalationStore) -> None:
        escalation_id = _open(escalations)

        async def main() -> None:
            task = asyncio.create_task(escalations.wait_async(escalation_id))
            await asyncio.sleep(0.1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        asyncio.run(main())
        assert plain(escalations.get(escalation_id))["status"] == "open"  # type: ignore[index]

    def test_heartbeat_while_waiting(
        self, store: TinyDBEngine, escalations: EscalationStore
    ) -> None:
        status = _start_run(store)
        escalation_id = _open(escalations)
        beats: List[float] = []
        threading.Timer(
            0.3, lambda: plain(escalations.resolve(escalation_id, "approve", responder="alex"))
        ).start()

        plain(
            escalations.wait(
                escalation_id,
                heartbeat_seconds=0.05,
                on_heartbeat=lambda: (beats.append(time.time()), escalations.heartbeat("run1")),
            )
        )

        assert len(beats) >= 2
        assert plain(status.get_run("run1"))["heartbeat_at"]  # type: ignore[index]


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

    assert plain(status.get_run("stale"))["status"] == "abandoned"  # type: ignore[index]
    assert plain(status.get_run("alive"))["status"] == "suspended"  # type: ignore[index]
    assert plain(escalations.get(stale))["status"] == CANCELLED  # type: ignore[index]
    assert plain(escalations.get(alive))["status"] == OPEN  # type: ignore[index]


def test_escalations_kept_for_a_resumed_run_are_taken_over_once(
    escalations: EscalationStore,
) -> None:
    lost = _open(escalations, node_id="n", node_run_id="lost")
    answered = _open(escalations, node_id="m", node_run_id="lost-m")
    plain(escalations.resolve(answered, "approve", responder="alex"))
    elsewhere = _open(escalations, node_id="x", node_run_id="other")

    assert escalations.keep_for_resume("run1", ["lost", "lost-m"], "worker") == 1
    assert plain(escalations.get(elsewhere))["status"] == CANCELLED  # type: ignore[index]

    resumed = plain(escalations.resume("run1", "n", "human_task", "new"))
    assert resumed is not None and resumed["escalation_id"] == lost
    assert resumed["status"] == OPEN and resumed["node_run_id"] == "new"
    assert "_resumable" not in resumed
    assert plain(escalations.events(lost))[-1]["event"] == "resumed"
    assert plain(escalations.resume("run1", "n", "human_task", "again")) is None
    assert plain(escalations.resume("run1", "n", "failure", "new")) is None

    # The run finished without asking "m" again: nothing left kept
    assert escalations.drop_resumable("run1") == 0
    assert plain(escalations.resume("run1", "m", "human_task", "new")) is None
    assert plain(escalations.get(lost))["status"] == OPEN  # type: ignore[index]


def test_a_kept_escalation_is_taken_over_by_path_and_kind_not_title(
    escalations: EscalationStore,
) -> None:
    first = _open(escalations, node_id="n", node_run_id="l0", path="loop/0/n")
    second = _open(escalations, node_id="n", node_run_id="l1", path="loop/1/n")
    escalations.keep_for_resume("run1", ["l0", "l1"], "worker")

    # The same node in another iteration: its own escalation, not the oldest of the node
    resumed = plain(escalations.resume("run1", "loop/1/n", "human_task", "new"))
    assert resumed is not None and resumed["escalation_id"] == second
    assert "_path" not in resumed
    assert plain(escalations.resume("run1", "loop/0/n", "node_failure", "new")) is None
    resumed = plain(escalations.resume("run1", "loop/0/n", "human_task", "new"))
    assert resumed is not None and resumed["escalation_id"] == first


def test_a_finished_run_cancels_the_kept_escalations_it_did_not_ask_again(
    escalations: EscalationStore,
) -> None:
    kept = _open(escalations, node_id="n", node_run_id="lost")
    escalations.keep_for_resume("run1", ["lost"], "worker")

    assert escalations.drop_resumable("run1") == 1
    assert plain(escalations.get(kept))["status"] == CANCELLED  # type: ignore[index]

"""Tests for scheduled workflow runs (agent_framework.runtime.scheduler)."""

import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, List, Set
from zoneinfo import ZoneInfo

import pytest

from agent_framework.core.nosql_engine import SQLiteEngine, TinyDBEngine
from agent_framework.core.records import Schedule
from agent_framework.runtime.leases import Lease, LeaseLost
from agent_framework.runtime.scheduler import (
    Cron,
    CronError,
    ScheduleError,
    ScheduleNotFound,
    Scheduler,
    ScheduleStore,
    ScheduleWaits,
    local_timezone,
    min_interval_seconds,
)
from agent_framework.tests.records import plain

BERLIN = ZoneInfo("Europe/Berlin")
FRIDAY = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)


def at(minute: int, hour: int = 10) -> datetime:
    return datetime(2026, 12, 18, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    "expression, after, expected",
    [
        ("*/15 * * * *", at(7), at(15)),
        ("0 9 * * mon-fri", FRIDAY, datetime(2026, 12, 21, 8, tzinfo=UTC)),  # 9:00 CET, Monday
        ("0 0 1 jan *", FRIDAY, datetime(2026, 12, 31, 23, tzinfo=UTC)),
        ("0 12 * * 7", FRIDAY, datetime(2026, 12, 20, 11, tzinfo=UTC)),  # 7 is Sunday
        # Both day fields restricted: either matches (the 1st, or a Monday)
        ("0 0 1 * 1", FRIDAY, datetime(2026, 12, 20, 23, tzinfo=UTC)),
        ("5,10-12/2 * * * *", at(10), at(12)),
        # 2:30 doesn't exist on 29 March 2026 in Berlin (clocks go 2:00 -> 3:00)
        (
            "30 2 * * *",
            datetime(2026, 3, 28, 12, tzinfo=UTC),
            datetime(2026, 3, 30, 0, 30, tzinfo=UTC),
        ),
    ],
)
def test_cron_next_after(expression: str, after: datetime, expected: datetime) -> None:
    assert Cron(expression).next_after(after, BERLIN) == expected


def test_cron_repeated_wall_time_fires_once() -> None:
    # 2:30 happens twice on 25 October 2026 in Berlin (3:00 -> 2:00)
    cron = Cron("30 2 25 10 *")
    first = cron.next_after(datetime(2026, 10, 24, tzinfo=UTC), BERLIN)
    assert first == datetime(2026, 10, 25, 0, 30, tzinfo=UTC)
    assert cron.next_after(first, BERLIN) == datetime(2027, 10, 25, 0, 30, tzinfo=UTC)


def test_cron_that_never_fires() -> None:
    assert Cron("0 0 30 2 *").next_after(FRIDAY, BERLIN) is None


@pytest.mark.parametrize(
    "expression", ["* * * *", "60 * * * *", "*/0 * * * *", "5-1 * * * *", "x * * * *", "* * 0 * *"]
)
def test_cron_rejects_invalid(expression: str) -> None:
    with pytest.raises(CronError):
        Cron(expression)


def test_min_interval_seconds() -> None:
    assert min_interval_seconds(Cron("*/5 * * * *"), BERLIN, FRIDAY) == 300
    assert min_interval_seconds(Cron("0 9 * * 1-5"), BERLIN, FRIDAY) == 24 * 3600
    assert min_interval_seconds(Cron("0 0 30 2 *"), BERLIN, FRIDAY) is None


def test_local_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "Europe/Berlin")
    assert local_timezone() == "Europe/Berlin"
    monkeypatch.setenv("TZ", "Not/AZone")
    assert ZoneInfo(local_timezone())  # falls back to /etc/localtime or UTC


@pytest.fixture
def schedules() -> ScheduleStore:
    return ScheduleStore(TinyDBEngine())


def test_store_create_update_delete(schedules: ScheduleStore) -> None:
    created = plain(schedules.create("a.json", " */5  * * * *", timezone="UTC", now=at(1)))
    assert created["cron"] == "*/5 * * * *"
    assert created["next_run_at"] == at(5).isoformat()
    assert created["overlap"] == "skip" and created["enabled"] and created["input"] == {}
    assert plain(schedules.get(created["schedule_id"])) == created

    paused = plain(schedules.update(created["schedule_id"], {"enabled": False}, now=at(2)))
    assert paused["next_run_at"] is None
    resumed = plain(
        schedules.update(created["schedule_id"], {"enabled": True, "cron": "0 * * * *"}, now=at(2))
    )
    assert resumed["next_run_at"] == at(0, hour=11).isoformat()
    assert [s["schedule_id"] for s in plain(schedules.list())] == [created["schedule_id"]]

    assert schedules.delete(created["schedule_id"])
    assert plain(schedules.get(created["schedule_id"])) is None
    with pytest.raises(ScheduleNotFound):
        plain(schedules.update(created["schedule_id"], {"enabled": False}))


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"cron": "* *"}, "cron"),
        ({"cron": "0 0 30 2 *"}, "never comes due"),
        ({"timezone": "Mars/Base"}, "timezone"),
        ({"overlap": "queue"}, "overlap"),
        ({"input": []}, "input"),
        ({"enabled": "yes"}, "enabled"),
    ],
)
def test_store_rejects_invalid(
    schedules: ScheduleStore, fields: Dict[str, Any], message: str
) -> None:
    with pytest.raises(ScheduleError, match=message):
        plain(schedules.create(**{"workflow_file": "a.json", "cron": "* * * * *", **fields}))


def test_store_rejects_unknown_change(schedules: ScheduleStore) -> None:
    created = plain(schedules.create("a.json", "* * * * *", timezone="UTC"))
    with pytest.raises(ScheduleError, match="last_run_id"):
        plain(schedules.update(created["schedule_id"], {"last_run_id": "x"}))


class Runs:
    """A fake launch and is_active: run IDs r1, r2, ... and which are still active."""

    def __init__(self) -> None:
        self.started: List[Dict[str, Any]] = []
        self.active: Set[str] = set()

    def launch(self, schedule: Schedule) -> str:
        self.started.append(schedule)
        run_id = f"r{len(self.started)}"
        self.active.add(run_id)
        return run_id


def test_scheduler_fires_due_schedules(schedules: ScheduleStore) -> None:
    runs = Runs()
    scheduler = Scheduler(schedules, runs.launch, runs.active.__contains__)
    due = plain(
        schedules.create("a.json", "*/5 * * * *", timezone="UTC", input={"x": 1}, now=at(1))
    )
    plain(schedules.create("b.json", "*/5 * * * *", timezone="UTC", enabled=False, now=at(1)))

    assert scheduler.tick(at(4)) == []
    [fired] = scheduler.tick(at(5))
    assert fired["last_outcome"] == "started" and fired["last_run_id"] == "r1"
    assert [s.input for s in runs.started] == [{"x": 1}]
    stored = plain(schedules.get(due["schedule_id"]))
    assert stored and stored["next_run_at"] == at(10).isoformat()
    assert stored["last_run_at"] == at(5).isoformat()


def test_scheduler_overlap(schedules: ScheduleStore) -> None:
    runs = Runs()
    scheduler = Scheduler(schedules, runs.launch, runs.active.__contains__)
    skip = plain(schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1)))
    allow = plain(
        schedules.create("b.json", "*/5 * * * *", timezone="UTC", overlap="allow", now=at(1))
    )
    scheduler.tick(at(5))
    outcomes = {f["schedule_id"]: f for f in scheduler.tick(at(10))}  # r1 and r2 still active
    assert outcomes[skip["schedule_id"]]["last_outcome"] == "skipped"
    assert "still active" in outcomes[skip["schedule_id"]]["last_error"]
    assert outcomes[allow["schedule_id"]]["last_outcome"] == "started"

    runs.active.clear()
    outcomes = {f["schedule_id"]: f for f in scheduler.tick(at(15))}
    assert outcomes[skip["schedule_id"]]["last_outcome"] == "started"


def test_scheduler_records_launch_failure(schedules: ScheduleStore) -> None:
    def launch(schedule: Schedule) -> str:
        raise RuntimeError("No model configured")

    scheduler = Scheduler(schedules, launch, lambda run_id: False)
    created = plain(schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1)))
    [fired] = scheduler.tick(at(5))
    assert fired["last_outcome"] == "failed" and fired["last_error"] == "No model configured"
    stored = plain(schedules.get(created["schedule_id"]))
    assert stored and stored["next_run_at"] == at(10).isoformat()


def test_only_the_leader_runs_maintenance_at_most_every_interval(
    schedules: ScheduleStore,
) -> None:
    calls: List[str] = []

    def maintain() -> None:
        calls.append("pruned")
        raise RuntimeError("logged, retried next interval")

    leader = Scheduler(
        schedules, Runs().launch, lambda run_id: False, name="a", maintenance=maintain
    )
    other = Scheduler(
        schedules, Runs().launch, lambda run_id: False, name="b", maintenance=maintain
    )
    leader.tick(at(1))
    other.tick(at(1))  # not the leader
    leader.tick(at(2))  # within maintenance_seconds
    assert calls == ["pruned"]
    leader.maintenance_seconds = 0
    leader.tick(at(3))
    assert calls == ["pruned", "pruned"]


def test_scheduler_skips_missed_runs(schedules: ScheduleStore) -> None:
    runs = Runs()
    scheduler = Scheduler(schedules, runs.launch, runs.active.__contains__)
    created = plain(schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1)))
    scheduler.skip_missed(at(32))  # down from 10:01 to 10:32
    stored = plain(schedules.get(created["schedule_id"]))
    assert stored and stored["next_run_at"] == at(35).isoformat()
    assert scheduler.tick(at(33)) == [] and runs.started == []


def test_a_run_missed_by_a_schedule_that_catches_up_starts_once(schedules: ScheduleStore) -> None:
    schedule = schedules.create("a.json", "0 9 * * *", timezone="UTC", catch_up=True, now=FRIDAY)
    started: List[Schedule] = []
    scheduler = Scheduler(schedules, lambda s: started.append(s) or "run", lambda run_id: False)
    days_later = datetime(2026, 12, 23, 15, tzinfo=UTC)
    scheduler.skip_missed(days_later)
    scheduler.tick(days_later)
    scheduler.tick(days_later)
    assert len(started) == 1
    found = schedules.get(schedule.schedule_id)
    assert found is not None and found.next_run_at == "2026-12-24T09:00:00+00:00"


def test_a_schedule_waits_until_its_run_can_start(schedules: ScheduleStore) -> None:
    schedule = schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=FRIDAY)
    missing = ["a model"]

    def launch(due: Schedule) -> str:
        if missing:
            raise ScheduleWaits(f"Waits for {missing[0]}")
        return "run"

    scheduler = Scheduler(schedules, launch, lambda run_id: False)
    waits = {"last_outcome": "waiting", "last_error": "Waits for a model"}
    assert scheduler.tick(at(5)) == [{"schedule_id": schedule.schedule_id, **waits}]
    assert scheduler.tick(at(6)) == []  # said once
    found = schedules.get(schedule.schedule_id)
    assert found is not None and found.last_run_at is None
    assert found.next_run_at == at(5).isoformat()  # still due
    missing.clear()
    [started] = scheduler.tick(at(7))
    assert (started["last_outcome"], started["last_error"]) == ("started", None)
    assert started["next_run_at"] == at(10).isoformat()


def test_a_changed_schedule_waits_no_more(schedules: ScheduleStore) -> None:
    schedule = schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=FRIDAY)
    schedules.record(schedule.schedule_id, {"last_outcome": "waiting", "last_error": "x"})
    changed = schedules.update(schedule.schedule_id, {"enabled": False})
    assert (changed.last_outcome, changed.last_error, changed.next_run_at) == (None, None, None)


def test_scheduler_thread_starts_and_stops(schedules: ScheduleStore) -> None:
    scheduler = Scheduler(schedules, Runs().launch, lambda run_id: False, interval_seconds=0.01)
    scheduler.start()
    scheduler.stop()
    assert scheduler._thread is None


def test_only_the_lease_holder_fires_and_the_lease_moves_on_stop(
    schedules: ScheduleStore,
) -> None:
    runs = Runs()
    first = Scheduler(schedules, runs.launch, runs.active.__contains__, name="first")
    second = Scheduler(schedules, runs.launch, runs.active.__contains__, name="second")
    plain(schedules.create("a.json", "*/5 * * * *", timezone="UTC", overlap="allow", now=at(1)))

    assert first.tick(at(4)) == [] and first.lease.holder_now() == "first"
    assert second.tick(at(5)) == []  # due, but not the leader
    assert [f["last_run_id"] for f in first.tick(at(5))] == ["r1"]

    first.stop()
    assert first.lease.holder_now() is None
    assert [f["last_run_id"] for f in second.tick(at(10))] == ["r2"]
    assert second.lease.holder_now() == "second" and first.tick(at(15)) == []
    assert len(runs.started) == 2


def test_an_expired_lease_passes_to_another_scheduler(schedules: ScheduleStore) -> None:
    runs = Runs()
    kw: Dict[str, Any] = {"lease_seconds": 0.05}
    first = Scheduler(schedules, runs.launch, lambda run_id: False, name="first", **kw)
    second = Scheduler(schedules, runs.launch, lambda run_id: False, name="second", **kw)
    plain(schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1)))
    assert first.tick(at(4)) == [] and second.tick(at(5)) == []
    time.sleep(0.1)  # the first scheduler died: its lease runs out
    assert len(second.tick(at(5))) == 1 and first.tick(at(10)) == []
    assert runs.started and len(runs.started) == 1


def test_schedulers_in_two_processes_start_each_due_run_once(tmp_path: Path) -> None:
    path = str(tmp_path / "status.db")  # one engine per "process", one file
    stores = [ScheduleStore(SQLiteEngine(path)) for _ in range(2)]
    stores[0].create("a.json", "* * * * *", timezone="UTC", overlap="allow", now=at(0))
    runs, lock = Runs(), threading.Lock()

    def launch(schedule: Dict[str, Any]) -> str:
        with lock:
            return runs.launch(schedule)

    schedulers = [Scheduler(store, launch, lambda run_id: False) for store in stores]
    minutes = range(1, 21)

    def tick_all(scheduler: Scheduler) -> None:
        for minute in minutes:
            scheduler.tick(at(minute))

    threads = [threading.Thread(target=tick_all, args=(s,)) for s in schedulers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(runs.started) == len(minutes)  # one leader: each due run once
    stored = plain(stores[1].list()[0])
    assert stored["last_run_id"] == f"r{len(runs.started)}"

    leader = next(s for s in schedulers if s.lease.holder_now() == s.lease.holder)
    other = next(s for s in schedulers if s is not leader)
    leader.stop()
    before = len(runs.started)
    assert len(other.tick(at(30))) == 1 and len(runs.started) == before + 1
    assert Lease(stores[0].store, "scheduler", "x", 1).holder_now() == other.lease.holder


def test_every_takeover_increases_the_fencing_token() -> None:
    store = TinyDBEngine()
    first, second = (Lease(store, "x", name, 0.05) for name in ("first", "second"))
    assert first.acquire() and first.token == 1
    assert first.acquire() and first.token == 1  # extended, not taken over
    assert not second.acquire()
    time.sleep(0.1)
    assert second.acquire() and second.token == 2
    assert not first.renew()  # renewing never takes the lease back
    with pytest.raises(LeaseLost):
        with first.fenced():
            pytest.fail("the fenced block must not run")
    second.release()
    assert first.acquire() and first.token == 3
    with first.fenced():
        assert first.holder_now() == "first"


def test_a_stalled_leader_does_not_start_a_run_the_new_leader_started(
    schedules: ScheduleStore,
) -> None:
    runs = Runs()
    stalled_store = ScheduleStore(schedules.store)  # the stalled leader's view
    kw: Dict[str, Any] = {"lease_seconds": 0.05}
    first = Scheduler(stalled_store, runs.launch, lambda run_id: False, name="first", **kw)
    second = Scheduler(schedules, runs.launch, lambda run_id: False, name="second", **kw)
    plain(schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1)))
    listed, resume = threading.Event(), threading.Event()
    list_schedules = stalled_store.list

    def stall_after_listing() -> List[Dict[str, Any]]:
        found = list_schedules()
        listed.set()
        resume.wait(5)  # the leader stalls after its lease check, before launching
        return found

    stalled_store.list = stall_after_listing  # type: ignore[method-assign]
    result: List[Any] = []
    thread = threading.Thread(target=lambda: result.append(first.tick(at(5))))
    thread.start()
    assert listed.wait(5)
    time.sleep(0.1)  # the stalled leader's lease runs out
    assert len(second.tick(at(5))) == 1  # the new leader starts the due run
    second.stop()  # and frees the lease: a plain lease check would pass again
    resume.set()
    thread.join(5)
    assert result == [[]] and len(runs.started) == 1  # started exactly once


def test_a_step_of_one_is_every_value() -> None:
    assert Cron("*/1 * * * *").minutes == frozenset(range(60))

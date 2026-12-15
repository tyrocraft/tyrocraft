"""Tests for scheduled workflow runs (agent_framework.core.schedules)."""

from datetime import UTC, datetime
from typing import Any, Dict, List, Set
from zoneinfo import ZoneInfo

import pytest

from agent_framework.core.nosql_engine import TinyDBEngine
from agent_framework.core.schedules import (
    Cron,
    CronError,
    ScheduleError,
    ScheduleNotFound,
    Scheduler,
    ScheduleStore,
    local_timezone,
    min_interval_seconds,
)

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
    created = schedules.create("a.json", " */5  * * * *", timezone="UTC", now=at(1))
    assert created["cron"] == "*/5 * * * *"
    assert created["next_run_at"] == at(5).isoformat()
    assert created["overlap"] == "skip" and created["enabled"] and created["input"] == {}
    assert schedules.get(created["schedule_id"]) == created

    paused = schedules.update(created["schedule_id"], {"enabled": False}, now=at(2))
    assert paused["next_run_at"] is None
    resumed = schedules.update(
        created["schedule_id"], {"enabled": True, "cron": "0 * * * *"}, now=at(2)
    )
    assert resumed["next_run_at"] == at(0, hour=11).isoformat()
    assert [s["schedule_id"] for s in schedules.list()] == [created["schedule_id"]]

    assert schedules.delete(created["schedule_id"])
    assert schedules.get(created["schedule_id"]) is None
    with pytest.raises(ScheduleNotFound):
        schedules.update(created["schedule_id"], {"enabled": False})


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
        schedules.create(**{"workflow_file": "a.json", "cron": "* * * * *", **fields})


def test_store_rejects_unknown_change(schedules: ScheduleStore) -> None:
    created = schedules.create("a.json", "* * * * *", timezone="UTC")
    with pytest.raises(ScheduleError, match="last_run_id"):
        schedules.update(created["schedule_id"], {"last_run_id": "x"})


class Runs:
    """A fake launch and is_active: run IDs r1, r2, ... and which are still active."""

    def __init__(self) -> None:
        self.started: List[Dict[str, Any]] = []
        self.active: Set[str] = set()

    def launch(self, schedule: Dict[str, Any]) -> str:
        self.started.append(schedule)
        run_id = f"r{len(self.started)}"
        self.active.add(run_id)
        return run_id


def test_scheduler_fires_due_schedules(schedules: ScheduleStore) -> None:
    runs = Runs()
    scheduler = Scheduler(schedules, runs.launch, runs.active.__contains__)
    due = schedules.create("a.json", "*/5 * * * *", timezone="UTC", input={"x": 1}, now=at(1))
    schedules.create("b.json", "*/5 * * * *", timezone="UTC", enabled=False, now=at(1))

    assert scheduler.tick(at(4)) == []
    [fired] = scheduler.tick(at(5))
    assert fired["last_outcome"] == "started" and fired["last_run_id"] == "r1"
    assert [s["input"] for s in runs.started] == [{"x": 1}]
    stored = schedules.get(due["schedule_id"])
    assert stored and stored["next_run_at"] == at(10).isoformat()
    assert stored["last_run_at"] == at(5).isoformat()


def test_scheduler_overlap(schedules: ScheduleStore) -> None:
    runs = Runs()
    scheduler = Scheduler(schedules, runs.launch, runs.active.__contains__)
    skip = schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1))
    allow = schedules.create("b.json", "*/5 * * * *", timezone="UTC", overlap="allow", now=at(1))
    scheduler.tick(at(5))
    outcomes = {f["schedule_id"]: f for f in scheduler.tick(at(10))}  # r1 and r2 still active
    assert outcomes[skip["schedule_id"]]["last_outcome"] == "skipped"
    assert "still active" in outcomes[skip["schedule_id"]]["last_error"]
    assert outcomes[allow["schedule_id"]]["last_outcome"] == "started"

    runs.active.clear()
    outcomes = {f["schedule_id"]: f for f in scheduler.tick(at(15))}
    assert outcomes[skip["schedule_id"]]["last_outcome"] == "started"


def test_scheduler_records_launch_failure(schedules: ScheduleStore) -> None:
    def launch(schedule: Dict[str, Any]) -> str:
        raise RuntimeError("No model configured")

    scheduler = Scheduler(schedules, launch, lambda run_id: False)
    created = schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1))
    [fired] = scheduler.tick(at(5))
    assert fired["last_outcome"] == "failed" and fired["last_error"] == "No model configured"
    stored = schedules.get(created["schedule_id"])
    assert stored and stored["next_run_at"] == at(10).isoformat()


def test_scheduler_skips_missed_runs(schedules: ScheduleStore) -> None:
    runs = Runs()
    scheduler = Scheduler(schedules, runs.launch, runs.active.__contains__)
    created = schedules.create("a.json", "*/5 * * * *", timezone="UTC", now=at(1))
    scheduler.skip_missed(at(32))  # down from 10:01 to 10:32
    stored = schedules.get(created["schedule_id"])
    assert stored and stored["next_run_at"] == at(35).isoformat()
    assert scheduler.tick(at(33)) == [] and runs.started == []


def test_scheduler_thread_starts_and_stops(schedules: ScheduleStore) -> None:
    scheduler = Scheduler(schedules, Runs().launch, lambda run_id: False, interval_seconds=0.01)
    scheduler.start()
    scheduler.stop()
    assert scheduler._thread is None

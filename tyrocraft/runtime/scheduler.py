"""Scheduled workflow runs: cron expressions, a schedule store and a scheduler.

A **schedule** starts a run of a workflow file with a fixed input whenever its
5-field cron expression comes due, in its IANA ``timezone``::

    schedules = ScheduleStore(store)
    schedules.create("daily.json", "0 9 * * 1-5", timezone="Europe/Berlin", input={})
    scheduler = Scheduler(schedules, launch=start_run_of, is_active=run_is_active)
    scheduler.start()  # a daemon thread; scheduler.stop() ends it

Schedules live in the ``schedules`` collection of a
:class:`~tyrocraft.core.nosql_engine.NoSQLEngine` (normally the status
logger's store). Runs only fire while a scheduler runs: those missed while it
was stopped are skipped, and :meth:`Scheduler.start` moves every schedule on
to its next due time. ``overlap`` says what happens when a schedule comes due
while its previous run is still active: ``skip`` (the default) records a
skipped run, ``allow`` starts another.

A schedule with ``catch_up`` (those the framework ships have it) is not skipped: a run
missed while no scheduler ran starts once with the next one. A launch may also raise
:class:`ScheduleWaits`, when something the run needs is missing: the schedule then
stays due, says what it waits for and starts its run as soon as it can.

Several schedulers (Studio processes, API workers) may share one store: before
it starts runs, a scheduler takes the store's ``scheduler``
:class:`~tyrocraft.runtime.leases.Lease`, and only its holder (the leader)
fires schedules. The leader renews the lease on every tick and releases it on
:meth:`Scheduler.stop`; if it dies, the lease expires after ``lease_seconds``.
Each launch (writing the run's job) and its schedule update happen in one store
transaction that first checks the lease's fencing token: a leader that stalled
past its lease while another took over starts nothing.
Either way another scheduler takes over on its next tick and fires the
schedules that came due meanwhile once (missed runs are skipped only by a
scheduler that leads when it starts).

Cron fields are ``minute hour day-of-month month day-of-week`` with ``*``,
``a-b``, ``a,b``, ``*/n`` and ``a-b/n``; months and weekdays also by their
first three letters (``jan``, ``mon``), Sunday as 0 or 7. As in cron, a time
matches when both day fields match, or either one if both are restricted.
Wall times a daylight-saving change skips don't fire; repeated ones fire once.
"""

import itertools
import logging
import os
import threading
import uuid
from contextvars import Context
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from ..core.nosql_engine import NoSQLEngine
from ..core.records import Schedule
from .leases import Lease, LeaseLost, default_holder

__all__ = [
    "OVERLAP_POLICIES",
    "Cron",
    "CronError",
    "ScheduleError",
    "ScheduleNotFound",
    "ScheduleStore",
    "ScheduleWaits",
    "Scheduler",
    "local_timezone",
    "min_interval_seconds",
]

#: ``last_outcome`` of a due schedule whose run can't start yet
WAITING = "waiting"
#: What a schedule does when it comes due while its previous run is still active
OVERLAP_POLICIES = ("skip", "allow")
SCHEDULES_COLLECTION = "schedules"
#: The lease a scheduler holds while it fires schedules (see the module docs)
LEASE_NAME = "scheduler"

logger = logging.getLogger(__name__)
#: How far ahead next_after looks before deciding an expression never fires
_SEARCH_YEARS = 8
_NAMES = {
    3: ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
    4: ["sun", "mon", "tue", "wed", "thu", "fri", "sat"],
}
# (low, high) of each field; day of week also takes 7 (Sunday)
_RANGES = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]
_FIELD_NAMES = ["minute", "hour", "day of month", "month", "day of week"]


class CronError(ValueError):
    """A cron expression is not valid."""


class ScheduleError(ValueError):
    """A schedule's fields are not valid."""


class ScheduleNotFound(KeyError):
    """No schedule with that ID."""


def _field(text: str, index: int) -> Tuple[frozenset[int], bool]:
    """The values of a cron field, and whether it is ``*`` (unrestricted)."""
    low, high = _RANGES[index]
    names = _NAMES.get(index)
    offset = 1 if index == 3 else 0

    def number(token: str) -> int:
        if names and token.lower() in names:
            return names.index(token.lower()) + offset
        if not token.isdigit() or not low <= int(token) <= high:
            raise CronError(f"{_FIELD_NAMES[index]}: '{token}' is not in {low}-{high}")
        return int(token)

    values: set[int] = set()
    for part in text.split(","):
        span, _, step_text = part.partition("/")
        if step_text and not (step_text.isdigit() and int(step_text) >= 1):
            raise CronError(f"{_FIELD_NAMES[index]}: step '{step_text}' is not a whole number >= 1")
        step = int(step_text) if step_text else 1
        if span == "*":
            first, last = low, high
        elif "-" in span:
            first, last = (number(t) for t in span.split("-", 1))
            if first > last:
                raise CronError(f"{_FIELD_NAMES[index]}: range '{span}' runs backwards")
        else:
            first = number(span)
            last = high if step_text else first
        values.update(range(first, last + 1, step))
    if index == 4 and 7 in values:
        values = (values - {7}) | {0}
    return frozenset(values), text == "*"


class Cron:
    """A 5-field cron expression (see the module docs)."""

    def __init__(self, expression: str):
        if not isinstance(expression, str):
            raise CronError("A cron expression is a string")
        fields = expression.split()
        if len(fields) != 5:
            raise CronError(
                f"'{expression}' has {len(fields)} fields, not 5 "
                "(minute hour day-of-month month day-of-week)"
            )
        self.expression = " ".join(fields)
        parsed = [_field(text, i) for i, text in enumerate(fields)]
        (self.minutes, _), (self.hours, _), (self.days, any_day), (self.months, _) = parsed[:4]
        self.weekdays, any_weekday = parsed[4]
        self._any_day, self._any_weekday = any_day, any_weekday

    def _day_matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        in_month = day.day in self.days
        in_week = (day.isoweekday() % 7) in self.weekdays
        if self._any_day or self._any_weekday:
            return in_month and in_week
        return in_month or in_week

    def next_after(self, after: datetime, timezone: ZoneInfo) -> Optional[datetime]:
        """The first time (UTC) after ``after`` (aware) the expression matches in ``timezone``.

        None if it never does (e.g. ``0 0 30 2 *``).
        """
        after = after.astimezone(UTC)
        start = after.astimezone(timezone).replace(tzinfo=None, second=0, microsecond=0)
        hours, minutes = sorted(self.hours), sorted(self.minutes)
        day = start.date()
        for _ in range(366 * _SEARCH_YEARS):
            if self._day_matches(day):
                for hour in hours:
                    for minute in minutes:
                        wall = datetime.combine(day, time(hour, minute))
                        if wall < start:
                            continue
                        local = wall.replace(tzinfo=timezone)
                        moment = local.astimezone(UTC)
                        if moment.astimezone(timezone).replace(tzinfo=None) != wall:
                            continue  # skipped by a daylight-saving change
                        if moment > after:
                            return moment
            day += timedelta(days=1)
        return None


def min_interval_seconds(
    cron: Cron, timezone: ZoneInfo, after: datetime, samples: int = 500
) -> Optional[float]:
    """The shortest time between two of the next ``samples`` runs (None: fewer than two)."""
    moments: List[datetime] = []
    moment: Optional[datetime] = after
    while moment is not None and len(moments) < samples:
        moment = cron.next_after(moment, timezone)
        if moment is not None:
            moments.append(moment)
        if len(moments) >= 2 and moments[-1] - moments[0] > timedelta(days=400):
            break
    gaps = [(b - a).total_seconds() for a, b in itertools.pairwise(moments)]
    return min(gaps) if gaps else None


def local_timezone() -> str:
    """The IANA name of this machine's time zone (``TZ``, then /etc/localtime), else ``UTC``."""
    candidates = [os.environ.get("TZ", "").removeprefix(":")]
    try:
        candidates.append(os.path.realpath("/etc/localtime").split("zoneinfo/", 1)[1])
    except (IndexError, OSError):
        pass
    for name in candidates:
        if name and _zone(name) is not None:
            return name
    return "UTC"


def _zone(name: str) -> Optional[ZoneInfo]:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return None


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: Optional[datetime]) -> Optional[str]:
    return moment.isoformat() if moment is not None else None


class ScheduleWaits(Exception):
    """A due run can't start yet; the message says what it waits for."""


class ScheduleStore:
    """The schedules in a store (see the module docs)."""

    def __init__(self, store: NoSQLEngine, collection: str = SCHEDULES_COLLECTION):
        self.store = store
        self.collection = collection

    def create(
        self,
        workflow_file: str,
        cron: str,
        *,
        workflow_id: Optional[str] = None,
        timezone: Optional[str] = None,
        input: Optional[Dict[str, Any]] = None,
        overlap: str = "skip",
        enabled: bool = True,
        catch_up: bool = False,
        now: Optional[datetime] = None,
    ) -> Schedule:
        """Add a schedule; ``timezone`` defaults to :func:`local_timezone`. ``catch_up``:
        start a run that was missed while no scheduler ran.

        Raises:
            ScheduleError: A field is not valid (cron, time zone, overlap, ...)
        """
        moment = now or _now()
        schedule = {
            "schedule_id": str(uuid.uuid4()),
            "workflow_file": workflow_file,
            "workflow_id": workflow_id,
            "cron": cron,
            "timezone": timezone or local_timezone(),
            "input": {} if input is None else input,
            "overlap": overlap,
            "enabled": enabled,
            "created_at": moment.isoformat(),
            "updated_at": moment.isoformat(),
            "last_run_at": None,
            "last_run_id": None,
            "last_outcome": None,
            "last_error": None,
            **({"catch_up": True} if catch_up else {}),
        }
        schedule.update(self._checked(schedule, moment))
        with self.store.transaction():
            self.store.insert(self.collection, schedule)
        return Schedule.model_validate(schedule)

    def get(self, schedule_id: str) -> Optional[Schedule]:
        found = self._get(schedule_id)
        return Schedule.model_validate(found) if found else None

    def list(self) -> List[Schedule]:
        """Every schedule, by workflow file and creation time."""
        found = [Schedule.model_validate(_public(s)) for s in self.store.find(self.collection, {})]
        return sorted(found, key=lambda s: (s.workflow_file, s.created_at or ""))

    def _get(self, schedule_id: str) -> Optional[Dict[str, Any]]:
        found = self.store.find_one(self.collection, {"schedule_id": schedule_id})
        return _public(found) if found else None

    def update(
        self, schedule_id: str, changes: Dict[str, Any], now: Optional[datetime] = None
    ) -> Schedule:
        """Change a schedule's ``cron``, ``timezone``, ``input``, ``overlap``, ``enabled``,
        ``workflow_file`` or ``workflow_id``; its next run is worked out again.

        Raises:
            ScheduleNotFound: No such schedule
            ScheduleError: A field is unknown or not valid
        """
        editable = {"workflow_file", "workflow_id", "cron", "timezone", "input", "overlap"}
        unknown = set(changes) - editable - {"enabled"}
        if unknown:
            raise ScheduleError(f"Can't change {', '.join(sorted(unknown))}")
        moment = now or _now()
        with self.store.transaction():
            schedule = self._get(schedule_id)
            if schedule is None:
                raise ScheduleNotFound(schedule_id)
            if schedule.get("last_outcome") == WAITING:  # due anew
                schedule.update(last_outcome=None, last_error=None)
            schedule.update(changes, updated_at=moment.isoformat())
            schedule.update(self._checked(schedule, moment))
            self.store.update(self.collection, {"schedule_id": schedule_id}, schedule)
        return Schedule.model_validate(schedule)

    def delete(self, schedule_id: str) -> bool:
        return self.store.delete(self.collection, {"schedule_id": schedule_id}) > 0

    def record(self, schedule_id: str, values: Dict[str, Any]) -> None:
        """Store what the scheduler did (``next_run_at``, ``last_*``); no checks."""
        self.store.update(self.collection, {"schedule_id": schedule_id}, values)

    @staticmethod
    def _checked(schedule: Dict[str, Any], now: datetime) -> Dict[str, Any]:
        """The schedule's ``next_run_at``, after checking its fields."""
        if not isinstance(schedule.get("workflow_file"), str) or not schedule["workflow_file"]:
            raise ScheduleError("workflow_file: a workflow file is required")
        if not isinstance(schedule.get("input"), dict):
            raise ScheduleError("input: must be a JSON object")
        if schedule.get("overlap") not in OVERLAP_POLICIES:
            raise ScheduleError(f"overlap: one of {', '.join(OVERLAP_POLICIES)}")
        if not isinstance(schedule.get("enabled"), bool):
            raise ScheduleError("enabled: true or false")
        zone = _zone(schedule["timezone"]) if isinstance(schedule.get("timezone"), str) else None
        if zone is None or schedule["timezone"] not in available_timezones():
            raise ScheduleError(f"timezone: '{schedule.get('timezone')}' is not an IANA time zone")
        try:
            cron = Cron(schedule.get("cron"))  # type: ignore[arg-type]
        except CronError as e:
            raise ScheduleError(f"cron: {e}") from e
        next_run = cron.next_after(now, zone)
        if next_run is None:
            raise ScheduleError(f"cron: '{cron.expression}' never comes due")
        return {
            "cron": cron.expression,
            "next_run_at": _iso(next_run) if schedule["enabled"] else None,
        }


def _public(document: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in document.items() if not k.startswith("_")}


#: Starts a run of a schedule and returns its run ID; raises if it can't start
Launch = Callable[[Schedule], str]


class Scheduler:
    """Fires due schedules: :meth:`tick` once, or :meth:`start` a thread that ticks.

    Args:
        schedules: The schedule store
        launch: Starts a run of a schedule, returns its run ID (raises: not started)
        is_active: Whether a run (by ID) is still running or waiting
        interval_seconds: How often the thread ticks
        name: This scheduler's lease holder name (default: unique per instance)
        lease_seconds: How long leadership lasts without a tick (default:
            three intervals, at least 30 seconds)
        maintenance: Called by the leader on a tick at most every
            ``maintenance_seconds`` (e.g. event log retention); errors are logged
    """

    def __init__(
        self,
        schedules: ScheduleStore,
        launch: Launch,
        is_active: Callable[[str], bool],
        interval_seconds: float = 15,
        name: Optional[str] = None,
        lease_seconds: Optional[float] = None,
        maintenance: Optional[Callable[[], Any]] = None,
        maintenance_seconds: float = 3600,
        context: Optional[Context] = None,
    ):
        #: The context variables of its thread (default: none)
        self.context = context or Context()
        self.schedules = schedules
        self.launch = launch
        self.is_active = is_active
        self.interval_seconds = interval_seconds
        self.lease = Lease(
            schedules.store,
            LEASE_NAME,
            name or default_holder("scheduler"),
            lease_seconds or max(3 * interval_seconds, 30.0),
        )
        self.maintenance = maintenance
        self.maintenance_seconds = maintenance_seconds
        self._maintained: Optional[float] = None  # monotonic() of the last maintenance
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def skip_missed(self, now: Optional[datetime] = None) -> None:
        """Move every enabled schedule without ``catch_up`` on to its next due time after
        ``now``."""
        moment = now or _now()
        with self.schedules.store.transaction():
            for schedule in self.schedules.list():
                if schedule.enabled and not schedule.catch_up:
                    self.schedules.record(schedule.schedule_id, self._next(schedule, moment))

    def tick(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Fire the enabled schedules due at ``now``; returns what each one did.

        Does nothing (returns ``[]``) unless this scheduler holds the lease.
        """
        moment = now or _now()
        fired: List[Dict[str, Any]] = []
        if not self.lease.acquire():
            return fired
        self.schedules.store.refresh()  # see schedules other processes changed
        for schedule in self.schedules.list():
            due = schedule.next_run_at
            if not schedule.enabled or due is None or datetime.fromisoformat(due) > moment:
                continue
            outcome: Dict[str, Any] = {"last_run_at": moment.isoformat(), "last_error": None}
            previous = schedule.last_run_id
            try:
                # Launch and record under the fencing token, in one transaction: a
                # leader that lost the lease (e.g. stalled) starts nothing
                with self.lease.fenced():
                    if schedule.overlap == "skip" and previous and self.is_active(previous):
                        outcome["last_outcome"] = "skipped"
                        outcome["last_error"] = f"The previous run {previous} was still active"
                    else:
                        try:
                            run_id = self.launch(schedule)
                            outcome.update(last_outcome="started", last_run_id=run_id)
                        except ScheduleWaits as e:  # stays due; stored once
                            waits = {"last_outcome": WAITING, "last_error": str(e)}
                            if (schedule.last_outcome, schedule.last_error) != (WAITING, str(e)):
                                self.schedules.record(schedule.schedule_id, waits)
                                fired.append({"schedule_id": schedule.schedule_id, **waits})
                            continue
                        except Exception as e:  # recorded on the schedule, shown in the studio
                            outcome.update(last_outcome="failed", last_error=str(e))
                    outcome.update(self._next(schedule, moment))
                    self.schedules.record(schedule.schedule_id, outcome)
            except LeaseLost:  # no longer the leader: no maintenance either
                return fired
            fired.append({"schedule_id": schedule.schedule_id, **outcome})
        self._maintain()
        return fired

    def _maintain(self) -> None:
        now = monotonic()
        if self.maintenance is None or (
            self._maintained is not None and now - self._maintained < self.maintenance_seconds
        ):
            return
        self._maintained = now
        try:
            self.maintenance()
        except Exception:  # retried after maintenance_seconds
            logger.exception("Scheduler maintenance failed")

    @staticmethod
    def _next(schedule: Schedule, now: datetime) -> Dict[str, Any]:
        next_run = Cron(schedule.cron).next_after(now, ZoneInfo(schedule.timezone))
        return {"next_run_at": _iso(next_run)}

    def start(self) -> None:
        """Skip missed runs (if leading), then tick in a daemon thread until :meth:`stop`."""
        if self.lease.acquire():
            self.skip_missed()
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(self.interval_seconds):
                try:
                    self.tick()
                except Exception:  # keep scheduling; the next tick tries again
                    logger.exception("Scheduler tick failed")

        self._thread = threading.Thread(
            target=self.context.run, args=(loop,), name="workflow-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """End the thread and release the lease, so another scheduler takes over."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        self.lease.release()

"""Schedule use cases: list, read, create, change, delete and check schedules.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~agent_framework.application.context.AppContext` first and returns
a model of :mod:`.models`; failures raise :mod:`~agent_framework.application.errors`.

A schedule is saved only if its workflow passes the run preflight and, unless it
allows overlapping runs, it doesn't run more often than its runs take (p95). The
app's :class:`~agent_framework.core.schedules.Scheduler` starts due schedules'
runs through :func:`launch_scheduled` and asks :func:`run_active` about them.
"""

import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, List, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..core.analytics import workflow_analytics
from ..core.schedules import (
    Cron,
    CronError,
    ScheduleError,
    ScheduleStore,
    local_timezone,
    min_interval_seconds,
)
from ..core.status_logger import QUEUED, RUNNING, SUSPENDED, WorkflowStatusLogger
from . import runs
from .errors import BadRequest, Invalid, NotFound
from .models import Deleted, SavedSchedule, Schedule, ScheduleCheck, ScheduleList, dump

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

#: Tag of the runs a schedule started
SCHEDULED_TAG = "scheduled"
#: The fields a create or update may send
EDITABLE = ("workflow_file", "cron", "timezone", "input", "overlap", "enabled")


def list_schedules(ctx: "AppContext") -> ScheduleList:
    """Every schedule, and the time zone new ones default to."""
    with ctx.status() as logger:
        found = ScheduleStore(logger.store).list()
    return ScheduleList(schedules=found, timezone=local_timezone())


def get_schedule(ctx: "AppContext", schedule_id: str) -> Schedule:
    """One schedule (``NotFound`` if there is none)."""
    with ctx.status() as logger:
        found = ScheduleStore(logger.store).get(schedule_id)
    if found is None:
        raise NotFound("No such schedule")
    return found


def check_schedule(ctx: "AppContext", file: str, cron: Any, timezone: Any) -> ScheduleCheck:
    """How often a schedule of ``file`` would run, against the p95 duration of its runs.

    ``interval_seconds``: the shortest time between two runs (None: invalid
    cron or time zone, or fewer than two runs); ``p95_seconds``: the p95
    duration of the workflow's last counted runs (None: too few);
    ``too_often``: the first is shorter than the second.
    """
    entry = ctx.workflow_files().get(file) or {}
    workflow_id = (entry.get("definition") or {}).get("workflow_id")
    p95 = None
    if isinstance(workflow_id, str):
        with ctx.status() as logger:
            kpis = workflow_analytics(logger, workflow_id, **ctx.analytics_options())
        p95_ms = kpis["workflow"]["duration_ms"]["p95"]
        p95 = p95_ms / 1000 if p95_ms is not None else None
    try:
        zone = ZoneInfo(timezone or local_timezone())
        interval = min_interval_seconds(Cron(cron), zone, datetime.now(UTC))
    except (CronError, ValueError, ZoneInfoNotFoundError):
        interval = None
    too_often = interval is not None and p95 is not None and interval < p95
    return ScheduleCheck(interval_seconds=interval, p95_seconds=p95, too_often=too_often)


def create_schedule(ctx: "AppContext", document: Any) -> SavedSchedule:
    """Create a schedule from ``document`` (see :func:`update_schedule`)."""
    return _save(ctx, document, None)


def update_schedule(ctx: "AppContext", schedule_id: str, document: Any) -> SavedSchedule:
    """Change some of a schedule's :data:`EDITABLE` fields, after checking it can run.

    Returns the saved schedule plus its ``check`` (:func:`check_schedule`).
    Raises ``BadRequest`` (not an object of editable fields), ``NotFound`` (no
    schedule, or the workflow isn't listed) and ``Invalid`` (missing fields,
    preflight failure, invalid cron or time zone, or it runs more often than
    its runs take; then ``details`` holds the ``check``).
    """
    return _save(ctx, document, schedule_id)


def _save(ctx: "AppContext", document: Any, schedule_id: Optional[str]) -> SavedSchedule:
    if not isinstance(document, dict) or set(document) - set(EDITABLE):
        raise BadRequest(f"Send a JSON object with some of: {', '.join(EDITABLE)}")
    store = ctx.run_store()
    with store.transaction():
        store.refresh()
        schedules = ScheduleStore(store)
        current = schedules.get(schedule_id) if schedule_id else None
        if schedule_id and current is None:
            raise NotFound(f"No schedule '{schedule_id}'")
        stored = dump(current) if current else {}
        merged = {"input": {}, "overlap": "skip", "timezone": None, **stored, **document}
        if not isinstance(merged.get("workflow_file"), str) or not isinstance(
            merged["input"], dict
        ):
            raise Invalid("workflow_file (a workflow file) and input (an object) are required")
        entry = runs.checked_workflow(
            ctx, merged["workflow_file"], merged["input"], runs.engine(ctx, True)
        )
        check = check_schedule(ctx, merged["workflow_file"], merged.get("cron"), merged["timezone"])
        if check.too_often and merged["overlap"] != "allow":
            raise Invalid(
                f"Runs every {check.interval_seconds:g}s, but its runs take "
                f"up to {check.p95_seconds:g}s (p95): choose a longer interval, "
                "or allow overlapping runs",
                details={"check": dump(check)},
            )
        fields = {k: merged[k] for k in EDITABLE if k in merged}
        fields["workflow_id"] = entry["definition"]["workflow_id"]
        try:
            if schedule_id:
                saved = schedules.update(schedule_id, fields)
            else:
                saved = schedules.create(**fields)
        except ScheduleError as e:
            raise Invalid(str(e)) from e
    if schedule_id:
        logger.info("Schedule of %s changed: %s", saved.workflow_file, ", ".join(document))
    else:
        logger.info("Schedule of %s created: %s", saved.workflow_file, saved.cron)
    return SavedSchedule.model_validate({**dump(saved), "check": check})


def delete_schedule(ctx: "AppContext", schedule_id: str) -> Deleted:
    """Delete a schedule (``NotFound`` if there is none)."""
    store = ctx.run_store()
    with store.transaction():
        store.refresh()
        schedules = ScheduleStore(store)
        schedule = schedules.get(schedule_id)
        deleted = schedules.delete(schedule_id)
    if schedule is None or not deleted:
        raise NotFound("No such schedule")
    logger.info("Schedule of %s deleted: %s", schedule.workflow_file, schedule.cron)
    return Deleted(deleted=True)


def launch_scheduled(ctx: "AppContext", schedule: Schedule) -> str:
    """Queue a due schedule's run (tagged :data:`SCHEDULED_TAG`); its run ID.

    Called inside the scheduler's fenced store transaction, so it doesn't wait
    for a worker to start the run.
    """
    tags: List[str] = [SCHEDULED_TAG]
    return runs.start_run(ctx, schedule.workflow_file, schedule.input, False, tags, wait=False)


def run_active(ctx: "AppContext", run_id: str) -> bool:
    """Whether a run is still queued, running or suspended (for a schedule's overlap)."""
    run = WorkflowStatusLogger(store=ctx.run_store()).get_run(run_id, include_nodes=False)
    return run is not None and run.status in (QUEUED, RUNNING, SUSPENDED)

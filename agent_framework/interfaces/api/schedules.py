"""Schedules: cron-started runs."""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ...application import schedules as schedules_uc
from ...application.models import (
    Deleted,
    SavedSchedule,
    Schedule,
    ScheduleCheck,
    ScheduleList,
    ScheduleRequest,
)
from .base import Ctx, body, json_body, returns

router = APIRouter(prefix="/api", tags=["schedules"])


@router.get("/schedules", **returns(ScheduleList))
async def list_schedules(ctx: Ctx) -> Dict[str, Any]:
    """Every schedule, and the time zone new ones default to."""
    return await run_in_threadpool(schedules_uc.list_schedules, ctx)


@router.post(
    "/schedules",
    **returns(SavedSchedule, 201),
    status_code=201,
    openapi_extra=body(ScheduleRequest),
)
async def create_schedule(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Create a schedule (its workflow must be listed and its input pass preflight)."""
    document = await json_body(request)
    return await run_in_threadpool(schedules_uc.create_schedule, ctx, document)


@router.get("/schedules/check", **returns(ScheduleCheck))
async def check_schedule(
    ctx: Ctx, file: str = "", cron: str = "", timezone: Optional[str] = None
) -> Dict[str, Any]:
    """The interval check (``interval_seconds``, ``p95_seconds``, ``too_often``)."""
    return await run_in_threadpool(schedules_uc.check_schedule, ctx, file, cron, timezone)


@router.get("/schedules/{schedule_id}", **returns(Schedule))
async def get_schedule(schedule_id: str, ctx: Ctx) -> Dict[str, Any]:
    """One schedule."""
    return await run_in_threadpool(schedules_uc.get_schedule, ctx, schedule_id)


@router.put(
    "/schedules/{schedule_id}", **returns(SavedSchedule), openapi_extra=body(ScheduleRequest)
)
async def update_schedule(schedule_id: str, request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Change any of a schedule's fields."""
    document = await json_body(request)
    return await run_in_threadpool(schedules_uc.update_schedule, ctx, schedule_id, document)


@router.delete("/schedules/{schedule_id}", **returns(Deleted))
async def delete_schedule(schedule_id: str, ctx: Ctx) -> Dict[str, Any]:
    """Delete a schedule."""
    return await run_in_threadpool(schedules_uc.delete_schedule, ctx, schedule_id)

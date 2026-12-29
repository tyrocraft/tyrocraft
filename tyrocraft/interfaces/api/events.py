"""Server-Sent Events: the store's event log (run, node and escalation changes) as streams.

Each event is sent as ``id: <seq>``, ``event: <kind>`` and ``data: <event JSON>``.
A client resumes where it left off with the ``Last-Event-ID`` header (browsers'
``EventSource`` sends it when it reconnects) or ``?after=<seq>``. A stream ends
after ``STREAM_SECONDS`` (``EventSource`` reconnects by itself) or when the server
stops, and a run's stream once the run and its chained build (if any) have finished.
"""

import asyncio
import json
import time
from contextlib import nullcontext
from typing import Any, AsyncIterator, Dict, Optional, Union

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from ...application import events as events_uc
from ...application.errors import ApplicationError
from ...application.models import EventPage, RunEventPage
from ...application.roles import Caller, acting_as
from ...core.records import Event, dump
from ..guard import CALLER
from .base import Ctx, returns, sender

router = APIRouter(prefix="/api", tags=["events"])

#: How often a stream looks for new events, and how long it stays open
POLL_SECONDS = 0.5
STREAM_SECONDS = 30.0
#: How often an open stream asks whether its reader may still read
RECHECK_SECONDS = 5.0
#: How long the browser waits before it reconnects (ms)
RETRY_MS = 1000

_STREAM: Dict[Union[int, str], Dict[str, Any]] = {
    "200": {"content": {"text/event-stream": {}}, "description": "An event stream"}
}


def _cursor(request: Request, after: Optional[str]) -> Optional[int]:
    value = request.headers.get("last-event-id") or after
    return int(value) if value and value.isdigit() else None


def _sse(event: Event) -> str:
    return f"id: {event.seq}\nevent: {event.kind}\ndata: {json.dumps(dump(event))}\n\n"


def _response(stream: AsyncIterator[str]) -> StreamingResponse:
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(stream, media_type="text/event-stream", headers=headers)


async def _stream(
    request: Request, ctx: Ctx, after: int, run_id: Optional[str], finished: bool
) -> AsyncIterator[str]:
    """Events after ``after`` as they come; ends once ``run_id`` has finished
    (:func:`~tyrocraft.application.events.run_finished`, its chained build
    included), after its last events. ``finished`` was read before any event."""
    yield f"retry: {RETRY_MS}\n\n"
    deadline = time.monotonic() + STREAM_SECONDS
    person: Optional[Caller] = request.scope.get(CALLER)
    allowed_until = time.monotonic() + RECHECK_SECONDS
    check = False  # the run may have finished: ask before the next read
    while True:
        if time.monotonic() >= allowed_until:
            try:
                person = await run_in_threadpool(sender, request)
            except ApplicationError:
                return  # the client asks again, and learns why
            allowed_until = time.monotonic() + RECHECK_SECONDS
        if check and run_id:
            finished = await run_in_threadpool(events_uc.run_finished, ctx, run_id)
            check = False
        with acting_as(person) if person else nullcontext():  # with the role they have now
            found = await run_in_threadpool(events_uc.list_events, ctx, after, run_id)
        for event in found:
            yield _sse(event)
            after = event.seq
            kind, status = event.kind, event.status
            if run_id and (kind == "build" or (kind == "run" and status in events_uc.FINISHED)):
                check = True
                check = True
        if finished or request.app.state.stopping or time.monotonic() >= deadline:
            return
        if await request.is_disconnected():
            return
        if not check:
            await asyncio.sleep(POLL_SECONDS)


@router.get("/events", responses=_STREAM)
async def all_events(request: Request, ctx: Ctx, after: Optional[str] = None) -> StreamingResponse:
    """Every run, node and escalation change from now on (or after the cursor)."""
    cursor = _cursor(request, after)
    if cursor is None:
        cursor = await run_in_threadpool(events_uc.latest_event, ctx)
    return _response(_stream(request, ctx, cursor, None, False))


@router.get("/event-log", **returns(EventPage))
async def event_log(
    ctx: Ctx, after: Optional[str] = None, limit: Optional[str] = None
) -> EventPage:
    """Every run's events after ``after`` (default 0), oldest first, at most ``limit``."""
    count = int(limit) if limit and limit.isdigit() else events_uc.EVENTS_LIMIT
    return await run_in_threadpool(events_uc.events, ctx, _int(after), count)


@router.get("/runs/{run_id}/event-log", **returns(RunEventPage))
async def run_event_log(run_id: str, ctx: Ctx, after: Optional[str] = None) -> RunEventPage:
    """The run's events after ``after`` (default 0), and whether it has finished."""
    return await run_in_threadpool(events_uc.run_events, ctx, run_id, _int(after))


def _int(value: Optional[str]) -> int:
    return int(value) if value and value.isdigit() else 0


@router.get("/runs/{run_id}/events", responses=_STREAM)
async def run_events(
    run_id: str, request: Request, ctx: Ctx, after: Optional[str] = None
) -> StreamingResponse:
    """The run's changes from its start (or after the cursor) until it has finished."""
    finished = await run_in_threadpool(events_uc.run_finished, ctx, run_id)
    cursor = _cursor(request, after) or 0
    return _response(_stream(request, ctx, cursor, run_id, finished))

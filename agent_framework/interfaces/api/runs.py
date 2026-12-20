"""Runs and builds: list, read, start, cancel."""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from ...application import runs as runs_uc
from ...application.errors import BadRequest
from ...application.models import (
    CancelRequest,
    NodeRun,
    Run,
    RunAccepted,
    RunCancelled,
    RunList,
    StartBuildRequest,
    StartRunRequest,
)
from .base import Ctx, body, json_body, returns

router = APIRouter(prefix="/api", tags=["runs"])


@router.get("/runs", **returns(RunList))
async def list_runs(
    ctx: Ctx,
    workflow_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[str] = None,
) -> Dict[str, Any]:
    """Runs, most recent first, and the workflow IDs of all runs (for filters)."""
    return await run_in_threadpool(
        runs_uc.list_runs,
        ctx,
        workflow_id=workflow_id or None,
        status=status or None,
        limit=int(limit) if limit and limit.isdigit() else None,
    )


@router.post(
    "/runs", status_code=202, response_model=RunAccepted, openapi_extra=body(StartRunRequest)
)
async def start_run(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Start a run of a listed workflow file in the background."""
    try:
        start = StartRunRequest.model_validate(await json_body(request))
    except ValidationError:
        raise BadRequest(
            'Send {"file": "<workflow file>", "input": {...}, "dry_run": false}'
        ) from None
    run_id = await run_in_threadpool(runs_uc.start_run, ctx, start.file, start.input, start.dry_run)
    return {"run_id": run_id}


@router.post(
    "/builds", status_code=202, response_model=RunAccepted, openapi_extra=body(StartBuildRequest)
)
async def start_build(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Build a workflow from a clarified task, as a recorded run of the workflow builder."""
    try:
        build = StartBuildRequest.model_validate(await json_body(request))
    except ValidationError:
        raise BadRequest('Send {"task": {<task clarifier output>}, "dry_run": false}') from None
    run_id = await run_in_threadpool(runs_uc.start_build, ctx, build.task, build.dry_run)
    return {"run_id": run_id}


@router.get("/runs/{run_id}", **returns(Run))
async def get_run(run_id: str, ctx: Ctx) -> Dict[str, Any]:
    """One run with its nodes, tool calls, build, escalations, payloads and graph."""
    return await run_in_threadpool(runs_uc.get_run, ctx, run_id)


@router.get("/runs/{run_id}/nodes/{node_run_id}", **returns(NodeRun))
async def get_node_run(run_id: str, node_run_id: str, ctx: Ctx) -> Dict[str, Any]:
    """One node execution of the run with its payloads, tool calls and lessons."""
    return await run_in_threadpool(runs_uc.get_node_run, ctx, run_id, node_run_id)


@router.post(
    "/runs/{run_id}/cancel",
    **returns(RunCancelled, 202),
    status_code=202,
    openapi_extra=body(CancelRequest),
)
async def cancel_run(run_id: str, request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Cancel a running or suspended run and its open escalations."""
    document = await json_body(request)
    responder = document.get("responder") if isinstance(document, dict) else None
    return await run_in_threadpool(runs_uc.cancel_run, ctx, run_id, responder)

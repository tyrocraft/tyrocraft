"""Runs and builds: list, read, start, cancel."""

from typing import Optional

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ...application import bpmn as bpmn_uc
from ...application import runs as runs_uc
from ...application.errors import BadRequest, Invalid
from ...application.models import (
    BpmnContent,
    BuildBpmnRequest,
    CancelRequest,
    NodeRun,
    ReadBpmnRequest,
    ResumePlan,
    ResumeRequest,
    Run,
    RunAccepted,
    RunCancelled,
    RunList,
    RunResumed,
    StartBuildRequest,
    StartRunRequest,
)
from .base import Ctx, body, request_model, returns

router = APIRouter(prefix="/api", tags=["runs"])


@router.get("/runs", **returns(RunList))
async def list_runs(
    ctx: Ctx,
    workflow_id: Optional[str] = None,
    status: Optional[str] = None,
    limit: Optional[str] = None,
    route: bool = False,
    finished_after: Optional[str] = None,
    overview: bool = False,
) -> RunList:
    """Runs, most recent first, and the workflow IDs of all runs (for filters);
    ``route``: each run with the nodes it ran, as its graph shows them; ``finished_after``:
    only runs that ended after this time (UTC, ISO 8601); ``overview``: with the numbers of
    runs by status and the figures of the last day, over all runs."""
    return await run_in_threadpool(
        runs_uc.list_runs,
        ctx,
        workflow_id=workflow_id or None,
        status=status or None,
        limit=int(limit) if limit and limit.isdigit() else None,
        route=route,
        finished_after=finished_after or None,
        overview=overview,
    )


@router.post("/runs", status_code=202, **returns(RunAccepted), openapi_extra=body(StartRunRequest))
async def start_run(request: Request, ctx: Ctx) -> RunAccepted:
    """Start a run of a listed workflow file, or a dry run of an unsaved definition, in the background."""
    refused = BadRequest(
        'Send {"file": "<workflow file>", "input": {...}, "dry_run": false}, '
        'or {"definition": {...}, "input": {...}, "dry_run": true}'
    )
    start = await request_model(request, StartRunRequest, refused)
    if start.file is not None and start.definition is None:
        run_id = await run_in_threadpool(
            runs_uc.start_run, ctx, start.file, start.input, start.dry_run
        )
    elif start.definition is not None and start.file is None:
        if not start.dry_run:
            raise BadRequest("An unsaved definition runs only as a dry run: save it to run it")
        run_id = await run_in_threadpool(
            runs_uc.start_draft_run, ctx, start.definition, start.input
        )
    else:
        raise refused
    return RunAccepted(run_id=run_id)


@router.post(
    "/builds", status_code=202, **returns(RunAccepted), openapi_extra=body(StartBuildRequest)
)
async def start_build(request: Request, ctx: Ctx) -> RunAccepted:
    """Build a workflow from a clarified task, as a recorded run of the workflow builder."""
    build = await request_model(
        request,
        StartBuildRequest,
        BadRequest('Send {"task": {<task clarifier output>}, "dry_run": false}'),
    )
    run_id = await run_in_threadpool(
        runs_uc.start_build, ctx, build.task, build.dry_run, None, build.without_model
    )
    return RunAccepted(run_id=run_id)


@router.post("/bpmn", **returns(BpmnContent), openapi_extra=body(ReadBpmnRequest))
async def read_bpmn(request: Request, ctx: Ctx) -> BpmnContent:
    """What a workflow built from a BPMN file will have and what it will lack."""
    file = await request_model(request, ReadBpmnRequest)
    return await run_in_threadpool(bpmn_uc.read_bpmn, ctx, file.xml, file.calls)


@router.post(
    "/bpmn/builds", status_code=202, **returns(RunAccepted), openapi_extra=body(BuildBpmnRequest)
)
async def build_bpmn(request: Request, ctx: Ctx) -> RunAccepted:
    """Build a workflow from a BPMN file, as a recorded run of the workflow builder."""
    build = await request_model(request, BuildBpmnRequest)
    run_id = await run_in_threadpool(
        bpmn_uc.build_bpmn,
        ctx,
        build.xml,
        build.leave_out,
        build.clarify,
        build.dry_run,
        build.without_model,
        build.calls,
    )
    return RunAccepted(run_id=run_id)


@router.get("/runs/{run_id}", **returns(Run))
async def get_run(run_id: str, ctx: Ctx) -> Run:
    """One run with its nodes, tool calls, build, escalations, payloads and graph."""
    return await run_in_threadpool(runs_uc.get_run, ctx, run_id)


@router.get("/runs/{run_id}/nodes/{node_run_id}", **returns(NodeRun))
async def get_node_run(run_id: str, node_run_id: str, ctx: Ctx) -> NodeRun:
    """One node execution of the run with its payloads, tool calls and lessons."""
    return await run_in_threadpool(runs_uc.get_node_run, ctx, run_id, node_run_id)


@router.get("/runs/{run_id}/resume", **returns(ResumePlan))
async def resume_plan(
    run_id: str, ctx: Ctx, file: Optional[str] = None, from_node: Optional[str] = None
) -> ResumePlan:
    """What resuming the run would reuse and run again (with ``file``: with that workflow
    file; ``from_node``: from that earlier node)."""
    return await run_in_threadpool(
        runs_uc.resume_plan, ctx, run_id, file or None, from_node or None
    )


@router.post(
    "/runs/{run_id}/resume",
    status_code=202,
    **returns(RunResumed),
    openapi_extra=body(ResumeRequest),
)
async def resume_run(run_id: str, request: Request, ctx: Ctx) -> RunResumed:
    """Resume a failed, cancelled or abandoned run from its last finished nodes, or an
    earlier one, as a new run."""
    resume = await request_model(request, ResumeRequest)
    return await run_in_threadpool(runs_uc.resume_run, ctx, run_id, resume.file, resume.from_node)


@router.post(
    "/runs/{run_id}/cancel",
    **returns(RunCancelled),
    status_code=202,
    openapi_extra=body(CancelRequest),
)
async def cancel_run(run_id: str, request: Request, ctx: Ctx) -> RunCancelled:
    """Cancel a running or suspended run and its open escalations."""
    cancel = await request_model(request, CancelRequest, Invalid("A responder name is required"))
    return await run_in_threadpool(runs_uc.cancel_run, ctx, run_id, cancel.responder)

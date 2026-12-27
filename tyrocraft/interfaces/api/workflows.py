"""Workflow definitions, schemas, validation and asset history."""

from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

from ...application import workflows as workflows_uc
from ...application.models import (
    AssetHistory,
    ExportMode,
    SavedWorkflow,
    SchemaDetail,
    SchemaList,
    WorkflowDescription,
    WorkflowDetail,
    WorkflowDocument,
    WorkflowList,
)
from .base import Ctx, body, raw_body, request_model, returns

router = APIRouter(prefix="/api", tags=["workflows"])


@router.get("/workflows", **returns(WorkflowList))
async def list_workflows(ctx: Ctx) -> WorkflowList:
    """Your workflow files, then the prebuilt ones, each with its validation result."""
    return await run_in_threadpool(workflows_uc.list_workflows, ctx)


@router.get("/assets/{kind}/history/{path:path}", **returns(AssetHistory))
async def asset_history(kind: str, path: str, ctx: Ctx) -> AssetHistory:
    """Every stored version of a workflow, schema or prompt, oldest first."""
    return await run_in_threadpool(workflows_uc.asset_history, ctx, kind, path)


@router.get("/schemas", **returns(SchemaList))
async def list_schemas(ctx: Ctx) -> SchemaList:
    """Every schema the schema loader can load, yours first, and the directories."""
    return await run_in_threadpool(workflows_uc.list_schemas, ctx)


@router.get("/schemas/{name:path}", **returns(SchemaDetail))
async def get_schema(name: str, ctx: Ctx) -> SchemaDetail:
    """One schema, raw and resolved, and the workflow files that use it."""
    return await run_in_threadpool(workflows_uc.get_schema, ctx, name)


@router.post("/validate", **returns(WorkflowDescription), openapi_extra=body(WorkflowDocument))
async def validate_workflow(request: Request, ctx: Ctx) -> WorkflowDescription:
    """Validate a workflow definition, as ``/api/workflows/{file}`` shows one; stores nothing."""
    document = await request_model(request, WorkflowDocument)
    return await run_in_threadpool(workflows_uc.validate_workflow, ctx, document.root)


@router.get(
    "/workflows/{file:path}/export",
    response_class=Response,
    responses={
        200: {"content": {"application/json": {}, "application/xml": {}}},
        422: {"description": "Unresolvable"},
    },
)
async def export_workflow(file: str, ctx: Ctx, mode: ExportMode = "stored") -> Response:
    """Download a workflow file as stored, self-contained with its schemas and prompts inlined,
    or as a BPMN diagram with or without its configuration."""
    export = await run_in_threadpool(workflows_uc.export_workflow, ctx, file, mode)
    disposition = f"attachment; filename*=UTF-8''{quote(export.name)}"
    return Response(
        export.content.encode("utf-8"),
        media_type="application/xml" if mode.startswith("bpmn") else "application/json",
        headers={"Content-Disposition": disposition},
    )


@router.get("/workflows/{file:path}", **returns(WorkflowDetail))
async def get_workflow(file: str, ctx: Ctx) -> WorkflowDetail:
    """One workflow file with its definition, validation, graph, plan, prompts and schemas."""
    return await run_in_threadpool(workflows_uc.get_workflow, ctx, file)


@router.post(
    "/workflows/{file:path}",
    **returns(SavedWorkflow),
    status_code=201,
    openapi_extra=body(WorkflowDocument, "A valid workflow definition, saved as sent"),
)
async def save_workflow(
    file: str,
    request: Request,
    ctx: Ctx,
    replaces: Optional[str] = None,
    author: Optional[str] = None,
) -> SavedWorkflow:
    """Save a valid workflow: a new file, or a new revision in the store. ``replaces``: the
    ``content_version`` that it overwrites, refused (409) if there is another one by now."""
    # name problems before body problems
    await run_in_threadpool(workflows_uc.check_save_target, ctx, file)
    document = await raw_body(request)
    return await run_in_threadpool(
        workflows_uc.save_workflow, ctx, file, document, replaces, author
    )

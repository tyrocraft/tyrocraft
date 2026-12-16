"""Workflow definitions, schemas, validation and asset history."""

from typing import Any, Dict

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ...application import workflows as workflows_uc
from .base import Ctx, json_body, object_body, raw_body

router = APIRouter(prefix="/api", tags=["workflows"])


@router.get("/workflows")
async def list_workflows(ctx: Ctx) -> Dict[str, Any]:
    """Your workflow files, then the prebuilt ones, each with its validation result."""
    return await run_in_threadpool(workflows_uc.list_workflows, ctx)


@router.get("/assets/{kind}/history/{path:path}")
async def asset_history(kind: str, path: str, ctx: Ctx) -> Dict[str, Any]:
    """Every stored version of a workflow, schema or prompt, oldest first."""
    return await run_in_threadpool(workflows_uc.asset_history, ctx, kind, path)


@router.get("/schemas")
async def list_schemas(ctx: Ctx) -> Dict[str, Any]:
    """Every schema the schema loader can load, yours first, and the directories."""
    return await run_in_threadpool(workflows_uc.list_schemas, ctx)


@router.get("/schemas/{name:path}")
async def get_schema(name: str, ctx: Ctx) -> Dict[str, Any]:
    """One schema, raw and resolved, and the workflow files that use it."""
    return await run_in_threadpool(workflows_uc.get_schema, ctx, name)


@router.post("/validate", openapi_extra=object_body("A workflow definition"))
async def validate_workflow(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Validate a workflow definition, as ``/api/workflows/{file}`` shows one; stores nothing."""
    document = await json_body(request)
    return await run_in_threadpool(workflows_uc.validate_workflow, ctx, document)


@router.get("/workflows/{file:path}")
async def get_workflow(file: str, ctx: Ctx) -> Dict[str, Any]:
    """One workflow file with its definition, validation, graph, plan, prompts and schemas."""
    return await run_in_threadpool(workflows_uc.get_workflow, ctx, file)


@router.post(
    "/workflows/{file:path}",
    status_code=201,
    openapi_extra=object_body("A valid workflow definition, saved as sent"),
)
async def save_workflow(file: str, request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Save a valid workflow: a new file, or a new revision in the store."""
    # name problems before body problems
    await run_in_threadpool(workflows_uc.check_save_target, ctx, file)
    document = await raw_body(request)
    return await run_in_threadpool(workflows_uc.save_workflow, ctx, file, document)

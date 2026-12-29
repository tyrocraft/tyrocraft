"""Groups, and copying workflows between them."""

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool

from ...application import groups as groups_uc
from ...application.models import (
    CopyWorkflowRequest,
    Deleted,
    DeleteGroupRequest,
    Group,
    GroupList,
    GroupRequest,
    SavedWorkflow,
)
from .base import Ctx, body, request_model, returns

router = APIRouter(prefix="/api", tags=["groups"])


@router.get("/groups", **returns(GroupList))
async def list_groups(ctx: Ctx) -> GroupList:
    """The groups in which the caller has a role, and how many requests wait in each."""
    return await run_in_threadpool(groups_uc.list_groups, ctx)


@router.post("/groups", **returns(Group), status_code=201, openapi_extra=body(GroupRequest))
async def create_group(request: Request, ctx: Ctx) -> Group:
    """Make a group with a project of its own."""
    new = await request_model(request, GroupRequest)
    return await run_in_threadpool(groups_uc.create_group, ctx, new.name)


@router.put("/groups/{name}", **returns(Group), openapi_extra=body(GroupRequest))
async def rename_group(name: str, request: Request, ctx: Ctx) -> Group:
    """Give a group another name."""
    new = await request_model(request, GroupRequest)
    return await run_in_threadpool(groups_uc.rename_group, ctx, name, new.name)


@router.post("/groups/{name}/delete", **returns(Deleted), openapi_extra=body(DeleteGroupRequest))
async def delete_group(name: str, request: Request, ctx: Ctx) -> Deleted:
    """Stop the group's runs and delete all of its data."""
    asked = await request_model(request, DeleteGroupRequest)
    return await run_in_threadpool(groups_uc.delete_group, ctx, name, asked.confirm)


@router.post(
    "/workflow-copies",
    **returns(SavedWorkflow),
    status_code=201,
    openapi_extra=body(CopyWorkflowRequest),
)
async def copy_workflow(request: Request, ctx: Ctx) -> SavedWorkflow:
    """Copy a workflow to another group, with the schemas and prompts it refers to."""
    asked = await request_model(request, CopyWorkflowRequest)
    return await run_in_threadpool(
        groups_uc.copy_workflow, ctx, asked.file, asked.to_group, asked.name
    )

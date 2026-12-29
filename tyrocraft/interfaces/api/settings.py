"""Settings, the folder picker, and copying assets or the store."""

from typing import Optional, Type

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ...application import assets as assets_uc
from ...application import groups as groups_uc
from ...application import settings as settings_uc
from ...application.context import AppContext
from ...application.errors import Conflict
from ...application.models import (
    AssetsCopied,
    Browse,
    BuilderWorkflowList,
    CopyAssetsRequest,
    CopyStoreRequest,
    McpServerList,
    ModelList,
    SettingsDocument,
    SettingsExport,
    SettingsView,
    StoreCopied,
    ToolList,
)
from ...application.roles import confirm
from .base import Ctx, M, body, request_model, returns

router = APIRouter(prefix="/api", tags=["settings"])


@router.get("/settings", **returns(SettingsView))
async def get_settings(ctx: Ctx) -> SettingsView:
    """The settings, where each comes from, and whether they can be saved."""
    return await run_in_threadpool(settings_uc.get_settings, ctx)


@router.get("/models", **returns(ModelList))
async def list_models(
    ctx: Ctx, refresh: Optional[str] = Query(None, description="1: ask the server again")
) -> ModelList:
    """The models of the model registry and the base URL, for the Settings and Create pages."""
    return await run_in_threadpool(settings_uc.list_models, ctx, refresh == "1")


@router.get("/tools", **returns(ToolList))
async def list_tools(ctx: Ctx) -> ToolList:
    """The tools of the MCP servers, for fields that choose from the available tools."""
    return await run_in_threadpool(settings_uc.list_tools, ctx)


@router.get("/mcp-servers", **returns(McpServerList))
async def list_mcp_servers(ctx: Ctx) -> McpServerList:
    """The MCP servers with their tools and what is switched off, for the Settings page."""
    return await run_in_threadpool(settings_uc.list_mcp_servers, ctx)


@router.get("/builder-workflows", **returns(BuilderWorkflowList))
async def list_builder_workflows(ctx: Ctx) -> BuilderWorkflowList:
    """The workflows the workflow builder may use as steps, or why it can't, for the Settings page."""
    return await run_in_threadpool(settings_uc.list_builder_workflows, ctx)


@router.get("/browse", **returns(Browse))
async def browse(
    ctx: Ctx,
    path: Optional[str] = None,
    files: Optional[str] = Query(None, description="1: list files too"),
) -> Browse:
    """The folders (and, with ``files=1``, files) in ``path``, for the Settings page's picker."""
    return await run_in_threadpool(settings_uc.browse, ctx, path, files=files == "1")


@router.put("/settings", **returns(SettingsView), openapi_extra=body(SettingsDocument))
async def save_settings(
    request: Request,
    ctx: Ctx,
    send_key: Optional[str] = Query(
        None, description="1: send the API key to the new server of base_url"
    ),
    replaces: Optional[str] = Query(
        None, description="The version that the change is based on: 409 if it changed meanwhile"
    ),
) -> SettingsView:
    """PUT the whole settings object: checked, kept and applied at once.

    What an admin may not change needs a super admin, and with a session also a personal token in
    the header ``X-Confirm-Token`` (403 with ``confirm: true``)."""
    settings_uc.check_editable(ctx)
    document = await request_model(request, SettingsDocument)
    return await run_in_threadpool(
        settings_uc.save_settings, ctx, document.root, send_key == "1", replaces
    )


@router.get("/settings/export", **returns(SettingsExport))
async def export_settings(ctx: Ctx) -> SettingsExport:
    """The settings to take to another project."""
    return await run_in_threadpool(settings_uc.export_settings, ctx)


@router.post("/settings/import", **returns(SettingsView), openapi_extra=body(SettingsDocument))
async def import_settings(request: Request, ctx: Ctx) -> SettingsView:
    """Take over exported settings; those that are left out stay as they are."""
    document = await request_model(request, SettingsDocument)
    return await run_in_threadpool(settings_uc.import_settings, ctx, document.root)


async def _settings_request(request: Request, ctx: AppContext, model: Type[M]) -> M:
    """The JSON body as ``model``; 409 without a settings file (checked first)."""
    if ctx.settings_path is None:
        raise Conflict("The studio was started without a settings file")
    return await request_model(request, model)


@router.post("/assets/copy", **returns(AssetsCopied), openapi_extra=body(CopyAssetsRequest))
async def copy_assets(request: Request, ctx: Ctx) -> AssetsCopied:
    """Copy the latest assets between the store and folders, for the Settings page."""
    copy = await _settings_request(request, ctx, CopyAssetsRequest)
    if not copy.dry_run:
        confirm()
    return await run_in_threadpool(
        lambda: assets_uc.copy_assets(
            ctx,
            copy.direction,
            copy.workflows,
            copy.schemas,
            copy.prompts,
            dry_run=copy.dry_run,
            author=copy.author,
            kinds=copy.kinds,
        )
    )


@router.post("/store/copy", **returns(StoreCopied), openapi_extra=body(CopyStoreRequest))
async def copy_store(request: Request, ctx: Ctx) -> StoreCopied:
    """Copy everything in the status store to an empty or new store."""
    copy = await _settings_request(request, ctx, CopyStoreRequest)
    if not copy.dry_run:
        confirm()
    use_case = groups_uc.copy_server if copy.with_groups else assets_uc.copy_store
    return await run_in_threadpool(lambda: use_case(ctx, copy.target, dry_run=copy.dry_run))

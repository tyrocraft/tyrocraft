"""Settings, the folder picker, and copying assets or the store."""

from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request
from starlette.concurrency import run_in_threadpool

from ...application import assets as assets_uc
from ...application import settings as settings_uc
from ...application.context import AppContext
from ...application.errors import Conflict
from ...application.models import (
    AssetsCopied,
    Browse,
    CopyAssetsRequest,
    CopyStoreRequest,
    SettingsView,
    StoreCopied,
)
from .base import Ctx, body, json_body, object_body, returns

router = APIRouter(prefix="/api", tags=["settings"])


@router.get("/settings", **returns(SettingsView))
async def get_settings(ctx: Ctx) -> Dict[str, Any]:
    """The settings, where each comes from, and whether they can be saved."""
    return await run_in_threadpool(settings_uc.get_settings, ctx)


@router.get("/browse", **returns(Browse))
async def browse(
    ctx: Ctx,
    path: Optional[str] = None,
    files: Optional[str] = Query(None, description="1: list files too"),
) -> Dict[str, Any]:
    """The folders (and, with ``files=1``, files) in ``path``, for the Settings page's picker."""
    return await run_in_threadpool(settings_uc.browse, ctx, path, files=files == "1")


@router.put(
    "/settings", **returns(SettingsView), openapi_extra=object_body("The whole settings object")
)
async def save_settings(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """PUT the whole settings object: checked, written to the file, applied at once."""
    settings_uc.check_editable(ctx)
    document = await json_body(request)
    return await run_in_threadpool(settings_uc.save_settings, ctx, document)


async def _settings_document(request: Request, ctx: AppContext) -> Dict[str, Any]:
    """The JSON body as a dict ({} if not an object); 409 without a settings file."""
    if ctx.settings_path is None:
        raise Conflict("The studio was started without a settings file")
    document = await json_body(request)
    return document if isinstance(document, dict) else {}


@router.post("/assets/copy", **returns(AssetsCopied), openapi_extra=body(CopyAssetsRequest))
async def copy_assets(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Copy the latest assets between the store and folders, for the Settings page."""
    doc = await _settings_document(request, ctx)
    return await run_in_threadpool(
        lambda: assets_uc.copy_assets(
            ctx,
            doc.get("direction"),
            doc.get("workflows"),
            doc.get("schemas"),
            doc.get("prompts"),
            dry_run=bool(doc.get("dry_run")),
            author=doc.get("author"),
            kinds=doc.get("kinds"),
        )
    )


@router.post("/store/copy", **returns(StoreCopied), openapi_extra=body(CopyStoreRequest))
async def copy_store(request: Request, ctx: Ctx) -> Dict[str, Any]:
    """Copy everything in the status store to an empty or new store."""
    doc = await _settings_document(request, ctx)
    return await run_in_threadpool(
        lambda: assets_uc.copy_store(ctx, doc.get("target"), dry_run=bool(doc.get("dry_run")))
    )

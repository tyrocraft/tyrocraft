"""Log routes: the project's stored log (:mod:`agent_framework.application.logs`)."""

from typing import Optional

from fastapi import APIRouter
from starlette.concurrency import run_in_threadpool

from ...application import logs as logs_uc
from ...application.models import LogPage
from .base import Ctx, returns

router = APIRouter(prefix="/api", tags=["logs"])


@router.get("/logs", **returns(LogPage))
async def logs(
    ctx: Ctx,
    before: Optional[int] = None,
    after: Optional[int] = None,
    level: Optional[str] = None,
    source: Optional[str] = None,
    workflow_id: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = logs_uc.LOGS_LIMIT,
) -> LogPage:
    """Log records, oldest first: the latest, or those before or after a cursor."""
    return await run_in_threadpool(
        logs_uc.logs, ctx, before, after, level, source, workflow_id, q, limit
    )

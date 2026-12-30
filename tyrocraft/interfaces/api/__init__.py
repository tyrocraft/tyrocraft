"""The REST API: one FastAPI router per area over the application's use cases.

Routes are ``async def`` and run the (blocking) use cases in the threadpool.
Bodies are read by :func:`~.base.raw_body` (JSON only, at most
``MAX_BODY_BYTES``); every :class:`~tyrocraft.application.errors.ApplicationError`
becomes ``{"error", "errors"?, ...details}`` with its status
(:func:`~.base.error_response`). The OpenAPI description is at ``/openapi.json``.
"""

import logging
from typing import Any, Callable, Dict, Optional

from fastapi import Depends, FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from ...application.context import AppContext
from ...application.errors import ApplicationError
from . import (
    access,
    analytics,
    escalations,
    events,
    groups,
    evaluations,
    improvement,
    lessons,
    logs,
    runs,
    schedules,
    settings,
    workflows,
)
from .base import application_error, authorize, error_response, in_group, validation_error

logger = logging.getLogger(__name__)

__all__ = ["ROUTERS", "create_api", "error_response"]

#: Every router, in mounting order
ROUTERS = (
    runs.router,
    analytics.router,
    escalations.router,
    evaluations.router,
    schedules.router,
    lessons.router,
    improvement.router,
    settings.router,
    workflows.router,
    events.router,
    logs.router,
    access.router,
    access.login,
    groups.router,
)


def create_api(ctx: AppContext, lifespan: Optional[Callable[[Any], Any]] = None) -> FastAPI:
    """The API over ``ctx`` (``app.state.ctx``), with every router and the error handlers."""
    app = FastAPI(
        title="Tyrocraft Studio API",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        exception_handlers={
            ApplicationError: application_error,
            RequestValidationError: validation_error,
        },
    )
    app.state.ctx = ctx
    app.state.stopping = False  # whether the server is about to end
    for router in ROUTERS:
        app.include_router(
            router, dependencies=[Depends(in_group, scope="function"), Depends(authorize)]
        )

    @app.get("/health", include_in_schema=False)
    def health() -> JSONResponse:
        """Whether the store can be read, for a platform that watches the process."""
        try:
            ctx.check_run_store()
        except Exception as e:  # whatever is wrong with it: a file that is gone, damaged, locked
            logger.warning("The store can't be read: %s", e)
            return JSONResponse({"status": "the store can't be read"}, status_code=503)
        return JSONResponse({"status": "ok"})

    describe = app.openapi

    def openapi() -> Dict[str, Any]:
        """The description, with the models that request bodies refer to (``base.body``)."""
        if app.openapi_schema is None:
            known = describe().setdefault("components", {}).setdefault("schemas", {})
            for operations in describe()["paths"].values():
                for operation in operations.values():
                    content = operation.get("requestBody", {}).get("content", {})
                    schema = content.get("application/json", {}).get("schema", {})
                    for name, model in schema.pop("$defs", {}).items():
                        known.setdefault(name, model)
        return describe()

    app.openapi = openapi  # type: ignore[method-assign]
    return app

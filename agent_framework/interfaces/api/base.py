"""What every router shares: the context dependency, the JSON body, the error mapping."""

import json
from typing import Annotated, Any, Dict, Optional, Type, cast

from fastapi import Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from starlette.responses import JSONResponse

from ...application.context import AppContext
from ...application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unavailable,
)

#: Largest JSON request body the API accepts (a workflow definition, a run input, ...)
MAX_BODY_BYTES = 2 * 1024 * 1024

#: The HTTP status of each application error (others: 400)
ERROR_STATUS: Dict[type, int] = {
    BadRequest: 400,
    NotFound: 404,
    Conflict: 409,
    Forbidden: 403,
    Invalid: 422,
    Unavailable: 409,
}


class BodyError(ApplicationError):
    """A request body the API refuses before any use case sees it (415, 413)."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


def error_response(error: ApplicationError) -> JSONResponse:
    """The response to an application error: ``{"error"}``, with ``"errors"`` and ``details`` if any."""
    status = getattr(error, "status", None) or next(
        (code for cls, code in ERROR_STATUS.items() if isinstance(error, cls)), 400
    )
    body: Dict[str, Any] = {"error": error.message}
    if error.errors is not None:
        body["errors"] = error.errors
    body.update(error.details or {})
    return JSONResponse(body, status_code=status)


async def application_error(request: Request, error: Exception) -> JSONResponse:
    """The exception handler for every ``ApplicationError``."""
    return error_response(cast(ApplicationError, error))


async def validation_error(request: Request, error: Exception) -> JSONResponse:
    """FastAPI's request validation errors, in the API's error shape (400)."""
    errors = [
        f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg')}"
        for e in cast(RequestValidationError, error).errors()
    ]
    return error_response(BadRequest("The request is not valid", errors))


def context(request: Request) -> AppContext:
    """The app's :class:`AppContext` (a FastAPI dependency)."""
    return cast(AppContext, request.app.state.ctx)


#: A route parameter that gets the app's :class:`AppContext`
Ctx = Annotated[AppContext, Depends(context)]


async def raw_body(request: Request) -> bytes:
    """The JSON request body as sent; handlers read it themselves, so they can
    check other things first (a save target, an editable settings file).

    JSON only: a cross-site page can't send it without a CORS preflight, which
    the studio doesn't answer. At most ``MAX_BODY_BYTES``.

    Raises:
        BodyError: Not ``application/json`` (415) or too large (413)
        BadRequest: Not valid JSON
    """
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise BodyError("Send the workflow definition as application/json", 415)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_BODY_BYTES:
            raise BodyError(f"Larger than {MAX_BODY_BYTES} bytes", 413)
    try:
        json.loads(bytes(body))
    except ValueError as e:
        raise BadRequest(f"Not valid JSON: {e}") from None
    return bytes(body)


async def json_body(request: Request) -> Any:
    """The parsed JSON request body (see :func:`raw_body`)."""
    return json.loads(await raw_body(request))


def body(model: Type[BaseModel], description: Optional[str] = None) -> Dict[str, Any]:
    """``openapi_extra`` documenting a JSON request body read by :func:`json_body`."""
    schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
    return {
        "requestBody": {
            "required": True,
            "description": description or model.__doc__ or "",
            "content": {"application/json": {"schema": schema}},
        }
    }


def object_body(description: str) -> Dict[str, Any]:
    """``openapi_extra`` for a body that is any JSON object (a workflow definition, settings)."""
    return {
        "requestBody": {
            "required": True,
            "description": description,
            "content": {"application/json": {"schema": {"type": "object"}}},
        }
    }


def returns(model: Type[BaseModel], status: int = 200) -> Dict[str, Any]:
    """Route arguments documenting the JSON response with ``model`` in OpenAPI.

    The handler's dict is still sent as it is (no ``response_model``): the body
    stays byte-identical, ``None`` values, extra keys and key order included.
    """
    return {"response_model": None, "responses": {status: {"model": model}}}

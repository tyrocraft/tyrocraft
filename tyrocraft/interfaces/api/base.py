"""What every router shares: the context dependency, the JSON body, the error mapping."""

import json
from dataclasses import replace
from typing import Annotated, Any, AsyncIterator, Dict, List, Optional, Type, TypeVar, cast

from fastapi import Depends, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse

from ...application.context import AppContext
from ...application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unauthorized,
    Unavailable,
)
from ...application.groups import NOT_IN_GROUP, REFUSED
from ...application.roles import WITHOUT_LOGIN, Caller, ConfirmationNeeded, act_as
from ...application.uses import refused
from ..guard import CALLER, FIND_CALLER, HOW_TO_LOG_IN, PROJECT

#: Largest JSON request body the API accepts (a workflow definition, a run input, ...)
MAX_BODY_BYTES = 2 * 1024 * 1024

M = TypeVar("M", bound=BaseModel)

#: The HTTP status of each application error (others: 400)
ERROR_STATUS: Dict[type, int] = {
    BadRequest: 400,
    Unauthorized: 401,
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
    if isinstance(error, Forbidden) and not isinstance(error, ConfirmationNeeded):
        await run_in_threadpool(refused)
    return error_response(cast(ApplicationError, error))


async def validation_error(request: Request, error: Exception) -> JSONResponse:
    """FastAPI's request validation errors, in the API's error shape (400)."""
    return error_response(invalid_request(cast(RequestValidationError, error).errors()))


def invalid_request(errors: Any) -> BadRequest:
    """``BadRequest("The request is not valid")`` listing Pydantic's ``errors`` as ``"loc: msg"``."""
    lines: List[str] = [
        f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg')}" for e in errors
    ]
    return BadRequest("The request is not valid", lines)


def context(request: Request) -> AppContext:
    """The project of the group that the request names (a FastAPI dependency):
    :class:`~..guard.LoginGuard` found it."""
    return cast(AppContext, request.scope.get(PROJECT) or request.app.state.ctx)


def authorize(request: Request) -> None:
    """Refuse the request unless its sender may use the route: a dependency of every router, by
    the table of roles and the route's name.

    Raises:
        Unauthorized: The Studio asks for a login, and :class:`~..guard.LoginGuard` found none
        NotFound, Forbidden: As :meth:`~tyrocraft.application.roles.Caller.check`
    """
    ctx, name = context(request), request.scope["route"].name
    ctx.refresh_settings()
    if not ctx.login or name in WITHOUT_LOGIN:
        return
    person: Optional[Caller] = request.scope.get(CALLER)
    if person is None:
        raise Unauthorized(HOW_TO_LOG_IN)
    person.check(name, ctx.group)


async def in_group(request: Request) -> AsyncIterator[None]:
    """Answer 404 if the request's group was deleted while it was carried out, whether it failed or
    seemed to succeed (as :func:`~tyrocraft.application.groups.acting_in`): a dependency of every
    router, the first, as :func:`authorize` reads there too. Its scope is the ``function``: it ends
    before the answer is sent."""
    ctx = context(request)
    try:
        yield
    except REFUSED:
        raise
    except Exception as e:
        try:
            await run_in_threadpool(ctx.groups.check, ctx.group)
        except NotFound as gone:
            raise gone from e
        raise
    if request.scope["route"].name not in NOT_IN_GROUP:
        await run_in_threadpool(ctx.groups.check, ctx.group)


def sender(request: Request) -> Optional[Caller]:
    """Who reads an open stream, as they are now, if they still may: their session, token or role
    may have ended meanwhile. Asks the store.

    Raises:
        ApplicationError: They may not any more
    """
    context(request).refresh_settings()
    if (find := request.scope.get(FIND_CALLER)) is None:
        return None
    person: Caller = find()
    person.check(request.scope["route"].name, context(request).group)
    return person


#: A route parameter that gets the app's :class:`AppContext`
Ctx = Annotated[AppContext, Depends(context)]


async def _still_there(request: Request) -> None:
    """Look up the request's sender, if there is a login, and its group again."""
    person: Optional[Caller] = request.scope.get(CALLER)
    ctx, name = context(request), request.scope["route"].name
    if name == "log_in":  # that one begins a new login
        return
    if person is not None and person.again is not None:
        person = replace(await run_in_threadpool(person.again), again=person.again)
        if name not in WITHOUT_LOGIN:
            person.check(name, ctx.group)
        request.scope[CALLER] = person
        act_as(person)
    await run_in_threadpool(ctx.groups.check, ctx.group)


async def raw_body(request: Request) -> bytes:
    """The JSON request body as sent; handlers read it themselves, so they can
    check other things first (a save target, an editable settings file).

    JSON only: a cross-site page can't send it without a CORS preflight, which
    the studio doesn't answer. At most ``MAX_BODY_BYTES``. The sender decides when it arrives, so
    they are looked up again then: what follows acts for them as they are now. So is the group,
    also without a login.

    Raises:
        ApplicationError: Their login has ended, or they may not use the route any more
        NotFound: The request's group was deleted meanwhile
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
    await _still_there(request)
    try:
        json.loads(bytes(body))
    except ValueError as e:
        raise BadRequest(f"Not valid JSON: {e}") from None
    return bytes(body)


async def json_body(request: Request) -> Any:
    """The parsed JSON request body (see :func:`raw_body`)."""
    return json.loads(await raw_body(request))


async def request_model(
    request: Request, model: Type[M], refused: Optional[ApplicationError] = None
) -> M:
    """The JSON body (:func:`json_body`) validated as the route's request ``model``.

    Handlers call it after their own checks (a save target, an editable settings
    file), so those come first. A body the model refuses raises ``refused``, the
    error the route gave before it had a model, else :func:`invalid_request`.
    """
    document = await json_body(request)
    try:
        return model.model_validate(document)
    except ValidationError as e:
        raise (refused or invalid_request(e.errors())) from None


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


def returns(model: Type[BaseModel]) -> Dict[str, Any]:
    """Route arguments that validate the handler's result against ``model`` and send
    it as JSON: only the keys it was built with, in their order (``models.dump``);
    ``model`` is the response in OpenAPI."""
    return {"response_model": model, "response_model_exclude_unset": True}

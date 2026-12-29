"""Users, their roles and personal tokens."""

from dataclasses import replace
from typing import Optional

from fastapi import APIRouter, Request, Response
from starlette.concurrency import run_in_threadpool

from ...application import access as access_uc
from ...application import activity as activity_uc
from ...application.errors import BadRequest
from ...application.models import (
    AccessChanges,
    AddUserRequest,
    CreateTokenRequest,
    Deleted,
    DisabledRequest,
    LoginActivity,
    LoginLink,
    LoginLinkRequest,
    LoginRequest,
    MemberList,
    NewToken,
    NewUser,
    PreferencesRequest,
    RoleRequest,
    SeenRequest,
    Session,
    TokenList,
    TokenRevoked,
    TokenRuns,
    User,
    UserList,
)
from ...application.roles import acting_as
from ..guard import cookie_name, session_cookie
from .base import Ctx, body, request_model, returns

#: The browser's login. For everyone, so not on ``router``
login = APIRouter(prefix="/api", tags=["access"])


@login.get("/session", **returns(Session))
async def whoami(ctx: Ctx) -> Session:
    """Who is logged in."""
    return await run_in_threadpool(access_uc.whoami, ctx)


@login.post("/session", **returns(Session), openapi_extra=body(LoginRequest))
async def log_in(request: Request, response: Response, ctx: Ctx) -> Session:
    """Log a browser in with a personal token or a one-time code: it gets a session cookie."""
    asked = await request_model(request, LoginRequest)
    before = session_cookie(request, await run_in_threadpool(ctx.access.studio_id))
    session_id = await run_in_threadpool(access_uc.log_in, ctx, asked, before)
    name = cookie_name(request, await run_in_threadpool(ctx.access.studio_id))
    response.set_cookie(
        name,
        session_id,
        max_age=int(access_uc.SESSION_LONGEST.total_seconds()),
        secure=request.url.scheme == "https",
        httponly=True,
        samesite="strict",
    )
    person = await run_in_threadpool(ctx.access.session, session_id)
    await run_in_threadpool(ctx.access.uses.of, person)
    if asked.token is not None:  # it was used, too, perhaps by somebody else
        await run_in_threadpool(ctx.access.uses.of, replace(person, login_id=None))
    with acting_as(person):
        return await run_in_threadpool(access_uc.whoami, ctx)


@login.put("/session", **returns(Session), openapi_extra=body(PreferencesRequest))
async def set_preferences(request: Request, ctx: Ctx) -> Session:
    """Keep what the user wants by default."""
    asked = await request_model(request, PreferencesRequest)
    return await run_in_threadpool(access_uc.set_preferences, ctx, asked)


@login.delete("/session", **returns(Session))
async def log_out(
    request: Request, response: Response, ctx: Ctx, everywhere: bool = False
) -> Session:
    """End this browser's session; ``everywhere``: all sessions of the user."""
    studio = await run_in_threadpool(ctx.access.studio_id)
    if everywhere:
        await run_in_threadpool(access_uc.log_out_everywhere, ctx)
    if session_id := session_cookie(request, studio):
        await run_in_threadpool(ctx.access.end_session, session_id)
    response.delete_cookie(
        cookie_name(request, studio),
        secure=request.url.scheme == "https",
        httponly=True,
        samesite="strict",
    )
    return Session(
        login=ctx.login,
        runs_of_others="act",
        name=None,
        role=None,
        super_admin=False,
        groups={},
        limited=False,
        by_proxy=False,
        claim_requests=False,
    )


router = APIRouter(prefix="/api", tags=["access"])


@router.get("/users", **returns(UserList))
async def list_users(ctx: Ctx) -> UserList:
    """Every user with their roles."""
    return await run_in_threadpool(access_uc.list_users, ctx)


@router.post("/users", **returns(NewUser), status_code=201, openapi_extra=body(AddUserRequest))
async def add_user(request: Request, ctx: Ctx) -> NewUser:
    """Add a user, with a first token that is only shown in this answer. With a browser's session, the header
    ``X-Confirm-Token`` needs a personal token of the caller (403 with ``confirm`` else)."""
    new = await request_model(request, AddUserRequest)
    return await run_in_threadpool(access_uc.add_user, ctx, new.name, new.role, new.expires)


@router.put("/users/{name}/role", **returns(User), openapi_extra=body(RoleRequest))
async def set_role(name: str, request: Request, ctx: Ctx) -> User:
    """Change the user's role in the group, or make them super admin."""
    new = await request_model(request, RoleRequest)
    return await run_in_threadpool(access_uc.set_role, ctx, name, new.role)


@router.put("/users/{name}/disabled", **returns(User), openapi_extra=body(DisabledRequest))
async def disable_user(name: str, request: Request, ctx: Ctx) -> User:
    """Lock a user out, or let them in again."""
    new = await request_model(request, DisabledRequest)
    change = access_uc.disable_user if new.disabled else access_uc.enable_user
    return await run_in_threadpool(change, ctx, name)


@router.delete("/users/{name}", **returns(Deleted))
async def remove_user(name: str, ctx: Ctx) -> Deleted:
    """Delete a user with their tokens."""
    return await run_in_threadpool(access_uc.remove_user, ctx, name)


@router.post("/login-links", **returns(LoginLink), openapi_extra=body(LoginLinkRequest))
async def login_link(request: Request, ctx: Ctx) -> LoginLink:
    """A link that logs the user in once. With a browser's session, the header
    ``X-Confirm-Token`` needs a personal token of the caller (403 with ``confirm`` else)."""
    name = (await request_model(request, LoginLinkRequest)).name
    return await run_in_threadpool(access_uc.login_link, ctx, name)


@router.get("/members", **returns(MemberList))
async def list_members(ctx: Ctx) -> MemberList:
    """Who has which role in the group."""
    return await run_in_threadpool(access_uc.list_members, ctx)


@router.get("/access-changes", **returns(AccessChanges))
async def access_changes(ctx: Ctx, limit: int = 100) -> AccessChanges:
    """Who changed which user, role or token, newest first."""
    return await run_in_threadpool(access_uc.access_changes, ctx, limit)


@router.get("/logins", **returns(LoginActivity))
async def login_activity(ctx: Ctx, user: Optional[str] = None, limit: int = 100) -> LoginActivity:
    """Where the caller's tokens and logins were used, and what may be somebody else's doing."""
    return await run_in_threadpool(activity_uc.login_activity, ctx, user, limit)


@router.post("/logins/seen", **returns(LoginActivity), openapi_extra=body(SeenRequest))
async def activity_seen(request: Request, ctx: Ctx) -> LoginActivity:
    """The caller knows what they were warned of: no more warnings of what was until then."""
    until = (await request_model(request, SeenRequest)).until
    return await run_in_threadpool(activity_uc.activity_seen, ctx, until)


@router.delete("/logins/{login_id}", **returns(Deleted))
async def end_login(login_id: str, ctx: Ctx) -> Deleted:
    """Log a browser out."""
    return await run_in_threadpool(activity_uc.end_login, ctx, login_id)


@router.get("/tokens", **returns(TokenList))
async def list_tokens(ctx: Ctx, user: Optional[str] = None) -> TokenList:
    """Personal tokens, without the secrets."""
    return await run_in_threadpool(access_uc.list_tokens, ctx, user)


@router.post(
    "/tokens", **returns(NewToken), status_code=201, openapi_extra=body(CreateTokenRequest)
)
async def create_token(request: Request, ctx: Ctx) -> NewToken:
    """Create a personal token, only shown in this answer. With a browser's session, the header
    ``X-Confirm-Token`` needs a personal token of the caller (403 with ``confirm`` else)."""
    new = await request_model(request, CreateTokenRequest)
    return await run_in_threadpool(
        access_uc.create_token, ctx, new.name, new.user, new.expires, new.only_group, new.max_role
    )


@router.get("/tokens/changes", **returns(AccessChanges))
async def token_changes(ctx: Ctx, user: Optional[str] = None, limit: int = 20) -> AccessChanges:
    """Who changed the caller's tokens, login links and roles, newest first."""
    return await run_in_threadpool(access_uc.token_changes, ctx, user, limit)


@router.get("/tokens/{token_id}/runs", **returns(TokenRuns))
async def token_runs(token_id: str, ctx: Ctx) -> TokenRuns:
    """The unfinished runs that were started with a token, or with those made with it."""
    return await run_in_threadpool(access_uc.token_runs, ctx, token_id)


@router.delete("/tokens/{token_id}", **returns(TokenRevoked))
async def revoke_token(
    request: Request, token_id: str, ctx: Ctx, stop_runs: bool = False
) -> TokenRevoked:
    """Make a token invalid at once, with those made with it; with ``stop_runs``, also stop the runs
    that were started with them, also of a token that was revoked before."""
    if unknown := set(request.query_params) - {"stop_runs", "group"}:  # nothing is half done
        raise BadRequest(f"Unknown: {', '.join(sorted(unknown))}. Did you mean stop_runs?")
    return await run_in_threadpool(access_uc.revoke_token, ctx, token_id, stop_runs)

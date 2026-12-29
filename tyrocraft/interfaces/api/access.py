"""Users, their roles and personal tokens."""

from typing import Optional

from fastapi import APIRouter, Depends, Request
from starlette.concurrency import run_in_threadpool

from ...application import access as access_uc
from ...application.errors import Forbidden
from ...application.models import (
    AccessChanges,
    AddUserRequest,
    CreateTokenRequest,
    Deleted,
    DisabledRequest,
    MemberList,
    NewToken,
    NewUser,
    RoleRequest,
    TokenList,
    User,
    UserList,
)
from ..guard import is_local
from .base import Ctx, body, request_model, returns


def _only_here(request: Request) -> None:
    """403 over the network, until the Studio asks for a login."""
    if not is_local(request):
        raise Forbidden("Users can only be managed on the machine the Studio runs on")


router = APIRouter(prefix="/api", tags=["access"], dependencies=[Depends(_only_here)])


@router.get("/users", **returns(UserList))
async def list_users(ctx: Ctx) -> UserList:
    """Every user with their roles."""
    return await run_in_threadpool(access_uc.list_users, ctx)


@router.post("/users", **returns(NewUser), status_code=201, openapi_extra=body(AddUserRequest))
async def add_user(request: Request, ctx: Ctx) -> NewUser:
    """Add a user, with a first token that is only shown in this answer."""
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


@router.get("/members", **returns(MemberList))
async def list_members(ctx: Ctx) -> MemberList:
    """Who has which role in the group."""
    return await run_in_threadpool(access_uc.list_members, ctx)


@router.get("/access-changes", **returns(AccessChanges))
async def access_changes(ctx: Ctx, limit: int = 100) -> AccessChanges:
    """Who changed which user, role or token, newest first."""
    return await run_in_threadpool(access_uc.access_changes, ctx, limit)


@router.get("/tokens", **returns(TokenList))
async def list_tokens(ctx: Ctx, user: Optional[str] = None) -> TokenList:
    """Personal tokens, without the secrets."""
    return await run_in_threadpool(access_uc.list_tokens, ctx, user)


@router.post(
    "/tokens", **returns(NewToken), status_code=201, openapi_extra=body(CreateTokenRequest)
)
async def create_token(request: Request, ctx: Ctx) -> NewToken:
    """Create a personal token, only shown in this answer."""
    new = await request_model(request, CreateTokenRequest)
    return await run_in_threadpool(
        access_uc.create_token, ctx, new.name, new.user, new.expires, new.only_group, new.max_role
    )


@router.delete("/tokens/{token_id}", **returns(Deleted))
async def revoke_token(token_id: str, ctx: Ctx) -> Deleted:
    """Make a token invalid at once."""
    return await run_in_threadpool(access_uc.revoke_token, ctx, token_id)

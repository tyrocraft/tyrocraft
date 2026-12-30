"""Tokens with which a run calls the framework's own MCP server, with the rights of its starter.

A worker makes one when it starts a run's job (:func:`issue`) and ends it with the job
(:func:`revoke`). Only its hash is kept, in the project's store, which a worker of its own and
the Studio share. Whose rights it has, is looked up at each call (:func:`run_caller`): the starter
may have lost their role meanwhile.

The list of MCP servers asks that server for its tools too, without a run: :func:`for_listing`.
"""

import logging
import secrets
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, Dict, Iterator, Optional

from ..core.escalations import EscalationStore
from ..core.nosql_engine import RUN_TOKENS_COLLECTION, store_exists
from ..core.status_logger import QUEUED, RUNNING, SUSPENDED, WorkflowStatusLogger
from .access import digest, now
from .errors import Unauthorized
from .roles import CREATOR, VIEWER, Caller

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

#: How long a token :func:`for_listing` works at most, should its process end before it does
LISTING_TIME = timedelta(minutes=2)

#: How every run's token starts
RUN_TOKEN_PREFIX = "tyrorun_"


NO_RUN_TOKEN = "This token isn't that of a run in progress"


def starter(person: Caller) -> Optional[Dict[str, Any]]:
    """What is kept of who starts a run; None for a schedule, or somebody without a login."""
    if person.user_id is None:
        return None
    return {
        "user_id": person.user_id,
        "name": person.name,
        "only_group": person.only_group,
        "max_role": person.max_role,
        "token_id": person.token_id,
    }


def issue(ctx: "AppContext", run_id: str, started_by: Optional[Dict[str, Any]]) -> str:
    """A new token for the run; earlier ones, of a worker that was lost, end."""
    token = RUN_TOKEN_PREFIX + secrets.token_urlsafe(32)
    store = ctx.run_store()
    with store.transaction():
        store.delete(RUN_TOKENS_COLLECTION, {"run_id": run_id})
        store.insert(
            RUN_TOKENS_COLLECTION,
            {"run_id": run_id, "hash": digest(token), "starter": started_by},
        )
    return token


def revoke(ctx: "AppContext", token: str) -> None:
    ctx.run_store().delete(RUN_TOKENS_COLLECTION, {"hash": digest(token)})


@contextmanager
def for_listing(ctx: "AppContext") -> Iterator[Optional[str]]:
    """A token to ask the server for its tools: it may only read, in this group, and ends with the
    block. None if it can't be stored; there is no store to share with a Studio then, or it fails."""
    token = None
    try:
        if store_exists(ctx.store):  # don't make one only to look
            new = RUN_TOKEN_PREFIX + secrets.token_urlsafe(32)
            until = (now() + LISTING_TIME).isoformat()
            row = {"run_id": None, "hash": digest(new), "listing_until": until}
            ctx.run_store().insert(RUN_TOKENS_COLLECTION, row)
            token = new
    except Exception as e:  # the other servers can be listed all the same
        logger.warning("No token to list the tools of the framework's MCP server: %s", e)
    try:
        yield token
    finally:
        if token:
            try:
                revoke(ctx, token)
            except Exception as e:  # it expires soon
                logger.warning("The token to list MCP tools wasn't deleted: %s", e)


def run_caller(ctx: "AppContext", token: str) -> Caller:
    """Who calls with a run's ``token``: its starter as they are now, with the limits of the
    token they started it with, in the run's group only. Runs without one, such as scheduled
    ones, act as creator of the group; a token :func:`for_listing` as viewer.

    Raises:
        Unauthorized: No such token, or the run has ended
    """
    store = ctx.run_store()
    store.refresh()
    found = store.find_one(RUN_TOKENS_COLLECTION, {"hash": digest(token)})
    if found and (until := found.get("listing_until")):
        if datetime.fromisoformat(until) <= now():
            raise Unauthorized(NO_RUN_TOKEN)
        return Caller("the list of MCP servers", only_group=ctx.group, groups={ctx.group: VIEWER})
    run = found and WorkflowStatusLogger(store=store).get_run(found["run_id"], include_nodes=False)
    ended = not run or run.status not in (QUEUED, RUNNING, SUSPENDED)
    # Nor one that was told to stop: until it notices, it could start others that nobody stops
    if not found or not run or ended or EscalationStore(store).cancel_requested(run.run_id):
        raise Unauthorized(NO_RUN_TOKEN)
    by = found["starter"]
    here = partial(Caller, only_group=ctx.group, run_id=run.run_id)
    if by is None:
        return here("a run", groups={ctx.group: CREATOR})
    nobody = here(by["name"], user_id=by["user_id"])
    if by["only_group"] not in (None, ctx.group):
        return nobody
    try:
        person = ctx.access.person(by["user_id"], ctx.group, by["max_role"])
    except Unauthorized:  # disabled or removed: the run learns why its calls are refused
        return nobody
    # So that a run it starts is known by the same token
    return replace(person, run_id=run.run_id, token_id=by.get("token_id"))

"""What people see of :mod:`.uses`: where their tokens and logins are used, and what may be somebody
else's doing."""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ..core.nosql_engine import NoSQLEngine
from . import models
from .access import (
    _changing,
    _is_past,
    _maker,
    _own_or_any,
    _session_over,
    _unlimited,
    session_name,
)
from .errors import BadRequest, NotFound, Unauthorized
from .roles import caller
from .uses import ENDED, KEPT, OTHER_PLACES, PROXY, TOKEN, USES, place

if TYPE_CHECKING:
    from .context import AppContext

#: From so many refusals on, a token gets a warning: one or two are a mistake
REFUSED_OFTEN = 5
#: For so long, a place counts as new
NEW = timedelta(days=7)


def login_activity(
    ctx: "AppContext", user: Optional[str] = None, limit: int = 100
) -> models.LoginActivity:
    """Where the tokens and logins of ``user`` (default: one's own) were used in the last 90 days,
    the browsers in which they are logged in, and warnings about what may not be theirs. ``limit``:
    of the places, the latest.

    Raises:
        NotFound: No such user
        Forbidden: It is somebody else, and the caller isn't super admin
    """
    owner, store = _own_or_any(ctx, user), ctx.access.store()
    assert store is not None  # it has the user
    ctx.access.uses.flush()
    mine = {"user_id": owner["user_id"]}
    tokens = {t["token_id"]: t for t in store.find("tokens", mine)}
    ended = {t["token_id"]: t for t in store.find(ENDED, mine)}
    kept = (datetime.now(UTC) - KEPT).isoformat()
    uses = sorted(
        (u for u in store.find(USES, mine) if u["last_at"] >= kept),
        key=lambda u: str(u["last_at"]),
        reverse=True,
    )
    logins = _logins(store, owner, tokens, uses)
    known = {login.login_id for login in logins}
    new = _new_addresses(uses)
    places = []
    for use in uses[: max(limit, 0)]:
        token = tokens.get(use["login_id"]) or ended.get(use["login_id"])
        others = use["program"] == OTHER_PLACES
        places.append(
            models.LoginPlace(
                kind=use["kind"],
                login_id=use["login_id"],
                name=token["name"] if token else None,
                ended=use["login_id"] not in (tokens if use["kind"] == TOKEN else known)
                and use["kind"] != PROXY,
                address=use["address"] or None,
                program=use["program"],
                more=others,
                first_at=use["first_at"],
                last_at=use["last_at"],
                refused=use["refused"],
                new=not others and use["address"] in new,
            )
        )
    here = place()
    return models.LoginActivity(
        user=owner["name"],
        warnings=_warnings(owner, uses, tokens, ended),
        logins=logins,
        places=places,
        total=len(uses),
        address=here.address if here else None,
        until=datetime.now(UTC).isoformat(),
    )


def _logins(
    store: NoSQLEngine,
    owner: Dict[str, Any],
    tokens: Dict[str, Dict[str, Any]],
    uses: List[Dict[str, Any]],
) -> List[models.BrowserLogin]:
    """The sessions of the user that go on."""
    found = []
    for session in store.find("sessions", {"user_id": owner["user_id"]}):
        token = tokens.get(session["token_id"]) if session["token_id"] else None
        if _session_over(session) or session["token_id"] and token is None:
            continue
        if token and _is_past(token["expires_at"]):
            continue
        login_id = session_name(session)
        latest = next((u for u in uses if u["login_id"] == login_id), None)
        found.append(
            models.BrowserLogin(
                login_id=login_id,
                here=login_id == caller().login_id,
                program=latest["program"] if latest else None,
                address=(latest["address"] or None) if latest else None,
                token=token["name"] if token else None,
                created_at=session["created_at"],
                last_used_at=session["last_used_at"],
            )
        )
    return sorted(found, key=lambda login: login.last_used_at, reverse=True)


def _new_addresses(uses: List[Dict[str, Any]]) -> List[str]:
    """The addresses that came lately, if others are known for longer: at first, all are new."""
    first: Dict[str, datetime] = {}
    for use in uses:
        at = datetime.fromisoformat(use["first_at"])
        first[use["address"]] = min(first.get(use["address"], at), at)
    lately = datetime.now(UTC) - NEW
    return [
        address
        for address, at in first.items()
        if at > lately and any(other < at - timedelta(days=1) for other in first.values())
    ]


def _where(where: Dict[str, Any]) -> str:
    return f"{where['address'] or 'an unknown address'} with {where['program']}"


def _warnings(
    owner: Dict[str, Any],
    uses: List[Dict[str, Any]],
    tokens: Dict[str, Dict[str, Any]],
    ended: Dict[str, Dict[str, Any]],
) -> List[models.LoginWarning]:
    """What the user should look at, since they said that they know what there was."""
    seen, found = owner.get("activity_seen_at") or "", []
    for token in tokens.values():
        made = token.get("made_by")
        # Not what they made with the login they look at it with. What is made on the server itself,
        # has no maker: whoever may do that may do anything
        if made and token["created_at"] > seen and made != _maker():
            who = "" if made["name"] == owner["name"] else f" by {made['name']}"
            text = f"The token {token['name']} was made for you{who}, from {_where(made)}"
            found.append(_warning("created", token, token["created_at"], text))
    for use in uses:
        at = use["refused_at"]
        if use["kind"] != TOKEN or at is None or at <= seen:
            continue
        revoked, live = ended.get(use["login_id"]), tokens.get(use["login_id"])
        if revoked is not None:
            if at > revoked["ended_at"]:
                text = f"The token {revoked['name']} was revoked, but is still tried"
                found.append(_warning("ended", revoked, at, f"{text} from {_where(use)}"))
        elif live is not None and not live.get("local"):
            if live["expires_at"] and at > live["expires_at"]:
                text = f"The token {live['name']} has expired, but is still tried"
                found.append(_warning("ended", live, at, f"{text} from {_where(use)}"))
            elif (times := use["refused"] - use.get("refused_seen", 0)) >= REFUSED_OFTEN:
                text = f"The token {live['name']} tried {times} times what it may not do"
                found.append(_warning("refused", live, at, f"{text}, from {_where(use)}"))
    return sorted(found, key=lambda warning: warning.at, reverse=True)


def _warning(kind: str, token: Dict[str, Any], at: str, text: str) -> models.LoginWarning:
    return models.LoginWarning(kind=kind, token_id=token["token_id"], at=at, text=text)


def activity_seen(ctx: "AppContext", until: str) -> models.LoginActivity:
    """The caller knows what :func:`login_activity` warned of: it doesn't again, but still lists
    it. ``until``: that of the answer they saw, so that nothing is hidden which came after it.

    Raises:
        BadRequest: That is no time, or it is still to come
        Unauthorized: Nobody is logged in
    """
    try:
        moment = datetime.fromisoformat(until)
        if moment.utcoffset() is None or moment > datetime.now(UTC):
            raise ValueError(until)
    except (TypeError, ValueError):
        raise BadRequest(f"until: the one that the activity had, not {until!r}") from None
    seen = moment.astimezone(UTC).isoformat()
    store = ctx.access.store()
    if caller().user_id is None or store is None:
        raise Unauthorized("Log in first: this is kept with your user")
    with _changing(ctx, store, "activity_seen") as person:
        mine = {"user_id": person.user_id}
        owner = store.find_one("users", mine) or {}
        if seen > (owner.get("activity_seen_at") or ""):
            store.update("users", mine, {"activity_seen_at": seen})
            for use in store.find(USES, {**mine, "refused_at": {"$lte": seen}}):
                key = {k: use[k] for k in ("kind", "login_id", "address", "program")}
                store.update(USES, key, {"refused_seen": use["refused"]})
            ctx.access.note(store, "said that they know the warnings so far", person.user_id)
    return login_activity(ctx)


def end_login(ctx: "AppContext", login_id: str) -> models.Deleted:
    """Log a browser out. Raises ``NotFound``, also for a login of somebody else, unless the caller
    is super admin."""
    _unlimited()
    store = ctx.access.store()
    if store is None:
        raise NotFound(f"There is no login {login_id!r}")
    with _changing(ctx, store, "end_login") as person:
        mine = None if person.super_admin else {"user_id": person.user_id}
        for session in store.find("sessions", mine):
            if session_name(session) == login_id:
                store.delete("sessions", {"hash": session["hash"]})
                name = ctx.access.person_name(session["user_id"])
                ctx.access.note(store, f"ended a login of {name}", session["user_id"])
                return models.Deleted(deleted=True)
    raise NotFound(f"There is no login {login_id!r}")

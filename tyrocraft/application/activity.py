"""What people see of :mod:`.uses`: where their tokens and logins are used, and what may be somebody
else's doing."""

from collections import Counter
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
from .uses import ENDED, ENDED_TOKEN, KEPT, OTHER_PLACES, PROXY, TOKEN, USES, place

if TYPE_CHECKING:
    from .context import AppContext

#: From so many refusals on, a token gets a warning: one or two are a mistake
REFUSED_OFTEN = 5
#: So many times that somebody said that they know the warnings are kept for each user
MOST_MARKS = 30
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
    new, here = _new_addresses(uses), place()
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
                here=here is not None and here.area is not None and use["address"] == here.area,
            )
        )
    return models.LoginActivity(
        user=owner["name"],
        warnings=_warnings(owner, uses, {**ended, **tokens}),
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


def _root(tokens: Dict[str, Dict[str, Any]], token_id: Optional[str]) -> Optional[str]:
    """The token at the start of what was made with one another. ``tokens``: also those that
    ended."""
    known = set()
    while token_id and token_id not in known:
        known.add(token_id)
        made_with = (tokens.get(token_id) or {}).get("made_with")
        token_id = made_with or token_id
    return token_id


def _warnings(
    owner: Dict[str, Any], uses: List[Dict[str, Any]], tokens: Dict[str, Dict[str, Any]]
) -> List[models.LoginWarning]:
    """What the user should look at, one for each token and kind, without what they said that they
    know (:func:`activity_seen`). ``tokens``: also those that ended, with ``ended_at``."""
    found = []
    for token_id, token in tokens.items():
        if token.get("local"):
            continue
        name, seen = token["name"], _seen(owner, _root(tokens, token_id))
        until = max((mark["at"] for mark in seen), default="")
        made = token.get("made_by")
        # Not what they made where they look at it. What is made on the server itself has no maker:
        # whoever may do that may do anything
        if made and "ended_at" not in token and token["created_at"] > until and made != _maker():
            by = f", from {_where(made)}"
            if made["name"] != owner["name"]:  # where others are, isn't theirs to know
                by = f" by {made['name']}"
            text = f"The token {name} was made for you{by}"
            found.append(_warning("created", token, token["created_at"], text))
        own = [u for u in uses if u["kind"] == TOKEN and u["login_id"] == token_id]
        after = "was revoked" if "ended_at" in token else "has expired"
        for kind, text in ((ENDED_TOKEN, f"{after}, but is still tried from"),):
            # Again only from a new place: a forgotten program would hide what matters
            if new := [u for u in own if (u.get(f"{kind}_at") or "") > until]:
                more = f" and {len(new) - 1} more" if len(new) > 1 else ""
                text = f"The token {name} {text} {_where(new[0])}{more}"
                found.append(_warning(kind, token, new[0][f"{kind}_at"], text))
        refused = [u for u in own if u["refused_at"] and not u.get(f"{ENDED_TOKEN}_at")]
        times = sum(u["refused"] for u in refused)
        times -= max((mark["refused"].get(token_id, 0) for mark in seen), default=0)
        if times >= REFUSED_OFTEN and "ended_at" not in token:
            last = max(refused, key=lambda u: str(u["refused_at"]))
            text = f"The token {name} tried {times} times what it may not do, last from"
            at = last["refused_at"]
            found.append(_warning("refused", token, at, f"{text} {_where(last)}"))
    return sorted(found, key=lambda warning: warning.at, reverse=True)


def _seen(owner: Dict[str, Any], root: Optional[str]) -> List[Dict[str, Any]]:
    """When the user said that they know the warnings, as far as it counts for one about a token
    that began with ``root``, where the caller is. Whoever got hold of a token could say so with it,
    or with one that they made with it: that only counts at the same address."""
    here = place()
    area = here.area if here else None
    return [
        mark
        for mark in owner.get("activity_seen") or []
        if mark["root"] != root or area is not None and mark["address"] == area
    ]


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
    at = moment.astimezone(UTC).isoformat()
    store = ctx.access.store()
    if caller().user_id is None or store is None:
        raise Unauthorized("Log in first: this is kept with your user")
    ctx.access.uses.flush()
    with _changing(ctx, store, "activity_seen") as person:
        mine = {"user_id": person.user_id}
        owner = store.find_one("users", mine) or {}
        tokens = {t["token_id"]: t for c in (ENDED, "tokens") for t in store.find(c, mine)}
        here = place()
        by = {"root": _root(tokens, person.token_id), "address": here.area if here else None}
        refused: Counter[str] = Counter()
        for use in store.find(USES, {**mine, "kind": TOKEN, "refused": {"$gt": 0}}):
            if use["refused_at"] <= at and not use.get(f"{ENDED_TOKEN}_at"):
                refused[use["login_id"]] += use["refused"]
        kept = (datetime.now(UTC) - KEPT).isoformat()
        marks = [m for m in owner.get("activity_seen") or [] if m["at"] >= kept]
        same = [m for m in marks if m.items() >= by.items()]
        if all(at > mark["at"] for mark in same):
            others = [m for m in marks if m not in same][-MOST_MARKS + 1 :]
            mark = {**by, "at": at, "refused": dict(refused)}
            store.update("users", mine, {"activity_seen": [*others, mark]})
            where = (
                f", from {here.area or 'an unknown address'} with {here.program}" if here else ""
            )
            change = f"said that they know the warnings so far{where}"
            ctx.access.note(store, change, person.user_id)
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

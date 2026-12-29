"""Where personal tokens and logins are used: from which address, with which program.

One record for each place, not for each request, so that people can go through it and notice what
isn't theirs. Nothing of the requests is kept. The servers say where a request comes from
(:func:`coming_from`) and for whom they answer it (:func:`used_by`); the use cases in
:mod:`.activity` show it.
"""

import logging
import re
import threading
import time
from collections import Counter, OrderedDict
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from ipaddress import IPv6Address, ip_address
from typing import Any, Callable, Dict, Iterator, Optional, Set, Tuple

from ..core.nosql_engine import NoSQLEngine
from .roles import Caller

logger = logging.getLogger(__name__)

#: The collections in the store of the users
USES, ENDED = "uses", "ended_tokens"
#: What a place belongs to: a personal token, a browser's login, or a user whom a proxy logs in
TOKEN, LOGIN, PROXY = "token", "login", "proxy"
#: How long places are kept after the last use, and what is known of tokens that were revoked
KEPT = timedelta(days=90)
#: A use is written at most this often for each place, refusals more often
USE_EVERY, REFUSAL_EVERY = 300.0, 10.0
#: So many places are kept apart for each token or login; further ones are counted as one
MOST_PLACES = 50
#: Of so many of those counted as one, the address is known, so that they are no news later
MOST_FOLDED = 500
OTHER_PLACES, OTHER_PROGRAMS = "other places", "other programs"
#: From so many refusals on, a token gets a warning (one or two are a mistake), and again at ten
#: times as many
REFUSED_OFTEN = 5
#: Why a token was refused, if not for what it may do
ENDED_TOKEN, ELSEWHERE = "ended", "elsewhere"
#: So many places are remembered in between
_REMEMBERED = 5000


@dataclass(frozen=True)
class Place:
    """Where a request comes from. ``address``: an IP address as text, None if it isn't known;
    ``program``: what the sender says that it is, which may be wrong."""

    address: Optional[str]
    program: str

    @property
    def area(self) -> Optional[str]:
        """The address as it is kept. Of IPv6 the network: computers change the rest every day."""
        try:
            address = ip_address(self.address or "")
        except ValueError:
            return None
        if isinstance(address, IPv6Address) and not address.is_loopback:
            groups = address.exploded.split(":")[:4]
            return f"{ip_address(':'.join(groups) + '::')}/64"
        return str(address)


_BROWSERS = (
    *(("Edg", "Edge"), ("OPR", "Opera"), ("Firefox", "Firefox"), ("FxiOS", "Firefox")),
    *(("CriOS", "Chrome"), ("Chrome", "Chrome"), ("Safari", "Safari")),
)
_SYSTEMS = (
    *(("Windows", "Windows"), ("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad")),
    *(("Mac OS X", "macOS"), ("CrOS", "ChromeOS"), ("Linux", "Linux")),
)


def program(user_agent: Optional[str]) -> str:
    """A short name for a ``User-Agent``, without the version, which changes with each update."""
    text = user_agent or ""
    if text.startswith("Mozilla/"):
        browser = next((name for mark, name in _BROWSERS if f"{mark}/" in text), "a browser")
        system = next((name for mark, name in _SYSTEMS if mark in text), None)
        return f"{browser} on {system}" if system else browser
    name = re.split(r"[/\s]", text.strip(), maxsplit=1)[0]
    return re.sub(r"[^\w.+-]", "", name)[:40] or "unknown"


_place: ContextVar[Optional[Place]] = ContextVar("tyrocraft_place", default=None)
_refused: ContextVar[Optional[Callable[[], None]]] = ContextVar("tyrocraft_refused", default=None)


def place() -> Optional[Place]:
    """Where the request that is being answered comes from; None outside one."""
    return _place.get()


@contextmanager
def coming_from(address: Optional[str], user_agent: Optional[str]) -> Iterator[None]:
    """A block that answers a request from there."""
    token = _place.set(Place(address, program(user_agent)))
    try:
        yield
    finally:
        _place.reset(token)


@contextmanager
def used_by(uses: "Uses", person: Caller) -> Iterator[None]:
    """A block that answers a request of ``person``, in which :func:`refused` counts for them."""
    token = _refused.set(lambda: uses.of(person, refused=1))
    try:
        yield
    finally:
        _refused.reset(token)


def refused() -> None:
    """What the caller asked for isn't allowed. Outside a request with a login: nothing. It asks
    the store."""
    if (count := _refused.get()) is not None:
        count()


@dataclass
class _Waiting:
    """What isn't written yet of a place."""

    user_id: str
    written: float = 0.0
    refusals_written: float = 0.0
    refused: int = 0
    tried: int = 0  # those of them that were refused for what the token was used for
    reason: Optional[str] = None  # that of the others


_Key = Tuple[str, str, Optional[str], str]


class Uses:
    """The places in the store of the users, which ``store`` returns (None: there is none)."""

    def __init__(self, store: Callable[[], Optional[NoSQLEngine]]) -> None:
        self._store = store
        self._guard = threading.Lock()
        self._places: OrderedDict[_Key, _Waiting] = OrderedDict()
        self._of_login: Dict[Tuple[str, str], Set[_Key]] = {}

    def of(self, person: Caller, refused: int = 0) -> None:
        """Note that ``person`` sent the request that is being answered. Runs aren't noted: they
        call from the server, for whoever started them."""
        if person.user_id is None or person.run_id is not None:
            return
        if person.login_id is not None:
            self.note(LOGIN, person.login_id, person.user_id, refused)
        elif person.token_id is not None:
            self.note(TOKEN, person.token_id, person.user_id, refused)
        elif person.by_proxy:
            self.note(PROXY, person.user_id, person.user_id, refused)

    def note(
        self,
        kind: str,
        login_id: str,
        user_id: str,
        refused: int = 0,
        reason: Optional[str] = None,
    ) -> None:
        """Note a use from the current :func:`place`, or ``refused`` ones, with the ``reason`` if
        the token itself was refused there. It never fails: people can work also if this can't be
        written."""
        if (here := place()) is None:
            return
        moment = time.monotonic()
        with self._guard:
            key = self._key((kind, login_id, here.area, here.program), moment)
            waiting = self._places.setdefault(key, _Waiting(user_id))
            self._places.move_to_end(key)
            self._of_login.setdefault(key[:2], set()).add(key)
            waiting.refused += refused
            waiting.tried += 0 if reason else refused
            waiting.reason = reason or waiting.reason
            written, every = waiting.written, USE_EVERY
            if refused:
                written, every = waiting.refusals_written, REFUSAL_EVERY
            due = not written or moment - written >= every
            forgotten = []
            while len(self._places) > _REMEMBERED:
                forgotten.append(self._forget(next(iter(self._places))))
        for old, left in forgotten:
            if left.refused:
                self._write(old, left)
        if due:
            self._write(key, waiting)

    def _key(self, key: _Key, moment: float) -> _Key:
        """``key``, or a common one if this login comes from ever more places right now, so that
        nobody can make the server write for each request by calling themselves something else."""
        known = self._of_login.get(key[:2], set())
        if key in known or len(known) < MOST_PLACES:
            return key
        for old in [k for k in known if k in self._places]:
            left = self._places[old]
            if not left.refused and moment - left.written >= USE_EVERY:
                self._forget(old)
        if len(known) < MOST_PLACES:
            return key
        common = (*key[:3], OTHER_PROGRAMS)
        if common in known or len(known) < 2 * MOST_PLACES:
            return common
        return (*key[:2], None, OTHER_PLACES)

    def _forget(self, key: _Key) -> Tuple[_Key, _Waiting]:
        known = self._of_login.get(key[:2], set())
        known.discard(key)
        if not known:
            self._of_login.pop(key[:2], None)
        return key, self._places.pop(key)

    def flush(self) -> None:
        """Write the refusals that wait, before somebody looks at them."""
        with self._guard:
            waiting = [(key, w) for key, w in self._places.items() if w.refused]
        for key, one in waiting:
            self._write(key, one)

    def _write(self, key: _Key, waiting: _Waiting) -> None:
        # No lock while it is written: whoever calls may be in a transaction that others wait for
        with self._guard:
            left = replace(waiting)
            waiting.refused, waiting.tried, waiting.reason = 0, 0, None
            waiting.written = time.monotonic()
            if left.refused:
                waiting.refusals_written = waiting.written
        try:
            if store := self._store():
                with store.transaction():
                    self._keep(store, key, left)
        except Exception as e:  # e.g. the disk is full: the request is answered all the same
            with self._guard:
                waiting.refused += left.refused
                waiting.tried += left.tried
                waiting.reason = waiting.reason or left.reason
            # Of a fresh context: not in the log of the group that the request was for
            Context().run(logger.warning, "Where a login is used can't be noted: %s", e)

    @staticmethod
    def _keep(store: NoSQLEngine, key: _Key, waiting: _Waiting) -> None:
        kind, login_id, area, with_program = key
        own = {"kind": kind, "login_id": login_id}
        moment = datetime.now(UTC).isoformat()
        where = own | {"address": area or "", "program": with_program}
        new: Dict[str, Any] = {
            "user_id": waiting.user_id,
            "first_at": moment,
            "last_at": moment,
            "refused": 0,
        }
        found = store.find_one(USES, where)
        if found is None:
            prune(store)
            if not store.find_one("users", {"user_id": waiting.user_id}):  # just removed
                return
            if where["program"] != OTHER_PLACES:
                _make_room(store, own)
            found = where | new | {"refused_at": None, "folded": []}
            others = store.find_one(USES, own | {"program": OTHER_PLACES})
            if others and where["address"] in others["folded"]:  # it comes back: no news
                reasons = {n: others[n] for n in ("ended_at", "elsewhere_at") if others.get(n)}
                found |= {"back": True, **reasons}
            store.insert(USES, found)
        change: Dict[str, Any] = {"last_at": moment}
        if waiting.refused:
            change |= {"refused": found["refused"] + waiting.refused, "refused_at": moment}
            if waiting.reason and not found.get(f"{waiting.reason}_at"):
                change[f"{waiting.reason}_at"] = moment  # the first time
        if waiting.tried and kind == TOKEN:
            before = found.get("tried") or 0
            change["tried"] = before + waiting.tried
            often = before < REFUSED_OFTEN <= change["tried"] and not found.get("back")
            _count(store, login_id, waiting.tried, moment, often)
        store.update(USES, where, change)


def _count(store: NoSQLEngine, token_id: str, refused: int, moment: str, here_often: bool) -> None:
    """Count what a token tried and may not do, wherever that was, and since when it is often;
    ``here_often``: it just became that at one more place."""
    token = store.find_one("tokens", {"token_id": token_id})
    if token is None:
        return
    before = token.get("refused") or 0
    often = REFUSED_OFTEN
    while often <= before:
        often *= 10
    change: Dict[str, Any] = {"refused": before + refused}
    if here_often or before + refused >= often:
        change["refused_often_at"] = moment
    store.update("tokens", {"token_id": token_id}, change)


def _make_room(store: NoSQLEngine, own: Dict[str, Any]) -> None:
    """Count one place of a login among the others, if there are :data:`MOST_PLACES`: the one that
    was unused the longest, first of the addresses that are there several times."""
    places = store.find(USES, own)
    others = next((p for p in places if p["program"] == OTHER_PLACES), None)
    places = [p for p in places if p is not others]
    if len(places) < MOST_PLACES:
        return
    times = Counter(p["address"] for p in places)
    old = min(places, key=lambda p: (times[p["address"]] == 1, p["last_at"]))
    store.delete(USES, own | {"address": old["address"], "program": old["program"]})
    if others is None:
        folded = {"address": "", "program": OTHER_PLACES, "folded": [old["address"]]}
        store.insert(USES, {**old, **folded})
        return
    first = {
        name: min(filter(None, (old.get(name), others.get(name))))
        for name in {**old, **others}
        if name.endswith("_at") and (old.get(name) or others.get(name))
    }
    latest = {
        name: max(old[name] or "", others[name] or "") or None for name in ("last_at", "refused_at")
    }
    store.update(
        USES,
        own | {"address": "", "program": OTHER_PLACES},
        first
        | latest
        | {
            "refused": old["refused"] + others["refused"],
            "tried": (old.get("tried") or 0) + (others.get("tried") or 0),
            "folded": [a for a in others["folded"] if a != old["address"]][-MOST_FOLDED + 1 :]
            + [old["address"]],
        },
    )


def prune(store: NoSQLEngine) -> None:
    """Delete what is older than :data:`KEPT`."""
    before = (datetime.now(UTC) - KEPT).isoformat()
    store.delete(USES, {"last_at": {"$lt": before}})
    store.delete(ENDED, {"ended_at": {"$lt": before}})


def forget(store: NoSQLEngine, user_id: str) -> None:
    """Delete everything about a user."""
    store.delete(USES, {"user_id": user_id})
    store.delete(ENDED, {"user_id": user_id})

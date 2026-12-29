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
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from ipaddress import IPv6Address, ip_address
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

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
OTHER_PLACES = "other places"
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


_Key = Tuple[str, str, Optional[str], str]


class Uses:
    """The places in the store of the users, which ``store`` returns (None: there is none)."""

    def __init__(self, store: Callable[[], Optional[NoSQLEngine]]) -> None:
        self._store = store
        self._guard = threading.Lock()
        self._places: OrderedDict[_Key, _Waiting] = OrderedDict()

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

    def note(self, kind: str, login_id: str, user_id: str, refused: int = 0) -> None:
        """Note a use from the current :func:`place`, or ``refused`` ones. It never fails: people
        can work also if this can't be written."""
        if (here := place()) is None:
            return
        key = (kind, login_id, here.area, here.program)
        with self._guard:
            waiting = self._places.setdefault(key, _Waiting(user_id))
            self._places.move_to_end(key)
            waiting.refused += refused
            moment = time.monotonic()
            if refused:
                due = not waiting.refusals_written or (
                    moment - waiting.refusals_written >= REFUSAL_EVERY
                )
            else:
                due = not waiting.written or moment - waiting.written >= USE_EVERY
            forgotten = []
            while len(self._places) > _REMEMBERED:
                forgotten.append(self._places.popitem(last=False))
        for old, left in forgotten:
            if left.refused:
                self._write(old, left)
        if due:
            self._write(key, waiting)

    def flush(self) -> None:
        """Write the refusals that wait, before somebody looks at them."""
        with self._guard:
            waiting = [(key, w) for key, w in self._places.items() if w.refused]
        for key, one in waiting:
            self._write(key, one)

    def _write(self, key: _Key, waiting: _Waiting) -> None:
        # No lock while it is written: whoever calls may be in a transaction that others wait for
        with self._guard:
            refused, waiting.refused = waiting.refused, 0
            waiting.written = time.monotonic()
            if refused:
                waiting.refusals_written = waiting.written
        try:
            if store := self._store():
                with store.transaction():
                    self._keep(store, key, waiting.user_id, refused)
        except Exception as e:  # e.g. the disk is full: the request is answered all the same
            with self._guard:
                waiting.refused += refused
            # Of a fresh context: not in the log of the group that the request was for
            Context().run(logger.warning, "Where a login is used can't be noted: %s", e)

    @staticmethod
    def _keep(store: NoSQLEngine, key: _Key, user_id: str, refused: int) -> None:
        kind, login_id, area, with_program = key
        own = {"kind": kind, "login_id": login_id}
        moment = datetime.now(UTC).isoformat()
        places = store.find(USES, own)
        where = {"address": area or "", "program": with_program}
        found = next((p for p in places if p.items() >= where.items()), None)
        if found is None and len(places) >= MOST_PLACES:
            where = {"address": "", "program": OTHER_PLACES}
            found = next((p for p in places if p.items() >= where.items()), None)
        change: Dict[str, Any] = {"last_at": moment}
        if refused:
            change |= {"refused": (found or {}).get("refused", 0) + refused, "refused_at": moment}
        if found is not None:
            store.update(USES, own | where, change)
            return
        prune(store)
        if not store.find_one("users", {"user_id": user_id}):  # they were removed just now
            return
        new = {"user_id": user_id, "first_at": moment, "refused": 0, "refused_at": None}
        store.insert(USES, own | where | new | change)


def prune(store: NoSQLEngine) -> None:
    """Delete what is older than :data:`KEPT`."""
    before = (datetime.now(UTC) - KEPT).isoformat()
    store.delete(USES, {"last_at": {"$lt": before}})
    store.delete(ENDED, {"ended_at": {"$lt": before}})


def forget(store: NoSQLEngine, user_id: str) -> None:
    """Delete everything about a user."""
    store.delete(USES, {"user_id": user_id})
    store.delete(ENDED, {"user_id": user_id})

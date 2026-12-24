"""Leases in a store: one holder at a time, passed on when it stops or dies.

A lease is a document with ``holder``, ``expires_at`` and a fencing ``token``,
found by ``{key: name}`` in a collection: a named lease ``{"name", ...}`` in
the store's ``leases`` collection (the scheduler's), or the lease fields of a
document elsewhere (a job in :mod:`agent_framework.runtime.worker`).
:meth:`Lease.acquire` takes it when it is free or expired, or extends it for
its holder, in one store transaction; the holder calls :meth:`Lease.renew`
(or ``acquire``) before ``seconds`` pass to keep it, and :meth:`Lease.release`
frees it at once.

**Fencing.** Every takeover increases the lease's ``token``. A holder that
stalled past ``expires_at`` may still believe it holds the lease; work that
must happen at most once goes inside :meth:`Lease.fenced`, which checks in the
same store transaction that the token is still this holder's. Expiry is
wall-clock based, so clocks only decide *when* another holder may take over;
the token decides whether a stalled holder's write still counts.

As with the job queue, on SQLite (WAL) several processes can share a lease;
TinyDB is safe within one process only.
"""

import os
import socket
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, Iterator, Optional

from ..core.nosql_engine import NoSQLEngine

#: Where named leases live
LEASES_COLLECTION = "leases"  # in nosql_engine.NOT_COPIED
#: The lease fields of a document
HOLDER, EXPIRES_AT, TOKEN = "holder", "expires_at", "token"


class LeaseLost(Exception):
    """The lease passed to another holder (its token changed)."""


def _now(offset: float = 0.0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=offset)).isoformat(timespec="microseconds")


def expired() -> Dict[str, Any]:
    """A filter for documents whose lease has run out."""
    return {EXPIRES_AT: {"$lt": _now()}}


def default_holder(prefix: str) -> str:
    """A name unique to this process and call: ``prefix@host:pid:random``."""
    return f"{prefix}@{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class Lease:
    """The lease ``{key: name}`` in ``store``, taken by ``holder`` for ``seconds`` at a time.

    ``token`` is the fencing token of this holder's current takeover (None
    until :meth:`acquire` succeeds).
    """

    def __init__(
        self,
        store: NoSQLEngine,
        name: str,
        holder: str,
        seconds: float,
        collection: str = LEASES_COLLECTION,
        key: str = "name",
    ):
        self.store, self.name, self.holder, self.seconds = store, name, holder, seconds
        self.collection, self.key = collection, key
        self.token: Optional[int] = None

    def _mine(self) -> Dict[str, Any]:
        """A filter for the lease document while this takeover holds it."""
        mine: Dict[str, Any] = {self.key: self.name, HOLDER: self.holder}
        if self.token is not None:
            mine[TOKEN] = self.token
        return mine

    def acquire(self) -> bool:
        """Take or extend the lease; whether ``holder`` now holds it."""
        with self.store.transaction():
            self.store.refresh()  # see what other processes wrote
            current = self.store.find_one(self.collection, {self.key: self.name})
            if current is None:
                self.token = 1
                self.store.insert(
                    self.collection,
                    {
                        self.key: self.name,
                        HOLDER: self.holder,
                        EXPIRES_AT: _now(self.seconds),
                        TOKEN: 1,
                    },
                )
                return True
            held = current.get(HOLDER) is not None and (current.get(EXPIRES_AT) or "") > _now()
            if held and current.get(HOLDER) != self.holder:
                return False
            token = int(current.get(TOKEN) or 0)
            if not (held and token == self.token):  # a takeover: fence off earlier holders
                token += 1
            claim = {HOLDER: self.holder, EXPIRES_AT: _now(self.seconds), TOKEN: token}
            self.store.update(self.collection, {self.key: self.name}, claim)
            self.token = token
            return True

    def renew(self) -> bool:
        """Extend the lease if this takeover still holds it (never takes it over)."""
        with self.store.transaction():
            self.store.refresh()
            return bool(
                self.store.update(self.collection, self._mine(), {EXPIRES_AT: _now(self.seconds)})
            )

    @contextmanager
    def fenced(self) -> Iterator[None]:
        """A store transaction in which this takeover holds the lease (renewed).

        Raises:
            LeaseLost: Another holder took it over since (nothing in the block ran)
        """
        with self.store.transaction():
            if not self.renew():
                raise LeaseLost(f"Lease {self.name!r} is no longer held by {self.holder}")
            yield

    def release(self) -> None:
        """Free the lease if ``holder`` holds it (another process may take it at once)."""
        with self.store.transaction():
            self.store.update(self.collection, self._mine(), {HOLDER: None, EXPIRES_AT: _now()})

    def holder_now(self) -> Optional[str]:
        """Who holds the lease now (None: free or expired)."""
        self.store.refresh()
        current = self.store.find_one(self.collection, {self.key: self.name})
        if current is None or (current.get(EXPIRES_AT) or "") <= _now():
            return None
        return current.get(HOLDER)

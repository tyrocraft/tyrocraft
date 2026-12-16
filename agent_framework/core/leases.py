"""Named leases in a store: one holder at a time, passed on when it stops or dies.

A lease is a document ``{"name", "holder", "expires_at"}`` in the store's
``leases`` collection. :meth:`Lease.acquire` takes it when it is free or
expired, or extends it for its holder, in one store transaction; the holder
calls it again before ``seconds`` pass to keep it, and :meth:`Lease.release`
frees it at once. As with the job queue (:mod:`agent_framework.runtime.worker`),
on SQLite (WAL) several processes can share a lease; TinyDB is safe within one
process only.
"""

import os
import socket
import uuid
from datetime import UTC, datetime, timedelta
from typing import Optional

from .nosql_engine import NoSQLEngine

#: Where leases live
LEASES_COLLECTION = "leases"  # in nosql_engine.NOT_COPIED


def _now(offset: float = 0.0) -> str:
    return (datetime.now(UTC) + timedelta(seconds=offset)).isoformat(timespec="microseconds")


def default_holder(prefix: str) -> str:
    """A name unique to this process and call: ``prefix@host:pid:random``."""
    return f"{prefix}@{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


class Lease:
    """The lease ``name`` in ``store``, taken by ``holder`` for ``seconds`` at a time."""

    def __init__(
        self,
        store: NoSQLEngine,
        name: str,
        holder: str,
        seconds: float,
        collection: str = LEASES_COLLECTION,
    ):
        self.store, self.name, self.holder, self.seconds = store, name, holder, seconds
        self.collection = collection

    def acquire(self) -> bool:
        """Take or extend the lease; whether ``holder`` now holds it."""
        with self.store.transaction():
            self.store.refresh()  # see what other processes wrote
            current = self.store.find_one(self.collection, {"name": self.name})
            claim = {"holder": self.holder, "expires_at": _now(self.seconds)}
            if current is None:
                self.store.insert(self.collection, {"name": self.name, **claim})
                return True
            if current.get("holder") not in (None, self.holder) and current["expires_at"] > _now():
                return False
            self.store.update(self.collection, {"name": self.name}, claim)
            return True

    def release(self) -> None:
        """Free the lease if ``holder`` holds it (another process may take it at once)."""
        with self.store.transaction():
            self.store.update(
                self.collection,
                {"name": self.name, "holder": self.holder},
                {"holder": None, "expires_at": _now()},
            )

    def holder_now(self) -> Optional[str]:
        """Who holds the lease now (None: free or expired)."""
        self.store.refresh()
        current = self.store.find_one(self.collection, {"name": self.name})
        if current is None or current["expires_at"] <= _now():
            return None
        return current.get("holder")

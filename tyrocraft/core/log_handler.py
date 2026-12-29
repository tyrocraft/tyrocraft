"""Log records in the store, linked to the workflow run that wrote them.

    >>> import logging
    >>> from tyrocraft.core import StoreLogHandler, open_store
    >>> handler = StoreLogHandler(open_store("./data/project.sqlite"))
    >>> logging.getLogger("tyrocraft").addHandler(handler)
    >>> handler.records(run_id=result.metadata["run_id"])  # doctest: +SKIP

Each record holds ``logged_at``, ``level``, ``logger``, ``message``,
``run_id`` and ``node_run_id`` (the run and node execution it was written
in, if any), ``module``, ``line`` and ``exception`` (the traceback, if any).
"""

import logging
import queue
import sys
import threading
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Union

from .nosql_engine import NoSQLEngine
from .records import LogRecord
from .status_logger import current_node_run_id, current_run_id

DEFAULT_LOG_COLLECTION = "log_records"
#: Holds the ``seq`` of the last record of each collection
LOG_SEQ_COLLECTION = "log_records_seq"
#: How long a QueuedLogHandler waits for its thread to store what was logged
FLUSH_SECONDS = 5.0


class StoreLogHandler(logging.Handler):
    """A ``logging.Handler`` that inserts each record into a store collection.

    Args:
        store: The store, best the one the project's runs are recorded in
        collection: The collection holding one document per record
        level: The lowest level stored (default: every level the logger passes)
    """

    def __init__(
        self,
        store: NoSQLEngine,
        collection: str = DEFAULT_LOG_COLLECTION,
        level: Union[int, str] = logging.NOTSET,
    ):
        super().__init__(level)
        self.store = store
        self.collection = collection
        self._emitting = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._emitting, "active", False):
            return  # a record logged while storing one (e.g. by the store) is dropped
        self._emitting.active = True
        try:
            self._insert([self.document(record)])
        except Exception:
            self.handleError(record)
        finally:
            self._emitting.active = False

    def _insert(self, documents: List[Dict[str, Any]]) -> None:
        """Store the documents with the next ``seq`` numbers."""
        with self.store.transaction():
            last = last_log_seq(self.store, self.collection)
            for seq, document in enumerate(documents, last + 1):
                document["seq"] = seq
            counter = {"name": self.collection}
            value = {"value": last + len(documents)}
            if last:
                self.store.update(LOG_SEQ_COLLECTION, counter, value)
            else:
                self.store.insert(LOG_SEQ_COLLECTION, {**counter, **value})
            self.store.insert_many(self.collection, documents)

    def document(self, record: logging.LogRecord) -> Dict[str, Any]:
        """The document stored for a record."""
        # A status record names its run and node execution itself
        event = getattr(record, "status_event", None)
        event = event if isinstance(event, dict) else {}
        exception = None
        if record.exc_info:
            exception = (self.formatter or logging.Formatter()).formatException(record.exc_info)
        return {
            "logged_at": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "run_id": event.get("run_id") or current_run_id.get(),
            "node_run_id": event.get("node_run_id") or current_node_run_id.get(),
            "module": record.module,
            "line": record.lineno,
            "exception": exception,
        }

    def records(
        self, run_id: Optional[str] = None, level: Optional[Union[int, str]] = None
    ) -> List[LogRecord]:
        """The stored records, oldest first; of one run, and at ``level`` or above."""
        return log_records(self.store, run_id, level, self.collection)


class QueuedLogHandler(StoreLogHandler):
    """A :class:`StoreLogHandler` that stores records in batches from its own thread.

    Logging never waits for the store, nor deadlocks with a transaction another
    thread holds, and a record logged in a transaction outlives its rollback.
    ``flush()`` waits until what was logged so far is stored; ``close()`` also
    ends the thread.
    """

    def __init__(
        self,
        store: NoSQLEngine,
        collection: str = DEFAULT_LOG_COLLECTION,
        level: Union[int, str] = logging.NOTSET,
    ):
        super().__init__(store, collection, level)
        # Documents to insert; an event to set once those before it are; None ends the thread
        self._queue: queue.SimpleQueue[Union[Dict[str, Any], threading.Event, None]] = (
            queue.SimpleQueue()
        )
        self._guard = threading.Lock()
        self._stopped = False
        self._start()

    def _start(self) -> None:
        self._thread = threading.Thread(target=self._write, name="log-writer", daemon=True)
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(self._emitting, "active", False):
            return  # logged by the store while this handler's thread writes to it
        try:
            # logging.config closes every handler there is, as when uvicorn is configured, but
            # leaves those of the root logger in place: go on
            with self._guard:
                if self._stopped:
                    return
                if not self._thread.is_alive() and not sys.is_finalizing():
                    self._start()
            self._queue.put(self.document(record))
        except Exception:
            self.handleError(record)

    def _write(self) -> None:
        self._emitting.active = True
        item: Union[Dict[str, Any], threading.Event, None] = self._queue.get()
        while item is not None:
            batch: List[Dict[str, Any]] = []
            while isinstance(item, dict):
                batch.append(item)
                try:
                    item = self._queue.get_nowait()
                except queue.Empty:
                    break
            if batch:
                try:
                    self._insert(batch)
                except Exception as e:
                    if logging.raiseExceptions and sys.stderr:
                        print(f"{len(batch)} log records not stored: {e}", file=sys.stderr)
            if isinstance(item, threading.Event):
                item.set()
            if item is None:
                return
            item = self._queue.get()

    def flush(self) -> None:
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            written = threading.Event()
            self._queue.put(written)
            written.wait(FLUSH_SECONDS)

    def stop(self) -> None:
        """Close it for good: a record that is on its way is dropped."""
        with self._guard:
            self._stopped = True
        self.close()

    def close(self) -> None:
        if self._thread.is_alive():
            self._queue.put(None)
            self._thread.join(FLUSH_SECONDS)
        super().close()


def last_log_seq(store: NoSQLEngine, collection: str = DEFAULT_LOG_COLLECTION) -> int:
    """The ``seq`` of the last record stored (0 if there is none)."""
    counter = store.find_one(LOG_SEQ_COLLECTION, {"name": collection})
    return int(counter["value"]) if counter else 0


def log_records(
    store: NoSQLEngine,
    run_id: Optional[str] = None,
    level: Optional[Union[int, str]] = None,
    collection: str = DEFAULT_LOG_COLLECTION,
) -> List[LogRecord]:
    """The records a StoreLogHandler stored, oldest first; of one run, at ``level`` or above."""
    found = store.find(collection, {"run_id": run_id} if run_id is not None else {})
    if level is not None:
        minimum = level if isinstance(level, int) else logging.getLevelName(level.upper())
        found = [r for r in found if logging.getLevelName(r["level"]) >= minimum]
    return [LogRecord.model_validate(r) for r in sorted(found, key=lambda r: r["logged_at"])]

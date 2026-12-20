"""Log records in the store, linked to the workflow run that wrote them.

    >>> import logging
    >>> from agent_framework.core import StoreLogHandler, open_store
    >>> handler = StoreLogHandler(open_store("./data/project.sqlite"))
    >>> logging.getLogger("agent_framework").addHandler(handler)
    >>> handler.records(run_id=result.metadata["run_id"])  # doctest: +SKIP

Each record holds ``logged_at``, ``level``, ``logger``, ``message``,
``run_id`` and ``node_run_id`` (the run and node execution it was written
in, if any), ``module``, ``line`` and ``exception`` (the traceback, if any).
"""

import logging
import threading
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Union

from .nosql_engine import NoSQLEngine
from .records import LogRecord
from .status_logger import current_node_run_id, current_run_id

DEFAULT_LOG_COLLECTION = "log_records"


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
            self.store.insert(self.collection, self.document(record))
        except Exception:
            self.handleError(record)
        finally:
            self._emitting.active = False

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

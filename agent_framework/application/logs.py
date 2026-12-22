"""Process-wide logging of a project: its log in the store and on the terminal.

:class:`ProjectLogs` stores what the process logs (runs, worker, scheduler, Studio
actions) in the project's store, from the setting ``log_level`` up, and shows it on
the terminal unless the application configured logging itself. Loggers outside the
framework are kept from ``WARNING`` up, at ``DEBUG`` entirely.
"""

import logging
import threading
from contextvars import ContextVar
from typing import TYPE_CHECKING, Dict, List, Optional

from ..core.log_handler import DEFAULT_LOG_COLLECTION, QueuedLogHandler
from ..core.nosql_engine import NoSQLEngine
from ..core.status_logger import STATUS_LOGGER_NAME, current_run_id

if TYPE_CHECKING:
    from .context import AppContext

#: Days the store keeps log records by default (setting ``log_retention_days``)
LOG_RETENTION_DAYS = 30
FRAMEWORK_LOGGER = "agent_framework"
TERMINAL_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

#: The project whose run executes in this context (parallel nodes copy it): its
#: records are not stored by other projects open in this process
current_project: ContextVar[Optional["AppContext"]] = ContextVar("current_project", default=None)

_lock = threading.RLock()
_started: List["ProjectLogs"] = []
_levels: Dict[str, int] = {}  # the loggers' own levels, restored when nothing is started
_terminal: Optional[logging.Handler] = None


def _kept(record: logging.LogRecord, level: int) -> bool:
    """Whether a log from ``level`` up has the record (see the module docstring)."""
    framework = record.name.split(".", 1)[0] == FRAMEWORK_LOGGER
    minimum = level if framework or level <= logging.DEBUG else max(level, logging.WARNING)
    return record.levelno >= minimum


def _configure() -> None:
    """Fit the loggers' levels and the terminal handler to the projects started."""
    global _terminal
    root, framework = logging.getLogger(), logging.getLogger(FRAMEWORK_LOGGER)
    if _terminal is not None:
        root.removeHandler(_terminal)
        _terminal = None
    for name, level in _levels.items():
        logging.getLogger(name).setLevel(level)
    _levels.clear()
    if not _started:
        return
    lowest = min(logs.level or logging.WARNING for logs in _started)
    for logger in (framework, root) if lowest <= logging.DEBUG else (framework,):
        if logger.getEffectiveLevel() > lowest:
            _levels[logger.name] = logger.level
            logger.setLevel(lowest)
    # Any handler on the root logger turns off Python's own output of warnings to stderr
    if all(isinstance(handler, QueuedLogHandler) for handler in root.handlers):
        shown = min(
            (logs.level or logging.WARNING) if logs.terminal else logging.WARNING
            for logs in _started
        )
        _terminal = logging.StreamHandler()
        _terminal.setFormatter(logging.Formatter(TERMINAL_FORMAT))
        _terminal.addFilter(lambda record: _kept(record, shown))
        root.addHandler(_terminal)


class ProjectLogs:
    """Keeps the process's log in a project's store, from construction to :meth:`stop`.

    Args:
        project: The context whose store it is (see :data:`current_project`)
        store: The store
        level: The lowest level stored (a level name); None stores nothing
        terminal: Show the same level on the terminal (else warnings and errors)
    """

    def __init__(
        self, project: "AppContext", store: NoSQLEngine, level: Optional[str], terminal: bool
    ):
        self.project, self.terminal = project, terminal
        self.level: Optional[int] = None
        self._handler = QueuedLogHandler(store)
        self._handler.addFilter(self._stores)
        # uvicorn's loggers don't reach the root logger once uvicorn configured them
        server = logging.getLogger("uvicorn")
        self._loggers = [logging.getLogger(), *([] if server.propagate else [server])]
        for logger in self._loggers:
            logger.addHandler(self._handler)
        with _lock:
            _started.append(self)
        self.set_level(level)

    def _stores(self, record: logging.LogRecord) -> bool:
        if self.level is None or not _kept(record, self.level):
            return False
        project = current_project.get()
        if project is None:
            # A run of the application's own engine is its to log: it may write to the
            # same TinyDB file, which takes one writer
            return current_run_id.get() is None and record.name != STATUS_LOGGER_NAME
        return project is self.project

    def set_level(self, level: Optional[str]) -> None:
        """Store (and show) records from ``level`` up from now on."""
        with _lock:
            self.level = None if level is None else logging.getLevelNamesMapping()[level]
            _configure()

    def flush(self) -> None:
        """Wait until everything logged so far is stored."""
        self._handler.flush()

    def stop(self) -> None:
        """Store what was logged and restore the process's logging."""
        for logger in self._loggers:
            logger.removeHandler(self._handler)
        with _lock:
            if self in _started:
                _started.remove(self)
            _configure()
        self._handler.close()


def prune(store: NoSQLEngine, before: str) -> int:
    """Delete the log records written before the time ``before`` (ISO); returns how many."""
    return store.delete(DEFAULT_LOG_COLLECTION, {"logged_at": {"$lt": before}})

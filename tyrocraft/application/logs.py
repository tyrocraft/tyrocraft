"""Process-wide logging of a project: its log in the store and on the terminal.

:class:`ProjectLogs` stores what the process logs (runs, worker, scheduler, Studio
actions) in the project's store, from the setting ``log_level`` up, and shows it on
the terminal unless the application configured logging itself. Loggers outside the
framework are kept from ``WARNING`` up, at ``DEBUG`` entirely. :func:`logs` reads the
stored log page by page.
"""

import logging
import threading
from contextlib import contextmanager
from contextvars import Context, ContextVar
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Optional

from ..core.log_handler import DEFAULT_LOG_COLLECTION, QueuedLogHandler, last_log_seq
from ..core.nosql_engine import NoSQLEngine, open_store, store_exists
from ..core.status_logger import STATUS_LOGGER_NAME, WorkflowStatusLogger, current_run_id
from .errors import BadRequest
from .models import LogEntry, LogPage
from .project_settings import LOG_LEVELS
from .roles import caller

if TYPE_CHECKING:
    from .context import AppContext

#: Days the store keeps log records by default (setting ``log_retention_days``)
LOG_RETENTION_DAYS = 30
#: How many records :func:`logs` returns by default and at most, how many it reads at
#: a time and at most per page (a filter that matches few continues on the next page)
LOGS_LIMIT, MAX_LOGS_LIMIT = 100, 200
SCAN_BLOCK, SCAN_LIMIT = 1000, 20_000
#: What :func:`logs` can be limited to: records written in runs, or outside them
SOURCES = ("runs", "process", "server")
FRAMEWORK_LOGGER = "tyrocraft"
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
        project: The context whose store it is (see :data:`current_project`); None: the server's
        process: Whether it stores what belongs to no project
        store: The store
        level: The lowest level stored (a level name); None stores nothing
        terminal: Show the same level on the terminal (else warnings and errors)
    """

    def __init__(
        self,
        project: Optional["AppContext"],
        store: NoSQLEngine,
        level: Optional[str],
        terminal: bool,
        process: Callable[[], bool] = lambda: True,
    ):
        self._process, self._store = process, store
        self.project, self.terminal = project, terminal
        self.level: Optional[int] = None
        self._handler = QueuedLogHandler(store)
        self._handler.addFilter(self._stores)
        self._loggers: List[logging.Logger] = []
        self.attach()
        with _lock:
            _started.append(self)
        self.set_level(level)

    def attach(self) -> None:
        """Listen to the root logger, and to uvicorn's own one once uvicorn configured it: its
        records don't reach the root logger then. Again if that happened after the start."""
        server = logging.getLogger("uvicorn")
        for logger in [logging.getLogger(), *([] if server.propagate else [server])]:
            if self._handler not in logger.handlers:
                logger.addHandler(self._handler)
            if logger not in self._loggers:
                self._loggers.append(logger)

    def _stores(self, record: logging.LogRecord) -> bool:
        if self.level is None or not _kept(record, self.level):
            return False
        project = current_project.get()
        if project is None:
            # A run of the application's own engine is its to log: it may write to the
            # same TinyDB file, which takes one writer
            own = current_run_id.get() is not None or record.name == STATUS_LOGGER_NAME
            return not own and self._process()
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


@contextmanager
def logged_for(ctx: "AppContext") -> Iterator[None]:
    """A block whose records are the project's."""
    token = current_project.set(ctx)
    try:
        yield
    finally:
        current_project.reset(token)


def project_context(ctx: "AppContext") -> Context:
    """What a thread of a project runs in: its records are the project's, also outside runs, and
    it acts for nobody, whoever's request started it."""
    context = Context()
    context.run(current_project.set, ctx)
    return context


def prune(store: NoSQLEngine, before: str) -> int:
    """Delete the log records written before the time ``before`` (ISO); returns how many."""
    return store.delete(DEFAULT_LOG_COLLECTION, {"logged_at": {"$lt": before}})


def logs(
    ctx: "AppContext",
    before: Optional[int] = None,
    after: Optional[int] = None,
    level: Optional[str] = None,
    source: Optional[str] = None,
    workflow_id: Optional[str] = None,
    q: Optional[str] = None,
    limit: int = LOGS_LIMIT,
) -> LogPage:
    """Stored log records, oldest first: the latest ``limit``, those before the cursor
    ``before``, or the first ones after ``after``.

    A page can hold fewer records than ``limit``, or none, although more match: go on
    with its ``next_before`` until that is None.

    Args:
        level: Only records from this level up
        source: Only records written in ``runs``, or outside them (``process``); ``server``: those
            that belong to no group, once there are several (super admins only)
        workflow_id: Only records of this workflow's runs
        q: Only records with this text in the message, logger, run ID or exception

    Raises:
        BadRequest: Both cursors, or an unknown level or source
    """
    if before is not None and after is not None:
        raise BadRequest("Give before or after, not both")
    if level and level.upper() not in LOG_LEVELS:
        raise BadRequest(f"level must be one of {', '.join(LOG_LEVELS)}")
    if source and source not in SOURCES:
        raise BadRequest(f"source must be one of {', '.join(SOURCES)}")
    limit = max(1, min(limit, MAX_LOGS_LIMIT))
    if source == "server":
        caller().check("server_log", ctx.group)
        ctx.groups.flush_server_log()
        location = ctx.groups.server_log()
        if location is None or not store_exists(location):
            return LogPage(
                records=[],
                next_after=0,
                next_before=None,
                stored_level=ctx.settings.stored_log_level(),
            )
        with open_store(location) as log:
            page = _page(ctx, log, before, after, level, "process", None, q, limit)
        return page
    ctx.flush_logs()
    return _page(ctx, ctx.run_store(), before, after, level, source, workflow_id, q, limit)


def _page(
    ctx: "AppContext",
    store: NoSQLEngine,
    before: Optional[int],
    after: Optional[int],
    level: Optional[str],
    source: Optional[str],
    workflow_id: Optional[str],
    q: Optional[str],
    limit: int,
) -> LogPage:
    store.refresh()  # see what other processes wrote
    runs_collection = WorkflowStatusLogger(store=store).runs_collection
    levels = LOG_LEVELS[LOG_LEVELS.index(level.upper()) :] if level else None
    runs = (
        {r["run_id"] for r in store.find(runs_collection, {"workflow_id": workflow_id})}
        if workflow_id
        else None
    )
    text = (q or "").strip().lower()

    def matches(record: Dict[str, Any]) -> bool:
        run_id = record.get("run_id")
        if (levels and record["level"] not in levels) or (runs is not None and run_id not in runs):
            return False
        if source and (source == "runs") != (run_id is not None):
            return False
        fields = (record.get(name) for name in ("message", "logger", "run_id", "exception"))
        return not text or any(text in str(field).lower() for field in fields if field)

    def read(above: int, upto: int) -> List[Dict[str, Any]]:
        found = store.find(DEFAULT_LOG_COLLECTION, {"seq": {"$gt": above, "$lte": upto}})
        return sorted(filter(matches, found), key=lambda r: r["seq"])

    last = last_log_seq(store)
    records: List[Dict[str, Any]] = []
    next_before: Optional[int] = None
    next_after = last
    if after is not None:
        position = after = min(after, last)  # beyond it: the cursor of another store
        while position < min(last, after + SCAN_LIMIT) and len(records) < limit:
            upto = min(position + SCAN_BLOCK, last)
            records += read(position, upto)
            position = upto
        next_after = position
        if len(records) > limit:
            records = records[:limit]
            next_after = records[-1]["seq"]
    else:
        top = last if before is None else min(before - 1, last)
        first = store.find_one(DEFAULT_LOG_COLLECTION, {"seq": {"$gt": 0}})
        lowest = first["seq"] - 1 if first else top  # older ones were deleted
        position = top
        while position > max(lowest, top - SCAN_LIMIT) and len(records) < limit:
            down = max(position - SCAN_BLOCK, lowest)
            records = read(down, position) + records
            position = down
        if len(records) > limit:
            records = records[-limit:]
            position = records[0]["seq"] - 1
        next_before = position + 1 if position > lowest else None
    return LogPage(
        records=_entries(store, records),
        next_after=next_after,
        next_before=next_before,
        stored_level=ctx.settings.stored_log_level(),
    )


def _entries(store: NoSQLEngine, records: List[Dict[str, Any]]) -> List[LogEntry]:
    """The records with their run's workflow and their node's ID."""
    status = WorkflowStatusLogger(store=store)

    def named(collection: str, key: str) -> Dict[str, Dict[str, Any]]:
        ids = sorted({r[key] for r in records if r.get(key)})
        return {d[key]: d for d in store.find(collection, {key: {"$in": ids}})} if ids else {}

    runs = named(status.runs_collection, "run_id")
    nodes = named(status.nodes_collection, "node_run_id")
    return [
        LogEntry.model_validate(
            {
                **{k: v for k, v in record.items() if not k.startswith("_")},
                "workflow_id": (run := runs.get(record.get("run_id") or "", {})).get("workflow_id"),
                "workflow_name": run.get("workflow_name"),
                "node_id": nodes.get(record.get("node_run_id") or "", {}).get("node_id"),
            }
        )
        for record in records
    ]

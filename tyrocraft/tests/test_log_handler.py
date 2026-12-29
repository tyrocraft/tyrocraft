"""Tests for StoreLogHandler: log records in the store, linked to runs."""

import json
import logging
import threading
from pathlib import Path
from typing import Any, Iterator

import pytest

from tyrocraft.core import (
    StoreLogHandler,
    WorkflowEngine,
    WorkflowStatusLogger,
    log_records,
    open_store,
)
from tyrocraft.core.log_handler import QueuedLogHandler
from tyrocraft.core.nosql_engine import NoSQLEngine
from tyrocraft.core.status_logger import current_node_run_id, current_run_id
from tyrocraft.dry_run import DryRunClient
from tyrocraft.tests.records import plain

EXAMPLES = Path(__file__).resolve().parents[1] / "workflows" / "templates"


@pytest.fixture(params=[":memory:", "sqlite:///:memory:"])
def store(request: pytest.FixtureRequest) -> Iterator[NoSQLEngine]:
    with open_store(request.param) as engine:
        yield engine


@pytest.fixture
def log() -> Iterator[logging.Logger]:
    logger = logging.getLogger("tyrocraft.tests.log_handler")
    level, logger.level = logger.level, logging.DEBUG
    yield logger
    logger.handlers.clear()
    logger.setLevel(level)


def test_records_are_stored_with_their_run_and_node(
    store: NoSQLEngine, log: logging.Logger
) -> None:
    handler = StoreLogHandler(store)
    log.addHandler(handler)

    log.info("outside %s", "a run")
    run_token, node_token = current_run_id.set("run-1"), current_node_run_id.set("node-run-1")
    try:
        log.warning("inside")
    finally:
        current_node_run_id.reset(node_token)
        current_run_id.reset(run_token)

    outside, inside = plain(handler.records())
    assert outside["message"] == "outside a run" and outside["run_id"] is None
    assert outside["level"] == "INFO" and outside["logger"] == log.name
    assert (inside["run_id"], inside["node_run_id"]) == ("run-1", "node-run-1")
    assert plain(handler.records(run_id="run-1")) == [inside]
    assert plain(handler.records(level="warning")) == [inside]
    assert plain(log_records(store, level=logging.ERROR)) == []


def test_exceptions_and_levels(store: NoSQLEngine, log: logging.Logger) -> None:
    handler = StoreLogHandler(store, collection="logs", level=logging.ERROR)
    log.addHandler(handler)

    log.warning("not stored")
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed")

    (record,) = store.find("logs", {})
    assert record["level"] == "ERROR" and record["message"] == "failed"
    assert "ValueError: boom" in record["exception"]
    json.dumps(record)  # plain JSON


def test_a_record_logged_while_storing_is_dropped(log: logging.Logger) -> None:
    class Noisy(NoSQLEngine):
        """A store that logs on every insert, to the logger being handled."""

        def __init__(self) -> None:
            self.inserted: list = []

        def insert(self, collection: str, document: dict) -> Any:  # type: ignore[override]
            log.warning("inserting")
            if collection == "log_records":
                self.inserted.append(document)
            return str(len(self.inserted))

        def insert_many(self, collection: str, documents: list) -> Any:  # type: ignore[override]
            return [self.insert(collection, document) for document in documents]

        def __getattr__(self, name: str) -> Any:
            raise NotImplementedError(name)

    Noisy.__abstractmethods__ = frozenset()  # type: ignore[misc]
    store = Noisy()
    log.addHandler(StoreLogHandler(store))

    log.warning("hello")

    assert [d["message"] for d in store.inserted] == ["hello"]


def test_a_failing_store_never_breaks_logging(
    store: NoSQLEngine, log: logging.Logger, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler = StoreLogHandler(store)
    handled = []
    monkeypatch.setattr(handler, "handleError", handled.append)
    monkeypatch.setattr(store, "insert", lambda *a: 1 / 0)
    log.addHandler(handler)

    log.error("still fine")

    assert [r.getMessage() for r in handled] == ["still fine"]


def test_a_runs_records_are_linked_to_it(store: NoSQLEngine) -> None:
    status_log = logging.getLogger("tyrocraft.status")
    level = status_log.level
    status_log.setLevel(logging.DEBUG)
    handler = StoreLogHandler(store)
    status_log.addHandler(handler)
    try:
        workflow = json.loads((EXAMPLES / "single_task_summary.json").read_text())
        engine = WorkflowEngine(
            llm_client=DryRunClient(),
            default_model="dry-run",
            status_logger=WorkflowStatusLogger(store=store),
        )
        run_id = engine.execute(workflow, {"text": "Logs live in the store."}).metadata["run_id"]
    finally:
        status_log.removeHandler(handler)
        status_log.setLevel(level)

    records = plain(handler.records(run_id=run_id))
    messages = [r["message"] for r in records]
    assert messages[0].endswith("started") and messages[-1].endswith("succeeded"), messages
    assert any(r["node_run_id"] for r in records)  # node records are linked to the node run
    assert current_run_id.get() is None  # reset after the run


def test_a_queued_handler_stores_in_order_and_never_waits_for_the_store(
    store: NoSQLEngine, log: logging.Logger
) -> None:
    handler = QueuedLogHandler(store)
    log.addHandler(handler)
    locked, release = threading.Event(), threading.Event()

    def transaction() -> None:
        with store.transaction():
            locked.set()
            release.wait(5)

    blocker = threading.Thread(target=transaction)
    blocker.start()
    assert locked.wait(5)
    token = current_run_id.set("run-1")
    try:
        for n in range(50):
            log.info("message %d", n)  # returns although the store is locked
    finally:
        current_run_id.reset(token)
        release.set()
    blocker.join()
    handler.flush()
    assert [r.message for r in handler.records(run_id="run-1")] == [
        f"message {n}" for n in range(50)
    ]

    log.info("last")
    handler.close()  # stores what is left
    handler.close()
    handler.flush()  # returns at once
    assert handler.records()[-1].message == "last"


def test_a_queued_handler_survives_a_failing_store(
    store: NoSQLEngine,
    log: logging.Logger,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    handler = QueuedLogHandler(store)
    log.addHandler(handler)

    def broken(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "insert_many", broken)
        log.info("lost")
        handler.flush()
    log.info("kept")
    handler.close()
    assert [r.message for r in handler.records()] == ["kept"]
    assert "1 log records not stored: disk full" in capsys.readouterr().err


def test_logs_go_on_after_logging_is_configured_anew(tmp_path: Path) -> None:
    """uvicorn.Config does so, which closes every handler."""
    uvicorn = pytest.importorskip("uvicorn")
    from tyrocraft.application.context import AppContext

    code = (tmp_path / "studio.json", '{"store": "s.sqlite"}')
    code[0].write_text(code[1])
    ctx = AppContext.from_settings(settings_path=code[0])
    server = logging.getLogger("uvicorn")
    before = server.propagate, list(server.handlers), server.level
    try:
        ctx.start_logs()
        logging.getLogger("tyrocraft.x").warning("before")
        uvicorn.Config(lambda: None)
        logging.getLogger("tyrocraft.x").warning("after")
        ctx.start_logs()  # as when the app starts
        logging.getLogger("uvicorn.error").error("the server's own")
        ctx.flush_logs()
        stored = [r["message"] for r in ctx.run_store().find("log_records")]
        assert stored == ["before", "after", "the server's own"]
    finally:
        ctx.close()
        server.propagate, server.handlers[:], server.level = before[0], before[1], before[2]


def test_a_stopped_handler_stays_so(tmp_path: Path) -> None:
    with open_store(tmp_path / "s.sqlite") as store:
        handler = QueuedLogHandler(store)
        handler.close()
        record = logging.LogRecord("x", logging.INFO, "f", 1, "%s", ("goes on",), None)
        handler.handle(record)  # closed by logging.config
        handler.flush()
        handler.stop()
        handler.handle(record)  # it was on its way
        assert not handler._thread.is_alive() and store.count("log_records") == 1

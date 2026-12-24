"""AppContext constructors and the Studio's mapping of application errors."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from agent_framework.application import (
    AppContext,
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unavailable,
)
from agent_framework.application.project_settings import SettingsError
from agent_framework.application.runs import get_run, list_runs
from agent_framework.core import nosql_engine
from agent_framework.core.nosql_engine import SQLiteEngine, open_store
from agent_framework.core.status_logger import WorkflowStatusLogger
from agent_framework.studio import create_app, error_response


@pytest.mark.parametrize(
    "error, status",
    [
        (BadRequest("bad"), 400),
        (NotFound("bad"), 404),
        (Conflict("bad"), 409),
        (Forbidden("bad"), 403),
        (Invalid("bad"), 422),
        (Unavailable("bad"), 409),
        (ApplicationError("bad"), 400),
    ],
)
def test_error_response_status(error, status):
    response = error_response(error)
    assert response.status_code == status
    assert json.loads(response.body) == {"error": "bad"}


def test_error_response_carries_errors():
    response = error_response(Invalid("Not valid", ["a", "b"]))
    assert json.loads(response.body) == {"error": "Not valid", "errors": ["a", "b"]}


def test_app_maps_raised_application_errors(tmp_path):
    from starlette.routing import Route

    app = create_app(store_path=tmp_path / "s.json", schedule_interval_seconds=None)

    def missing(request):
        raise NotFound("No such thing")

    app.router.routes.insert(0, Route("/api/missing", missing))
    with TestClient(app) as client:
        response = client.get("/api/missing")
    assert response.status_code == 404
    assert response.json() == {"error": "No such thing"}


def test_from_settings_merges_file_and_arguments(tmp_path):
    (tmp_path / "wf").mkdir()
    settings = tmp_path / "studio.json"
    settings.write_text(
        json.dumps({"store": "runs.json", "workflows": "wf", "analytics_last_runs": 7})
    )
    ctx = AppContext.from_settings(settings_path=settings, assets="files")
    assert ctx.root == tmp_path
    assert ctx.store == str(tmp_path / "runs.json")
    assert ctx.workflows_dir == tmp_path / "wf"
    assert ctx.overridden == ["assets"]
    assert ctx.llm_client is None
    assert ctx.analytics_options() == {"last": 7}
    assert ctx.recommendation_options() == {}
    assert ctx.catalog() is None  # assets as files
    assert all(k.startswith("prebuilt:") for k in ctx.workflow_files())  # empty folder


def test_from_settings_needs_a_store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SettingsError):
        AppContext.from_settings()


def test_from_store_opens_the_store(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ctx = AppContext.from_store("runs.json")
    assert ctx.store == str(Path(tmp_path) / "runs.json")
    assert ctx.settings.store == ctx.store
    assert ctx.workflows_dir is None and ctx.llm_client is None
    with ctx.status() as logger:
        assert logger.query() == []
    with ctx.escalations() as escalations:
        assert escalations.query() == []
    assert ctx.run_store() is ctx.run_store()
    ctx.close()
    assert ctx._run_stores == []


def test_sqlite_reads_and_writes_dont_wait_for_each_other(tmp_path):
    ctx = AppContext.from_store(f"sqlite:///{tmp_path}/runs.sqlite")
    store = ctx.run_store()
    store.insert("c", {"n": 1})
    other = open_store(ctx.store)  # as another process has it
    other._conn.execute("PRAGMA busy_timeout = 0")  # waiting for a lock is an error

    with ctx.status() as logger:
        assert logger.store.count("c") == 1
        other.insert("c", {"n": 2})
        with ThreadPoolExecutor(1) as thread:
            thread.submit(store.insert, "c", {"n": 3}).result(timeout=5)
        assert logger.store.count("c") == 1  # one state for the whole read
    with store.transaction(), ThreadPoolExecutor(1) as thread:

        def read() -> int:
            with ctx.status() as logger:
                return logger.store.count("c")

        assert thread.submit(read).result(timeout=5) == 3
    other.close()
    ctx.close()


def test_apply_replaces_settings(tmp_path):
    ctx = AppContext.from_store(tmp_path / "runs.json")
    settings = ctx.settings.merged({"assets": "store", "degradation_delta": 20})
    ctx.apply(settings)
    assert ctx.settings is settings
    assert ctx.recommendation_options() == {"delta": 0.2}
    assert ctx.catalog() is not None
    ctx.close()


def test_a_limited_run_list_loads_only_those_runs(tmp_path, monkeypatch):
    ctx = AppContext.from_store(f"sqlite:///{tmp_path}/runs.sqlite")
    status = WorkflowStatusLogger(store=ctx.run_store())
    for i in range(5):
        status.workflow_started(f"r{i}", {"workflow_id": f"w{i % 2}"})
    status.workflow_started("r0", {"workflow_id": "w0"})  # started again: the latest
    monkeypatch.setattr(SQLiteEngine, "find", None)  # it would load every run

    listed = list_runs(ctx, limit=2)

    assert [run.run_id for run in listed.runs] == ["r0", "r4"]
    assert listed.workflow_ids == ["w0", "w1"]
    ctx.close()


def test_a_run_page_does_not_load_the_payloads_of_its_nodes(tmp_path, monkeypatch):
    ctx = AppContext.from_store(f"sqlite:///{tmp_path}/runs.sqlite")
    status = WorkflowStatusLogger(store=ctx.run_store())
    status.workflow_started("r", {"workflow_id": "w"})
    status.record_payload("r", "input", {"own": True})
    node = status.node_started("r", "w", {"node_id": "n"})
    status.record_payload("r", "output", {"secretly": "large"}, node_run_id=node, node_id="n")
    loaded = []
    monkeypatch.setattr(
        nosql_engine.json,
        "loads",
        lambda text: loaded.append(text) or json.JSONDecoder().decode(text),
    )

    run = get_run(ctx, "r")

    assert [p.data for p in run.payloads] == [{"own": True}]
    assert [(p.kind, p.data) for p in run.nodes[0].payloads] == [("output", None)]
    assert run.nodes[0].payloads[0].size_bytes == len('{"secretly": "large"}')
    assert loaded and not any("secretly" in text for text in loaded)
    ctx.close()

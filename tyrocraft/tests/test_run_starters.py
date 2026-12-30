"""Who started a run is recorded, and its calls to the framework's own MCP server have their
rights (application/run_tokens.py)."""

import json
import time
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

import httpx
import pytest

pytest.importorskip("starlette")

from tyrocraft.application import (  # noqa: E402
    access,
    escalations,
    run_tokens,
    runs,
    schedules,
    settings,
)
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Forbidden, Unauthorized  # noqa: E402
from tyrocraft.application.project_settings import OWN_MCP_SERVER  # noqa: E402
from tyrocraft.application.roles import acting_as  # noqa: E402
from tyrocraft.core import PREBUILT_WORKFLOWS_DIR  # noqa: E402
from tyrocraft.core.events import STARTER  # noqa: E402
from tyrocraft.core.nosql_engine import RUN_TOKENS_COLLECTION, open_store  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_mcp_tools import (  # noqa: E402
    ScriptedLLM,
    _answer,
    _message,
    _task,
    _workflow,
)
from tyrocraft.tests.test_studio_mcp import HEADERS, INITIALIZE, serving  # noqa: E402

TEMPLATE = PREBUILT_WORKFLOWS_DIR / "templates" / "single_task_summary.json"
SUMMARY = json.loads(TEMPLATE.read_text())["workflow_input"]["examples"][0]
SAVE = f"{OWN_MCP_SERVER}__save_workflow"


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    """A Studio whose workflow asks to save a workflow, which a person has to approve."""
    workflow = _workflow(_task("ask", [{"server": OWN_MCP_SERVER, "tool": "save_workflow"}]))
    (tmp_path / "ask.json").write_text(json.dumps(workflow))
    new = {**workflow, "workflow_id": "new"}
    calls = [(SAVE, {"workflow": new, "file": "new.json"})]
    llm = ScriptedLLM(_message(calls=calls), _answer(answer="done"))
    app = create_app(
        tmp_path / "s.sqlite", tmp_path, llm_client=llm.client, default_model="m", login=True
    )
    context: AppContext = app.state.ctx
    context.app, context.llm = app, llm  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    access.add_user(context, "alex", "runner")
    yield context
    context.close()


def _until(ctx: AppContext, run_id: str, *statuses: str) -> Any:
    deadline = time.monotonic() + 30
    while (run := runs.get_run(ctx, run_id)).status not in statuses:
        assert time.monotonic() < deadline, (run.status, run.error)
        time.sleep(0.05)
    return run


def _login(ctx: AppContext, name: str, **limits: Any) -> Any:
    token = access.create_token(ctx, "t", name, **limits).token
    return acting_as(ctx.access.authenticate(token))


def _save_through_a_run(ctx: AppContext, monkeypatch: Any, person: Optional[Any]) -> str:
    """What the model gets back from its call, which somebody else approved."""
    with serving(ctx.app, monkeypatch):  # type: ignore[attr-defined]
        if person is None:
            run_id = runs.start_run(ctx, "ask.json", {})
        else:
            with person:
                run_id = runs.start_run(ctx, "ask.json", {})
        waiting = _until(ctx, run_id, "suspended", "failed", "succeeded")
        assert waiting.status == "suspended", waiting.error
        [asked] = waiting.escalations
        escalations.act_on_escalation(ctx, asked.escalation_id, "resolve", "boss", "approve")
        _until(ctx, run_id, "succeeded", "failed")
    return str(ctx.llm.tool_results(1)[0])  # type: ignore[attr-defined]


@pytest.mark.parametrize("role", ["runner", "limited", "nobody"])
def test_an_approved_call_does_no_more_than_the_starter_may(
    ctx: AppContext, tmp_path: Path, monkeypatch: Any, role: str
) -> None:
    limits: Dict[str, Any] = {}
    if role == "limited":
        access.set_role(ctx, "alex", "creator")
        limits = {"max_role": "runner"}
    person = _login(ctx, "alex", **limits)
    if role == "nobody":  # when the call comes
        resolve = escalations.act_on_escalation

        def fire_first(*args: Any) -> Any:
            access.disable_user(ctx, "alex")
            return resolve(*args)

        monkeypatch.setattr(escalations, "act_on_escalation", fire_first)
    answer = _save_through_a_run(ctx, monkeypatch, person)
    assert "needs the role" in answer and "alex" in answer
    assert not (tmp_path / "new.json").exists()


@pytest.mark.parametrize("person", ["creator", None])
def test_a_creators_run_and_one_without_a_starter_may_save(
    ctx: AppContext, tmp_path: Path, monkeypatch: Any, person: Optional[str]
) -> None:
    access.set_role(ctx, "alex", "creator")
    answer = _save_through_a_run(ctx, monkeypatch, person and _login(ctx, "alex"))
    assert (tmp_path / "new.json").exists(), answer


def test_the_token_is_nowhere_and_ends_with_the_run(
    ctx: AppContext, tmp_path: Path, monkeypatch: Any
) -> None:
    issued = []
    issue = run_tokens.issue
    monkeypatch.setattr(run_tokens, "issue", lambda *a: issued.append(issue(*a)) or issued[-1])
    _save_through_a_run(ctx, monkeypatch, _login(ctx, "alex"))
    [token] = issued
    ctx.flush_logs()
    store = ctx.run_store()
    assert store.count(RUN_TOKENS_COLLECTION) == 0
    for collection in store.list_collections():
        assert token not in json.dumps(store.find(collection), default=str), collection
    with pytest.raises(Unauthorized):
        run_tokens.run_caller(ctx, token)
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        sent = {**HEADERS, "authorization": f"Bearer {token}"}
        assert httpx.post(f"{url}/mcp", json=INITIALIZE, headers=sent).status_code == 401


def test_only_the_frameworks_own_server_gets_the_token(ctx: AppContext) -> None:
    config = ctx.mcp_config("secret")
    assert config[OWN_MCP_SERVER].headers == {"Authorization": "Bearer secret"}
    assert "secret" not in repr(config)
    assert not any(c.headers for name, c in config.items() if name != OWN_MCP_SERVER)
    ctx.mcp_servers = {"mcpServers": {OWN_MCP_SERVER: {"url": "http://elsewhere.example/mcp"}}}
    assert "secret" not in str([c.headers for c in ctx.mcp_config("secret").values()])


def test_a_request_cannot_say_who_starts_a_run(ctx: AppContext) -> None:
    from starlette.testclient import TestClient

    token = access.create_token(ctx, "t", "alex").token
    http = TestClient(ctx.app, headers={"authorization": f"Bearer {token}"})  # type: ignore[attr-defined]
    body = {"file": "ask.json", "input": {}, "dry_run": True}
    said = http.post("/api/runs", json={**body, "started_by": "boss"})
    assert said.status_code == 400
    run_id = http.post("/api/runs", json=body).json()["run_id"]
    assert http.get(f"/api/runs/{run_id}").json()["started_by"] == "alex"


def test_what_a_run_leads_to_has_its_starter(ctx: AppContext, tmp_path: Path) -> None:
    ask = {
        "node_id": "ask",
        "node_type": "human",
        "dependencies": [],
        "input_mapping": {},
        "output_mapping": {"is_workflow_output": True},
        "human_config": {
            "title": "OK?",
            "actions": [{"id": "yes", "label": "Yes", "outcome": "continue"}],
        },
    }
    child = {**_workflow(ask), "workflow_id": "child"}
    run_child = {
        "node_id": "sub",
        "node_type": "workflow",
        "dependencies": [],
        "input_mapping": {},
        "output_mapping": {"is_workflow_output": True},
        "workflow_config": {"workflow": "child.json"},
    }
    parent = {**_workflow(run_child), "workflow_id": "parent"}
    (tmp_path / "child.json").write_text(json.dumps(child))
    (tmp_path / "parent.json").write_text(json.dumps(parent))
    user_id = ctx.access.user("alex")["user_id"]
    with _login(ctx, "alex"):
        run_id = runs.start_run(ctx, "parent.json", {})
    run = _until(ctx, run_id, "suspended", "failed")
    assert (run.status, run.started_by) == ("suspended", "alex"), run.error
    store = ctx.run_store()
    for collection in ("workflow_runs", "workflow_escalations", "events"):
        found = store.find(collection)
        assert found and {d.get(STARTER) for d in found} == {user_id}, collection
    assert user_id not in json.dumps(run.model_dump(), default=str)
    with _login(ctx, "boss"):  # who resumes a run, starts the new one
        runs.cancel_run(ctx, run_id, "boss")
        _until(ctx, run_id, "cancelled")
        resumed = runs.resume_run(ctx, run_id).run_id
    assert runs.get_run(ctx, resumed).started_by == "boss"


def test_a_scheduled_run_has_no_starter_whoever_made_the_schedule(ctx: AppContext) -> None:
    access.set_role(ctx, "alex", "creator")
    document = {"workflow_file": "ask.json", "cron": "0 9 * * *", "timezone": "UTC", "input": {}}
    with _login(ctx, "alex"):
        made = schedules.create_schedule(ctx, document)
    ctx.run_worker = False
    run_id = schedules.launch_scheduled(ctx, made)
    assert runs.get_run(ctx, run_id).started_by is None
    caller = run_tokens.run_caller(ctx, run_tokens.issue(ctx, run_id, None))
    assert caller.role_in("default") == "creator" and caller.role_in("sales") is None
    with pytest.raises(Forbidden):
        caller.check("act_on_escalation", "default")


def test_a_worker_that_goes_on_gets_a_token_of_its_own(ctx: AppContext, tmp_path: Path) -> None:
    ctx.run_worker = False
    with _login(ctx, "alex", max_role="viewer"):
        run_id = runs.start_run(ctx, "ask.json", {})
    job = ctx.run_store().find_one("jobs", {"run_id": run_id})
    assert job is not None
    first = run_tokens.issue(ctx, run_id, job["spec"]["starter"])
    second = run_tokens.issue(ctx, run_id, job["spec"]["starter"])
    with pytest.raises(Unauthorized):
        run_tokens.run_caller(ctx, first)
    assert run_tokens.run_caller(ctx, second).role_in("default") == "viewer"
    with open_store(tmp_path / "copy.sqlite") as copy:
        from tyrocraft.core.nosql_engine import copy_store

        assert RUN_TOKENS_COLLECTION not in copy_store(ctx.run_store(), copy)


def test_a_job_of_an_earlier_version_runs(ctx: AppContext) -> None:
    ctx.run_worker = False
    run_id = runs.start_run(ctx, "prebuilt:templates/single_task_summary.json", SUMMARY, True)
    store = ctx.run_store()
    [job] = store.find("jobs")
    store.update("jobs", {}, {"spec": {k: v for k, v in job["spec"].items() if k != "starter"}})
    ctx.run_worker = True
    ctx.worker()
    assert _until(ctx, run_id, "succeeded", "failed").status == "succeeded"


def _own_server(ctx: AppContext) -> Any:
    servers = {s.server: s for s in settings.list_mcp_servers(ctx).servers}
    assert servers["basic-tools"].tools
    return servers[OWN_MCP_SERVER]


def test_the_settings_page_lists_the_tools_of_a_studio_with_a_login(
    ctx: AppContext, monkeypatch: Any
) -> None:
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        token = access.create_token(ctx, "t", "boss").token
        headers = {"Authorization": f"Bearer {token}"}
        answer = httpx.get(f"{url}/api/mcp-servers", headers=headers, timeout=60).json()
        [listed] = [s for s in answer["servers"] if s["server"] == OWN_MCP_SERVER]
        assert listed["error"] is None and "save_workflow" in {t["tool"] for t in listed["tools"]}
        assert ctx.run_store().count(RUN_TOKENS_COLLECTION) == 0


def test_a_token_for_the_list_only_reads_and_ends(ctx: AppContext, monkeypatch: Any) -> None:
    ctx.run_store().list_collections()  # makes the file
    with run_tokens.for_listing(ctx) as token:
        assert token
        person = run_tokens.run_caller(ctx, token)
        person.check("list_workflows", ctx.group)
        for operation in ("start_run", "save_workflow", "save_settings"):
            with pytest.raises(Forbidden):
                person.check(operation, ctx.group)
        assert person.role_in("another") is None
        later = access.now() + run_tokens.LISTING_TIME
        with monkeypatch.context() as patch, pytest.raises(Unauthorized):
            patch.setattr(run_tokens, "now", lambda: later)
            run_tokens.run_caller(ctx, token)
    with pytest.raises(Unauthorized):
        run_tokens.run_caller(ctx, token)


def test_the_list_needs_no_store(tmp_path: Path, monkeypatch: Any) -> None:
    project = AppContext.from_settings(tmp_path / "new.sqlite")
    assert _own_server(project).error  # no Studio serves it
    assert not (tmp_path / "new.sqlite").exists()  # looking makes none

    def broken() -> Any:
        raise OSError("disk full")

    (tmp_path / "new.sqlite").touch()
    monkeypatch.setattr(project, "run_store", broken)
    assert _own_server(project).error

"""Groups, each with a project of its own: whoever has no role in one learns and changes nothing."""

import asyncio
import json
import re
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import httpx
import pytest

pytest.importorskip("sqlcipher3")
pytest.importorskip("starlette")

from fastapi.routing import APIRoute  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import (  # noqa: E402
    access,
    escalations,
    groups,
    logs,
    run_tokens,
    runs,
    schedules,
    settings,
)
from tyrocraft.application.context import MCP_URL_VARIABLE, AppContext  # noqa: E402
from tyrocraft.application.errors import (  # noqa: E402
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unavailable,
)
from tyrocraft.application.project_settings import OWN_MCP_SERVER  # noqa: E402
from tyrocraft.application.roles import WITHOUT_LOGIN, acting_as  # noqa: E402
from tyrocraft.core.nosql_engine import open_store  # noqa: E402
from tyrocraft.interfaces import guard  # noqa: E402
from tyrocraft.interfaces.api import ROUTERS  # noqa: E402
from tyrocraft.interfaces.api import events as events_api  # noqa: E402
from tyrocraft.interfaces.client import AsyncLocalClient, HttpClient  # noqa: E402
from tyrocraft.mcp_server import Offer, build_server  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_claims import _human  # noqa: E402
from tyrocraft.tests.test_mcp_tools import _workflow  # noqa: E402
from tyrocraft.tests.test_run_starters import SUMMARY  # noqa: E402
from tyrocraft.tests.test_studio_mcp import HEADERS, INITIALIZE, serving  # noqa: E402

PLAN = "sales-plan-for-ACME"
TEMPLATE = "prebuilt:templates/single_task_summary.json"
ROUTES = [r for router in ROUTERS for r in router.routes if isinstance(r, APIRoute)]


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: Any) -> Iterator[AppContext]:
    """A served project with the groups sales (Sam) and support (Uma), and a run in sales that
    waits for an answer."""
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 0.0)
    monkeypatch.setattr(groups, "SYNC_SECONDS", 0.2)
    cli.main(["init", "--served", str(tmp_path / "p")])
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    context: AppContext = app.state.ctx
    context.app = app  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    for name, person in (("sales", "sam"), ("support", "uma")):
        groups.create_group(context, name)
        access.add_user(_in(context, name), person, "admin")
    sales = _in(context, "sales")
    ask = {**_workflow(_human("ask")), "workflow_id": "sales_only", "workflow_name": PLAN}
    from tyrocraft.application.workflows import save_workflow

    save_workflow(sales, "ask.json", json.dumps(ask).encode(), None, "sam")
    with _as(context, "sam"):
        context.run_id = runs.start_run(sales, "ask.json", {"why": PLAN})  # type: ignore[attr-defined]
    context.asked = _waiting(sales).escalation_id  # type: ignore[attr-defined]
    yield context
    context.close()


def _in(ctx: AppContext, name: str) -> AppContext:
    return ctx.groups.open(ctx.groups.find(name))


def _as(ctx: AppContext, name: str) -> Any:
    return acting_as(ctx.access.person(ctx.access.user(name)["user_id"]))


def _waiting(ctx: AppContext) -> Any:
    deadline = time.monotonic() + 30
    while not (found := escalations.list_escalations(ctx).escalations):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return found[0]


def _headers(ctx: AppContext, name: str, **limits: Any) -> Dict[str, str]:
    return {"authorization": f"Bearer {access.create_token(ctx, 't', name, **limits).token}"}


def _http(ctx: AppContext, name: str, **limits: Any) -> TestClient:
    app = ctx.app  # type: ignore[attr-defined]
    return TestClient(app, headers=_headers(ctx, name, **limits), raise_server_exceptions=False)


def _requests(ctx: AppContext) -> Iterator[Tuple[str, str]]:
    """Every request of every route, with the IDs of what is in sales."""
    ids = {
        "run_id": ctx.run_id,  # type: ignore[attr-defined]
        "escalation_id": ctx.asked,  # type: ignore[attr-defined]
        "file": "ask.json",
        "verb": "claim",
        "name": "sales",
    }
    for route in ROUTES:
        if route.name in WITHOUT_LOGIN:
            continue
        for method in route.methods - {"HEAD"}:
            yield method, re.sub(r"\{(\w+)[^}]*\}", lambda m: ids.get(m[1], "x"), route.path)


def test_members_of_other_groups_get_404_for_everything(ctx: AppContext) -> None:
    http = _http(ctx, "uma")
    for query in (
        "?group=sales",
        "?group=nosuch",
        "?group=",
        "?group=Sales",
        "?group=%20sales",
        "?group=default",
        "?group=support&group=sales",
        "?group=sales&group=support",
        f"?group={ctx.groups.find('sales')}",
    ):
        for method, path in _requests(ctx):
            answer = http.request(method, path + query, json={} if method != "GET" else None)
            assert (answer.status_code, answer.text) == (404, '{"error":"Not found"}'), path + query


def test_ids_of_another_group_in_ones_own_say_nothing(ctx: AppContext) -> None:
    http = _http(ctx, "uma")
    for method, path in _requests(ctx):
        if "/tokens" in path or "/groups" in path:
            continue
        answer = http.request(method, f"{path}?group=support", json={} if method != "GET" else None)
        assert PLAN not in answer.text, path
        if ctx.run_id in path or ctx.asked in path:  # type: ignore[attr-defined]
            assert answer.status_code in (400, 404), path
    assert _waiting(_in(ctx, "sales")).status == "open"


def test_every_person_in_their_group(ctx: AppContext) -> None:
    run = f"/api/runs/{ctx.run_id}"  # type: ignore[attr-defined]
    for name, group, status in (
        ("sam", "sales", 200),
        ("sam", None, 404),
        ("boss", "sales", 200),
        ("boss", None, 404),  # the run isn't in the server's own project
        ("uma", "support", 404),
    ):
        params = {"group": group} if group else None
        assert _http(ctx, name).get(run, params=params).status_code == status, (name, group)
    limited = _http(ctx, "boss", only_group="support")
    assert limited.get("/api/runs?group=support").status_code == 200
    for query in ("?group=sales", ""):
        assert limited.get(f"/api/runs{query}").status_code == 404
    me = _http(ctx, "sam").get("/api/session").json()
    assert me["groups"] == {"sales": "admin"} and me["role"] is None
    listed = _http(ctx, "sam").get("/api/groups").json()["groups"]
    assert [(g["name"], g["role"], g["open_count"]) for g in listed] == [("sales", "admin", 1)]


def test_nothing_of_a_group_is_in_another_ones_store(ctx: AppContext, monkeypatch: Any) -> None:
    headers = {name: _headers(ctx, name) for name in ("sam", "uma")}
    ctx.close()  # uvicorn's configuration ends the logs that were started before it
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        sales = _in(ctx, "sales")
        for name in ("sam", "uma"):  # requests and an error in sales, all with its name in it
            for path in ("runs", f"runs/{ctx.run_id}", "runs/x/resume"):  # type: ignore[attr-defined]
                httpx.get(f"{url}/api/{path}?group=sales&q={PLAN}", headers=headers[name])
        saved = httpx.post(  # which is logged
            f"{url}/api/workflows/{PLAN}.json",
            params={"group": "sales"},
            json={**_workflow(_human("ask")), "workflow_id": "logged"},
            headers=headers["sam"],
        )
        assert saved.status_code == 201, saved.text
        run_id = runs.start_run(sales, TEMPLATE, SUMMARY, dry_run=True)
        deadline = time.monotonic() + 30
        while runs.get_run(sales, run_id).status in ("queued", "running"):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        ctx.groups.flush_server_log()
        for name in ("default", "sales", "support"):
            _in(ctx, name).flush_logs()
        everything = {
            name: json.dumps(
                {c: project.run_store().find(c) for c in project.run_store().list_collections()},
                default=str,
            )
            for name in ("default", "sales", "support")
            for project in [_in(ctx, name)]
        }
        with open_store(str(ctx.groups.server_log())) as log:
            everything["server"] = json.dumps(log.find("log_records"), default=str)
        written = [r["message"] for r in sales.run_store().find("log_records")]
    assert f"Workflow {PLAN}.json saved, revision 1" in written
    assert PLAN in everything["sales"] and run_id in everything["sales"]
    for name in ("default", "support", "server"):
        for text in (PLAN, run_id, ctx.run_id, "sales"):  # type: ignore[attr-defined]
            assert text not in everything[name], (name, text)


def test_the_servers_own_log_is_for_super_admins(ctx: AppContext, monkeypatch: Any) -> None:
    import logging

    with serving(ctx.app, monkeypatch):  # type: ignore[attr-defined]
        logging.getLogger("tyrocraft.server").warning("about no group")
        with logs.logged_for(_in(ctx, "support")):
            logging.getLogger("tyrocraft.x").warning("about support")
        time.sleep(0.2)
        text = {}
        for name, query in (
            ("server", "?source=server"),
            ("default", ""),
            ("support", "?group=support"),
        ):
            answer = _http(ctx, "boss").get(f"/api/logs{query}")
            assert answer.status_code == 200, answer.text
            text[name] = answer.text
        assert "about no group" in text["server"] and "about support" not in text["server"]
        assert "about no group" not in text["default"] + text["support"]
        assert "about support" in text["support"] and "about support" not in text["default"]
        refused = _http(ctx, "sam").get("/api/logs?group=sales&source=server")
        assert refused.status_code == 403


def test_the_mcp_server_of_each_group(ctx: AppContext, monkeypatch: Any) -> None:
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]

        def ask(who: Dict[str, str], group: str, method: str = "", params: Any = None) -> Any:
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
            return httpx.post(
                f"{url}/mcp?tools=all&{group}",
                json=body if method else INITIALIZE,
                headers={**HEADERS, **who},
                timeout=30,
            )

        uma, sam = _headers(ctx, "uma"), _headers(ctx, "sam")
        for group in ("group=sales", "group=nosuch", "", "group=support&group=sales", "group="):
            answer = ask(uma, group)
            assert (answer.status_code, answer.json()) == (404, {"error": "Not found"}), group
        call = {"name": "get_execution_status", "arguments": {"run_id": ctx.run_id}}  # type: ignore[attr-defined]
        assert "suspended" in ask(sam, "group=sales", "tools/call", call).text
        assert "suspended" not in ask(uma, "group=support", "tools/call", call).text
        listed = {"name": "get_workflows", "arguments": {}}
        assert "sales_only" in ask(sam, "group=sales", "tools/call", listed).text
        assert "sales_only" not in ask(uma, "group=support", "tools/call", listed).text

        # a run calls the server for its own group, and in no other
        sales = _in(ctx, "sales")
        own_url = sales.mcp_config("t")[OWN_MCP_SERVER].url
        assert own_url is not None and own_url.endswith(f"&group={ctx.groups.find('sales')}")
        assert "group=" not in str(ctx.mcp_config("t")[OWN_MCP_SERVER].url)
        job = sales.run_store().find_one("jobs", {"run_id": ctx.run_id})  # type: ignore[attr-defined]
        assert job is not None
        token = run_tokens.issue(sales, ctx.run_id, job["spec"]["starter"])  # type: ignore[attr-defined]
        run = {"authorization": f"Bearer {token}"}
        assert "sales_only" in ask(run, "group=sales", "tools/call", listed).text
        for group in ("group=support", "", "group=nosuch"):
            assert ask(run, group).status_code in (401, 404), group

        # so does the list of the MCP servers
        servers = {s.server: s for s in settings.list_mcp_servers(sales).servers}
        assert servers[OWN_MCP_SERVER].error is None and servers[OWN_MCP_SERVER].tools
        with run_tokens.for_listing(sales) as token:
            run = {"authorization": f"Bearer {token}"}
            assert "sales_only" in ask(run, "group=sales", "tools/call", listed).text
            for group in ("group=support", "", "group=nosuch"):
                assert ask(run, group).status_code in (401, 404), group


def test_a_stopping_studio_fails_no_run_that_calls_it(ctx: AppContext, monkeypatch: Any) -> None:
    """The run waits at the Studio's own MCP server, which cuts its call off."""
    from tyrocraft.application.workflows import save_workflow

    arguments = {"after": 100_000, "wait_seconds": 25}
    follow = {
        "node_id": "follow",
        "node_type": "tool",
        "dependencies": [],
        "tool_config": {"server": OWN_MCP_SERVER, "tool": "get_execution_events"},
        "input_mapping": {
            "run_id": {"from": "workflow_input.run_id"},
            **{name: {"value": value} for name, value in arguments.items()},
        },
    }
    sales, asks = _in(ctx, "sales"), ctx.run_id  # type: ignore[attr-defined]
    calls = json.dumps({**_workflow(follow), "workflow_id": "calls"})
    save_workflow(sales, "calls.json", calls.encode(), None, "sam")
    store, started = sales.store, []
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setenv(MCP_URL_VARIABLE, f"http://127.0.0.1:{port}/mcp")
    # It remembers a signal for the whole process, and ends the streams of later tests
    monkeypatch.setattr("sse_starlette.sse.AppStatus.should_exit", False)

    def start_and_stop() -> None:
        try:
            project = _in(ctx, "sales")
            with _as(ctx, "sam"):
                started.append(runs.start_run(project, "calls.json", {"run_id": asks}))
            deadline = time.monotonic() + 30
            while not [n for n in runs.get_run(project, started[0]).nodes if n.status == "running"]:
                assert time.monotonic() < deadline
                time.sleep(0.05)
            time.sleep(1)  # the call has arrived
        finally:
            signal.raise_signal(signal.SIGINT)

    stopping = threading.Thread(target=start_and_stop)
    app, close = ctx.app, ctx.close  # type: ignore[attr-defined]
    monkeypatch.setattr(ctx, "close", lambda: (time.sleep(2), close()))  # as with many groups
    # uvicorn sends the signal on: an earlier test may have left a handler that ends the process
    before = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        cli._serve(app, stopping.start, lambda: None, host="127.0.0.1", port=port)
    finally:
        signal.signal(signal.SIGINT, before)
    stopping.join()
    with open_store(store) as left:
        jobs = {job["run_id"]: job["status"] for job in left.find("jobs")}
        [run] = left.find("workflow_runs", {"run_id": started[0]})
    assert (run["status"], run.get("error")) == ("running", None)  # goes on later
    assert jobs == {asks: "queued", started[0]: "queued"}


def test_no_worker_starts_for_a_group_that_is_opened_at_the_end(ctx: AppContext) -> None:
    with TestClient(ctx.app):  # type: ignore[attr-defined]
        groups.create_group(ctx, "early")
        ctx.hand_back()
        groups.create_group(ctx, "late")
        started = {name: _in(ctx, name)._worker is not None for name in ("early", "late")}
    assert started == {"early": True, "late": False}


def test_whoever_isnt_logged_in_learns_no_names(ctx: AppContext) -> None:
    http = TestClient(ctx.app)  # type: ignore[attr-defined]
    for token in ("junk", "tyro_junk", "tyrorun_junk"):
        for path in ("/mcp", "/api/runs"):
            answers = {
                (a.status_code, a.text)
                for group in ("?group=sales", "?group=nosuch", "", "?group=a&group=sales")
                for a in [
                    http.post(path + group, headers={"authorization": f"Bearer {token}"})
                    if path == "/mcp"
                    else http.get(path + group, headers={"authorization": f"Bearer {token}"})
                ]
            }
            assert len(answers) == 1 and answers.pop()[0] == 401, (token, path)
    # nor members of others whether its project is damaged
    sales_id = ctx.groups.find("sales")
    ctx.groups._close(sales_id)
    (ctx.groups.folder() / sales_id / "studio.sqlite").write_bytes(b"damaged" * 1000)
    uma = _headers(ctx, "uma")
    for name in ("sales", "nosuch"):
        assert http.post(f"/mcp?group={name}", headers=uma).status_code == 404
        assert http.get(f"/api/runs?group={name}", headers=uma).status_code == 404


def test_the_log_of_default_names_no_other_group(tmp_path: Path, monkeypatch: Any) -> None:
    cli.main(["init", "--served", str(tmp_path / "p")])
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    ctx: AppContext = app.state.ctx
    ctx.app = app  # type: ignore[attr-defined]
    for name, role in (("boss", "super_admin"), ("dave", "creator")):
        access.add_user(ctx, name, role)
    with serving(app, monkeypatch) as url:
        with HttpClient(url, token=_headers(ctx, "boss")["authorization"][7:]) as boss:
            boss.create_group("layoffs")  # the first one
            boss.create_group("second")
            boss.rename_group("second", "third")
            with monkeypatch.context() as broken:
                broken.setattr(groups, "_stop_runs", lambda _: 1 / 0)
                boss.delete_group("third", "third")
            server = " ".join(r.message for r in boss.logs(source="server", level="INFO").records)
        with HttpClient(url, token=_headers(ctx, "dave")["authorization"][7:]) as dave:
            seen = " ".join(r.message for r in dave.logs(level="DEBUG").records)
            for name in ("layoffs", "second", "third"):
                assert name not in seen
    assert "renamed the group second to third" in server
    assert "The runs of the group third can't be stopped" in server


def test_an_admin_doesnt_learn_a_members_other_groups(ctx: AppContext) -> None:
    body = {"role": "viewer"}
    [route] = [r for r in ROUTES if r.name == "set_role"]
    [method] = route.methods
    path = re.sub(r"\{\w+\}", "sam", route.path)
    answer = _http(ctx, "uma").request(method, f"{path}?group=support", json=body)
    assert answer.status_code == 200 and answer.json()["groups"] == {"support": "viewer"}


def test_the_error_of_a_group_is_in_no_other_ones_log(ctx: AppContext) -> None:
    sales_id = ctx.groups.find("sales")
    ctx.groups._close(sales_id)
    (ctx.groups.folder() / sales_id / "studio.sqlite").write_bytes(b"damaged" * 1000)
    support = _in(ctx, "support")
    support.start_logs()
    with logs.logged_for(support):
        access.set_role(support, "sam", "viewer")  # looks for claims in every group
    support.flush_logs()
    assert "sales" not in str(support.run_store().find("log_records"))


def test_a_group_that_cant_be_started_leaves_nothing_behind(ctx: AppContext) -> None:
    ctx.groups._close(ctx.groups.find("sales"))
    before = list(logs._started)

    def start(project: AppContext) -> Any:
        project.start_logs()
        raise RuntimeError("no")

    ctx.groups._start = start
    for _ in range(3):
        with pytest.raises(Unavailable):
            _in(ctx, "sales")
    assert logs._started == before


def test_opening_a_group_while_it_is_deleted(ctx: AppContext, monkeypatch: Any) -> None:
    """Whoever opens it at the same time gets it before the delete, or not at all."""
    support_id = ctx.groups.find("support")
    ctx.groups._close(support_id)
    opening, go_on, project = threading.Event(), threading.Event(), ctx.groups._open_project

    def slowly(group_id: str) -> AppContext:
        opening.set()
        go_on.wait(10)
        return project(group_id)

    monkeypatch.setattr(ctx.groups, "_open_project", slowly)
    visitor = threading.Thread(target=lambda: ctx.groups.open(support_id))
    visitor.start()
    assert opening.wait(10)
    monkeypatch.setattr(groups, "_stop_runs", lambda _: None)
    deleting = threading.Thread(target=lambda: ctx.groups.delete(support_id))
    deleting.start()
    time.sleep(0.2)
    go_on.set()
    visitor.join(20)
    deleting.join(20)
    assert support_id not in ctx.groups._open
    assert not (ctx.groups.folder() / support_id).exists()


def test_a_delete_that_was_interrupted_goes_on(ctx: AppContext, monkeypatch: Any) -> None:
    folder = ctx.groups.folder() / ctx.groups.find("sales")
    monkeypatch.setattr(groups, "DELETING", groups.timedelta(0))
    with monkeypatch.context() as broken:
        broken.setattr(groups.shutil, "rmtree", lambda *_, **__: None)
        broken.setattr(groups, "_stop_runs", lambda _: 1 / 0)
        groups.delete_group(ctx, "sales", "sales")
        assert folder.exists() and "sales" not in ctx.groups.names().values()
    ctx.groups.sync()
    store = ctx.access.store()
    assert not folder.exists() and store is not None
    assert [g["name"] for g in store.find("groups")] == ["support"]


def _whole_server(ctx: AppContext) -> Dict[str, Any]:
    """What has to be the same on the copy."""
    stores = {name: _in(ctx, name).run_store() for name in ctx.groups.names().values()}
    users = ctx.access.store()
    assert users is not None
    return {
        "users": users.find("users"),
        "tokens": [t["hash"] for t in users.find("tokens")],
        "groups": users.find("groups"),
        "runs": {n: s.find("workflow_runs") for n, s in stores.items()},
        "workflows": {n: sorted(_in(ctx, n).workflow_files()) for n in stores},
    }


def _copied(ctx: AppContext, tmp_path: Path, target: str, place: str) -> None:
    """Copy the server there with the command line, and try it."""
    token = _headers(ctx, "sam")
    ctx.app = None  # type: ignore[attr-defined]
    before = _whole_server(ctx)
    ctx.close()
    source = ["--settings", str(tmp_path / "p" / "studio.json")]
    cli.main(["store", "copy", *source, "--with-groups", "--dry-run", target])
    cli.main(["store", "copy", *source, "--with-groups", target])
    new = tmp_path / "new" / "studio.json"
    new.parent.mkdir(exist_ok=True)
    new.write_text(json.dumps({"assets": "store", "store": place}))
    app = create_app(settings_path=new, login=True)
    there: AppContext = app.state.ctx
    try:
        assert _whole_server(there) == before
        http = TestClient(app, headers=token)  # the token goes on working, with its role
        assert http.get(f"/api/runs/{ctx.run_id}?group=sales").status_code == 200  # type: ignore[attr-defined]
        assert http.get("/api/runs?group=support").status_code == 404
        assert there.access.store().count("sessions") == 0  # type: ignore[union-attr]
    finally:
        there.close()


def test_a_whole_server_moves_to_another_folder(
    ctx: AppContext, tmp_path: Path, capsys: Any
) -> None:
    ctx.access.start_session(ctx.access.person(ctx.access.user("sam")["user_id"]), None, None)
    (tmp_path / "new").mkdir()
    _copied(
        ctx,
        tmp_path,
        f"sqlcipher:///{tmp_path / 'new' / 'studio.sqlite'}",
        "sqlcipher:///studio.sqlite",
    )
    said = capsys.readouterr().out
    assert "Copied 3 users" in said and "of the group sales" in said
    assert (tmp_path / "new" / "access.sqlite").stat().st_mode & 0o077 == 0
    with pytest.raises(SystemExit):  # there is something now
        source = ["--settings", str(tmp_path / "p" / "studio.json")]
        target = f"sqlcipher:///{tmp_path / 'new' / 'other.sqlite'}"
        cli.main(["store", "copy", *source, "--with-groups", target])


def test_a_copy_of_the_server_that_fails_leaves_nothing(
    ctx: AppContext, tmp_path: Path, monkeypatch: Any
) -> None:
    (tmp_path / "new").mkdir()
    target = f"sqlcipher:///{tmp_path / 'new' / 'studio.sqlite'}"
    monkeypatch.setattr(groups, "_copy_users", lambda *_: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        groups.copy_server(ctx, target)
    assert [p for p in (tmp_path / "new").rglob("*") if p.is_file()] == []
    sales = ctx.groups.find("sales")
    for there in ("studio.sqlite", "access.sqlite", f"groups/{sales}/note.txt"):
        file = tmp_path / "new" / there
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("")
        for dry_run in (True, False):
            with pytest.raises(Invalid, match="already"):
                groups.copy_server(ctx, target, dry_run)
        found = [p for p in (tmp_path / "new").rglob("*") if p.is_file()]
        assert found == [file]  # it stays, and nothing was made
        file.unlink()
        if "groups" in there:
            file.parent.rmdir()
    with pytest.raises(Invalid, match="is encrypted"):
        groups.copy_server(ctx, str(tmp_path / "new" / "plain.sqlite"))
    with monkeypatch.context() as broken:
        broken.setattr(groups, "save_settings", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            groups.copy_server(ctx, target)
    assert [p.name for p in (tmp_path / "new").rglob("*")] in ([], ["groups"])
    beside = f"sqlcipher:///{tmp_path / 'p' / 'other.sqlite'}"
    with pytest.raises(Conflict, match="stay where they are"):
        groups.copy_server(ctx, beside)
    for wrong in ("", None, ":memory:"):
        with pytest.raises(BadRequest):
            groups.copy_server(ctx, wrong)
    with pytest.raises(BadRequest):
        groups.copy_server(_in(ctx, "sales"), target)


def test_a_waiting_tool_stops_when_the_role_is_taken(ctx: AppContext, monkeypatch: Any) -> None:
    sales = _in(ctx, "sales")
    seen = len(sales.run_store().find("events"))
    sam = _headers(ctx, "sam")
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        arguments = {"run_id": ctx.run_id, "after": seen + 1000, "wait_seconds": 20}  # type: ignore[attr-defined]
        call = {"name": "get_execution_events", "arguments": arguments}
        taking = threading.Timer(1.5, lambda: access.set_role(sales, "sam", "none"))
        taking.start()
        started = time.monotonic()
        answer = httpx.post(
            f"{url}/mcp?tools=all&group=sales",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={**HEADERS, **sam},
            timeout=40,
        )
        taking.join()
    assert "You have no role in this group" in answer.text and time.monotonic() - started < 10


def _lookups(monkeypatch: Any) -> threading.Semaphore:
    """Released each time that an MCP server has looked up who sends a request."""
    done, bearer = threading.Semaphore(0), guard.bearer

    def counted(*args: Any) -> Any:
        try:
            return bearer(*args)
        finally:
            done.release()

    monkeypatch.setattr(guard, "bearer", counted)
    return done


@pytest.mark.parametrize("ends", ["role", "token"])
@pytest.mark.parametrize("late", ["the end", "the body"])
def test_mcp_over_http_acts_for_the_sender_as_they_are_now(
    ctx: AppContext, monkeypatch: Any, ends: str, late: str
) -> None:
    """``tyrocraft mcp --http``: while a tool waits, and if the body comes after the headers."""
    sales = _in(ctx, "sales")
    token = access.create_token(sales, "t", "sam")
    headers = {**HEADERS, "authorization": f"Bearer {token.token}"}
    seen = len(sales.run_store().find("events"))
    arguments = {"run_id": ctx.run_id, "after": seen + 1000, "wait_seconds": 20}  # type: ignore[attr-defined]
    call = {"name": "get_execution_events", "arguments": arguments}
    if late == "the body":
        call = {"name": "cancel_execution", "arguments": {"run_id": ctx.run_id}}  # type: ignore[attr-defined]
    body = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": call})

    def end() -> None:
        if ends == "role":
            access.set_role(sales, "sam", "none")
        else:
            access.revoke_token(sales, token.token_id)

    def sent() -> Iterator[bytes]:
        if late == "the body":
            yield body[:1].encode()
            assert looked_up.acquire(timeout=20)  # by the headers
            end()
        yield body[late == "the body" :].encode()

    def end_while_it_waits() -> None:
        for _ in ("by the headers", "by the tool's first look at the run"):
            assert looked_up.acquire(timeout=20)
        end()

    app = build_server(AsyncLocalClient(sales)).streamable_http_app()
    with serving(guard.TokenGuard(app, None, sales), monkeypatch) as url:
        session = httpx.post(f"{url}/mcp", json=INITIALIZE, headers=headers)
        headers["mcp-session-id"] = session.headers["mcp-session-id"]
        ready = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        assert httpx.post(f"{url}/mcp", json=ready, headers=headers).status_code == 202
        looked_up = _lookups(monkeypatch)
        ending = threading.Thread(target=end_while_it_waits)
        if late == "the end":
            ending.start()
        started = time.monotonic()
        headers["content-type"] = "application/json"
        answer = httpx.post(f"{url}/mcp", content=sent(), headers=headers, timeout=40)
        if late == "the end":
            ending.join()
    assert '"isError":true' in answer.text and time.monotonic() - started < 10
    expected = "You have no role in this group" if ends == "role" else "token"
    assert expected in answer.text, answer.text
    assert runs.get_run(sales, ctx.run_id).status == "suspended"  # type: ignore[attr-defined]


def test_a_waiting_tool_of_a_run_stops_without_a_login_too(
    ctx: AppContext, monkeypatch: Any
) -> None:
    """With ``--no-login``, the calls of runs still have their starter's rights, by their token."""
    ctx.login = False
    run_id = ctx.run_id  # type: ignore[attr-defined]
    sales = _in(ctx, "sales")
    job = sales.run_store().find_one("jobs", {"run_id": run_id})
    assert job is not None
    token = run_tokens.issue(sales, run_id, job["spec"]["starter"])
    after = len(sales.run_store().find("events")) + 1000
    arguments = {"run_id": run_id, "after": after, "wait_seconds": 20}
    call = {"name": "get_execution_events", "arguments": arguments}
    looked_up = _lookups(monkeypatch)

    def end_while_it_waits() -> None:
        for _ in ("by the headers", "by the tool's first look at the run"):
            assert looked_up.acquire(timeout=20)
        run_tokens.revoke(sales, token)

    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        ending = threading.Thread(target=end_while_it_waits)
        ending.start()
        started = time.monotonic()
        answer = httpx.post(
            f"{url}/mcp?tools=all&group=sales",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
            headers={**HEADERS, "authorization": f"Bearer {token}"},
            timeout=40,
        )
        ending.join()
    assert "isn't that of a run in progress" in answer.text, answer.text
    assert time.monotonic() - started < 15


def test_losing_the_role_ends_everything_at_once(ctx: AppContext, monkeypatch: Any) -> None:
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 60.0)
    monkeypatch.setattr(events_api, "RECHECK_SECONDS", 0.2)
    sales = _in(ctx, "sales")
    job = sales.run_store().find_one("jobs", {"run_id": ctx.run_id})  # type: ignore[attr-defined]
    assert job is not None
    token = run_tokens.issue(sales, ctx.run_id, job["spec"]["starter"])  # type: ignore[attr-defined]
    headers = _headers(ctx, "sam")
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        address = f"{url}/api/events?group=sales"
        with httpx.stream("GET", address, headers=headers, timeout=20) as stream:
            lines = stream.iter_lines()
            assert next(lines).startswith("retry")
            access.set_role(sales, "sam", "none")
            assert not [line for line in lines if line]
        assert httpx.get(address, headers=headers).status_code == 404
    with pytest.raises(Forbidden, match="no role"):
        run_tokens.run_caller(sales, token).check("save_workflow", sales.group)


def test_deleting_a_group(ctx: AppContext) -> None:
    sales, group_id = _in(ctx, "sales"), ctx.groups.find("sales")
    folder = ctx.groups.folder() / group_id
    assert (folder / "studio.sqlite").is_file()
    limited = _headers(ctx, "boss", only_group="sales")
    for confirm in ("", "Sales", "support", None):
        with pytest.raises(BadRequest):
            groups.delete_group(ctx, "sales", confirm)
    with pytest.raises(Conflict):
        groups.delete_group(ctx, "default", "default")
    with _as(ctx, "sam"), pytest.raises(NotFound):  # an admin of the group isn't enough
        from tyrocraft.interfaces.client import LocalClient

        LocalClient(ctx).delete_group("sales", "sales")
    assert groups.delete_group(ctx, "sales", "sales").deleted
    assert not folder.exists()
    assert ctx.access.user("sam")["groups"] == {}
    http = TestClient(ctx.app, headers=limited)  # type: ignore[attr-defined]
    assert http.get("/api/runs?group=sales").status_code == 401  # the token is gone too
    assert _http(ctx, "boss").get("/api/runs?group=sales").status_code == 404
    groups.create_group(ctx, "sales")  # another one of that name
    again = _in(ctx, "sales")
    assert again is not sales and runs.list_runs(again).runs == []
    assert "sales_only" not in str(again.workflow_files())
    assert access.list_members(again).members == []
    assert _http(ctx, "sam").get("/api/runs?group=sales").status_code == 404


def test_the_list_of_mcp_tools_names_a_deleted_group(ctx: AppContext) -> None:
    client = AsyncLocalClient(_in(ctx, "sales"))
    server = build_server(client, None, lambda: Offer(workflows=["any.json"]))

    async def names() -> List[str]:
        return [tool.name for tool in await server.list_tools()]

    with _as(ctx, "boss"):
        assert "get_workflows" in asyncio.run(names())  # only the file is missing
        groups.delete_group(ctx, "sales", "sales")
        with pytest.raises(MCPError, match=groups.DELETED):
            asyncio.run(names())


def test_deleting_stops_the_runs_first(ctx: AppContext, monkeypatch: Any) -> None:
    sales = _in(ctx, "sales")
    seen: List[str] = []
    stop = groups._stop_runs

    def stop_and_look(project: AppContext) -> None:
        stop(project)
        seen.append(runs.get_run(project, ctx.run_id).status)  # type: ignore[attr-defined]

    monkeypatch.setattr(groups, "_stop_runs", stop_and_look)
    groups.delete_group(ctx, "sales", "sales")
    assert seen == ["cancelled"] and sales._worker is None


def test_renaming_keeps_everything(ctx: AppContext) -> None:
    http = _http(ctx, "sam", only_group="sales")
    groups.rename_group(ctx, "sales", "Revenue")
    run = f"/api/runs/{ctx.run_id}"  # type: ignore[attr-defined]
    assert http.get(f"{run}?group=revenue").status_code == 200
    assert http.get(f"{run}?group=sales").status_code == 404
    assert [u.groups for u in access.list_users(ctx).users if u.name == "sam"] == [
        {"revenue": "admin"}
    ]
    assert access.list_tokens(ctx, "sam").tokens[-1].only_group == "revenue"
    for new_name in ("support", "default", "", "a b", "x" * 41, "0123456789ab", None):
        with pytest.raises((BadRequest, Conflict)):
            groups.rename_group(ctx, "revenue", new_name)


def test_a_damaged_group_leaves_the_others_alone(ctx: AppContext, tmp_path: Path) -> None:
    sales_id = ctx.groups.find("sales")
    ctx.close()
    file = tmp_path / "p" / "groups" / sales_id / "studio.sqlite"
    file.write_bytes(b"\x00damaged" * 1000)
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    again: AppContext = app.state.ctx
    again.app = app  # type: ignore[attr-defined]
    with TestClient(app):  # it starts
        assert _http(again, "uma").get("/api/runs?group=support").status_code == 200
        broken = _http(again, "sam").get("/api/runs?group=sales")
        assert broken.status_code == 503 and "super admin" in broken.json()["error"]
        by_name = {
            g["name"]: g["problem"]
            for g in _http(again, "boss").get("/api/groups").json()["groups"]
        }
        assert "studio.sqlite" in by_name["sales"] and by_name["support"] is None
        [told] = _http(again, "sam").get("/api/groups").json()["groups"]
        assert "studio.sqlite" not in told["problem"]
        with pytest.raises(Unavailable):
            _in(again, "sales")


def test_schedules_and_workers_of_each_group(ctx: AppContext, tmp_path: Path) -> None:
    """A worker of its own takes the runs of every group, also of one made while it runs."""
    ctx.close()
    ctx.run_worker = False
    for name in ("sales", "support"):
        project = _in(ctx, name)
        project.run_worker = False
        document = {"workflow_file": TEMPLATE, "cron": "0 9 * * *", "input": SUMMARY}
        schedules.create_schedule(project, document)
        assert len(schedules.list_schedules(project).schedules) == 1
    settings = str(tmp_path / "p" / "studio.json")
    worker = subprocess.Popen(
        [sys.executable, "-m", "tyrocraft.cli", "worker", "--settings", settings],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        groups.create_group(ctx, "new")
        started = {}
        for name in ("default", "sales", "support", "new"):
            project = _in(ctx, name)
            project.run_worker = False
            started[name] = project, runs.start_run(project, TEMPLATE, SUMMARY, dry_run=True)
        deadline = time.monotonic() + 40
        for name, (project, run_id) in started.items():
            while runs.get_run(project, run_id).status != "succeeded":
                assert time.monotonic() < deadline, name
                time.sleep(0.1)
    finally:
        worker.terminate()
        worker.wait(30)


def test_a_limit_for_all_groups_together(ctx: AppContext) -> None:
    ctx.groups.max_jobs = 1
    projects = [_in(ctx, name) for name in ("default", "sales", "support")]
    deadline = time.monotonic() + 20
    while runs.get_run(projects[1], ctx.run_id).status != "suspended":  # type: ignore[attr-defined]
        assert time.monotonic() < deadline  # its question is there a moment before
        time.sleep(0.02)
    assert not ctx.groups.full()  # what waits for a person doesn't count
    active = projects[0].active_jobs
    projects[0].active_jobs = lambda: 1  # type: ignore[method-assign]
    assert ctx.groups.full()
    projects[2].worker()  # after the limit is reached: one that just looked may still claim
    run_id = runs.start_run(projects[2], TEMPLATE, SUMMARY, dry_run=True, wait=False)
    time.sleep(1.5)
    assert runs.get_run(projects[2], run_id).status == "queued"
    projects[0].active_jobs = active  # type: ignore[method-assign]
    deadline = time.monotonic() + 20
    while runs.get_run(projects[2], run_id).status != "succeeded":
        assert time.monotonic() < deadline
        time.sleep(0.05)


def test_copying_a_workflow_to_another_group(ctx: AppContext) -> None:
    sales, support = _in(ctx, "sales"), _in(ctx, "support")
    support.start_logs()
    with _as(ctx, "sam"):
        for group in ("support", "nosuch"):
            with pytest.raises(NotFound, match="Not found"):
                groups.copy_workflow(sales, "ask.json", group)
    access.set_role(support, "sam", "runner")
    with _as(ctx, "sam"), pytest.raises(Forbidden):
        groups.copy_workflow(sales, "ask.json", "support")
    access.set_role(support, "sam", "creator")
    with _as(ctx, "sam"):
        assert groups.copy_workflow(sales, "ask.json", "support").valid
        with pytest.raises(Conflict):
            groups.copy_workflow(sales, "ask.json", "support")
        groups.copy_workflow(sales, "ask.json", "support", "other.json")
    assert {"ask.json", "other.json"} <= set(support.workflow_files())
    for project in (sales, support):
        project.flush_logs()
    said = "Workflow other.json saved, revision 1"
    assert said in [r["message"] for r in support.run_store().find("log_records")]
    assert said not in [r["message"] for r in sales.run_store().find("log_records")]


def test_the_command_line_and_client_name_a_group(
    ctx: AppContext, tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    ctx.close()
    here = ["--settings", str(tmp_path / "p" / "studio.json"), "--json"]
    cli.main(["runs", "list", *here, "--group", "sales"])
    assert len(json.loads(capsys.readouterr().out)["runs"]) == 1
    cli.main(["runs", "list", *here])
    assert json.loads(capsys.readouterr().out)["runs"] == []
    cli.main(["users", "add", "sue", "--role", "viewer", *here, "--group", "support"])
    assert json.loads(capsys.readouterr().out)["user"]["groups"] == {"support": "viewer"}
    cli.main(["store", "backup", *here[:2], "--group", "sales", str(tmp_path / "copy.sqlite")])
    with open_store(f"sqlcipher:///{tmp_path / 'copy.sqlite'}") as store:
        assert store.count("workflow_runs", {"run_id": ctx.run_id}) == 1  # type: ignore[attr-defined]
    cli.main(["assets", "export", str(tmp_path / "out"), *here[:2], "--group", "sales"])
    assert [f.name for f in (tmp_path / "out").rglob("ask.json")] == ["ask.json"]
    for command in (["runs", "list"], ["store", "backup", str(tmp_path / "x.sqlite")]):
        with pytest.raises(SystemExit):
            cli.main([*command, *here[:2], "--group", "salez"])
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["runs", "list", *here, "--group", "salez"])
    assert "there is no group salez" in capsys.readouterr().err
    token = _headers(ctx, "sam")["authorization"][7:]
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        with HttpClient(url, token=token, group="sales") as client:
            assert [r.run_id for r in client.list_runs().runs] == [ctx.run_id]  # type: ignore[attr-defined]
        with HttpClient(url, token=token) as client, pytest.raises(NotFound):
            client.list_runs()


def test_a_limited_token_makes_no_groups(ctx: AppContext) -> None:
    limited = _http(ctx, "boss", only_group="sales")
    assert limited.post("/api/groups?group=sales", json={"name": "x"}).status_code in (403, 404)


def test_the_default_group_is_the_project_as_it_was(ctx: AppContext, tmp_path: Path) -> None:
    ctx.close()
    with open_store(f"sqlcipher:///{tmp_path / 'p' / 'studio.sqlite'}") as store:
        assert not [c for c in store.list_collections() if "group" in c]
    assert ctx.groups.find("default") == "default"


def test_a_run_and_its_groups_settings(ctx: AppContext) -> None:
    """A group's admin changes the settings of that group only."""
    http = _http(ctx, "sam")
    view = http.get("/api/settings?group=sales").json()["settings"]
    saved = http.put("/api/settings?group=sales", json={**view, "max_jobs": 3})
    assert saved.status_code == 200, saved.text
    assert _in(ctx, "sales").settings.max_jobs == 3
    assert ctx.settings.max_jobs is None and _in(ctx, "support").settings.max_jobs is None
    refused = http.put("/api/settings?group=sales", json={**view, "store": "../../studio.sqlite"})
    assert refused.status_code == 403

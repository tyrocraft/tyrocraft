"""The group's setting ``runs_of_others``: what viewers and runners see of runs that others started
and may do with them (application/visibility.py)."""

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import httpx
import pytest

pytest.importorskip("starlette")

from fastapi.routing import APIRoute  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft.application import access, escalations, run_tokens, runs, visibility  # noqa: E402
from tyrocraft.application import settings as settings_uc  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Invalid  # noqa: E402
from tyrocraft.application.models import StartRunRequest  # noqa: E402
from tyrocraft.application.roles import acting_as  # noqa: E402
from tyrocraft.core import NodeMemory  # noqa: E402
from tyrocraft.core.events import STARTER, forget_starters, starter_of  # noqa: E402
from tyrocraft.core.nosql_engine import NoSQLEngine, open_store  # noqa: E402
from tyrocraft.dry_run import full_instance  # noqa: E402
from tyrocraft.interfaces.api import ROUTERS  # noqa: E402
from tyrocraft.interfaces.api import events as events_api  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_analytics import Recorder, _task  # noqa: E402
from tyrocraft.tests.test_claims import _human  # noqa: E402
from tyrocraft.tests.test_mcp_tools import _workflow  # noqa: E402
from tyrocraft.tests.test_studio_mcp import HEADERS, serving  # noqa: E402

SECRET = "alex-travels-to-ACME"  # in everything that is about Alex's run
ROUTES = [r for router in ROUTERS for r in router.routes if isinstance(r, APIRoute)]


@pytest.fixture
def ctx(tmp_path: Path, monkeypatch: Any) -> Iterator[AppContext]:
    """Alex's run waits for an answer, in a run of its workflow node too, and left a lesson; Bo
    has a run as well, and there is a scheduled one."""
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 0.0)
    folder = tmp_path / "workflows"
    folder.mkdir()
    human = _human("ask")
    human["input_mapping"] = {"why": {"from": "workflow_input.why"}}
    (folder / "child.json").write_text(json.dumps({**_workflow(human), "workflow_id": "child"}))
    node = {**human, "node_id": "sub", "node_type": "workflow"}
    node["workflow_config"] = {"workflow": "child.json"}
    node.pop("human_config")
    (folder / "top.json").write_text(json.dumps({**_workflow(node), "workflow_id": "top_level"}))
    (tmp_path / "studio.json").write_text('{"store": "s.sqlite", "workflows": "workflows"}')
    app = create_app(settings_path=tmp_path / "studio.json", login=True)
    context: AppContext = app.state.ctx
    context.app = app  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    for name, role in (("alex", "runner"), ("bo", "runner"), ("cleo", "creator")):
        access.add_user(context, name, role)
    access.add_user(context, "vera", "viewer")
    context.ids = {}  # type: ignore[attr-defined]
    for name in ("alex", "bo"):
        with _as(context, name):
            why = SECRET if name == "alex" else "bo"
            context.ids[name] = runs.start_run(context, "top.json", {"why": why})  # type: ignore[attr-defined]
    context.ids["schedule"] = runs.start_run(  # type: ignore[attr-defined]
        context, "top.json", {"why": "schedule"}, tags=[runs.SCHEDULED_TAG]
    )
    deadline = time.monotonic() + 30
    while len(escalations.list_escalations(context).escalations) < 3:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    memory = NodeMemory(store=context.run_store())
    memory.propose("child", "ask", f"Think of {SECRET}.", context.ids["alex"])  # type: ignore[attr-defined]
    yield context
    context.close()


def _as(ctx: AppContext, name: str) -> Any:
    return acting_as(ctx.access.person(ctx.access.user(name)["user_id"]))


def _set(ctx: AppContext, value: Any) -> None:
    settings_uc.import_settings(ctx, {"runs_of_others": value})


def _http(ctx: AppContext, name: str, **limits: Any) -> TestClient:
    token = access.create_token(ctx, "t", name, **limits).token
    headers = {"authorization": f"Bearer {token}"}
    return TestClient(ctx.app, headers=headers, raise_server_exceptions=False)  # type: ignore[attr-defined]


def _things(ctx: AppContext, name: str) -> Dict[str, str]:
    """The IDs of what belongs to the person's run, for the parameters of routes and tools."""
    top = ctx.ids[name]  # type: ignore[attr-defined]
    store = ctx.run_store()
    child = store.find("workflow_runs", {"parent_run_id": top})[0]["run_id"]
    [asked] = store.find("workflow_escalations", {"run_id": child})
    node = store.find("workflow_node_runs", {"run_id": top})[0]["node_run_id"]
    return {
        "run_id": top,
        "child": child,
        "escalation_id": asked["escalation_id"],
        "node_run_id": node,
    }


def _ask(http: TestClient, ids: Dict[str, str]) -> Dict[str, Tuple[int, str]]:
    """What every route answers about these things, with their IDs made alike."""
    found = {}
    for route in ROUTES:
        for method in route.methods - {"HEAD"}:
            path = route.path
            for run in ("run_id", "child"):
                values = {**ids, "run_id": ids[run]}
                url = re.sub(r"\{(\w+)[^}]*\}", lambda m, v=values: v.get(m[1], "top_level"), path)
                if route.name == "act_on_escalation":
                    url = url.replace("top_level", "claim")
                query = {"run_id": values["run_id"]} if method == "GET" else None
                answer = http.request(method, url, params=query, json={} if not query else None)
                text = answer.text
                for value in ids.values():
                    text = text.replace(value, "ID")
                found[f"{method} {path} {run}"] = answer.status_code, text
    return found


MISSING = {
    k: f"{i}" * 32 for i, k in enumerate(("run_id", "child", "escalation_id", "node_run_id"))
}


@pytest.mark.parametrize("name", ["bo", "vera", "cleo-limited"])
def test_hidden_runs_are_like_runs_that_do_not_exist(ctx: AppContext, name: str) -> None:
    _set(ctx, "hidden")
    limits = {"max_role": "runner"} if "-" in name else {}
    http = _http(ctx, name.partition("-")[0], **limits)
    others = _ask(http, _things(ctx, "alex"))
    missing = _ask(http, MISSING)
    changing = re.compile(
        r'"(at|heartbeat_at|created_at|last_used_at|token_id|expires_at)": ?"[^"]*"|"seq":\d+'
        # Asking is counted itself, whatever it was about (GET /api/logins)
        r'|"(first_at|last_at|until)":"[^"]*"|"refused":\d+|tried \d+ times'
        # When the learning report was made, also in its text
        r'|"reported_at":"[^"]*"|, reported [\d:.T-]+\+00:00'
    )
    for route, (status, text) in others.items():
        assert SECRET not in text, route
        same = changing.sub("", missing[route][1])
        assert (status, changing.sub("", text)) == (missing[route][0], same), route
    if name == "bo":  # the filter shows one's own
        own = _ask(http, _things(ctx, "bo"))
        for route in (
            "GET /api/runs/{run_id} run_id",
            "GET /api/escalations/{escalation_id} child",
        ):
            assert own[route][0] == 200, route


def test_lists_and_counts(ctx: AppContext) -> None:
    def seen(name: str) -> Tuple[int, int, int, List[str]]:
        http = _http(ctx, name)
        listed = http.get("/api/runs?limit=50&overview=true").json()
        inbox = http.get("/api/escalations").json()
        assert len(listed["runs"]) == listed["total"] == listed["overview"]["counts"]["all"]
        events = http.get("/api/event-log?limit=1000").json()["events"]
        started = {e["run_id"] for e in events}
        assert started == {r["run_id"] for r in listed["runs"]}
        found = http.get(f"/api/runs?search={ctx.ids['alex']}").json()["runs"]  # type: ignore[attr-defined]
        return listed["total"], inbox["open_count"], len(found), listed["workflow_ids"]

    both = ["child", "top_level"]
    assert seen("bo") == seen("vera") == (6, 3, 1, both)
    _set(ctx, "hidden")
    assert seen("bo") == (4, 2, 0, both)  # one's own and the scheduled ones, each with its child
    assert seen("alex") == (4, 2, 1, both)
    assert seen("vera") == (2, 1, 0, both)
    assert seen("cleo") == seen("boss") == (6, 3, 1, both)
    total = {n: _http(ctx, n).get("/api/analytics/workflows").json() for n in ("vera", "cleo")}
    assert total["vera"] == total["cleo"]  # numbers, not runs


def test_whether_lessons_help_counts_all_runs(ctx: AppContext) -> None:
    """The answer for a step agrees with the workflow's, which has only totals."""
    rec = Recorder(ctx.run_store())
    for group in ("lessons", "control"):
        for _ in range(10):
            memory = {"used": 1, "group": group}
            run_id = rec.run([_task(memory=memory)])
            rec.status.store.update("workflow_runs", {"run_id": run_id}, {"_starter": "alex"})
    _set(ctx, "hidden")
    for name in ("vera", "cleo"):
        http, path = _http(ctx, name), "/api/analytics/workflows/flow"
        node = http.get(f"{path}/nodes/a").json()
        assert node["executions"] == (0 if name == "vera" else 20)
        assert node["lessons"] == http.get(f"{path}/history").json()["lessons"]
        assert node["lessons"]["control"]["executions"] == 10


def test_viewing_without_acting(ctx: AppContext) -> None:
    _set(ctx, "view")
    bo, cleo = _http(ctx, "bo"), _http(ctx, "cleo")
    alexs, own, scheduled = (_things(ctx, name) for name in ("alex", "bo", "schedule"))

    def acts(http: TestClient, ids: Dict[str, str]) -> List[int]:
        paths = (
            f"/api/escalations/{ids['escalation_id']}/claim",
            f"/api/escalations/{ids['escalation_id']}/release",
            f"/api/runs/{ids['child']}/cancel",
            f"/api/runs/{ids['run_id']}/resume",
            f"/api/runs/{ids['run_id']}/cancel",
        )
        return [http.post(path, json={}).status_code for path in paths]

    assert bo.get(f"/api/runs/{alexs['run_id']}").json()["may_act"] is False
    assert bo.get(f"/api/escalations/{alexs['escalation_id']}").json()["may_act"] is False
    assert acts(bo, alexs) == [403] * 5
    for http, ids in ((bo, own), (bo, scheduled), (cleo, alexs)):
        assert 403 not in acts(http, ids)
        assert http.get(f"/api/runs/{ids['run_id']}").json()["may_act"] is True


def test_by_default_everybody_acts(ctx: AppContext) -> None:
    ids = _things(ctx, "alex")
    for value in (None, "act"):
        _set(ctx, value)
        answer = _http(ctx, "bo").post(f"/api/escalations/{ids['escalation_id']}/claim", json={})
        assert answer.status_code == 200


def test_a_value_nobody_knows_hides(ctx: AppContext) -> None:
    for value in ("hiden", "", "ALL", 1):
        if value == "":
            continue  # an emptied field: the default
        with pytest.raises(Invalid):
            _set(ctx, value)
    ctx.settings.runs_of_others = "newer"
    with _as(ctx, "bo"):
        assert visibility.rule(ctx) == "hidden"


def test_the_mcp_server_shows_no_more(ctx: AppContext, monkeypatch: Any) -> None:
    _set(ctx, "hidden")
    ids = _things(ctx, "alex")
    token = access.create_token(ctx, "t", "bo").token
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]

        def ask(method: str, params: Any) -> Any:
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            sent = {**HEADERS, "authorization": f"Bearer {token}"}
            answer = httpx.post(f"{url}/mcp?tools=all", json=body, headers=sent, timeout=60)
            return json.loads(answer.text.partition("data: ")[2] or answer.text)["result"]

        def call(tool: Any, known: Dict[str, str]) -> str:
            """The tool's answer with the arguments it needs, IDs of ``known`` made alike."""
            schema = tool["inputSchema"]
            names = {*schema.get("required", []), "workflow_id"} & set(schema["properties"])
            values = {**full_instance(schema), **known, "workflow_id": "top_level"}
            given = {name: values[name] for name in names}
            text = json.dumps(ask("tools/call", {"name": tool["name"], "arguments": given}))
            assert "has no argument" not in text and "validation error" not in text, text
            for value in known.values():
                text = text.replace(value, "ID")
            return text

        about_runs = 0
        for tool in ask("tools/list", {})["tools"]:
            for run in ("run_id", "child"):
                found, missing = (
                    call(tool, {**known, "run_id": known[run]}) for known in (ids, MISSING)
                )
                assert SECRET not in found, tool["name"]
                if "run_id" in tool["inputSchema"]["properties"]:
                    about_runs += 1
                    assert found == missing, tool["name"]
            if tool["name"] == "get_execution_status":
                assert '\\"status\\": \\"suspended' in call(tool, _things(ctx, "bo")).replace(
                    '\\":\\"', '\\": \\"'
                )
        assert about_runs >= 10


def test_a_runs_own_calls_follow_its_starter(ctx: AppContext) -> None:
    _set(ctx, "hidden")
    job = ctx.run_store().find_one("jobs", {"run_id": ctx.ids["bo"]})  # type: ignore[attr-defined]
    assert job is not None
    token = run_tokens.issue(ctx, ctx.ids["bo"], job["spec"]["starter"])  # type: ignore[attr-defined]
    with acting_as(run_tokens.run_caller(ctx, token)):
        shown = {r.run_id for r in runs.list_runs(ctx).runs}
    assert ctx.ids["bo"] in shown and ctx.ids["alex"] not in shown  # type: ignore[attr-defined]


def test_the_setting_counts_at_once_for_open_streams(ctx: AppContext, monkeypatch: Any) -> None:
    monkeypatch.setattr(events_api, "STREAM_SECONDS", 4.0)
    monkeypatch.setattr(events_api, "RECHECK_SECONDS", 0.2)
    token = access.create_token(ctx, "t", "bo").token
    headers = {"authorization": f"Bearer {token}"}
    with serving(ctx.app, monkeypatch) as url:  # type: ignore[attr-defined]
        with httpx.stream("GET", f"{url}/api/events", headers=headers, timeout=20) as stream:
            lines = stream.iter_lines()
            assert next(lines).startswith("retry")
            _set(ctx, "hidden")
            time.sleep(0.6)
            ids = _things(ctx, "alex")
            with _as(ctx, "alex"):
                escalations.act_on_escalation(ctx, ids["escalation_id"], "claim")
            with _as(ctx, "bo"):
                own = _things(ctx, "bo")
                escalations.act_on_escalation(ctx, own["escalation_id"], "claim")
            text = "\n".join(lines)
    assert own["escalation_id"] in text and ids["escalation_id"] not in text


def test_a_key_that_somebody_else_used_tells_nothing(ctx: AppContext) -> None:
    body = {"file": "top.json", "input": {"why": "x"}, "dry_run": True, "idempotency_key": "k"}
    first = _http(ctx, "alex").post("/api/runs", json=body).json()
    second = _http(ctx, "bo").post("/api/runs", json=body).json()
    assert second["run_id"] != first["run_id"] and not second.get("repeated")
    assert _http(ctx, "alex").post("/api/runs", json=body).json()["run_id"] == first["run_id"]


def test_scheduled_runs_of_earlier_versions(ctx: AppContext) -> None:
    store = ctx.run_store()
    scheduled = _things(ctx, "schedule")
    for collection in ("workflow_runs", "workflow_escalations", "events"):
        documents = store.find(collection, {STARTER: "schedule"})
        assert documents
        store.delete(collection, {STARTER: "schedule"})
        store.insert_many(
            collection, [{k: v for k, v in d.items() if k != STARTER} for d in documents]
        )
    _set(ctx, "hidden")
    http = _http(ctx, "bo")
    assert http.get(f"/api/runs/{scheduled['run_id']}").status_code == 200
    assert http.get(f"/api/escalations/{scheduled['escalation_id']}").status_code == 200


def test_a_scheduled_run_that_was_seen_before_it_is_marked(ctx: AppContext) -> None:
    ids = _things(ctx, "schedule")
    store = ctx.run_store()
    for collection in ("workflow_runs", "workflow_escalations", "events"):
        store.update(collection, {STARTER: "schedule"}, {STARTER: None})
    for document in store.find("workflow_runs", {STARTER: None}):  # as it was stored before
        store.delete("workflow_runs", {"run_id": document["run_id"]})
        store.insert("workflow_runs", {k: v for k, v in document.items() if k != STARTER})
    forget_starters()
    assert starter_of(store, ids["run_id"]) is None
    _set(ctx, "hidden")
    assert _http(ctx, "bo").get(f"/api/runs/{ids['run_id']}").json()["nodes"]


def test_a_run_that_somebody_else_resumes_stays_whose_it_was(ctx: AppContext) -> None:
    _set(ctx, "hidden")
    for name in ("bo", "schedule"):
        old = ctx.ids[name]  # type: ignore[attr-defined]
        with _as(ctx, "cleo"):
            runs.cancel_run(ctx, old, "")
            deadline = time.monotonic() + 30
            while runs.get_run(ctx, old).status != "cancelled":
                assert time.monotonic() < deadline
                time.sleep(0.02)
            new = runs.resume_run(ctx, old).run_id
        shown = _http(ctx, "bo").get(f"/api/runs/{new}")
        assert shown.status_code == 200 and shown.json()["started_by"] == "cleo", name
        assert _http(ctx, "alex").get(f"/api/runs/{new}").status_code == (
            200 if name == "schedule" else 404
        )
        job = ctx.run_store().find_one("jobs", {"run_id": new})
        assert job is not None and job["spec"]["starter"]["name"] == "cleo"  # their rights


def test_a_key_from_before_there_were_users(ctx: AppContext) -> None:
    body = {"file": "top.json", "input": {"why": "x"}, "dry_run": True, "idempotency_key": "old"}
    asked = StartRunRequest.model_validate(body)
    first = runs.start_requested(ctx, asked).run_id  # nobody is logged in
    answer = _http(ctx, "bo").post("/api/runs", json=body).json()
    assert answer["run_id"] == first and answer["repeated"]


def test_the_filter_offers_what_an_engine_does() -> None:
    """A method that a store gets later must not reach past the filter."""
    passes = {
        "__init__",
        "transaction",
        "snapshot",
        "optimize",
        "undone",
        "distinct",
        "__enter__",
        "__exit__",
    }
    public = {n for n in vars(NoSQLEngine) if callable(getattr(NoSQLEngine, n))}
    assert public - passes - set(vars(visibility.OwnRuns)) == set()


def test_a_long_list_is_as_fast(tmp_path: Path) -> None:
    ctx = AppContext.from_store(tmp_path / "s.sqlite")
    ctx.settings.assets = "store"
    access.add_user(ctx, "boss", "super_admin")
    access.add_user(ctx, "bo", "runner")
    user_id = ctx.access.user("bo")["user_id"]
    ctx.run_store().insert_many(
        "workflow_runs",
        [
            {
                "run_id": f"r{n}",
                "workflow_id": "w",
                "tags": [],
                "status": "succeeded",
                "started_at": f"2026-01-01T00:00:{n:05d}",
                STARTER: user_id if n % 2 else "other",
            }
            for n in range(10_000)
        ],
    )

    def best() -> float:
        times = []
        for _ in range(5):
            started = time.perf_counter()
            listed = runs.list_runs(ctx, limit=50)
            times.append(time.perf_counter() - started)
        assert len(listed.runs) == 50
        best.total = listed.total  # type: ignore[attr-defined]
        return min(times)

    with _as(ctx, "bo"):
        everything = best()
        assert best.total == 10_000  # type: ignore[attr-defined]
        ctx.settings.runs_of_others = "hidden"
        best()
        ctx.run_store().insert("other", {})  # with the next write, the field gets its index
        own = best()
        assert best.total == 5_000  # type: ignore[attr-defined]
    ctx.close()
    assert own < max(everything * 3, 0.1), (own, everything)


def test_a_store_in_memory_and_tinydb(tmp_path: Path) -> None:
    for location in (tmp_path / "t.json", "sqlite:///:memory:"):
        with open_store(location) as store:
            store.insert_many("workflow_runs", [{"run_id": "a", STARTER: "me"}, {"run_id": "b"}])
            store.insert_many("workflow_payloads", [{"run_id": "a"}, {"run_id": "b"}])
            store.insert("something_new", {"run_id": "b"})
            own = visibility.OwnRuns(store, ["me", "schedule"])
            for collection in ("workflow_runs", "workflow_payloads"):
                assert [d["run_id"] for d in own.find(collection)] == ["a"]
                assert own.count(collection) == 1
                assert own.distinct(collection, "run_id") == ["a"]
                assert own.find_one(collection, {"run_id": "b"}) is None
            assert own.find("something_new") == [] and own.count("something_new") == 0
            with pytest.raises(RuntimeError):
                own.insert("workflow_runs", {})

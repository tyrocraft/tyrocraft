"""Requests claimed for whoever starts the run, and claims that somebody takes over."""

import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft.application import access, escalations, runs  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Conflict, Forbidden, Invalid, Unauthorized  # noqa: E402
from tyrocraft.application.models import (  # noqa: E402
    PreferencesRequest,
    ResumeRequest,
    StartRunRequest,
)
from tyrocraft.application.roles import acting_as  # noqa: E402
from tyrocraft.core.escalations import EscalationStore  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_mcp_tools import _workflow  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402


def _human(node_id: str, dependencies: Any = (), **config: Any) -> Dict[str, Any]:
    text = {"type": "object", "properties": {"why": {"type": "string"}}, "required": ["why"]}
    return {
        "node_id": node_id,
        "node_type": "human",
        "dependencies": list(dependencies),
        "input_mapping": {},
        "output_mapping": {"is_workflow_output": True},
        "human_config": {
            "title": f"OK, {node_id}?",
            "actions": [
                {"id": "yes", "label": "Yes", "outcome": "continue"},
                {
                    "id": "no",
                    "label": "No",
                    "outcome": "continue",
                    "response_schema": {"source_type": "inline", "inline": text},
                },
            ],
            **config,
        },
    }


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    folder = tmp_path / "workflows"
    folder.mkdir()
    ask = _workflow(_human("first"), _human("second", ["first"]))
    (folder / "ask.json").write_text(json.dumps({**ask, "workflow_id": "ask"}))
    nested = {
        **_human("sub"),
        "node_type": "workflow",
        "workflow_config": {"workflow": "ask.json"},
    }
    nested.pop("human_config")
    (folder / "nested.json").write_text(json.dumps({**_workflow(nested), "workflow_id": "nested"}))
    app = create_app(tmp_path / "s.sqlite", folder, login=True)
    context: AppContext = app.state.ctx
    context.app = app  # type: ignore[attr-defined]
    for name, role in (("boss", "super_admin"), ("ann", "creator"), ("vera", "viewer")):
        access.add_user(context, name, role)
    for name in ("alex", "bo"):
        access.add_user(context, name, "runner")
    yield context
    context.close()


def _as(ctx: AppContext, name: str) -> Any:
    return acting_as(ctx.access.person(ctx.access.user(name)["user_id"]))


def _start(ctx: AppContext, claim: Optional[bool] = True, file: str = "ask.json") -> str:
    asked = StartRunRequest(file=file, input={}, claim=claim)
    return runs.start_requested(ctx, asked).run_id


def _asked(ctx: AppContext, count: int = 1) -> List[Any]:
    """The requests, oldest first, once there are ``count``."""
    deadline = time.monotonic() + 30
    while len(found := escalations.list_escalations(ctx).escalations) < count:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return sorted(found, key=lambda e: e.created_at)


def test_a_request_is_never_open_in_between(ctx: AppContext) -> None:
    with _as(ctx, "alex"):
        _start(ctx)
        [first] = _asked(ctx)
        assert (first.status, first.claimed_by) == ("claimed", "alex")
        escalations.act_on_escalation(ctx, first.escalation_id, "resolve", "", "yes")
    second = _asked(ctx, 2)[1]
    assert second.claimed_by == "alex"
    events = [e for e in ctx.run_store().find("events") if e["kind"] == "escalation"]
    assert "open" not in {e["status"] for e in events if e["event"] in ("created", "claimed")}
    history = EscalationStore(ctx.run_store()).events(second.escalation_id)
    assert [(e.event, e.by) for e in history] == [("created", None), ("claimed", "alex")]
    with _as(ctx, "bo"), pytest.raises(Conflict, match="alex"):
        escalations.act_on_escalation(ctx, second.escalation_id, "resolve", "", "yes")
    with _as(ctx, "alex"):
        released = escalations.act_on_escalation(ctx, second.escalation_id, "release")
    assert released.status == "open"


def test_child_runs_and_a_worker_of_its_own(ctx: AppContext, tmp_path: Path) -> None:
    ctx.run_worker = False
    with _as(ctx, "alex"):
        _start(ctx, file="nested.json")
    worker = AppContext.from_settings(tmp_path / "s.sqlite", tmp_path / "workflows")
    worker.worker()
    assert _asked(ctx)[0].claimed_by == "alex"
    worker.close()  # its run goes back to the queue, and to the next worker
    again = AppContext.from_settings(tmp_path / "s.sqlite", tmp_path / "workflows")
    again.worker()
    with _as(ctx, "alex"):
        escalations.act_on_escalation(ctx, _asked(ctx)[0].escalation_id, "resolve", "", "yes")
    assert _asked(ctx, 2)[1].claimed_by == "alex"
    again.close()


def test_who_says_nothing_gets_their_preference(ctx: AppContext) -> None:
    with _as(ctx, "alex"):
        _start(ctx, claim=None)
        assert _asked(ctx)[0].status == "open"
        assert access.set_preferences(ctx, PreferencesRequest(claim_requests=True)).claim_requests
        _start(ctx, claim=None)
        assert _asked(ctx, 2)[1].claimed_by == "alex"
        _start(ctx, claim=False)
        assert _asked(ctx, 3)[2].status == "open"
    with pytest.raises(Invalid, match="logged in"):  # a command on the project
        _start(ctx)
    with pytest.raises(Unauthorized):
        access.set_preferences(ctx, PreferencesRequest(claim_requests=True))
    assert _start(ctx, claim=None)


def test_no_claim_for_somebody_who_cannot_answer(ctx: AppContext) -> None:
    with _as(ctx, "alex"):
        _start(ctx)
        _start(ctx)
    first = _asked(ctx, 2)
    assert {e.claimed_by for e in first} == {"alex"}
    access.set_role(ctx, "alex", "viewer")  # what they hold is open again
    assert {e.status for e in _asked(ctx, 2)} == {"open"}
    with _as(ctx, "bo"):
        escalations.act_on_escalation(ctx, first[0].escalation_id, "resolve", "", "yes")
    assert _asked(ctx, 3)[2].status == "open"
    access.set_role(ctx, "bo", "creator")
    with _as(ctx, "bo"):
        escalations.act_on_escalation(ctx, first[1].escalation_id, "claim")
    access.set_role(ctx, "bo", "admin")
    assert "claimed" in {e.status for e in _asked(ctx, 3)}  # still allowed to answer
    access.disable_user(ctx, "bo")
    assert "claimed" not in {e.status for e in _asked(ctx, 3)}


def test_taking_over(ctx: AppContext) -> None:
    with _as(ctx, "alex"):
        _start(ctx)
        request = _asked(ctx)[0].escalation_id
    access.add_user(ctx, "cleo", "creator")

    def take(name: str, holder: Optional[str]) -> Any:
        with _as(ctx, name):
            return escalations.act_on_escalation(ctx, request, "take-over", holder=holder)

    for name in ("bo", "vera"):
        with pytest.raises(Forbidden, match="creator"):
            take(name, "alex")
    won, told = [], []

    def race(name: str) -> None:
        try:
            won.append(take(name, "alex").claimed_by)
        except Conflict as e:
            told.append(e.message)

    threads = [threading.Thread(target=race, args=(name,)) for name in ("ann", "cleo")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(won) == len(told) == 1 and won[0] in told[0]
    [event] = [
        e for e in EscalationStore(ctx.run_store()).events(request) if e.event == "taken_over"
    ]
    assert event.by == won[0] and event.data == {"from": "alex"}
    with pytest.raises(Conflict):
        take("boss", None)


def test_a_resumed_run_asks_again_for_whoever_resumes_it(ctx: AppContext) -> None:
    with _as(ctx, "alex"):
        run_id = _start(ctx)
        _asked(ctx)
        runs.cancel_run(ctx, run_id, "")
        while runs.get_run(ctx, run_id).status != "cancelled":
            time.sleep(0.02)
    with _as(ctx, "ann"):
        runs.resume_requested(ctx, run_id, ResumeRequest(claim=True))
        assert _asked(ctx, 2)[1].claimed_by == "ann"


def test_a_run_that_goes_on_is_claimed_as_asked_now(ctx: AppContext, tmp_path: Path) -> None:
    ctx.run_worker = False
    for asked, expected in ((False, None), (True, "bo"), (None, "alex")):
        with _as(ctx, "alex"):
            run_id = _start(ctx)
        with _as(ctx, "bo"):
            again = runs.resume_requested(ctx, run_id, ResumeRequest(claim=asked))
        assert again.run_id == run_id  # nobody had started it yet
        run = ctx.run_store().find_one("workflow_runs", {"run_id": run_id})
        assert run is not None and run["started_by"] == "alex"
        assert (run["_claim"] and run["_claim"]["name"]) == expected


def test_a_build_from_bpmn_follows_the_preference(ctx: AppContext, monkeypatch: Any) -> None:
    from tyrocraft.application import bpmn
    from tyrocraft.tests.test_bpmn import INVOICE

    ctx.run_worker = False
    with _as(ctx, "ann"):
        access.set_preferences(ctx, PreferencesRequest(claim_requests=True))
        run_id = bpmn.build_bpmn(ctx, INVOICE, leave_out=True, clarify=True, dry_run=True)
    run = ctx.run_store().find_one("workflow_runs", {"run_id": run_id})
    assert run is not None and run["_claim"]["name"] == "ann"


def test_a_limited_token_changes_no_preference(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "ann", max_role="viewer").token
    with acting_as(ctx.access.authenticate(token)), pytest.raises(Forbidden, match="limited"):
        access.set_preferences(ctx, PreferencesRequest(claim_requests=True))


def test_the_command_line_can_say_no() -> None:
    from tyrocraft.cli import build_parser

    for flags, claim in (([], None), (["--claim"], True), (["--no-claim"], False)):
        args = build_parser().parse_args(["runs", "start", "f.json", *flags])
        assert args.claim is claim


def test_misspelled_fields_are_refused(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "ann").token
    http = TestClient(
        ctx.app,  # type: ignore[attr-defined]
        headers={"authorization": f"Bearer {token}"},
    )
    for path, body in (
        ("/api/runs", {"file": "ask.json", "claims": True}),
        ("/api/runs", {"file": "ask.json", "claim": "yes"}),
        ("/api/builds", {"task": {}, "claimed": True}),
        ("/api/runs/x/resume", {"clam": True}),
        ("/api/escalations/x/take-over", {"from": "alex"}),
    ):
        assert http.post(path, json=body).status_code == 400, path


def test_a_timeout_takes_its_action_from_the_holder(ctx: AppContext, tmp_path: Path) -> None:
    timed = _workflow(_human("first", timeout_seconds=1, on_timeout="yes"))
    (tmp_path / "workflows" / "timed.json").write_text(
        json.dumps({**timed, "workflow_id": "timed"})
    )
    with _as(ctx, "alex"):
        run_id = _start(ctx, file="timed.json")
    deadline = time.monotonic() + 30
    while runs.get_run(ctx, run_id).status != "succeeded":
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert _asked(ctx)[0].status == "expired"


@needs_browser
def test_claiming_and_taking_over_in_the_browser(ctx: AppContext) -> None:
    ctx.worker()
    links = {name: access.login_link(ctx, name).path for name in ("alex", "ann")}
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            const links = {json.dumps(links)}, out = {{}};
            await open(links.alex);
            await page.locator("#me summary").waitFor();
            await open("#/settings");
            await page.getByLabel(/^Claim the requests of runs I start/).check();
            await open("#/workflows/ask.json");
            const box = page.getByLabel("Claim its requests for me");
            out.preset = await box.isChecked();
            await page.locator(".run-cta").click();
            await page.getByRole("button", {{ name: "No", exact: true }}).click();
            const why = page.locator(".response-form").getByRole("textbox").first();
            await why.fill("my long reason");
            const other = await (await browser.newContext()).newPage();
            await other.goto(`${{url}}/${{links.ann}}`);
            await other.locator("#me summary").waitFor();
            await other.goto(`${{url}}/#/inbox`);
            await other.getByText("OK, first?").first().click();
            await other.getByRole("button", {{ name: "Take over" }}).click();
            await other.getByRole("button", {{ name: "Release" }}).waitFor();
            await page.getByText("Claimed by ann").waitFor();
            out.kept = await page.locator(".held").innerText();
            out.offered = await page.getByRole("button", {{ name: "Take over" }}).count();
            return out;
            """,
        )
    assert found["preset"] is True
    assert "my long reason" in found["kept"] and "wasn't sent" in found["kept"]
    assert found["offered"] == 0  # a runner can't

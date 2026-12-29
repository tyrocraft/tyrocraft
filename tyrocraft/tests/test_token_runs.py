"""What is left of a token that was revoked: the runs that were started with it, and who changed
what about somebody's access."""

import json
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

pytest.importorskip("starlette")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, groups, run_tokens, runs  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Forbidden, NotFound, Unavailable  # noqa: E402
from tyrocraft.application.roles import acting_as  # noqa: E402
from tyrocraft.core.status_logger import WorkflowStatusLogger  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_run_starters import SUMMARY  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

WORKFLOW = "prebuilt:templates/single_task_summary.json"


@pytest.fixture
def ctx(tmp_path: Path) -> Iterator[AppContext]:
    """A served project with the group sales, whose runs stay queued: no worker takes them."""
    cli.main(["init", "--served", str(tmp_path / "p")])
    app = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    context: AppContext = app.state.ctx
    context.run_worker = False
    context.app = app  # type: ignore[attr-defined]
    access.add_user(context, "boss", "super_admin")
    access.add_user(context, "alex", "runner")
    groups.create_group(context, "sales")
    yield context
    context.close()


def _headers(token: str) -> Dict[str, str]:
    return {"authorization": f"Bearer {token}"}


def _start(ctx: AppContext, token: str, group: str = "default", **more: Any) -> str:
    http = TestClient(ctx.app, headers=_headers(token))  # type: ignore[attr-defined]
    body = {"file": WORKFLOW, "input": SUMMARY, "dry_run": True, **more}
    answer = http.post(f"/api/runs?group={group}", json=body)
    assert answer.status_code == 202, answer.text
    return str(answer.json()["run_id"])


def _status(ctx: AppContext, run_id: str) -> str:
    return str(runs.get_run(ctx, run_id).status)


def _as(ctx: AppContext, token: str) -> Any:
    return acting_as(ctx.access.authenticate(token))


def _sales(ctx: AppContext) -> AppContext:
    project = ctx.groups.open(ctx.groups.find("sales"))
    project.run_worker = False
    return project


def test_runs_of_a_token_and_of_those_made_with_it(ctx: AppContext) -> None:
    leaked = access.create_token(ctx, "leaked", "alex")
    other = access.create_token(ctx, "other", "alex")
    with _as(ctx, leaked.token):
        second = access.create_token(ctx, "second") if _confirmed(ctx, leaked.token) else None
    started = {_start(ctx, leaked.token), _start(ctx, second.token)}
    mine = _start(ctx, other.token)
    with _as(ctx, other.token):
        assert {r.run_id for r in access.token_runs(ctx, leaked.token_id).runs} == started
        done = access.revoke_token(ctx, leaked.token_id, stop_runs=True)
    assert (done.also_ended, done.runs_stopped, done.runs_active) == (1, 2, 0)
    assert {_status(ctx, r) for r in started} == {"cancelled"}
    assert _status(ctx, mine) == "queued"


def _confirmed(ctx: AppContext, token: str) -> bool:
    """A request with a token as its login is confirmed; the use cases here have only the caller."""
    from dataclasses import replace

    from tyrocraft.application.roles import act_as, caller

    act_as(replace(caller(), confirmed=True))
    return True


def test_they_go_on_unless_asked_to_stop_and_the_answer_says_so(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    own = access.create_token(ctx, "own", "alex")
    run_id = _start(ctx, token.token)
    http = TestClient(ctx.app, headers=_headers(own.token))  # type: ignore[attr-defined]
    # A wrong value is refused before anything ends
    assert http.delete(f"/api/tokens/{token.token_id}?stop_runs=perhaps").status_code == 400
    answer = http.delete(f"/api/tokens/{token.token_id}").json()
    assert (answer["deleted"], answer["runs_stopped"], answer["runs_active"]) == (True, 0, 1)
    assert _status(ctx, run_id) == "queued"


def test_a_browser_that_logged_in_with_the_token_counts(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    http = TestClient(ctx.app, headers={"origin": "http://127.0.0.1"})  # type: ignore[attr-defined]
    assert http.post("/api/session", json={"token": token.token}).status_code == 200
    body = {"file": WORKFLOW, "input": SUMMARY, "dry_run": True}
    assert http.post("/api/runs", json=body).status_code == 202
    assert access.revoke_token(ctx, token.token_id).runs_active == 1


def test_runs_that_a_run_starts_are_known_by_the_same_token(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    first = _start(ctx, token.token)
    starter = run_tokens.starter(ctx.access.authenticate(token.token))
    with acting_as(run_tokens.run_caller(ctx, run_tokens.issue(ctx, first, starter))):
        runs.start_run(ctx, WORKFLOW, SUMMARY, dry_run=True)
    assert access.revoke_token(ctx, token.token_id, True).runs_stopped == 2


def test_no_run_follows_the_revocation(ctx: AppContext, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preparing a run can take a while: the workflow is checked, a model asked for."""
    token = access.create_token(ctx, "t", "alex")
    real = runs.checked_workflow

    def slowly(*args: Any, **kwargs: Any) -> Any:
        with acting_as(ctx.access.person(ctx.access.user("boss")["user_id"])):
            assert access.revoke_token(ctx, token.token_id, True).runs_active == 0
        return real(*args, **kwargs)

    monkeypatch.setattr(runs, "checked_workflow", slowly)
    http = TestClient(ctx.app, headers=_headers(token.token))  # type: ignore[attr-defined]
    body = {"file": WORKFLOW, "input": SUMMARY, "dry_run": True}
    assert http.post("/api/runs", json=body).status_code == 401
    assert ctx.run_store().count("workflow_runs") == 0


def test_starters_of_an_earlier_version_have_no_token(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    first = _start(ctx, token.token)
    starter = run_tokens.starter(ctx.access.authenticate(token.token))
    assert starter is not None and starter.pop("token_id") == token.token_id
    assert run_tokens.run_caller(ctx, run_tokens.issue(ctx, first, starter)).token_id is None


def test_a_child_run_belongs_to_its_parent(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    parent = _start(ctx, token.token)
    log = WorkflowStatusLogger(store=ctx.run_store())
    log.workflow_started("child", {"workflow_id": "c"}, parent=(parent, "node"))
    assert [r.run_id for r in access.token_runs(ctx, token.token_id).runs] == [parent]
    access.revoke_token(ctx, token.token_id, True)
    assert _status(ctx, "child") == "cancelled"


def test_every_group_and_nothing_of_those_one_has_left(ctx: AppContext) -> None:
    sales = _sales(ctx)
    access.set_role(sales, "alex", "runner")
    token = access.create_token(ctx, "t", "alex")
    here, there = _start(ctx, token.token), _start(ctx, token.token, "sales")
    own = access.create_token(ctx, "own", "alex").token
    with _as(ctx, own):
        assert {r.group for r in access.token_runs(ctx, token.token_id).runs} == {
            "default",
            "sales",
        }
    access.set_role(sales, "alex", "none")
    with _as(ctx, own):
        found = access.token_runs(ctx, token.token_id)
        assert ([r.run_id for r in found.runs], found.others) == ([here], 1)
        assert "sales" not in found.model_dump_json()
        assert access.revoke_token(ctx, token.token_id, True).runs_stopped == 2
    assert _status(sales, there) == "cancelled"


def test_a_group_that_cant_be_opened_is_told_of_and_hides_no_other(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = access.create_token(ctx, "t", "alex")
    run_id = _start(ctx, token.token)
    real = ctx.groups.open

    def broken(group_id: str) -> AppContext:
        if group_id != "default":
            raise Unavailable("damaged")
        return real(group_id)

    monkeypatch.setattr(ctx.groups, "open", broken)
    assert "1 group" in (access.token_runs(ctx, token.token_id).problem or "")
    done = access.revoke_token(ctx, token.token_id, True)
    assert done.deleted and done.runs_stopped == 1 and "1 group" in (done.problem or "")
    assert _status(ctx, run_id) == "cancelled"


def test_only_ones_own(ctx: AppContext) -> None:
    access.add_user(ctx, "sam", "admin")
    token = access.create_token(ctx, "t", "alex")
    limited = access.create_token(ctx, "limited", "alex", max_role="runner").token
    with _as(ctx, access.create_token(ctx, "s", "sam").token):
        with pytest.raises(NotFound):
            access.token_runs(ctx, token.token_id)
        with pytest.raises(NotFound):
            access.revoke_token(ctx, token.token_id, True)
        with pytest.raises(Forbidden):
            access.token_changes(ctx, "alex")
        assert "alex" not in access.token_changes(ctx).model_dump_json()
    with _as(ctx, limited):
        for call in (access.token_changes, lambda c: access.token_runs(c, token.token_id)):
            with pytest.raises(Forbidden):
                call(ctx)
    with _as(ctx, access.create_token(ctx, "b", "boss").token):
        assert access.token_runs(ctx, token.token_id).runs == []
        assert access.token_changes(ctx, "alex").total


def test_somebody_sees_what_was_changed_about_them(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    access.login_link(ctx, "alex")
    access.set_role(ctx, "alex", "creator")
    store = ctx.access.store()
    assert store is not None
    store.insert("changes", {"at": "2020", "by": "boss", "change": "of an earlier version"})
    with _as(ctx, token.token):
        found = access.token_changes(ctx, limit=3)
    assert [c.change.split(" of ")[0] for c in found.changes] == [
        "set the role",
        "made a login link for alex",
        f"created the token {token.token_id}",
    ]
    assert found.total == 4  # and that they were added; not what has nobody's ID
    access.remove_user(ctx, "alex")
    access.add_user(ctx, "alex", "viewer")  # somebody else of that name
    assert access.token_changes(ctx, "alex").total == 1


def test_the_id_of_the_token_isnt_shown_with_the_run(ctx: AppContext) -> None:
    token = access.create_token(ctx, "t", "alex")
    run_id = _start(ctx, token.token)
    http = TestClient(ctx.app, headers=_headers(token.token))  # type: ignore[attr-defined]
    for path in (f"/api/runs/{run_id}", "/api/runs", f"/api/runs/{run_id}/event-log"):
        assert token.token_id not in http.get(path).text, path


def test_by_command(ctx: AppContext, capsys: Any) -> None:
    token = access.create_token(ctx, "t", "alex")
    _start(ctx, token.token)
    settings = ["--settings", str(ctx.settings_path)]
    capsys.readouterr()
    cli.main(["tokens", "runs", token.token_id, *settings, "--json"])
    assert len(json.loads(capsys.readouterr().out)["runs"]) == 1
    cli.main(["tokens", "revoke", token.token_id, "--stop-runs", *settings, "--json"])
    assert json.loads(capsys.readouterr().out)["runs_stopped"] == 1
    cli.main(["tokens", "changes", "--user", "alex", *settings])
    assert "revoked the token" in capsys.readouterr().out


@needs_browser
def test_the_page_asks_about_the_runs(ctx: AppContext) -> None:
    unknown = access.create_token(ctx, "unknown", "alex")
    quiet = access.create_token(ctx, "quiet", "alex")
    run_id = _start(ctx, unknown.token)
    link = access.login_link(ctx, "alex").path
    with _serving(ctx.app) as url:  # type: ignore[attr-defined]
        found = in_browser(
            url,
            f"""
            page.removeAllListeners("dialog");
            const asked = [];
            page.on("dialog", (d) => {{ asked.push(d.message()); d.accept(); }});
            await page.goto(`${{url}}/{link}`); await page.locator("#me summary").waitFor();
            await page.goto(`${{url}}/#/settings`);
            const section = page.locator('section[aria-label="Your tokens"]');
            await section.getByText("made a login link for alex").waitFor();
            await section.getByRole("button", {{ name: "Revoke quiet" }}).click();
            await page.locator('tr[data-id="{quiet.token_id}"]').waitFor({{ state: "detached" }});
            const before = asked.length;
            await section.getByRole("button", {{ name: "Revoke unknown" }}).click();
            await page.locator('tr[data-id="{unknown.token_id}"]').waitFor({{ state: "detached" }});
            await section.getByText("revoked the token {unknown.token_id}").waitFor();
            return {{ before, asked, said: await section.getByRole("alert").textContent() }};
            """,
        )
    assert found["before"] == 1 and len(found["asked"]) == 3
    assert "1 run started with it isn't finished" in found["asked"][2]
    assert found["said"] == "The token is revoked. 1 run told to stop."
    assert _status(ctx, run_id) == "cancelled"

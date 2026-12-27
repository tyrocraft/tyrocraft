"""The CLI's Client commands (``interfaces/commands.py``) on a ``LocalClient``, plus a
remote smoke test through ``--server``."""

import json
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from agent_framework import cli
from agent_framework.application.errors import ApplicationError, Conflict, Invalid, NotFound
from agent_framework.application.models import RunEventPage
from agent_framework.core import NodeMemory
from agent_framework.core.nosql_engine import open_store
from agent_framework.interfaces import commands
from agent_framework.tests.client_contract import FILE, RECOMMENDATION, ClientContract, Project
from agent_framework.tests.test_application_runs import MODEL_FREE


@pytest.fixture
def project(tmp_path: Path) -> Project:
    built: Project = ClientContract.project.__wrapped__(None, tmp_path)  # type: ignore[attr-defined]
    return built


class Cli:
    def __init__(self, project: Project, capsys: Any) -> None:
        self.project, self.capsys = project, capsys

    def __call__(self, *args: str, remote: bool = False) -> Tuple[int, str, str]:
        """Run ``agent-framework *args`` on the project: exit code, stdout, stderr."""
        where = (
            ["--server", "http://studio"]
            if remote
            else ["--settings", str(self.project.settings_path)]
        )
        try:
            cli.main([*args, *where])
            code = 0
        except SystemExit as e:
            code = int(e.code or 0)
        out, err = self.capsys.readouterr()
        return code, out, err

    def json(self, *args: str, **kw: Any) -> Any:
        code, out, err = self(*args, "--json", **kw)
        assert code == 0, err
        return json.loads(out)


@pytest.fixture
def run(project: Project, capsys: Any) -> Cli:
    return Cli(project, capsys)


def _write(project: Project, name: str, data: Any) -> str:
    path = project.root / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_workflows_and_schemas(run: Cli, project: Project) -> None:
    assert FILE in [w["file"] for w in run.json("workflows", "list")["workflows"]]
    definition = run.json("workflows", "get", FILE)["definition"]
    path = _write(project, "def.json", definition)
    assert run.json("workflows", "validate", path)["valid"] is True
    assert run.json("workflows", "validate", json.dumps(definition))["valid"] is True
    assert run.json("workflows", "save", "copy.json", path)["file"] == "copy.json"
    assert (project.root / "workflows" / "copy.json").read_text() == Path(path).read_text()
    code, _, err = run("workflows", "get", "missing.json")
    assert code == 3 and "missing.json" in err
    assert run("workflows", "save", "copy.json", path)[0] == 4  # Conflict
    assert run("workflows", "validate", "{not json")[0] == 2  # BadRequest
    assert run("workflows", "history", "workflow", FILE)[0] == 3
    name = run.json("schemas", "list")["schemas"][0]["name"]
    assert run.json("schemas", "get", name)["name"] == name


def test_runs_and_build(run: Cli, project: Project) -> None:
    example = run.json("workflows", "get", FILE)["run"]["input"]
    inputs = _write(project, "input.json", example)
    finished = run.json("runs", "start", FILE, "--input", inputs, "--dry-run")
    assert finished["status"] == "succeeded"  # in-process runs are waited for
    run_id, node_run_id = finished["run_id"], finished["nodes"][0]["node_run_id"]
    listed = run.json("runs", "list", "--workflow-id", finished["workflow_id"], "--limit", "5")
    assert [r["run_id"] for r in listed["runs"]] == [run_id]
    assert run.json("runs", "get", run_id)["status"] == "succeeded"
    assert run.json("runs", "node", run_id, node_run_id)["node_run_id"] == node_run_id
    assert run("runs", "cancel", run_id, "--responder", "alex")[0] == 4
    assert run("runs", "cancel", run_id)[0] == 2  # --responder is required (argparse)
    assert run("runs", "start", FILE, "--input", inputs)[0] == 4  # no LLM: Unavailable
    (project.root / "workflows" / "free.json").write_text(json.dumps(MODEL_FREE))
    free = run.json("runs", "start", "free.json", "--input", '{"given": {"a": 1}}')
    assert free["status"] == "succeeded" and free["tags"] == []  # needs no LLM
    code, _, err = run("build", "{}", "--dry-run")
    assert code == 6 and "task_specification" in err


def test_run_events(run: Cli, project: Project) -> None:
    example = run.json("workflows", "get", FILE)["run"]["input"]
    run_id = run.json("runs", "start", FILE, "--input", json.dumps(example), "--dry-run")["run_id"]
    page = run.json("runs", "events", run_id)
    assert page["finished"] is True and page["events"][-1]["status"] == "succeeded"
    code, out, _ = run("runs", "events", run_id, "--follow", "--json")
    assert code == 0 and [json.loads(line) for line in out.splitlines()] == page["events"]
    after = str(page["events"][-2]["seq"])
    code, out, _ = run("runs", "events", run_id, "--follow", "--after", after)
    assert code == 0 and out.split()[2:] == ["run", "succeeded"]
    assert run("runs", "events", "nope", "--follow")[0] == 3
    assert len(run.json("events", "--after", "0", "--limit", "2")["events"]) == 2


def test_follow_prints_events_until_the_run_has_finished(capsys: Any) -> None:
    def event(seq: int, status: str) -> Any:
        return {"seq": seq, "at": "t", "kind": "run", "run_id": "r", "status": status}

    pages = [
        {"events": [event(1, "queued")], "next_after": 1, "finished": False},
        {"events": [], "next_after": 1, "finished": False},
        {"events": [event(2, "running"), event(3, "failed")], "next_after": 3, "finished": True},
    ]
    calls: List[Tuple[str, int]] = []

    class Client:
        def run_events(self, run_id: str, after: int = 0) -> Any:
            calls.append((run_id, after))
            return RunEventPage.model_validate({"run_id": run_id, **pages[len(calls) - 1]})

    commands._follow(Client(), "r", 0, as_json=False, poll=0)  # type: ignore[arg-type]
    assert calls == [("r", 0), ("r", 1), ("r", 1)]
    assert capsys.readouterr().out.splitlines() == [
        "1  t  run  queued",
        "2  t  run  running",
        "3  t  run  failed",
    ]


def test_escalations(run: Cli, project: Project) -> None:
    escalation_id = project.escalation_id
    listed = run.json("escalations", "list", "--status", "open", "--unclaimed")
    assert [e["escalation_id"] for e in listed["escalations"]] == [escalation_id]
    assert run.json("escalations", "get", escalation_id)["escalation_id"] == escalation_id
    claimed = run.json("escalations", "claim", escalation_id, "--responder", "alex")
    assert claimed["claimed_by"] == "alex"
    assert run("escalations", "release", escalation_id, "--responder", "kim")[0] == 4
    resolved = run.json(
        "escalations", "resolve", escalation_id, "--responder", "alex",
        "--action", "edit", "--response", '{"reply": "ok"}', "--idempotency-key", "k1",
    )  # fmt: skip
    assert resolved["status"] == "resolved"


def test_schedules(run: Cli, project: Project) -> None:
    example = run.json("workflows", "get", FILE)["run"]["input"]
    body = {"workflow_file": FILE, "cron": "0 9 * * *", "input": example}
    schedule_id = run.json("schedules", "create", json.dumps(body))["schedule_id"]
    assert run.json("schedules", "get", schedule_id)["cron"] == "0 9 * * *"
    assert len(run.json("schedules", "list")["schedules"]) == 1
    update = run.json("schedules", "update", schedule_id, '{"enabled": false}')
    assert update["enabled"] is False
    assert run.json("schedules", "check", FILE, "*/5 * * * *")["interval_seconds"] == 300
    run.json("schedules", "delete", schedule_id)
    assert run("schedules", "get", schedule_id)[0] == 3
    assert run("schedules", "create", "[]")[0] == 2


def test_settings_recommendations_and_browse(run: Cli, project: Project) -> None:
    assert run.json("settings", "get")["settings"]["store"] == "status.sqlite"
    code, _, err = run("settings", "set", '{"store": "status.sqlite", "workflows": "missing"}')
    assert code == 6 and "workflows:" in err
    assert len(run.json("recommendations", "list", "--status", "open")["items"]) == 1
    acknowledged = run.json("recommendations", "acknowledge", "flow", "--responder", "ann")
    assert acknowledged["status"] == "acknowledged"
    dismissed = run.json("recommendations", "dismiss", "flow", RECOMMENDATION, "--responder", "a")
    assert RECOMMENDATION in dismissed["dismissed"]
    listed = run.json("browse", str(project.root), "--files")
    assert "studio.json" in listed["files"]


def test_lessons(run: Cli, project: Project) -> None:
    with open_store(str(project.root / "status.sqlite")) as store:
        NodeMemory(store=store).propose("flow", "a", "Be brief", run_id="r1")
    (proposed,) = run.json("lessons", "list", "--status", "proposed")["lessons"]
    lesson_id = proposed["lesson_id"]
    approved = run.json("lessons", "approve", lesson_id, "--responder", "ann", "--text", "Short")
    assert (approved["approved"], approved["text"]) == (True, "Short")
    assert run.json("lessons", "pin", lesson_id)["pinned"] is True
    assert run.json("lessons", "unpin", lesson_id)["pinned"] is False
    assert run.json("lessons", "change", lesson_id, "--text", "Shorter")["text"] == "Shorter"
    assert run("lessons", "reject", lesson_id, "--responder", "ann")[0] == 4  # not waiting
    suggested = run.json("lessons", "suggest", lesson_id, "delete", "Useless", "bot")
    suggestion_id = suggested["suggestion"]["suggestion_id"]
    declined = run.json("lessons", "decline", lesson_id, suggestion_id, "--responder", "ann")
    assert declined["suggestion"]["status"] == "declined"
    assert run.json("lessons", "delete", lesson_id) == {"deleted": 1}
    assert run.json("lessons", "delete-old") == {"deleted": 0}


def test_text_output(run: Cli) -> None:
    code, out, _ = run("workflows", "list")
    assert code == 0 and "workflows:" in out and "FILE" in out and FILE in out
    assert commands.render({"a": 1, "b": {"c": 2}}) == 'a: 1\nb: {"c": 2}'
    table = commands.render({"rows": [{"id": "x", "n": None, "nested": {}}, {"id": "yy"}]})
    assert table.splitlines() == ["rows:", "  ID  N", "  x", "  yy"]


def test_exit_codes() -> None:
    assert commands.exit_code(NotFound("x")) == 3
    assert commands.exit_code(Conflict("x")) == 4
    assert commands.exit_code(Invalid("x")) == 6
    assert commands.exit_code(ApplicationError("x")) == 1


def test_every_command_names_a_client_method() -> None:
    methods: List[str] = sorted({c.method for c in commands.COMMANDS if c.call is None})
    from agent_framework.interfaces.client import Client

    assert all(callable(getattr(Client, m)) for m in methods)
    assert [c.group for c in commands.COMMANDS if c.call] == ["run", "analytics"]


def test_remote_smoke(run: Cli, project: Project, monkeypatch: Any) -> None:
    from starlette.testclient import TestClient

    from agent_framework.interfaces import client as client_module
    from agent_framework.studio import create_app

    app = create_app(**project.options, schedule_interval_seconds=None)
    real = client_module.HttpClient
    urls: List[str] = []

    def http_client(url: str) -> Any:
        urls.append(url)
        return real(http=TestClient(app))

    monkeypatch.setattr(client_module, "HttpClient", http_client)
    assert FILE in [w["file"] for w in run.json("workflows", "list", remote=True)["workflows"]]
    assert run("workflows", "get", "missing.json", remote=True)[0] == 3
    code, out, _ = run("analytics", remote=True)
    assert code == 1 and json.loads(out)["workflows"][0]["workflow_id"] == "flow"
    assert urls == ["http://studio"] * 3


def _serve(project: Project, monkeypatch: Any) -> None:
    """``--server`` URLs reach a studio on ``project`` (in-process)."""
    from starlette.testclient import TestClient

    from agent_framework.interfaces import client as client_module
    from agent_framework.studio import create_app

    app = create_app(**project.options, schedule_interval_seconds=None)
    real = client_module.HttpClient
    monkeypatch.setattr(client_module, "HttpClient", lambda url: real(http=TestClient(app)))


@pytest.mark.parametrize("remote", [False, True], ids=["store", "server"])
def test_assets_and_store_copy_on_a_store_or_a_server(
    project: Project, capsys: Any, monkeypatch: Any, remote: bool
) -> None:
    def main(*args: str) -> Tuple[int, str, str]:
        try:
            cli.main(list(args))
            code = 0
        except SystemExit as e:
            code = int(e.code or 0)
        out, err = capsys.readouterr()
        return code, out, err

    if remote:
        _serve(project, monkeypatch)
    root, store = project.root, str(project.root / "status.sqlite")
    where = ["--server", "http://studio"] if remote else [store]

    code, out, err = main("assets", "import", *where, "--workflows", str(root / "workflows"))
    assert code == 0, err
    assert out.strip() == "Imported 1 workflows"  # only the kind given
    code, out, err = main("assets", "export", *where, str(root / "out"))
    assert code == 0 and out.startswith("Exported 1 workflows"), err
    assert (root / "out" / "workflows" / FILE).is_file()

    target = str(root / "new.json")
    code, out, err = main("store", "copy", *where, target, "--dry-run")
    assert code == 0 and out.startswith("Would copy ") and not Path(target).exists(), err
    assert main("store", "copy", *where, target)[0] == 0
    code, _, err = main("store", "copy", *where, target)
    assert code == commands.EXIT_CODES[Invalid] and "is not empty" in err
    code, _, err = main("assets", "import", *where, "--schemas", str(root / "missing"))
    assert code == (commands.EXIT_CODES[Invalid] if remote else 2), err


def test_store_commands_take_a_store_or_server(project: Project, capsys: Any) -> None:
    store = str(project.root / "status.sqlite")
    for args in (
        ["assets", "export", store, "out", "--server", "http://studio"],
        ["assets", "import", store, "--workflows", "w", "--settings", "studio.json"],
        ["store", "copy", store, "new.json", "--server", "http://studio"],
        ["store", "copy", store, "new.json", "--store", store],
    ):
        with pytest.raises(SystemExit) as exit_:
            cli.main(args)
        assert exit_.value.code == 2
        assert "--server" in capsys.readouterr().err


def test_analytics_reports_an_error_with_its_exit_code(
    project: Project, capsys: Any, monkeypatch: Any
) -> None:
    from agent_framework.application import analytics
    from agent_framework.application.errors import Unavailable

    def unavailable(ctx: Any) -> Any:
        raise Unavailable("the store is busy")

    monkeypatch.setattr(analytics, "analytics_overview", unavailable)
    with pytest.raises(SystemExit) as exit_:
        cli.main(["analytics", "--store", str(project.root / "status.sqlite")])
    assert exit_.value.code == commands.EXIT_CODES[Unavailable]
    out, err = capsys.readouterr()
    assert out == "" and err == "error: the store is busy\n"


def test_assets_and_store_copy_on_the_selected_project(
    run: Cli, project: Project, tmp_path: Path, monkeypatch: Any
) -> None:
    """Without a store, ``assets``/``store copy`` work on the project of ``--settings``
    (``run`` adds it); paths are relative to the working directory."""
    cwd = tmp_path / "cwd"
    (cwd / "mine").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    (cwd / "mine" / "other.json").write_text(
        (project.root / "workflows" / FILE).read_text(encoding="utf-8"), encoding="utf-8"
    )
    code, out, err = run("assets", "import", "--workflows", "mine", "--author", "bo")
    assert (code, out.strip()) == (0, "Imported 1 workflows"), err

    code, out, err = run("assets", "export", "out")
    assert code == 0 and out.startswith("Exported "), err
    assert (cwd / "out" / "workflows" / "other.json").is_file()  # imported into the project

    code, out, err = run("store", "copy", "copy.json")
    assert code == 0 and out.startswith("Copied "), err
    assert (cwd / "copy.json").is_file() and not (project.root / "copy.json").exists()
    code, _, err = run("store", "copy", str(project.root / "status.sqlite"))
    assert code == 2 and "same store" in err


def test_analytics_on_the_selected_project(run: Cli) -> None:
    code, out, err = run("analytics")
    assert code == 1, err  # the project's flow has recommendations
    assert json.loads(out)["workflows"][0]["workflow_id"] == "flow"
    code, out, _ = run("analytics", "flow", "--node", "a", "--last", "all", "--json")
    assert code in (0, 1) and json.loads(out)["node_id"] == "a"
    code, _, err = run("analytics", "--node", "a")
    assert code == 2 and err == "error: --node needs a workflow_id\n"


def test_analytics_help_describes_each_option(capsys: Any) -> None:
    import argparse

    from agent_framework.interfaces import commands

    parser = argparse.ArgumentParser(prog="agent-framework")
    commands.add_commands(
        parser.add_subparsers(dest="group"), argparse.ArgumentParser(add_help=False)
    )
    with pytest.raises(SystemExit):
        parser.parse_args(["analytics", "--help"])
    out = capsys.readouterr().out
    for name in ("workflow_id", "node", "last"):
        assert commands.PARAM_HELP[name] in " ".join(out.split())

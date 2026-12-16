"""The CLI's Client commands (``interfaces/commands.py``) on a ``LocalClient``, plus a
remote smoke test through ``--server``."""

import json
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from agent_framework import cli
from agent_framework.application.errors import ApplicationError, Conflict, Invalid, NotFound
from agent_framework.interfaces import commands
from agent_framework.tests.client_contract import FILE, RECOMMENDATION, ClientContract, Project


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
    code, _, err = run("build", "{}", "--dry-run")
    assert code == 6 and "task_specification" in err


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
    assert run.json("settings", "get")["settings"]["store"] == "status.db"
    code, _, err = run("settings", "set", '{"store": "status.db", "workflows": "missing"}')
    assert code == 6 and "workflows:" in err
    assert len(run.json("recommendations", "list", "--status", "open")["items"]) == 1
    acknowledged = run.json("recommendations", "acknowledge", "flow", "--responder", "ann")
    assert acknowledged["status"] == "acknowledged"
    dismissed = run.json("recommendations", "dismiss", "flow", RECOMMENDATION, "--responder", "a")
    assert RECOMMENDATION in dismissed["dismissed"]
    listed = run.json("browse", str(project.root), "--files")
    assert "studio.json" in listed["files"]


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
    methods: List[str] = sorted({c.method for c in commands.COMMANDS})
    from agent_framework.interfaces.client import Client

    assert all(callable(getattr(Client, m)) for m in methods)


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

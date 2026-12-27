"""The command line for people: help, a file by its path, no traces of commands that only read (#613)."""

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, List

import pytest

from agent_framework import cli
from agent_framework.interfaces.command_help import COMMAND_HELP, PARAM_HELP, SECTIONS
from agent_framework.interfaces.commands import COMMANDS
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR
from agent_framework.workflow_guide import guide

SUMMARY = "single_task_summary.json"


@pytest.fixture(autouse=True)
def nowhere(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty folder without a project, and an empty home folder."""
    (tmp_path / "home").mkdir()
    (tmp_path / "here").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path / "here")
    return tmp_path


def _run(capsys: Any, *args: str) -> Any:
    """Exit code, stdout and stderr of a command."""
    code: Any = 0
    try:
        cli.main(list(args))
    except SystemExit as e:
        code = e.code or 0
    return (code, *capsys.readouterr())


def test_every_command_and_argument_has_a_help_for_users() -> None:
    names = [command.name for command in COMMANDS]
    assert set(names) == set(COMMAND_HELP)
    used = set()
    for command in COMMANDS:
        for param in command.params:
            own = f"{command.name}.{param.name}"
            assert own in PARAM_HELP or param.name in PARAM_HELP, own
            used.add(own if own in PARAM_HELP else param.name)
    assert used == set(PARAM_HELP)
    for text in [*COMMAND_HELP.values(), *PARAM_HELP.values()]:
        assert not re.search(r"/api/|\b(GET|POST|PUT|DELETE|Raises)\b|``", text), text


def test_the_overview_has_every_command_once(capsys: Any) -> None:
    listed = [name for _, names in SECTIONS for name in names]
    [commands] = [
        a.choices for a in cli.build_parser()._actions if a.dest == "command" and a.choices
    ]
    assert sorted(listed) == sorted(commands)
    code, out, _ = _run(capsys, "--help")
    assert code == 0 and "Run workflows:" in out and "  run " in out
    _, out, _ = _run(capsys, "runs", "start", "--help")
    out = out[out.index("positional arguments:") :]
    assert out.index("--dry-run") < out.index("project options:") < out.index("--base-url")


@pytest.mark.parametrize(
    "args, said",
    [
        (["workflow", "list"], "did you mean workflows"),
        (["runs", "strat"], "did you mean start"),
        (["xyz"], "see agent-framework --help"),
    ],
)
def test_a_mistyped_command_names_the_closest(capsys: Any, args: List[str], said: str) -> None:
    code, _, err = _run(capsys, *args)
    assert code == 2 and said in err and "choose from" not in err


@pytest.mark.parametrize(
    "args",
    [
        ["workflows", "list"],
        ["workflows", "get", "prebuilt:workflow_builder.json"],
        ["workflows", "validate", str(EXAMPLES_DIR / SUMMARY)],
        ["runs", "list"],
        ["escalations", "list"],
        ["schedules", "list"],
        ["settings", "get"],
        ["analytics"],
        ["logs"],
        ["tools"],
    ],
)
def test_reading_leaves_no_trace(nowhere: Path, capsys: Any, args: List[str]) -> None:
    (nowhere / "home").chmod(0o555)
    code, out, err = _run(capsys, *args)
    assert (code, err) == (0, "") and out
    assert [p for p in nowhere.rglob("*") if p.is_file()] == []


def test_a_file_runs_by_its_path_without_a_project(nowhere: Path, capsys: Any) -> None:
    shutil.copy(EXAMPLES_DIR / SUMMARY, "flow.json")
    given = json.dumps({"text": "Some text to summarize.", "max_points": 2})
    code, out, err = _run(
        capsys, "run", "./flow.json", "--input", given, "--dry-run", "--output-only"
    )
    assert code == 0 and "headline" in json.loads(out)
    assert "Using the project in" in err and ".agent-framework" in err
    path = str(Path("flow.json").resolve())
    code, out, err = _run(capsys, "run", path, "--input", given, "--dry-run")
    assert code == 0 and "status: succeeded" in out and "Using the project" not in err
    _, out, _ = _run(capsys, "runs", "list", "--json")
    assert len(json.loads(out)["runs"]) == 2

    code, _, err = _run(capsys, "run", "./flow.json", "--input", given)
    assert code == 4 and "No model configured" in err
    code, _, err = _run(capsys, "run", "nope.json")
    assert (code, err) == (3, "error: no such file: nope.json\n")
    Path("list.json").write_text("[]")
    assert _run(capsys, "run", "list.json")[0] == 6
    code, _, err = _run(capsys, "run", "flow.json", "--server", "http://127.0.0.1:9")
    assert code == 2 and "leave out --server" in err


def test_a_file_finds_its_schemas_and_prompts(capsys: Any) -> None:
    Path("schemas").mkdir()
    Path("prompts/read").mkdir(parents=True)
    Path("schemas/in.json").write_text(json.dumps({"type": "object", "required": ["message"]}))
    Path("prompts/read/system.md").write_text("Read it.")
    workflow = guide()["example"]
    workflow["workflow_input"]["schema"] = {"source_type": "file", "file_path": "in.json"}
    workflow["nodes"][0]["agent_component"]["system_prompt"] = {
        "source_type": "file",
        "file_path": "read/system.md",
    }
    Path("flow.json").write_text(json.dumps(workflow))
    given = json.dumps(workflow["workflow_input"]["examples"][0])
    options = ["--input", given, "--dry-run", "--schemas", "schemas", "--prompts", "prompts"]
    code, out, err = _run(capsys, "run", "flow.json", *options)
    assert code == 0, err + out


def test_init_starts_a_project_whose_dry_run_succeeds(nowhere: Path, capsys: Any) -> None:
    code, out, _ = _run(capsys, "init", "demo")
    assert code == 0 and "cd demo\n" in out
    command = next(line for line in out.splitlines() if "--dry-run" in line).split()
    assert _run(capsys, "init", "demo")[0] == 2  # nothing is overwritten

    os.chdir("demo")
    code, out, err = _run(capsys, *command[1:])
    assert (code, err) == (0, "") and "status: succeeded" in out
    assert not list((nowhere / "home").iterdir())
    os.chdir("..")
    for wrong in (["--model", "m"], ["--base-url", "notaurl"]):
        assert _run(capsys, "init", "wrong", *wrong)[0] == 2
        assert not Path("wrong").exists()
    Path("file").touch()
    code, _, err = _run(capsys, "init", "file")
    assert code == 2 and "can't create the project in file" in err
    _run(capsys, "init", "other", "--base-url", "http://llm/v1", "--model", "m")
    settings = json.loads(Path("other/studio.json").read_text())
    assert (settings["base_url"], settings["model"]) == ("http://llm/v1", "m")


def test_mcp_refuses_options_that_offer_nothing(capsys: Any) -> None:
    for args, said in (
        (["--tools", ","], "name at least one of run, author, improve"),
        (["--tools", "runs"], "runs is none of"),
        (["--read-only", "--workflow-tool", "x.json"], "leave out --workflow-tool"),
    ):
        code, _, err = _run(capsys, "mcp", *args)
        assert code == 2 and said in err


def test_saving_settings_says_that_the_key_waits(capsys: Any, monkeypatch: Any) -> None:
    from agent_framework.application.models import SettingsView
    from agent_framework.application.project_settings import StudioSettings
    from agent_framework.interfaces.client import HttpClient

    asked = []

    def send(self: Any, call: Any) -> Any:
        asked.append(call.params)
        settings = StudioSettings(base_url="http://new/v1")
        return SettingsView.model_construct(settings=settings, api_key_withheld=len(asked) == 1)

    monkeypatch.setattr(HttpClient, "send", send)
    args = ["settings", "set", '{"base_url": "http://new/v1"}', "--server", "http://localhost:1"]
    _, _, err = _run(capsys, *args)
    assert "http://new/v1 doesn't get the API key yet" in err
    _, _, err = _run(capsys, *args, "--send-key")
    assert err == "" and [q["send_key"] for q in asked] == [None, "1"]

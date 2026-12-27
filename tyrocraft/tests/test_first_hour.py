"""What a new user meets first: the quick start, and commands that tell the truth."""

import asyncio
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import httpx
import openai
import pytest

from tyrocraft import cli
from tyrocraft.application.errors import Unavailable
from tyrocraft.core import WorkflowEngine
from tyrocraft.core.model_registry import ModelRegistry
from tyrocraft.dry_run import DryRunClient
from tyrocraft.interfaces.client import AsyncHttpClient, HttpClient
from tyrocraft.tests.test_example_workflows import EXAMPLES_DIR

ROOT = Path(__file__).resolve().parents[2]
SUMMARY = "single_task_summary.json"


def _cli(*args: str) -> int:
    """The exit code of a command."""
    try:
        cli.main(list(args))
    except SystemExit as e:
        return int(e.code or 0)
    return 0


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A directory with a workflow and no settings: the home project keeps assets in the store."""
    home = tmp_path / "home"
    (work := tmp_path / "work").mkdir()
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(work)
    shutil.copy(EXAMPLES_DIR / SUMMARY, work / "flow.json")
    definition = json.loads((work / "flow.json").read_text())
    (work / "input.json").write_text(json.dumps(definition["workflow_input"]["examples"][0]))
    return work


def test_the_quick_start_of_the_readme_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    section = (ROOT / "README.md").read_text().split("## Quick Start")[1]
    code = re.search(r"```python\n(.*?)```", section, re.S)
    assert code
    monkeypatch.chdir(tmp_path)  # as after `pip install`: without the repository's files
    monkeypatch.setattr(openai, "OpenAI", lambda **options: DryRunClient())
    exec(code.group(1), {})  # noqa: S102 - the README's own code
    assert isinstance(json.loads(capsys.readouterr().out), dict)


def _registry(path: Path) -> str:
    with ModelRegistry(db_path=str(path)):
        return str(path)


def _run_with(registry: str, default_model: Any) -> Any:
    asked: List[Any] = []
    answer = DryRunClient().chat.completions.create

    def create(**request: Any) -> Any:
        asked.append(request.get("model"))
        return answer(**request)

    client: Any = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    engine = WorkflowEngine(client, default_model=default_model, model_registry_path=registry)
    definition = json.loads((EXAMPLES_DIR / SUMMARY).read_text())
    return engine.execute(definition, definition["workflow_input"]["examples"][0]), asked


def test_an_empty_registry_leaves_the_default_model(tmp_path: Path) -> None:
    result, asked = _run_with(_registry(tmp_path / "r.db"), "mine")
    assert result.success, result.error
    assert asked == ["mine"]

    result, asked = _run_with(_registry(tmp_path / "r2.db"), None)
    assert not result.success and "No suitable model" in result.error and not asked


def test_a_node_without_requirements_takes_the_default_else_the_registrys_first(
    tmp_path: Path,
) -> None:
    file = _registry(tmp_path / "r.db")
    with ModelRegistry(db_path=file) as registry:
        for name, score in (("weak", 0.6), ("strong", 0.95)):
            scores = dict.fromkeys(("reasoning", "json_output", "instruction_following"), score)
            empty: Any = dict.fromkeys(
                ("basic_info", "performance_characteristics", "constraints"), {}
            )
            registry.add_model(
                {"model_id": name, "capability_scores": scores, "domain_tags": [], **empty}
            )
    for default, expected in (("mine", "mine"), (None, "weak")):
        result, asked = _run_with(file, default)
        assert result.success, result.error
        assert asked == [expected]


def test_a_directory_given_is_used(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = ("runs", "start", "flow.json", "--input", "input.json", "--dry-run", "--workflows", ".")
    assert _cli(*run) == 0
    out = capsys.readouterr().out
    assert "status: succeeded" in out and "output:\n{" in out and "headline" in out

    assert _cli(*run, "--assets", "store") == 2
    assert "'store' doesn't use the workflows given" in capsys.readouterr().err

    assert _cli("workflows", "save", "mine.json", "flow.json", "--workflows", ".") == 0
    assert (project / "mine.json").is_file()


def test_output_only_prints_the_output(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    run = ("runs", "start", "flow.json", "--dry-run", "--workflows", ".", "--output-only")
    assert _cli(*run, "--input", "input.json") == 0
    assert set(json.loads(capsys.readouterr().out)) >= {"headline"}


def test_validate_says_what_is_wrong(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _cli("workflows", "validate", "flow.json") == 0
    assert capsys.readouterr().out == "valid\n"
    (project / "bad.json").write_text('{"workflow_id": "bad"}')
    assert _cli("workflows", "validate", "bad.json") == 6
    *lines, skipped = capsys.readouterr().out.splitlines()
    assert skipped.startswith("not checked yet: ")
    assert len(lines) > 1 and all("is a required property" in line for line in lines)
    assert _cli("workflows", "validate", "bad.json", "--json") == 6
    assert json.loads(capsys.readouterr().out)["valid"] is False


def test_tools_of_a_server_that_cannot_start(project: Path) -> None:
    servers = {"mcpServers": {"broken": {"command": "no-such-command"}}}
    (project / "mcp.json").write_text(json.dumps(servers))
    assert _cli("tools", "--mcp", "mcp.json") == 4


def test_an_unreachable_studio_is_one_line(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _cli("runs", "list", "--server", "http://127.0.0.1:1") == 4
    err = capsys.readouterr().err
    assert "No Studio answers at http://127.0.0.1:1" in err and len(err.splitlines()) == 1


@pytest.mark.parametrize(
    "error, starts, lists",
    [
        (httpx.ConnectError("refused"), "No Studio answers", "No Studio answers"),
        (httpx.ReadTimeout("slow"), "may have been carried out", "didn't answer"),
    ],
)
def test_both_clients_say_whether_a_request_may_have_been_carried_out(
    error: httpx.TransportError, starts: str, lists: str
) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise error

    transport = httpx.MockTransport(fail)
    client = HttpClient(http=httpx.Client(base_url="http://studio", transport=transport))
    with pytest.raises(Unavailable, match=starts):
        client.start_run("flow.json", {})
    with pytest.raises(Unavailable, match=lists) as listed:
        client.list_runs()
    assert "carried out" not in str(listed.value)

    async def start() -> None:
        http = httpx.AsyncClient(base_url="http://studio", transport=transport)
        async with AsyncHttpClient(http=http) as asynchronous:
            await asynchronous.start_run("flow.json", {})

    with pytest.raises(Unavailable, match=starts):
        asyncio.run(start())

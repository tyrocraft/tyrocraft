"""Tests for the agent framework's MCP server (agent_framework.mcp_server, #211)."""

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional
from unittest.mock import Mock

import pytest

pytest.importorskip("mcp")

from mcp import Client  # noqa: E402

from agent_framework import cli  # noqa: E402
from agent_framework.core import WorkflowValidator  # noqa: E402
from agent_framework.dry_run import DryRunClient  # noqa: E402
from agent_framework.mcp_server import build_server  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402

SUMMARY = "single_task_summary.json"
APPROVAL = "reply_approval.json"


class _RealClient:
    """Answers task nodes with minimal valid outputs, as a real (not dry-run) client."""

    def __init__(self) -> None:
        self.chat = DryRunClient().chat


def _example(file: str) -> Dict[str, Any]:
    definition = json.loads((EXAMPLES_DIR / file).read_text())
    return dict(definition["workflow_input"]["examples"][0])


@pytest.fixture
def workflows(tmp_path: Path) -> Path:
    directory = tmp_path / "workflows"
    directory.mkdir()
    for file in (SUMMARY, APPROVAL):
        shutil.copy(EXAMPLES_DIR / file, directory / file)
    return directory


def _session(
    tmp_path: Path,
    workflows: Path,
    scenario: Callable[[Client], Awaitable[None]],
    **app_options: Any,
) -> None:
    """Run ``scenario`` against the server over an in-process MCP client."""
    app = create_app(
        tmp_path / "runs.json", workflows, schedule_interval_seconds=None, **app_options
    )

    async def main() -> None:
        async with Client(build_server(app)) as client:
            await scenario(client)

    asyncio.run(main())


async def _call(client: Client, tool: str, **arguments: Any) -> Any:
    result = await client.call_tool(tool, arguments)
    assert not result.is_error, result.content[0].text  # type: ignore[union-attr]
    structured = result.structured_content or {}
    return structured.get("result", structured)


async def _error(client: Client, tool: str, **arguments: Any) -> str:
    result = await client.call_tool(tool, arguments)
    assert result.is_error, result.structured_content
    return str(result.content[0].text)  # type: ignore[union-attr]


async def _status(
    client: Client, run_id: str, until: Callable[[Dict[str, Any]], bool], timeout: float = 30
) -> Dict[str, Any]:
    """The run's status once ``until`` holds."""
    deadline = asyncio.get_running_loop().time() + timeout
    while not until(status := await _call(client, "get_execution_status", run_id=run_id)):
        assert asyncio.get_running_loop().time() < deadline, f"timed out: {status}"
        await asyncio.sleep(0.05)
    return status  # type: ignore[no-any-return]


def _done(status: Dict[str, Any]) -> bool:
    build: Optional[Dict[str, Any]] = status["build"]
    return status["status"] not in ("running", "suspended") and (
        build is None or build["status"] not in ("waiting", "building")
    )


def test_offers_the_workflow_tools(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools == {
            "get_workflows",
            "get_workflow_definition",
            "validate_workflow",
            "save_workflow",
            "build_workflow",
            "execute_workflow",
            "get_execution_status",
            "cancel_execution",
        }

    _session(tmp_path, workflows, scenario)


def test_lists_stored_and_prebuilt_workflows(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        listing = await _call(client, "get_workflows")
        by_file = {w["file"]: w for w in listing["workflows"]}
        assert by_file[SUMMARY]["workflow_id"] == "single_task_summary"
        assert by_file[SUMMARY]["valid"] and not by_file[SUMMARY]["prebuilt"]
        assert by_file["prebuilt:workflow_builder.json"]["prebuilt"]

    _session(tmp_path, workflows, scenario)


def test_gets_a_definition_or_its_input_or_output_schema(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        full = await _call(client, "get_workflow_definition", file=SUMMARY)
        assert full["definition"]["workflow_id"] == "single_task_summary"
        assert full["valid"] and full["errors"] == []

        given = await _call(client, "get_workflow_definition", file=SUMMARY, type="input")
        assert given["schema"]["type"] == "object" and "$ref" not in json.dumps(given["schema"])
        assert given["example"] == _example(SUMMARY)

        output = await _call(client, "get_workflow_definition", file=SUMMARY, type="output")
        assert output["schema"]["type"] == "object"

        assert "No workflow file" in await _error(client, "get_workflow_definition", file="no")

    _session(tmp_path, workflows, scenario)


def test_validates_a_definition_with_its_plan(tmp_path: Path, workflows: Path) -> None:
    definition = json.loads((workflows / SUMMARY).read_text())

    async def scenario(client: Client) -> None:
        valid = await _call(client, "validate_workflow", workflow=definition)
        assert valid["valid"] and valid["errors"] == [] and valid["plan"]

        invalid = await _call(client, "validate_workflow", workflow={"workflow_id": "x"})
        assert not invalid["valid"] and invalid["errors"] and invalid["plan"] is None

    _session(tmp_path, workflows, scenario)


def test_saves_only_valid_new_workflows(tmp_path: Path, workflows: Path) -> None:
    definition = json.loads((workflows / SUMMARY).read_text())
    definition["workflow_id"] = "my_summary"

    async def scenario(client: Client) -> None:
        saved = await _call(client, "save_workflow", file="mine/summary.json", workflow=definition)
        assert saved["file"] == "mine/summary.json" and saved["valid"]
        files = [w["file"] for w in (await _call(client, "get_workflows"))["workflows"]]
        assert "mine/summary.json" in files

        assert "already exists" in await _error(
            client, "save_workflow", file="mine/summary.json", workflow=definition
        )
        assert "Only a valid workflow" in await _error(
            client, "save_workflow", file="broken.json", workflow={"workflow_id": "x"}
        )

    _session(tmp_path, workflows, scenario)
    assert json.loads((workflows / "mine" / "summary.json").read_text()) == definition


def test_executes_in_the_background_and_reports_the_outcome(
    tmp_path: Path, workflows: Path
) -> None:
    async def scenario(client: Client) -> None:
        started = await _call(
            client, "execute_workflow", file=SUMMARY, workflow_input=_example(SUMMARY), dry_run=True
        )
        status = await _status(client, started["run_id"], _done)

        assert status["status"] == "succeeded", status["error"]
        assert status["workflow_id"] == "single_task_summary"
        assert status["workflow_file"] == SUMMARY
        assert set(status["output"]) == {"headline", "key_points"}
        assert status["nodes"] and all(n["status"] == "succeeded" for n in status["nodes"])
        assert status["escalations"] == [] and status["build"] is None

    _session(tmp_path, workflows, scenario)


def test_refuses_runs_that_cannot_start(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        no_model = await _error(
            client, "execute_workflow", file=SUMMARY, workflow_input=_example(SUMMARY)
        )
        assert "No model configured" in no_model

        bad_input = await _error(
            client, "execute_workflow", file=SUMMARY, workflow_input={}, dry_run=True
        )
        assert "The run can't start" in bad_input and "text" in bad_input

        assert "No run" in await _error(client, "get_execution_status", run_id="nope")

    _session(tmp_path, workflows, scenario)


def test_a_run_waiting_for_a_person_can_be_cancelled(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        started = await _call(
            client, "execute_workflow", file=APPROVAL, workflow_input=_example(APPROVAL)
        )
        run_id = started["run_id"]
        waiting = await _status(client, run_id, lambda s: bool(s["escalations"]))
        assert waiting["escalations"][0]["status"] == "open"

        cancelled = await _call(client, "cancel_execution", run_id=run_id)
        assert cancelled["run_id"] == run_id and cancelled["escalations_cancelled"] == 1
        assert (await _status(client, run_id, _done))["status"] == "cancelled"
        assert "nothing to cancel" in await _error(client, "cancel_execution", run_id=run_id)

    _session(tmp_path, workflows, scenario, llm_client=_RealClient(), default_model="m")


def test_builds_a_workflow_from_a_task_description(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        started = await _call(
            client,
            "build_workflow",
            task_name="Summarize tickets",
            task_description="Summarize a support ticket in three sentences.",
            clarifications=[{"question": "Who reads it?", "answer": "The team lead"}],
            dry_run=True,
        )
        status = await _status(client, started["run_id"], _done)

        assert status["workflow_id"] == "workflow_builder" and status["output"] is None
        build = status["build"]
        assert build["status"] == "succeeded", build["error"]
        assert build["validation"]["is_valid"]
        assert WorkflowValidator().validate(build["workflow_definition"])[0]

    _session(tmp_path, workflows, scenario)


def test_a_build_without_a_model_is_refused(tmp_path: Path, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        error = await _error(
            client,
            "build_workflow",
            task_name="Summarize tickets",
            task_description="Summarize a support ticket in three sentences.",
        )
        assert "No model configured" in error

    _session(tmp_path, workflows, scenario)


@pytest.mark.parametrize(
    "flags, transport, options",
    [
        ([], "stdio", {}),
        (["--http", "--port", "9000"], "streamable-http", {"host": "127.0.0.1", "port": 9000}),
    ],
)
def test_cli_serves_the_studio_settings_over_a_transport(
    tmp_path: Path,
    workflows: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list,
    transport: str,
    options: Dict[str, Any],
) -> None:
    create_app_spy = Mock(wraps=create_app)
    run = Mock()
    monkeypatch.setattr("agent_framework.studio.create_app", create_app_spy)
    monkeypatch.setattr("mcp.server.mcpserver.MCPServer.run", run)
    store = tmp_path / "runs.json"

    cli.main(["mcp", "--store", str(store), "--workflows", str(workflows), *flags])

    assert create_app_spy.call_args.args[:2] == (str(store), workflows)
    # The studio, if running, schedules: the MCP server never does
    assert create_app_spy.call_args.kwargs["schedule_interval_seconds"] is None
    run.assert_called_once_with(transport, **options)

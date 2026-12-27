"""Tests for the agent framework's MCP server (agent_framework.mcp_server, #211, #232).

Every tool test runs against both clients: ``AsyncLocalClient`` and ``AsyncHttpClient``.
"""

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("mcp")

import httpx  # noqa: E402
from mcp import Client  # noqa: E402

from agent_framework import cli  # noqa: E402
from agent_framework.application.context import AppContext  # noqa: E402
from agent_framework.application.errors import Invalid  # noqa: E402
from agent_framework.core import WorkflowValidator  # noqa: E402
from agent_framework.core.nosql_engine import open_store  # noqa: E402
from agent_framework.core.recommendations import refresh_recommendations  # noqa: E402
from agent_framework.interfaces.client import AsyncHttpClient, AsyncLocalClient  # noqa: E402
from agent_framework.mcp_server import build_server, tool_error  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.test_analytics import Recorder, _task  # noqa: E402
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402
from agent_framework.tests.test_human_in_the_loop import SchemaClient  # noqa: E402

SUMMARY = "single_task_summary.json"
APPROVAL = "reply_approval.json"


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


Session = Callable[..., None]


@pytest.fixture(params=["local", "http"])
def session(request: pytest.FixtureRequest, tmp_path: Path, workflows: Path) -> Session:
    """Runs a scenario against the server over an in-process MCP client, on either client."""

    def run(scenario: Callable[[Client], Awaitable[None]], **options: Any) -> None:
        store = tmp_path / "runs.json"
        if request.param == "local":
            ctx = AppContext.from_settings(store, workflows, **options)
            client: Any = AsyncLocalClient(ctx)
        else:
            app = create_app(store, workflows, schedule_interval_seconds=None, **options)
            ctx = app.state.ctx
            transport = httpx.ASGITransport(app=app)
            client = AsyncHttpClient(
                http=httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1")
            )

        async def main() -> None:
            async with client, Client(build_server(client)) as mcp:
                await scenario(mcp)

        try:
            asyncio.run(main())
        finally:
            ctx.close()  # the transport runs no lifespan, which would

    return run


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
    client: Client, run_id: str, until: Callable[[Dict[str, Any]], bool]
) -> Dict[str, Any]:
    """The run's status once ``until`` holds (within 30 s)."""
    async with asyncio.timeout(30):
        while True:  # polls through the MCP tool, so no event to wait for
            status = await _call(client, "get_execution_status", run_id=run_id)
            if until(status):
                return status  # type: ignore[no-any-return]
            await asyncio.sleep(0.05)


def _done(status: Dict[str, Any]) -> bool:
    build: Optional[Dict[str, Any]] = status["build"]
    return status["status"] not in ("running", "suspended") and (
        build is None or build["status"] not in ("waiting", "building")
    )


def test_every_tool_says_what_it_does_to_the_project() -> None:
    tools = asyncio.run(build_server(Mock()).list_tools())
    kinds: Dict[str, set] = {"reads": set(), "adds": set(), "acts": set()}
    for tool in tools:
        hints = tool.annotations
        assert tool.title and hints and hints.read_only_hint is not None, tool.name
        assert hints.open_world_hint is not None, tool.name
        # Explicit: without the hint a tool that writes counts as destructive
        assert hints.read_only_hint or hints.destructive_hint is not None, tool.name
        kind = "reads" if hints.read_only_hint else "acts" if hints.destructive_hint else "adds"
        kinds[kind].add(tool.name)
    assert all(name.startswith("get_") or name == "validate_workflow" for name in kinds["reads"])
    assert kinds["acts"] == {"execute_workflow", "resume_execution", "cancel_execution"}


@pytest.mark.parametrize(
    "tool, arguments, error",
    [
        ("get_runs", {"workflowid": "nope"}, "no argument 'workflowid'; it takes: workflow_id"),
        ("get_runs", {"status": "bogus"}, "'queued', 'running'"),
        ("get_runs", {"limit": -1}, "greater than or equal to 1"),
        ("get_runs", {"workflow_id": "nope"}, "No workflow has the ID 'nope'; did you mean"),
        (
            "get_workflow_analytics",
            {"workflow_id": "reply_aproval"},
            "did you mean: reply_approval",
        ),
        (
            "execute_workflow",
            {"file": "reply_aproval.json", "workflow_input": {}},
            "did you mean: reply_approval.json",
        ),
        ("get_workflows", {"x": 1}, "it takes: none"),
        ("get_recommendations", {"workflow_id": "nope"}, "No workflow has the ID 'nope'"),
        ("get_lessons", {"workflow_id": "nope"}, "No workflow has the ID 'nope'"),
        ("get_decisions", {"workflow_id": "nope"}, "No workflow has the ID 'nope'"),
    ],
)
def test_wrong_arguments_are_refused_with_the_valid_choices(
    session: Session, tool: str, arguments: Dict[str, Any], error: str
) -> None:
    async def scenario(client: Client) -> None:
        assert error in await _error(client, tool, **arguments)

    session(scenario)


def test_a_misspelled_dry_run_starts_nothing(session: Session) -> None:
    async def scenario(client: Client) -> None:
        arguments = {"file": SUMMARY, "workflow_input": _example(SUMMARY), "dryrun": True}
        assert "no argument 'dryrun'" in await _error(client, "execute_workflow", **arguments)
        assert (await _call(client, "get_runs"))["runs"] == []
        for tool in (await client.list_tools()).tools:
            assert tool.input_schema["additionalProperties"] is False

    session(scenario)


def test_a_dry_run_is_recognisable(session: Session) -> None:
    async def scenario(client: Client) -> None:
        run = await _call(
            client,
            "execute_workflow",
            file=SUMMARY,
            workflow_input=_example(SUMMARY),
            dry_run=True,
        )
        build = await _call(
            client,
            "build_workflow",
            task_name="Summarize tickets",
            task_description="Summarize a support ticket in three sentences.",
            dry_run=True,
        )
        for started in (run, build):
            status = await _status(client, started["run_id"], _done)
            assert status["dry_run"] is True and "dry-run" in status["tags"]
        runs = (await _call(client, "get_runs"))["runs"]
        assert len(runs) >= 2 and all(r["dry_run"] for r in runs if not r.get("parent_run_id"))

    session(scenario)


def test_offers_the_workflow_tools(session: Session, workflows: Path) -> None:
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
            "get_execution_events",
            "resume_execution",
            "cancel_execution",
            "get_runs",
            "get_workflow_analytics",
            "get_recommendations",
            "get_lessons",
            "get_decisions",
            "propose_lesson",
            "propose_recommendation",
            "get_improvement_targets",
            "get_improvement_evidence",
            "record_improvement_review",
            "suggest_lesson_change",  # no tool approves, changes or deletes one: people do
        }

    session(scenario)


def test_runs_analytics_and_recommendations_are_evidence(session: Session, tmp_path: Path) -> None:
    with open_store(str(tmp_path / "runs.json")) as store:
        recorder = Recorder(store)
        for _ in range(10):
            recorder.run([_task(llm_parameters={"model": "m2", "temperature": 0.2})])
        for _ in range(10):
            recorder.run([_task(llm_attempts=2)])
        recorder.run([_task(status="failed", error="Boom")], status="failed", workflow_id="other")
        refresh_recommendations(recorder.status, "flow")

    async def scenario(client: Client) -> None:
        runs = (await _call(client, "get_runs"))["runs"]
        assert len(runs) == 20  # the default limit, of 21
        assert (runs[0]["workflow_id"], runs[0]["status"]) == ("other", "failed")
        assert len((await _call(client, "get_runs", workflow_id="flow", limit=3))["runs"]) == 3
        failed = await _call(client, "get_runs", status="failed")
        assert [run["run_id"] for run in failed["runs"]] == [runs[0]["run_id"]]

        kpis = await _call(client, "get_workflow_analytics", workflow_id="flow")
        assert (kpis["runs"], kpis["nodes"]["a"]["first_pass_rate"]) == (20, 0.5)
        node = await _call(client, "get_workflow_analytics", workflow_id="flow", node_id="a")
        assert (node["executions"], "model" in node["segments"]) == (20, True)
        assert (await _call(client, "get_workflow_analytics", workflow_id="flow", last=5))[
            "runs"
        ] == 5

        every = (await _call(client, "get_recommendations"))["workflows"]
        assert [w["workflow_id"] for w in every] == ["flow"]
        assert every[0]["recommendations"][0]["evidence"]
        one = (await _call(client, "get_recommendations", workflow_id="flow"))["workflows"]
        assert [r["id"] for r in one[0]["recommendations"]] == [
            r["id"] for r in every[0]["recommendations"]
        ]
        assert await _call(client, "get_recommendations", workflow_id="reply_approval") == {
            "workflows": []
        }

    session(scenario)


def test_lessons_are_listed_and_proposed_but_not_used(session: Session) -> None:
    async def scenario(client: Client) -> None:
        run = await _call(
            client,
            "execute_workflow",
            file=SUMMARY,
            workflow_input=_example(SUMMARY),
            dry_run=True,
        )
        status = await _status(client, run["run_id"], _done)
        node = next(n["node_id"] for n in status["nodes"] if n["node_type"] == "task")
        assert await _call(client, "get_lessons") == {"lessons": []}

        proposal = {"run_id": run["run_id"], "node_id": node, "lesson": "Be  brief."}
        proposed = await _call(client, "propose_lesson", **proposal)
        assert (proposed["status"], proposed["pinned"]) == ("proposed", False)
        assert (proposed["lesson"], proposed["proposed_by"]) == ("Be brief.", "mcp")
        assert proposed["workflow_id"] == status["workflow_id"]
        again = await _call(client, "propose_lesson", **proposal)
        assert (again["lesson_id"], again["count"]) == (proposed["lesson_id"], 1)

        listed = await _call(client, "get_lessons", workflow_id=status["workflow_id"])
        assert [m["lesson_id"] for m in listed["lessons"]] == [proposed["lesson_id"]]
        assert await _call(client, "get_lessons", status="active") == {"lessons": []}
        assert await _call(client, "get_lessons", workflow_id="reply_approval") == {"lessons": []}

        suggested = await _call(
            client,
            "suggest_lesson_change",
            lesson_id=proposed["lesson_id"],
            action="approve",
            reason="It holds for any input",
            text="Answer briefly.",
        )
        assert (suggested["status"], suggested["suggestion"]["status"]) == ("proposed", "open")
        assert suggested["suggestion"]["proposed_by"] == "mcp"
        error = await _error(
            client,
            "suggest_lesson_change",
            lesson_id=proposed["lesson_id"],
            action="reject",
            reason="No",
        )
        assert "Another suggestion" in error

        for wrong, message in (
            ({"run_id": "nope"}, "No run 'nope'"),
            ({"node_id": "nope"}, "No task node 'nope' ran"),
            ({"lesson": " "}, "1 to 1000 characters"),
            ({"lesson": "x" * 1001}, "1 to 1000 characters"),
        ):
            assert message in await _error(client, "propose_lesson", **{**proposal, **wrong})

    session(scenario)


def test_lists_stored_and_prebuilt_workflows(session: Session, workflows: Path) -> None:
    async def scenario(client: Client) -> None:
        listing = await _call(client, "get_workflows")
        by_file = {w["file"]: w for w in listing["workflows"]}
        assert by_file[SUMMARY]["workflow_id"] == "single_task_summary"
        assert by_file[SUMMARY]["valid"] and not by_file[SUMMARY]["prebuilt"]
        assert by_file["prebuilt:workflow_builder.json"]["prebuilt"]

    session(scenario)


def test_gets_a_definition_or_its_input_or_output_schema(session: Session) -> None:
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

    session(scenario)


def test_validates_a_definition_with_its_plan(session: Session, workflows: Path) -> None:
    definition = json.loads((workflows / SUMMARY).read_text())

    async def scenario(client: Client) -> None:
        valid = await _call(client, "validate_workflow", workflow=definition)
        assert valid["valid"] and valid["errors"] == [] and valid["plan"]

        invalid = await _call(client, "validate_workflow", workflow={"workflow_id": "x"})
        assert not invalid["valid"] and invalid["errors"] and invalid["plan"] is None

    session(scenario)


def test_saves_only_valid_new_workflows(session: Session, workflows: Path) -> None:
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

    session(scenario)
    assert json.loads((workflows / "mine" / "summary.json").read_text()) == definition


def test_executes_in_the_background_and_reports_the_outcome(session: Session) -> None:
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

    session(scenario)


def test_refuses_runs_that_cannot_start(session: Session) -> None:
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

    session(scenario)


def test_a_run_waiting_for_a_person_can_be_cancelled(session: Session) -> None:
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

        logged = await _call(client, "get_execution_events", run_id=run_id)
        assert logged["finished"] is True
        requested = [e for e in logged["events"] if e.get("event") == "cancel_requested"]
        assert [e["cancelled_by"] for e in requested] == ["mcp"]
        newer = await _call(
            client, "get_execution_events", run_id=run_id, after=requested[0]["seq"]
        )
        assert newer["events"] == logged["events"][logged["events"].index(requested[0]) + 1 :]
        assert "No run" in await _error(client, "get_execution_events", run_id="nope")

    session(scenario, llm_client=SchemaClient(), default_model="m")


def test_builds_a_workflow_from_a_task_description(session: Session) -> None:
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

    session(scenario)


def test_a_build_without_a_model_is_refused(session: Session) -> None:
    async def scenario(client: Client) -> None:
        error = await _error(
            client,
            "build_workflow",
            task_name="Summarize tickets",
            task_description="Summarize a support ticket in three sentences.",
        )
        assert "No model configured" in error

    session(scenario)


@pytest.mark.parametrize(
    "flags, target, options",
    [
        ([], "mcp.server.mcpserver.MCPServer.run_stdio_async", ()),
        (
            ["--http", "--port", "9000"],
            "agent_framework.cli._serve_http",
            ("127.0.0.1", 9000, [], None),
        ),
    ],
)
def test_cli_serves_the_studio_settings_over_a_transport(
    tmp_path: Path,
    workflows: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: list,
    target: str,
    options: tuple,
) -> None:
    from_settings = Mock(wraps=AppContext.from_settings)
    run = AsyncMock()
    monkeypatch.setattr(AppContext, "from_settings", from_settings)
    monkeypatch.setattr(target, run)
    store = tmp_path / "runs.json"

    cli.main(["mcp", "--store", str(store), "--workflows", str(workflows), *flags])

    # In-process: a LocalClient on the studio options, no app (and so no scheduler)
    assert from_settings.call_args.args[:2] == (str(store), workflows)
    run.assert_awaited_once()
    assert run.await_args.args[1:] == options


def test_cli_calls_a_running_studio_with_server(monkeypatch: pytest.MonkeyPatch) -> None:
    served = []

    async def serve(server: Any) -> None:
        served.append(server)

    monkeypatch.setattr("mcp.server.mcpserver.MCPServer.run_stdio_async", serve)
    from_settings = Mock()
    monkeypatch.setattr(AppContext, "from_settings", from_settings)
    clients = []
    monkeypatch.setattr(
        "agent_framework.mcp_server.build_server",
        lambda client: clients.append(client) or build_server(client),
    )

    cli.main(["mcp", "--server", "http://127.0.0.1:8765"])

    assert served and not from_settings.called
    assert isinstance(clients[0], AsyncHttpClient)
    assert str(clients[0].http.base_url) == "http://127.0.0.1:8765"


def test_tool_error_joins_the_individual_errors() -> None:
    assert str(tool_error(Invalid("Bad", ["a", "b"]))) == "Bad: a; b"
    assert str(tool_error(Invalid("Bad", {"port": "too big"}))) == "Bad: port: too big"
    assert str(tool_error(Invalid("Bad"))) == "Bad"

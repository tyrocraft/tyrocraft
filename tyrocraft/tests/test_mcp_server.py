"""Tests for Tyrocraft's MCP server (tyrocraft.mcp_server, #211, #232).

Every tool test runs against both clients: ``AsyncLocalClient`` and ``AsyncHttpClient``.
"""

import asyncio
import json
import re
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Dict, List, Optional
from unittest.mock import AsyncMock, Mock

import pytest

pytest.importorskip("mcp")

import httpx  # noqa: E402
from mcp import Client  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import (
    __version__,  # noqa: E402
    cli,  # noqa: E402
)
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Invalid  # noqa: E402
from tyrocraft.core import WorkflowValidator  # noqa: E402
from tyrocraft.core.nosql_engine import open_store  # noqa: E402
from tyrocraft.core.recommendations import refresh_recommendations  # noqa: E402
from tyrocraft.interfaces.client import AsyncHttpClient, AsyncLocalClient  # noqa: E402
from tyrocraft.mcp_server import (  # noqa: E402
    _at,
    _limited,
    _page,
    _question,
    _shown_nodes,
    build_server,
    tool_error,
)
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_analytics import Recorder, _task  # noqa: E402
from tyrocraft.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402
from tyrocraft.tests.test_human_in_the_loop import SchemaClient  # noqa: E402
from tyrocraft.workflow_guide import TOPICS, guide  # noqa: E402

PACKAGE = Path(__file__).parents[1]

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
        directory = None if options.pop("no_directory", False) else workflows
        if request.param == "local":
            ctx = AppContext.from_settings(store, directory, **options)
            client: Any = AsyncLocalClient(ctx)
        else:
            app = create_app(store, directory, schedule_interval_seconds=None, **options)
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
        ("get_workflows", {"x": 1}, "it takes: search, prebuilt, offset"),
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
            "dry_run_workflow",
            "get_workflow_guide",
            "get_available_tools",
            "get_available_models",
            "build_workflow",
            "execute_workflow",
            "get_execution_status",
            "get_node_execution",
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
            "propose_lesson_change",  # no tool approves, changes or deletes one: people do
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


def test_whether_lessons_help_is_the_same_in_every_interface(
    session: Session, tmp_path: Path, workflows: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The answer of a workflow and of a node, by the project's thresholds."""
    store_path = tmp_path / "runs.json"
    with open_store(str(store_path)) as store:
        recorder = Recorder(store)
        for group, valid, invalid in (("lessons", 36, 4), ("control", 13, 7)):
            for attempts in [1] * valid + [2] * invalid:
                recorder.run([_task(memory={"used": 1, "group": group}, llm_attempts=attempts)])
    settings = tmp_path / "studio.json"
    settings.write_text(json.dumps({"recommendation_certainty": 99}))
    answers: List[Dict[str, Any]] = []

    async def scenario(client: Client) -> None:
        for node in ({}, {"node_id": "a"}):
            found = await _call(client, "get_workflow_analytics", workflow_id="flow", **node)
            answers.append(found["lessons"])

    session(scenario, settings_path=settings)
    with TestClient(create_app(store_path, workflows, settings_path=settings)) as http:
        for path in ("history", "nodes/a"):
            found = http.get(f"/api/analytics/workflows/flow/{path}").json()
            answers.append(found["lessons"])
    for node in ([], ["--node", "a"]):
        with pytest.raises(SystemExit):
            project = ["--store", str(store_path), "--settings", str(settings)]
            cli.main(["analytics", "flow", *node, *project])
        found = json.loads(capsys.readouterr().out)
        answers.append((found if node else found["history"])["lessons"])

    first = answers[0]
    assert (first["answer"], first["certainty"]) == ("not_enough", 0.99)  # at 95%: help
    assert first["more_executions"] and first["text"]
    assert len(answers) == 6 and all(answer == first for answer in answers)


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

        proposed = await _call(
            client,
            "propose_lesson_change",
            lesson_id=proposed["lesson_id"],
            action="approve",
            reason="It holds for any input",
            text="Answer briefly.",
        )
        assert (proposed["status"], proposed["proposed_change"]["status"]) == ("proposed", "open")
        assert proposed["proposed_change"]["proposed_by"] == "mcp"
        error = await _error(
            client,
            "propose_lesson_change",
            lesson_id=proposed["lesson_id"],
            action="reject",
            reason="No",
        )
        assert "Another change" in error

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

        assert "exists. To replace it" in await _error(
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
            "tyrocraft.cli._serve_http",
            ("127.0.0.1", 9000, [], None),  # and the users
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
    assert run.await_args.args[1:5] == options


def test_cli_calls_a_running_studio_with_server(monkeypatch: pytest.MonkeyPatch) -> None:
    served = []

    async def serve(server: Any) -> None:
        served.append(server)

    monkeypatch.setattr("mcp.server.mcpserver.MCPServer.run_stdio_async", serve)
    from_settings = Mock()
    monkeypatch.setattr(AppContext, "from_settings", from_settings)
    clients = []
    monkeypatch.setattr(
        "tyrocraft.mcp_server.build_server",
        lambda client, studio, offer: clients.append(client) or build_server(client),
    )

    cli.main(["mcp", "--server", "http://127.0.0.1:8765"])

    assert served and not from_settings.called
    assert isinstance(clients[0], AsyncHttpClient)
    assert str(clients[0].http.base_url) == "http://127.0.0.1:8765"


def test_tool_error_joins_the_individual_errors() -> None:
    assert str(tool_error(Invalid("Bad", ["a", "b"]))) == "Bad: a; b"
    assert str(tool_error(Invalid("Bad", {"port": "too big"}))) == "Bad: port: too big"
    assert str(tool_error(Invalid("Bad"))) == "Bad"


# ------------------------------------------------------------ following and understanding runs


def test_a_long_value_is_replaced_by_the_sizes_of_its_parts() -> None:
    value = {"report": {"title": "T", "sections": ["a" * 15_000, "b" * 15_000]}, "n": 1}
    whole = _limited("output", value, None)
    assert whole["output"] is None and whole["output_truncated"]
    assert whole["output_size"] > 30_000 and whole["output_preview"].startswith('{"report"')
    assert set(whole["output_parts"]) == {"report", "n"}
    assert set(_limited("output", value, "report")["output_parts"]) == {
        "report.title",
        "report.sections",
    }
    parts = _limited("output", value, "report.sections")["output_parts"]
    assert _limited("output", value, list(parts)[1])["output"] == "b" * 15_000  # as named there
    long = {"text": "0123456789" * 3_000}
    assert _limited("output", long, "text")["output_truncated"]
    read = "".join(
        _limited("output", long, f"text[{start}:{start + 15_000}]")["output"]
        for start in (0, 15_000)
    )
    assert read == long["text"]
    for wrong in ("nope", "report.sections[9]", "report..x", "n.x"):
        with pytest.raises(ToolError, match="Nothing at"):
            _limited("output", value, wrong)


def test_lists_come_in_pages_that_fit() -> None:
    items = [{"n": n, "text": "x" * 5_000} for n in range(10)]
    seen, offset = [], 0
    while True:
        page = _page("items", items, offset)
        assert len(json.dumps(page)) < 21_000
        seen += page["items"]
        if "next_offset" not in page:
            break
        offset = page["next_offset"]
    assert seen == items
    assert _page("items", items[:2], 0, 1) == {"items": items[:1], "total": 2, "next_offset": 1}
    assert len(_page("items", ["x" * 30_000])["items"]) == 1  # one alone may be longer


def test_workflows_are_found_by_words(session: Session) -> None:
    async def scenario(client: Client) -> None:
        own = await _call(client, "get_workflows", prebuilt=False)
        assert [w["file"] for w in own["workflows"]] == [APPROVAL, SUMMARY]
        found = await _call(client, "get_workflows", search="reply APPROVAL", prebuilt=False)
        assert [w["file"] for w in found["workflows"]] == [APPROVAL]
        whole = await _call(
            client, "get_workflow_definition", file="prebuilt:workflow_builder.json"
        )
        assert whole["definition_truncated"] and whole["definition"] is None
        assert "nodes" in whole["definition_parts"]
        node = await _call(
            client,
            "get_workflow_definition",
            file="prebuilt:workflow_builder.json",
            path="nodes[0].node_id",
        )
        assert isinstance(node["definition"], str)

    session(scenario)


def test_a_waiting_run_says_what_it_asks(session: Session) -> None:
    async def scenario(client: Client) -> None:
        started = await _call(
            client, "execute_workflow", file=APPROVAL, workflow_input=_example(APPROVAL)
        )
        status = await _status(client, started["run_id"], lambda s: bool(s["escalations"]))
        [asked] = status["escalations"]
        assert asked["kind"] == "human_task" and asked["title"]
        assert asked["context"] and asked["context_truncated"] is False
        assert {"approve", "reject"} <= {action["id"] for action in asked["actions"]}
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert not any("escalation" in n or "resolve" in n or "claim" in n for n in names)

    session(scenario, llm_client=SchemaClient(), default_model="m")


def test_where_to_answer_is_said_if_a_studio_is_known() -> None:
    question = _question({"escalation_id": "e1", "actions": []}, "http://127.0.0.1:8765")
    assert question["answer_at"] == "http://127.0.0.1:8765/#/escalations/e1"
    assert _question({"escalation_id": "e1"}, None)["answer_at"] is None


def test_a_failed_node_can_be_looked_into(session: Session) -> None:
    class Wrong:
        """A model that never answers with JSON."""

        def __init__(self) -> None:
            message = SimpleNamespace(content="sorry", tool_calls=None)
            answer = SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)
            create = SimpleNamespace(create=lambda **request: answer)
            self.chat = SimpleNamespace(completions=create)

    async def scenario(client: Client) -> None:
        started = await _call(
            client, "execute_workflow", file=SUMMARY, workflow_input=_example(SUMMARY)
        )
        status = await _status(client, started["run_id"], _done)
        assert status["status"] == "failed"
        [node] = status["nodes"]
        about = {"run_id": started["run_id"], "node_run_id": node["node_run_id"]}
        found = await _call(client, "get_node_execution", **about)
        assert found["status"] == "failed" and found["data"]["input"]
        assert found["llm"]["llm_attempts"] > 1 and found["llm"]["correction_errors"]
        field = next(iter(found["data"]["input"]))
        part = await _call(client, "get_node_execution", path=f"input.{field}", **about)
        assert part["data"] == found["data"]["input"][field]
        wrong = await _error(client, "get_node_execution", run_id="x", node_run_id="y")
        assert "No node execution" in wrong

    session(scenario, llm_client=Wrong(), default_model="m")


def test_executions_of_a_loop_can_be_told_apart_and_are_cut_to_a_number() -> None:
    nodes = [
        {"node_id": "step", "node_run_id": str(n), "status": "succeeded", "loop_iteration": n}
        for n in range(400)
    ]
    nodes[7]["status"] = "failed"
    shown = _shown_nodes(nodes)
    assert (shown[0]["loop_iteration"], len(shown)) == (7, 51)
    assert shown[-1]["loop_iteration"] == 399


def test_one_call_waits_for_the_next_change(session: Session) -> None:
    async def scenario(client: Client) -> None:
        started = await _call(
            client, "execute_workflow", file=APPROVAL, workflow_input=_example(APPROVAL)
        )
        run_id, after, seen = started["run_id"], 0, []
        while "suspended" not in seen:  # comes back when a person is asked, not after the time
            page = await _call(
                client, "get_execution_events", run_id=run_id, after=after, wait_seconds=20
            )
            assert page["events"], "it came back without anything new"
            after = page["next_after"]
            seen.append(page.get("status"))
        began = asyncio.get_running_loop().time()
        idle = await _call(
            client, "get_execution_events", run_id=run_id, after=after, wait_seconds=0.6
        )
        assert idle["next_after"] >= after and not idle["finished"]
        assert idle["events"] or asyncio.get_running_loop().time() - began >= 0.5
        await _call(client, "cancel_execution", run_id=run_id)
        while not page["finished"]:
            page = await _call(
                client, "get_execution_events", run_id=run_id, after=after, wait_seconds=20
            )
            after = page["next_after"]
        few = await _call(client, "get_execution_events", run_id=run_id, limit=2)
        assert len(few["events"]) == 2 and not few["finished"]
        assert "less than or equal to 25" in await _error(
            client, "get_execution_events", run_id=run_id, wait_seconds=60
        )

    session(scenario, llm_client=SchemaClient(), default_model="m")


# ------------------------------------------------------------ writing workflows


def test_the_server_introduces_itself(session: Session) -> None:
    async def scenario(client: Client) -> None:
        assert "get_workflow_guide" in (client.instructions or "")
        assert client.server_info.version == __version__
        for tool in (await client.list_tools()).tools:
            for name, parameter in tool.input_schema.get("properties", {}).items():
                assert parameter.get("description"), f"{tool.name}.{name}"
        resources = {str(r.uri) for r in (await client.list_resources()).resources}
        assert {f"workflow-guide://{topic}" for topic in ("overview", *TOPICS)} == resources
        [page] = (await client.read_resource("workflow-guide://loop")).contents
        assert "Loop Node" in page.text and "max_iterations" in page.text

    session(scenario)


def test_the_guide_has_a_topic_for_every_node_type_and_fits_an_answer(session: Session) -> None:
    enums = json.loads((PACKAGE / "schemas" / "common" / "enums.json").read_text())
    text = json.dumps(enums)

    async def scenario(client: Client) -> None:
        overview = await _call(client, "get_workflow_guide")
        assert set(overview["topics"]) == set(TOPICS)
        for topic in ("overview", *TOPICS):
            found = await _call(client, "get_workflow_guide", topic=topic)
            assert found["text"] and len(json.dumps(found)) < 20_000
        assert "there are: overview, structure" in await _error(
            client, "get_workflow_guide", topic="nope"
        )

    session(scenario)
    types = re.search(r'"node_type":.*?"enum": \[(.*?)\]', text)
    assert types and {t.strip(' "') for t in types.group(1).split(",")} <= set(TOPICS)


def test_the_guides_example_is_checked_tried_and_saved_without_a_template(
    session: Session,
) -> None:
    async def scenario(client: Client) -> None:
        workflow = (await _call(client, "get_workflow_guide"))["example"]
        assert {n["node_type"] for n in workflow["nodes"]} == {"task", "tool", "human"}
        checked = await _call(client, "validate_workflow", workflow=workflow)
        assert (checked["valid"], checked["errors"], checked["warnings"]) == (True, [], [])
        tools = await _call(client, "get_available_tools", search="calculate")
        [tool] = [t for t in tools["tools"] if t["tool_id"] == "basic-tools/calculate"]
        assert "expressions" in tool["input_schema"]["properties"]
        assert "models" in await _call(client, "get_available_models")

        given = workflow["workflow_input"]["examples"][0]
        started = await _call(client, "dry_run_workflow", workflow=workflow, workflow_input=given)
        status = await _status(client, started["run_id"], _done)
        assert status["status"] == "succeeded", status["error"]
        assert status["dry_run"] and {"draft", "mcp"} <= set(status["tags"])
        listed = await _call(client, "get_workflows", prebuilt=False)
        assert len(listed["workflows"]) == 2  # nothing was saved

        saved = await _call(client, "save_workflow", file="refund.json", workflow=workflow)
        assert saved["valid"] and saved["content_version"]

    session(scenario)


@pytest.mark.parametrize("assets", ["files", "store"])
def test_a_saved_workflow_is_corrected_but_no_change_is_lost(session: Session, assets: str) -> None:
    async def scenario(client: Client) -> None:
        workflow = guide()["example"]
        first = await _call(client, "save_workflow", file="r.json", workflow=workflow)
        again = {"file": "r.json", "workflow": {**workflow, "workflow_name": "Second"}}
        assert "'r.json' exists" in await _error(client, "save_workflow", **again)
        second = await _call(client, "save_workflow", replaces=first["content_version"], **again)
        assert second["content_version"] != first["content_version"]
        if assets == "store":  # the Studio says who saved a revision
            shown = await _call(client, "get_workflow_definition", file="r.json")
            assert (shown["revision"], shown["saved_by"]) == (2, "mcp")
            assert shown["saved_at"].endswith("+00:00")
        refused = await _error(client, "save_workflow", replaces=first["content_version"], **again)
        assert "was changed meanwhile" in refused
        kept = await _call(client, "get_workflow_definition", file="r.json", path="workflow_name")
        assert kept["definition"] == "Second"
        missing = {"file": "new.json", "workflow": workflow, "replaces": "r1"}
        assert "no 'new.json' to replace" in await _error(client, "save_workflow", **missing)

    if assets == "store":
        session(scenario, assets="store", no_directory=True)
    else:
        session(scenario)


def test_a_request_with_a_key_starts_one_run(session: Session) -> None:
    async def scenario(client: Client) -> None:
        request = {
            "file": SUMMARY,
            "workflow_input": _example(SUMMARY),
            "dry_run": True,
            "idempotency_key": "k1",
        }
        answers = await asyncio.gather(
            *(_call(client, "execute_workflow", **request) for _ in range(5))
        )
        assert len({a["run_id"] for a in answers}) == 1
        assert sum(not a.get("repeated") for a in answers) == 1
        other = {**request, "workflow_input": {**_example(SUMMARY), "text": "Another one"}}
        assert "used for another request" in await _error(client, "execute_workflow", **other)
        runs = (await _call(client, "get_runs"))["runs"]
        assert len(runs) == 1 and "mcp" in runs[0]["tags"]
        for _ in range(2):  # without a key: as before
            await _call(client, "execute_workflow", **{**request, "idempotency_key": None})
        assert len((await _call(client, "get_runs"))["runs"]) == 3

        wrong = {**request, "idempotency_key": "k2", "workflow_input": {"nope": 1}}
        assert "can't start" in await _error(client, "execute_workflow", **wrong)
        fixed = await _call(client, "execute_workflow", **{**request, "idempotency_key": "k2"})
        assert not fixed.get("repeated")  # a refused request doesn't use up its key

        await _status(client, runs[0]["run_id"], _done)
        waiting = await _call(
            client, "execute_workflow", file=APPROVAL, workflow_input=_example(APPROVAL)
        )
        await _status(client, waiting["run_id"], lambda s: bool(s["escalations"]))
        await _call(client, "cancel_execution", run_id=waiting["run_id"])
        await _status(client, waiting["run_id"], _done)
        resume = {"run_id": waiting["run_id"], "idempotency_key": "k3"}
        first = await _call(client, "resume_execution", **resume)
        second = await _call(client, "resume_execution", **resume)
        assert first["run_id"] == second["run_id"] and second["repeated"]

    session(scenario, llm_client=SchemaClient(), default_model="m")


def test_a_key_with_a_dot_is_a_part_too() -> None:
    value = {"report.md": {"a": [1, 2]}, "report": {"md": 3, "x": 4}}
    assert _at(value, "report.md.a[1]") == 2
    assert _at(value, "report.x") == 4
    assert _at({"deep": value}, "deep.report.md") == {"a": [1, 2]}


def test_long_lists_are_read_on_from_their_offset(session: Session) -> None:
    async def scenario(client: Client) -> None:
        started = [
            await _call(
                client,
                "execute_workflow",
                file=SUMMARY,
                workflow_input=_example(SUMMARY),
                dry_run=True,
            )
            for _ in range(3)
        ]
        for run in started:
            await _status(client, run["run_id"], _done)
        rest = await _call(client, "get_runs", limit=2, offset=1)
        assert [r["run_id"] for r in rest["runs"]] == [r["run_id"] for r in started[1::-1]]
        assert (await _call(client, "get_decisions", offset=5))["decisions"] == []

    session(scenario)


def test_no_answer_is_over_the_limit_by_default(session: Session, tmp_path: Path) -> None:
    """Of a workflow with far more nodes than usual."""

    async def scenario(client: Client) -> None:
        workflow = guide()["example"]
        [task] = [n for n in workflow["nodes"] if n["node_type"] == "task"]
        many = [
            {**task, "node_id": f"read_{i}", "output_mapping": {"is_workflow_output": True}}
            for i in range(45)
        ]
        workflow = {**workflow, "workflow_id": "many", "nodes": many}
        saved = await client.call_tool("save_workflow", {"file": "many.json", "workflow": workflow})
        assert not saved.is_error, saved.content
        given = workflow["workflow_input"]["examples"][0]
        started = await _call(client, "execute_workflow", file="many.json", workflow_input=given)
        run_id, after = started["run_id"], 0
        async with asyncio.timeout(60):
            while True:  # polling the status of so many nodes would slow the run down
                page = await _call(
                    client, "get_execution_events", run_id=run_id, after=after, wait_seconds=20
                )
                after = page["next_after"]
                if page["finished"]:
                    break
        run, one = {"run_id": run_id}, {"workflow_id": "many"}
        asked: Any = [
            ("get_workflow_definition", {"file": "many.json"}),
            ("validate_workflow", {"workflow": {**workflow, "nodes": [{}] * 45}}),
            ("get_execution_status", run),
            ("get_execution_events", run),
            ("get_workflow_analytics", one),
            ("get_workflow_analytics", {**one, "node_id": "read_1"}),
            *((name, {}) for name in ("get_workflows", "get_runs", "get_recommendations")),
            *((name, {}) for name in ("get_lessons", "get_decisions", "get_improvement_targets")),
            *((name, {}) for name in ("get_available_tools", "get_available_models")),
        ]
        sizes = {}
        for name, arguments in asked:
            answer = await client.call_tool(name, arguments)
            assert not answer.is_error, answer.content
            sizes[f"{name} {arguments.get('node_id', '')}"] = len(answer.content[0].text)
        assert {name: size for name, size in sizes.items() if size > 25_000} == {}
        analytics = await _call(client, "get_workflow_analytics", **one)
        assert analytics["nodes_truncated"] and len(analytics["node_ids"]) == 45

    session(scenario, llm_client=SchemaClient(), default_model="m")


@pytest.mark.parametrize("nodes, ways", [(2, 251), (400, 90), (3, 3)])
def test_a_resume_preview_is_read_on_until_both_lists_end(nodes: int, ways: int) -> None:
    node = {"node_id": "n", "action": "run", "reason": "It is after the node that failed. " * 4}
    plan = {
        "run_id": "r",
        "nodes": [{**node, "node_id": f"n{i}"} for i in range(nodes)],
        "from_nodes": [f"review/{i}/draft" for i in range(ways)],
    }

    class Plans:
        async def resume_plan(self, *_: Any) -> Any:
            return SimpleNamespace(model_dump=lambda **_: dict(plan))

    async def scenario() -> Any:
        found: Any = {"nodes": [], "from_nodes": []}
        offset = 0
        server: Any = build_server(Plans())  # type: ignore[arg-type]
        async with Client(server) as client:
            while offset is not None:
                arguments = {"run_id": "r", "preview": True, "offset": offset}
                answer = await client.call_tool("resume_execution", arguments)
                assert not answer.is_error, answer.content
                assert len(answer.content[0].text) < 30_000
                page: Any = answer.structured_content
                for key, items in found.items():
                    items += page[key]
                offset = page.get("next_offset")
        return found

    assert asyncio.run(scenario()) == {key: plan[key] for key in ("nodes", "from_nodes")}

"""What the MCP server offers: tool sets, reading only, and workflows as tools (#592, #595)."""

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any, Dict, List

import pytest

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

from mcp import Client  # noqa: E402
from mcp.shared.exceptions import MCPError  # noqa: E402

from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import (  # noqa: E402
    Forbidden,
    NotFound,
    Unauthorized,
    Unavailable,
)
from tyrocraft.application.project_settings import (  # noqa: E402
    StudioSettings,
    load_settings,
    save_settings,
)
from tyrocraft.application.roles import Caller, acting_as  # noqa: E402
from tyrocraft.interfaces.client import AsyncHttpClient, AsyncLocalClient  # noqa: E402
from tyrocraft.mcp_server import (  # noqa: E402
    NO_ROLE,
    READ_ONLY,
    TOOL_SETS,
    Offer,
    _arguments,
    _explained,
    build_server,
)
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402
from tyrocraft.tests.test_human_in_the_loop import SchemaClient  # noqa: E402

SUMMARY, APPROVAL = "single_task_summary.json", "reply_approval.json"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    (tmp_path / "workflows").mkdir()
    for file in (SUMMARY, APPROVAL):
        shutil.copy(EXAMPLES_DIR / file, tmp_path / "workflows" / file)
    return tmp_path


def _with(folder: Path, offer: Offer, scenario: Any) -> Any:
    async def run() -> Any:
        ctx = AppContext.from_settings(
            folder / "s.sqlite", folder / "workflows", llm_client=SchemaClient(), default_model="m"
        )
        async with (
            AsyncLocalClient(ctx) as client,
            Client(build_server(client, "http://studio", lambda: offer)) as c,
        ):
            return await scenario(c)

    return asyncio.run(run())


async def _names(client: Client) -> List[str]:
    return [tool.name for tool in (await client.list_tools()).tools]


def test_a_client_gets_the_sets_it_was_given(folder: Path) -> None:
    async def names(client: Client) -> List[str]:
        return await _names(client)

    everything = _with(folder, Offer(), names)
    assert set(everything) == frozenset().union(*TOOL_SETS.values())  # each is in a set
    for name, tools in TOOL_SETS.items():
        assert set(_with(folder, Offer([name]), names)) == tools
    assert set(_with(folder, Offer(["run", "author"]), names)) == (
        TOOL_SETS["run"] | TOOL_SETS["author"]
    )

    async def reading(client: Client) -> Any:
        tools = (await client.list_tools()).tools
        refused = await client.call_tool("cancel_execution", {"run_id": "r"})
        return all(t.annotations.read_only_hint for t in tools), len(tools), refused

    only, count, refused = _with(folder, Offer([READ_ONLY], [SUMMARY]), reading)
    assert only and count == 16
    assert refused.is_error and "isn't offered" in refused.content[0].text


def test_a_workflow_is_a_typed_tool_that_returns_its_output(folder: Path) -> None:
    given = {"text": "Some text to summarize.", "max_points": 2}

    async def scenario(client: Client) -> None:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        tool = tools["single_task_summary"]
        assert set(tool.input_schema["properties"]) == {"text", "max_points", "_dry_run"}
        assert "gone" not in tools
        done = (await client.call_tool("single_task_summary", given)).structured_content
        assert done["status"] == "succeeded" and "headline" in done["output"]
        assert done["dry_run"] is False
        tried = await client.call_tool("single_task_summary", {**given, "_dry_run": True})
        assert tried.structured_content["dry_run"] is True
        wrong = await client.call_tool("single_task_summary", {"max_points": 2})
        assert wrong.is_error and "'text' is a required property" in wrong.content[0].text

        example = json.loads((EXAMPLES_DIR / APPROVAL).read_text())["workflow_input"]["examples"][0]
        asked = (await client.call_tool("reply_approval", example)).structured_content
        assert asked["status"] == "suspended" and asked["escalations"][0]["actions"]
        assert asked["escalations"][0]["answer_at"].startswith("http://studio/#/escalations/")
        await client.call_tool("cancel_execution", {"run_id": asked["run_id"]})

    _with(folder, Offer(workflows=[SUMMARY, APPROVAL, "gone.json"]), scenario)


def _call_as(folder: Path, again: Any, started: Any, tool: Any, arguments: Any) -> Any:
    """Call ``tool`` (None: list the tools) for a sender whom ``again`` looks up; ``started``
    gets each new run."""

    async def scenario() -> Any:
        ctx = AppContext.from_settings(
            folder / "s.sqlite", folder / "workflows", llm_client=SchemaClient(), default_model="m"
        )
        async with AsyncLocalClient(ctx) as client:
            start = client.start_run

            async def noted(*args: Any) -> Any:
                run = await start(*args)
                started(run.run_id)
                return run

            client.start_run = noted  # type: ignore[method-assign]
            offer = Offer(workflows=[SUMMARY])
            server = build_server(client, "http://studio", lambda: offer)
            with acting_as(Caller("ann", super_admin=True, again=again)):
                async with Client(server) as c:
                    if tool is None:
                        try:
                            return await _names(c)
                        except MCPError as e:
                            return e
                    return await c.call_tool(tool, arguments)

    return asyncio.run(scenario())


@pytest.mark.parametrize("tool", ["single_task_summary", "no_such_tool"])
def test_an_ended_token_is_named_not_a_missing_tool(folder: Path, tool: str) -> None:
    def ended() -> Caller:
        raise Unauthorized("This token isn't valid: it is misspelled or was revoked")

    result = _call_as(folder, ended, print, tool, {"text": "Some text."})
    assert result.is_error and "This token isn't valid" in result.content[0].text


def test_a_list_of_tools_names_an_ended_token_but_survives_other_failures(folder: Path) -> None:
    def fails(error: Exception) -> Any:
        def again() -> Caller:
            raise error

        return _call_as(folder, again, print, None, {})

    ended = fails(Unauthorized("This token isn't valid"))
    assert isinstance(ended, MCPError) and ended.message == "This token isn't valid"
    assert "get_workflows" in fails(Unavailable("The Studio didn't answer"))


def test_a_run_that_cant_be_followed_any_more_is_named(folder: Path) -> None:
    runs: List[str] = []

    def again() -> Caller:
        return Caller("ann", super_admin=not runs)  # the role ends once the run has started

    result = _call_as(folder, again, runs.append, "single_task_summary", {"text": "Some text."})
    [run_id] = runs
    assert result.is_error and run_id in result.content[0].text
    assert NO_ROLE in result.content[0].text


@pytest.mark.parametrize(
    "tool", ["single_task_summary", "no_such_tool", "get_workflows", "get_workflow_definition"]
)
def test_a_lost_role_is_named_not_a_missing_tool(folder: Path, tool: str) -> None:
    arguments = {"get_workflows": {}, "get_workflow_definition": {"file": SUMMARY}}
    result = _call_as(
        folder, lambda: Caller("ann"), print, tool, arguments.get(tool, {"text": "Some text."})
    )
    assert result.is_error and NO_ROLE in result.content[0].text


def test_a_list_of_tools_names_a_lost_role(folder: Path) -> None:
    lost = _call_as(folder, lambda: Caller("ann"), print, None, {})
    assert isinstance(lost, MCPError) and lost.message == NO_ROLE
    # A run knows its group: it gets the reason as it is
    lost = _call_as(folder, lambda: Caller("ann", run_id="r"), print, None, {})
    assert isinstance(lost, MCPError) and "has no role in the group (any more)" in lost.message


def test_a_list_of_tools_names_a_limited_token(folder: Path) -> None:
    limited = Caller("ann", groups={"default": "admin"}, only_group="0123456789ab")
    refused = _call_as(folder, lambda: limited, print, None, {})
    assert isinstance(refused, MCPError) and "limited to another group" in refused.message


@pytest.mark.parametrize("studio", [True, False])
def test_a_lost_role_is_named_over_the_api(studio: bool) -> None:
    """``tyrocraft mcp --server URL --workflow-tool FILE``; a wrong address isn't about roles."""
    import httpx

    body = {"error": "Not found"} if studio else {"detail": "Not Found"}

    async def scenario() -> Any:
        http = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda request: httpx.Response(404, json=body)),
            base_url="http://studio",
        )
        async with AsyncHttpClient(http=http) as client:
            offer = Offer(workflows=[SUMMARY])
            async with Client(build_server(client, None, lambda: offer)) as c:
                called = (await c.call_tool("get_runs", {})).content[0].text
                try:
                    return await _names(c), called
                except MCPError as e:
                    return e.message, called

    listed, called = asyncio.run(scenario())
    if studio:
        assert listed == NO_ROLE and NO_ROLE in called
    else:
        assert "get_workflows" in listed and "Not Found" in called


def test_a_file_that_cant_be_read_leaves_the_other_tools(folder: Path) -> None:
    (folder / "workflows" / "broken.json").write_text("{")

    async def scenario() -> Any:
        ctx = AppContext.from_settings(folder / "s.sqlite", folder / "workflows")
        async with AsyncLocalClient(ctx) as client:
            get, listing, asked = client.get_workflow, client.list_workflows, []

            async def get_workflow(file: str) -> Any:
                if file == "forbidden.json":
                    raise Forbidden("No permission to read forbidden.json")
                return await get(file)

            async def list_workflows() -> Any:
                asked.append(1)
                return await listing()

            client.get_workflow = get_workflow  # type: ignore[method-assign]
            client.list_workflows = list_workflows  # type: ignore[method-assign]
            files = ["gone.json", "forbidden.json", "broken.json", "gone_too.json", SUMMARY]
            offer = Offer(workflows=files)
            async with Client(build_server(client, None, lambda: offer)) as c:
                names = await _names(c)
                count = len(asked)
                missing = await c.call_tool("get_execution_status", {"run_id": "nosuch"})
                return names, count, missing.content[0].text

    names, count, missing = asyncio.run(scenario())
    assert "get_workflows" in names and "single_task_summary" in names
    assert count == 1  # however many files are missing
    assert "nosuch" in missing and NO_ROLE not in missing


def test_a_failure_while_asking_for_the_role_keeps_the_first_error() -> None:
    class Failing:
        async def list_workflows(self) -> Any:
            raise Unavailable("The Studio didn't answer")

    first = NotFound("No workflow file 'gone.json'")
    assert asyncio.run(_explained(Failing(), first)) is first  # type: ignore[arg-type]


def test_the_studio_offers_what_its_settings_say_but_all_to_its_own_runs(folder: Path) -> None:
    settings = folder / "studio.json"
    base = StudioSettings(store="s.sqlite", workflows="workflows")
    save_settings(settings, base.merged({"mcp_tools": ["run"], "mcp_workflows": [SUMMARY]}))
    assert load_settings(settings).mcp_tools == ["run"]
    assert "mcp_tools" in StudioSettings(mcp_tools=["everything"]).problems(folder)

    from starlette.testclient import TestClient

    listing: Dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"accept": "application/json, text/event-stream"}

    def offered(client: TestClient, address: str) -> str:
        answer = client.post(address, json=listing, headers=headers)
        assert answer.status_code == 200, answer.text
        return answer.text

    with TestClient(create_app(settings_path=settings, llm_client=SchemaClient())) as client:
        limited = offered(client, "/mcp")
        assert "execute_workflow" in limited and "single_task_summary" in limited
        assert "propose_lesson" not in limited
        assert "propose_lesson" in offered(client, "/mcp?tools=all")


def _workflow(workflow_id: str, schema: Dict[str, Any]) -> str:
    definition = json.loads((EXAMPLES_DIR / SUMMARY).read_text())
    definition["workflow_id"] = workflow_id
    definition["workflow_input"] = {"schema": {"source_type": "inline", "inline": schema}}
    return json.dumps(definition)


def test_every_input_schema_makes_a_tool(folder: Path) -> None:
    fields = {"properties": {"text": {"type": "string"}}, "required": ["text"]}
    closed = {**fields, "type": "object", "additionalProperties": False}
    schemas = {
        "untyped": fields,
        "referring": {"$ref": "#/$defs/I", "$defs": {"I": closed}},
        "combined": {"allOf": [closed]},
    }
    for name, schema in schemas.items():
        (folder / "workflows" / f"{name}.json").write_text(_workflow(name, schema))

    async def scenario(client: Client) -> None:
        tools = {tool.name: tool.input_schema for tool in (await client.list_tools()).tools}
        assert {*schemas, "get_workflows"} <= set(tools)
        assert all(tool["type"] == "object" for tool in tools.values())
        assert set(tools["referring"]["properties"]) == {"text", "_dry_run"}
        assert "_dry_run" not in tools["combined"]["properties"]
        for name in schemas:
            done = await client.call_tool(name, {"text": "x"})
            assert done.structured_content["status"] == "succeeded", name

        slip = await client.call_tool("untyped", {"text": "x", "dry_run": True})
        assert slip.is_error and "use '_dry_run'" in slip.content[0].text

    _with(folder, Offer(workflows=[f"{name}.json" for name in schemas]), scenario)


def test_two_workflows_never_share_a_name(folder: Path) -> None:
    for file, workflow_id in (("a.json", "workflow_get_runs"), ("b.json", "get_runs")):
        text = _workflow(workflow_id, {"type": "object"}).replace('"Single', f'"{file} Single')
        (folder / "workflows" / file).write_text(text)

    async def scenario(client: Client) -> None:
        tools = [t for t in (await client.list_tools()).tools if t.name == "workflow_get_runs"]
        assert [t.title[:6] for t in tools] == ["a.json"]

    _with(folder, Offer(workflows=["a.json", "b.json"]), scenario)


def test_one_unusual_workflow_does_not_hide_the_other_tools(folder: Path) -> None:
    (folder / "workflows" / "list.json").write_text(_workflow("listing", {"type": "array"}))

    async def scenario(client: Client) -> None:
        names = await _names(client)
        assert "single_task_summary" in names and "get_runs" in names

    _with(folder, Offer(workflows=["list.json", SUMMARY]), scenario)


def test_the_dry_run_is_never_mistaken(folder: Path) -> None:
    text = {"text": {"type": "string"}}
    flag = {"type": "boolean"}
    schemas = {
        "open": {"type": "object", "properties": text},
        "then": {
            "type": "object",
            "properties": text,
            "if": {"required": ["text"]},
            "then": {"properties": {"_dry_run": flag}},
        },
        "own": {
            "type": "object",
            "properties": {**text, "_dry_run": flag},
            "required": ["_dry_run"],
        },
        "closed": {"allOf": [{"type": "object", "properties": text}]},
        "either": {"anyOf": [{"type": "object", "properties": {**text, "dry_run": flag}}]},
    }
    for name, schema in schemas.items():
        (folder / "workflows" / f"{name}.json").write_text(_workflow(name, schema))

    async def scenario(client: Client) -> None:
        for slip in ("dry_run", "_dryrun", "dryRun"):
            refused = await client.call_tool("open", {"text": "x", slip: True})
            assert refused.is_error and "use '_dry_run'" in refused.content[0].text
        refused = await client.call_tool("open", {"text": "x", "_dry_run": "false"})
        assert refused.is_error and "true or false" in refused.content[0].text
        # Also where the schema can't show the argument
        tried = await client.call_tool("closed", {"text": "x", "_dry_run": True})
        assert tried.structured_content["dry_run"] is True
        refused = await client.call_tool("closed", {"text": "x", "dry_run": True})
        assert refused.is_error and "use '_dry_run'" in refused.content[0].text
        # Only where it is one, the description promises a dry run
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}
        promised = {name for name in schemas if "only tried" in tools[name].description}
        assert promised == {"open", "closed", "either"}
        assert "_dry_run" not in tools["then"].input_schema["properties"]
        # A field of the workflow itself goes to the workflow
        own = await client.call_tool("own", {"text": "x", "_dry_run": True})
        assert own.structured_content["dry_run"] is False
        either = await client.call_tool("either", {"text": "x", "dry_run": True})
        assert either.structured_content["dry_run"] is False

    _with(folder, Offer(workflows=[f"{name}.json" for name in schemas]), scenario)


def test_references_at_the_top_of_a_schema_are_followed() -> None:
    fields = {"properties": {"a": {"$ref": "#/$defs/n"}}}
    root = {"$defs": {"a/b": fields, "n": {"type": "string"}}}
    for schema in (
        {"$ref": "#/$defs/a~1b", **root},
        {"$ref": "#/$defs/a%7E1b", **root},
        {"$ref": "#/x/0", "x": [{**fields, "$defs": {"m": {}}}], **root},
    ):
        found = _arguments(schema)
        assert set(found["properties"]) == {"a", "_dry_run"}, schema
        assert "n" in found["$defs"]
    assert set(_arguments({"$ref": "#/$defs/gone", **root})["properties"]) == {"_dry_run"}

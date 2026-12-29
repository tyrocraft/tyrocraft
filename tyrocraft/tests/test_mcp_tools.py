"""Tests for MCP tools: configuration, connections, the tool-calling loop and the engine."""

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple, Union
from unittest.mock import Mock

import httpx
import pytest
from openai import OpenAI

from tyrocraft.application.settings import list_mcp_servers
from tyrocraft.core import (
    AgentComponent,
    MCPConfigError,
    MCPToolManager,
    ModelRegistry,
    SchemaLoader,
    ToolConnectionError,
    WorkflowEngine,
    WorkflowStatusLogger,
    load_mcp_config,
)
from tyrocraft.core.agent_component import TOOL_BUDGET_EXHAUSTED
from tyrocraft.core.availability import available_tools
from tyrocraft.core.escalations import EscalationStore
from tyrocraft.core.mcp_tools import (
    MAX_TOOL_RESULT_CHARS,
    MCPServerConfig,
    NodeToolbox,
    ToolSpec,
    _Connection,
    _describe_error,
    _expand_env,
    resolve_approval_handler,
)
from tyrocraft.core.nosql_engine import TinyDBEngine
from tyrocraft.core.workflow_exceptions import WorkflowError
from tyrocraft.tests.mcp_test_server import build_server
from tyrocraft.tests.records import plain

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_SERVER = [sys.executable, "-m", "tyrocraft.tests.mcp_test_server"]

ToolCall = Tuple[str, Union[str, Dict[str, Any]]]


# ------------------------------------------------------------------ helpers


def _message(content: Optional[str] = None, calls: Sequence[ToolCall] = ()) -> Any:
    """An assistant message: a final answer, or tool calls (function name, arguments)."""
    tool_calls = [
        SimpleNamespace(
            id=f"call_{index}_{name}",
            function=SimpleNamespace(
                name=name, arguments=args if isinstance(args, str) else json.dumps(args)
            ),
        )
        for index, (name, args) in enumerate(calls)
    ]
    return SimpleNamespace(content=content, tool_calls=tool_calls or None)


def _answer(**fields: Any) -> Any:
    return _message(json.dumps(fields))


class ScriptedLLM:
    """Mock OpenAI client answering with scripted messages; records every request."""

    def __init__(self, *steps: Union[Any, Callable[[Dict[str, Any]], Any]]) -> None:
        self.steps = list(steps)
        self.requests: List[Dict[str, Any]] = []
        self.client = Mock(spec=OpenAI)
        self.client.chat.completions.create.side_effect = self._create

    def _create(self, **kwargs: Any) -> Any:
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        if not self.steps:
            raise AssertionError("unexpected LLM call")
        step = self.steps.pop(0)
        message = step(kwargs) if callable(step) else step
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=5)
        )

    def tool_results(self, request: int) -> List[str]:
        """The tool results the model had seen in a request."""
        return [m["content"] for m in self.requests[request]["messages"] if m["role"] == "tool"]


OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}


def _component(llm: ScriptedLLM, toolbox: Any) -> AgentComponent:
    return AgentComponent(
        input_schema={"type": "object"},
        output_schema=OUTPUT_SCHEMA,
        system_prompt="Answer with the requested JSON object.",
        llm_client=llm.client,
        llm_parameters={"model": "gpt-4"},
        toolbox=toolbox,
    )


def _task(node_id: str, tools: List[Dict[str, str]], **component: Any) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": [],
        "agent_component": {
            "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "output_schema": {"source_type": "inline", "inline": OUTPUT_SCHEMA},
            "system_prompt": {
                "source_type": "inline",
                "inline": f"You are the {node_id} step. Use the tools, then answer in JSON.",
            },
            "model_requirements": {
                "required_capabilities": ["json_output"],
                "reasoning_depth": "basic",
                **component.pop("model_requirements", {"selected_model": "test-model"}),
            },
            "tools": tools,
            **component,
        },
        "input_mapping": {},
        "output_mapping": {"is_workflow_output": True, "consumed_by": []},
    }


def _workflow(*nodes: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "workflow_id": "tool_workflow",
        "workflow_name": "Tool Workflow",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "nodes": list(nodes),
    }


ADD = {"server": "calc", "tool": "add"}
LOOKUP = {"server": "calc", "tool": "lookup"}
WRITE_NOTE = {"server": "calc", "tool": "write_note"}

APPROVALS: List[Dict[str, Any]] = []


def approve_all(context: Dict[str, Any]) -> bool:
    """Approval handler referenced by module path."""
    APPROVALS.append(context)
    return True


@pytest.fixture
def notes() -> List[str]:
    return []


@pytest.fixture
def manager(notes: List[str]) -> Iterator[MCPToolManager]:
    servers = load_mcp_config(
        {
            "calc": build_server(notes),
            "careful": build_server(notes),
        }
    )
    # Mark write_note as side-effecting on both in-process servers
    servers = {
        name: type(config)(
            name=name, server=config.server, side_effect_tools=frozenset({"write_note"})
        )
        for name, config in servers.items()
    }
    with MCPToolManager(servers) as manager:
        yield manager


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def http_server() -> Iterator[str]:
    port = _free_port()
    process = subprocess.Popen(
        [*TEST_SERVER, "--http", str(port)],
        cwd=REPO_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                if time.monotonic() > deadline or process.poll() is not None:
                    raise RuntimeError("test MCP HTTP server did not start") from None
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        process.wait(10)


# ------------------------------------------------------------------ configuration


class TestConfig:
    def test_mcp_json_layout(self, tmp_path: Path) -> None:
        path = tmp_path / "mcp.json"
        path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "files": {"command": "npx", "args": ["server-filesystem", "/data"]},
                        "search": {
                            "url": "https://tools.example.com/mcp",
                            "headers": {"Authorization": "Bearer ${TOKEN}"},
                            "side_effects": ["index"],
                            "timeout_seconds": 5,
                        },
                        "python": {"command": "sandbox", "side_effects": True},
                    }
                }
            )
        )
        servers = load_mcp_config(path)
        assert servers["files"].args == ["server-filesystem", "/data"]
        assert servers["search"].timeout_seconds == 5
        assert servers["search"].has_side_effects("index")
        assert not servers["search"].has_side_effects("query")
        assert servers["python"].has_side_effects("anything")

    def test_plain_mapping(self) -> None:
        assert set(load_mcp_config({"a": {"command": "x"}, "b": {"url": "http://h/mcp"}})) == {
            "a",
            "b",
        }

    @pytest.mark.parametrize(
        "entry,message",
        [
            ({}, "exactly one of"),
            ({"command": "x", "url": "http://h"}, "exactly one of"),
            ({"command": "x", "port": 1}, "unknown keys"),
            ({"command": "x", "side_effects": "yes"}, "side_effects"),
            ({"command": "x", "timeout_seconds": 0}, "timeout_seconds"),
            ({"command": "x", "args": "--flag"}, "args"),
            ({"url": "http://h", "headers": {"X": 1}}, "headers"),
        ],
    )
    def test_invalid_entries(self, entry: Dict[str, Any], message: str) -> None:
        with pytest.raises(MCPConfigError, match=message):
            load_mcp_config({"server": entry})

    @pytest.mark.parametrize("name", ["has space", "double__underscore", "", "dot.name"])
    def test_invalid_server_names(self, name: str) -> None:
        with pytest.raises(MCPConfigError, match="Invalid MCP server name"):
            load_mcp_config({name: {"command": "x"}})

    def test_unreadable_file(self, tmp_path: Path) -> None:
        with pytest.raises(MCPConfigError, match="Cannot read"):
            load_mcp_config(tmp_path / "missing.json")

    def test_function_names_are_unique_and_short(self) -> None:
        spec = ToolSpec("files", "read.file", "", {}, False)
        assert spec.function_name == "files__read_file"
        long_a = ToolSpec("s", "a" * 80, "", {}, False).function_name
        long_b = ToolSpec("s", "a" * 79 + "b", "", {}, False).function_name
        assert len(long_a) == 64 and long_a != long_b

    def test_approval_handler_from_module_path(self) -> None:
        assert resolve_approval_handler(f"{__name__}.approve_all") is approve_all
        assert resolve_approval_handler(None) is None
        with pytest.raises(MCPConfigError, match="Cannot load"):
            resolve_approval_handler("tyrocraft.nowhere.approve")
        with pytest.raises(MCPConfigError, match="Invalid"):
            resolve_approval_handler("approve")

    def test_missing_environment_variable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("AF_MISSING_TOKEN", raising=False)
        servers = load_mcp_config(
            {"remote": {"url": "http://127.0.0.1:9/mcp", "headers": {"X": "${AF_MISSING_TOKEN}"}}}
        )
        with MCPToolManager(servers) as manager:
            with pytest.raises(MCPConfigError, match="AF_MISSING_TOKEN"):
                manager.list_tools("remote")

    @pytest.mark.parametrize(
        "value, url", [(None, "http://a:1/mcp"), ("http://b/mcp", "http://b/mcp")]
    )
    def test_url_with_a_variable_and_its_default(
        self, monkeypatch: pytest.MonkeyPatch, value: Optional[str], url: str
    ) -> None:
        monkeypatch.delenv("AF_URL", raising=False)
        if value:
            monkeypatch.setenv("AF_URL", value)
        assert _expand_env("s", {"url": "${AF_URL:-http://a:1/mcp}"}) == {"url": url}

    @pytest.mark.parametrize("key", ["builder", "dry_run"])
    def test_switches_must_be_booleans(self, key: str) -> None:
        with pytest.raises(MCPConfigError, match=f"'{key}' must be true or false"):
            load_mcp_config({"s": {"url": "http://a/mcp", key: "no"}})


# ------------------------------------------------------------------ connections


class TestManager:
    def test_discovers_and_calls_tools(self, manager: MCPToolManager) -> None:
        tools = {spec.name: spec for spec in manager.list_tools("calc")}
        assert {"add", "lookup", "write_note"} <= set(tools)
        assert tools["add"].description == "Add two integers."
        assert tools["add"].input_schema["required"] == ["a", "b"]
        result = manager.call(tools["add"], {"a": 2, "b": 40})
        assert (result.text, result.is_error) == ("42", False)

    def test_tool_errors_are_results(self, manager: MCPToolManager) -> None:
        lookup = manager.resolve([LOOKUP])[0]
        result = manager.call(lookup, {"key": "initech"})
        assert result.is_error
        # A ToolError's message reaches the model, so it can correct the call
        assert "no record 'initech' (known keys: acme, globex)" in result.text

    def test_unexpected_tool_errors_stay_on_the_server(self, manager: MCPToolManager) -> None:
        # The MCP SDK reports any other exception without its message
        divide = manager.resolve([{"server": "calc", "tool": "divide"}])[0]
        result = manager.call(divide, {"a": 1, "b": 0})
        assert result.is_error
        assert result.text == "Error executing tool divide"

    def test_long_results_are_truncated(self, manager: MCPToolManager) -> None:
        long_text = manager.resolve([{"server": "calc", "tool": "long_text"}])[0]
        result = manager.call(long_text, {"chars": MAX_TOOL_RESULT_CHARS + 500})
        assert result.text.endswith("[... 500 characters truncated]")

    def test_unknown_server_and_tool(self, manager: MCPToolManager) -> None:
        with pytest.raises(MCPConfigError, match="Unknown MCP server 'nope'"):
            manager.resolve([{"server": "nope", "tool": "add"}])
        with pytest.raises(MCPConfigError, match="has no tool 'subtract'"):
            manager.resolve([{"server": "calc", "tool": "subtract"}])

    def test_parallel_calls(self, manager: MCPToolManager) -> None:
        add = manager.resolve([ADD])[0]
        results: List[str] = []
        threads = [
            threading.Thread(
                target=lambda i=i: results.append(manager.call(add, {"a": i, "b": 0}).text)
            )
            for i in range(8)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(results, key=int) == [str(i) for i in range(8)]

    def test_close_stops_the_loop(self, notes: List[str]) -> None:
        manager = MCPToolManager(load_mcp_config({"calc": build_server(notes)}))
        manager.resolve([ADD])
        manager.close()
        manager.close()  # idempotent
        assert not any(t.name == "mcp-tools" for t in threading.enumerate())
        with pytest.raises(ToolConnectionError, match="closed"):
            manager.resolve([ADD])

    def test_unused_manager_starts_nothing(self) -> None:
        with MCPToolManager(load_mcp_config({"x": {"command": "does-not-exist"}})):
            pass
        assert not any(t.name == "mcp-tools" for t in threading.enumerate())


class TestTransports:
    def test_stdio(self) -> None:
        servers = load_mcp_config(
            {"local": {"command": TEST_SERVER[0], "args": TEST_SERVER[1:], "cwd": str(REPO_ROOT)}}
        )
        with MCPToolManager(servers) as manager:
            add = manager.resolve([{"server": "local", "tool": "add"}])[0]
            assert manager.call(add, {"a": 1, "b": 2}).text == "3"

    def test_stdio_environment_with_variables(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("AF_TEST_SECRET", "s3cret")
        servers = load_mcp_config(
            {
                "local": {
                    "command": TEST_SERVER[0],
                    "args": TEST_SERVER[1:],
                    "cwd": str(REPO_ROOT),
                    "env": {"PASSED": "value=${AF_TEST_SECRET}"},
                }
            }
        )
        with MCPToolManager(servers) as manager:
            env_value = manager.resolve([{"server": "local", "tool": "env_value"}])[0]
            assert manager.call(env_value, {"name": "PASSED"}).text == "value=s3cret"

    def test_stdio_environment_does_not_inherit_unlisted_variables(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AF_TEST_SECRET", "s3cret")
        monkeypatch.setenv("AF_TEST_LISTED", "listed")
        servers = load_mcp_config(
            {
                "local": {
                    "command": TEST_SERVER[0],
                    "args": TEST_SERVER[1:],
                    "cwd": str(REPO_ROOT),
                    "env": {"AF_TEST_LISTED": "${AF_TEST_LISTED}"},
                }
            }
        )
        with MCPToolManager(servers) as manager:
            env_value = manager.resolve([{"server": "local", "tool": "env_value"}])[0]
            assert manager.call(env_value, {"name": "AF_TEST_SECRET"}).text == ""
            assert manager.call(env_value, {"name": "AF_TEST_LISTED"}).text == "listed"
            assert manager.call(env_value, {"name": "PATH"}).text != ""

    def test_streamable_http_with_headers(
        self, http_server: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("AF_TEST_TOKEN", "t0ken")
        servers = load_mcp_config(
            {
                "remote": {
                    "url": http_server,
                    "headers": {"Authorization": "Bearer ${AF_TEST_TOKEN}"},
                }
            }
        )
        with MCPToolManager(servers) as manager:
            lookup = manager.resolve([{"server": "remote", "tool": "lookup"}])[0]
            assert json.loads(manager.call(lookup, {"key": "acme"}).text)["plan"] == "enterprise"

    def test_server_that_cannot_start(self) -> None:
        servers = load_mcp_config({"broken": {"command": "af-no-such-mcp-server"}})
        with MCPToolManager(servers) as manager:
            with pytest.raises(ToolConnectionError, match="Cannot connect to MCP server 'broken'"):
                manager.list_tools("broken")

    def test_server_that_exits_at_startup_names_the_cause(self) -> None:
        servers = load_mcp_config(
            {"broken": {"command": sys.executable, "args": ["-c", "import sys; sys.exit(1)"]}}
        )
        with MCPToolManager(servers) as manager:
            with pytest.raises(ToolConnectionError) as info:
                manager.list_tools("broken")
        message = str(info.value)
        assert message.startswith("Cannot connect to MCP server 'broken': ")
        assert "Connection closed" in message
        assert "TaskGroup" not in message

    def test_http_error_inside_exception_group_is_unwrapped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        url = f"http://127.0.0.1:{_free_port()}/mcp"
        response = httpx.Response(401, request=httpx.Request("POST", url))
        error = httpx.HTTPStatusError(
            f"Client error '401 Unauthorized' for url '{url}'",
            request=response.request,
            response=response,
        )

        async def fail(self: Any) -> None:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [error])

        monkeypatch.setattr(_Connection, "wait_ready", fail)
        servers = load_mcp_config({"shop": {"url": url}})
        with MCPToolManager(servers) as manager:
            with pytest.raises(ToolConnectionError) as info:
                manager.list_tools("shop")
        assert str(info.value) == (
            "Cannot connect to MCP server 'shop': HTTPStatusError: "
            f"Client error '401 Unauthorized' for url '{url}'"
        )

    def test_describe_error_unwraps_nested_groups(self) -> None:
        nested = ExceptionGroup(
            "outer",
            [ValueError("bad"), ExceptionGroup("inner", [KeyError("k"), OSError("down")])],
        )
        assert _describe_error(nested) == "ValueError: bad; KeyError: 'k'; OSError: down"
        assert _describe_error(RuntimeError("plain")) == "RuntimeError: plain"

    def test_lost_connection_fails_and_reconnects(self) -> None:
        servers = load_mcp_config(
            {"local": {"command": TEST_SERVER[0], "args": TEST_SERVER[1:], "cwd": str(REPO_ROOT)}}
        )
        with MCPToolManager(servers) as manager:
            crash, add = manager.resolve(
                [{"server": "local", "tool": "crash"}, {"server": "local", "tool": "add"}]
            )
            with pytest.raises(ToolConnectionError, match="Lost the connection"):
                manager.call(crash, {})
            # The dead connection was dropped: the next call starts the server again
            assert manager.call(add, {"a": 1, "b": 1}).text == "2"


# ------------------------------------------------------------------ toolbox


class TestNodeToolbox:
    def test_errors_go_back_to_the_model(self, manager: MCPToolManager) -> None:
        records: List[Dict[str, Any]] = []
        toolbox = NodeToolbox(manager, [ADD, LOOKUP], max_tool_calls=5, listener=records.append)
        assert toolbox.call("calc__add", '{"a": 1, "b": 2}') == "3"
        assert toolbox.call("calc__lookup", '{"key": "nope"}').startswith("Error: ")
        assert toolbox.call("calc__add", "not json").startswith("Error: invalid arguments")
        assert toolbox.call("calc__add", "[1, 2]").startswith("Error: invalid arguments")
        assert toolbox.call("calc__subtract", "{}").startswith("Error: unknown tool")
        assert toolbox.calls_used == 5 and toolbox.remaining == 0
        assert [(r["tool"], r["status"], r["error_type"]) for r in records] == [
            ("add", "succeeded", None),
            ("lookup", "failed", "tool_error"),
            ("add", "failed", "invalid_arguments"),
            ("add", "failed", "invalid_arguments"),
        ]
        # Metadata only: sizes, never arguments or results
        assert records[0]["argument_chars"] == len('{"a": 1, "b": 2}')
        assert records[0]["result_chars"] == 1
        assert not {"arguments", "result"} & set(records[0])

    def test_awaited_calls_and_async_approval(
        self, manager: MCPToolManager, notes: List[str]
    ) -> None:
        records: List[Dict[str, Any]] = []

        async def approve(context: Dict[str, Any]) -> Any:
            return context["arguments"]["text"] == "yes", "said no"

        async def main() -> List[str]:
            toolbox = await NodeToolbox.open(
                manager, [ADD, WRITE_NOTE], approval_handler=approve, listener=records.append
            )
            return [
                await toolbox.call_async("calc__add", '{"a": 1, "b": 2}'),
                await toolbox.call_async("calc__write_note", '{"text": "yes"}'),
                await toolbox.call_async("calc__write_note", '{"text": "no"}'),
            ]

        added, stored, denied = asyncio.run(main())
        assert (added, stored) == ("3", "stored note 1")
        assert "not approved" in denied and "said no" in denied
        assert notes == ["yes"]
        assert [r["status"] for r in records] == ["succeeded", "succeeded", "denied"]

    def test_side_effects_need_an_approval_handler(self, manager: MCPToolManager) -> None:
        with pytest.raises(MCPConfigError, match="no tool_approval_handler"):
            NodeToolbox(manager, [WRITE_NOTE], node_id="writer")

    def test_approved_and_denied_calls(self, manager: MCPToolManager, notes: List[str]) -> None:
        decisions = iter([True, False])
        seen: List[Dict[str, Any]] = []

        def approve(context: Dict[str, Any]) -> bool:
            seen.append(context)
            return next(decisions)

        records: List[Dict[str, Any]] = []
        toolbox = NodeToolbox(
            manager,
            [WRITE_NOTE],
            approval_handler=approve,
            workflow_id="wf",
            node_id="writer",
            listener=records.append,
        )
        assert toolbox.call("calc__write_note", '{"text": "first"}') == "stored note 1"
        assert "not approved" in toolbox.call("calc__write_note", '{"text": "second"}')
        assert notes == ["first"]
        assert seen[0] == {
            "workflow_id": "wf",
            "node_id": "writer",
            "server": "calc",
            "tool": "write_note",
            "arguments": {"text": "first"},
        }
        assert [r["status"] for r in records] == ["succeeded", "denied"]

    def test_failing_approval_handler_denies(
        self, manager: MCPToolManager, notes: List[str]
    ) -> None:
        def broken(context: Dict[str, Any]) -> bool:
            raise RuntimeError("approval service down")

        toolbox = NodeToolbox(manager, [WRITE_NOTE], approval_handler=broken)
        assert "not approved" in toolbox.call("calc__write_note", '{"text": "x"}')
        assert notes == []

    def test_read_only_tools_skip_approval(self, manager: MCPToolManager) -> None:
        handler = Mock(return_value=False)
        toolbox = NodeToolbox(manager, [ADD], approval_handler=handler)
        assert toolbox.call("calc__add", '{"a": 1, "b": 1}') == "2"
        handler.assert_not_called()


# ------------------------------------------------------------------ tool-calling loop


class TestToolLoop:
    def test_tools_then_answer(self, manager: MCPToolManager) -> None:
        llm = ScriptedLLM(
            _message(calls=[("calc__lookup", {"key": "acme"}), ("calc__add", {"a": 3, "b": 4})]),
            _answer(answer="ACME has 3 open tickets"),
        )
        toolbox = NodeToolbox(manager, [ADD, LOOKUP])
        component = _component(llm, toolbox)
        assert component.execute({}) == {"answer": "ACME has 3 open tickets"}
        assert component.get_execution_metadata().tool_calls == 2

        first, second = llm.requests
        assert {t["function"]["name"] for t in first["tools"]} == {"calc__add", "calc__lookup"}
        assert first["tool_choice"] == "auto"
        assert "response_format" not in first  # structured output would block tool calls
        assert "at most 10 tool calls" in first["messages"][0]["content"]
        results = llm.tool_results(1)
        assert json.loads(results[0])["customer"] == "ACME Corp"
        assert results[1] == "7"
        assistant = second["messages"][1]
        assert [c["function"]["name"] for c in assistant["tool_calls"]] == [
            "calc__lookup",
            "calc__add",
        ]

    def test_tool_error_reaches_the_model(self, manager: MCPToolManager) -> None:
        llm = ScriptedLLM(
            _message(calls=[("calc__lookup", {"key": "initech"})]),
            _message(calls=[("calc__lookup", {"key": "globex"})]),
            _answer(answer="Globex has no open tickets"),
        )
        component = _component(llm, NodeToolbox(manager, [LOOKUP]))
        assert component.execute({})["answer"] == "Globex has no open tickets"
        assert llm.tool_results(1)[0].startswith("Error: ")
        assert "no record 'initech' (known keys: acme, globex)" in llm.tool_results(1)[0]

    def test_budget_then_final_answer(self, manager: MCPToolManager) -> None:
        llm = ScriptedLLM(
            _message(calls=[("calc__add", {"a": 1, "b": 1})]),
            # Asks for two more calls with one left: the second is not run
            _message(calls=[("calc__add", {"a": 2, "b": 2}), ("calc__add", {"a": 3, "b": 3})]),
            _answer(answer="done"),
        )
        toolbox = NodeToolbox(manager, [ADD], max_tool_calls=2)
        component = _component(llm, toolbox)
        assert component.execute({}) == {"answer": "done"}
        assert toolbox.calls_used == 2
        assert llm.tool_results(2) == [
            "2",
            "4",
            "Error: the tool budget is used up; this call was not run.",
        ]
        final = llm.requests[2]
        assert final["tool_choice"] == "none"
        assert final["response_format"]["type"] == "json_schema"
        assert final["messages"][-1] == {"role": "user", "content": TOOL_BUDGET_EXHAUSTED}

    def test_invalid_final_answer_is_corrected(self, manager: MCPToolManager) -> None:
        llm = ScriptedLLM(
            _message(calls=[("calc__add", {"a": 1, "b": 1})]),
            _message("not json at all"),
            _answer(answer="2"),
        )
        toolbox = NodeToolbox(manager, [ADD])
        component = _component(llm, toolbox)
        assert component.execute({}) == {"answer": "2"}
        assert component.get_execution_metadata().attempts == 2
        # The retry still has the rest of the budget and the tools
        assert llm.requests[2]["tool_choice"] == "auto"
        assert toolbox.calls_used == 1

    def test_lost_connection_fails_the_component(self) -> None:
        servers = load_mcp_config(
            {"local": {"command": TEST_SERVER[0], "args": TEST_SERVER[1:], "cwd": str(REPO_ROOT)}}
        )
        llm = ScriptedLLM(_message(calls=[("local__crash", {})]))
        with MCPToolManager(servers) as manager:
            component = _component(
                llm, NodeToolbox(manager, [{"server": "local", "tool": "crash"}])
            )
            with pytest.raises(ToolConnectionError):
                component.execute({})


# ------------------------------------------------------------------ engine


class TestEngine:
    def test_node_uses_tools_and_calls_are_logged(self, notes: List[str]) -> None:
        status = WorkflowStatusLogger()
        llm = ScriptedLLM(
            _message(calls=[("calc__lookup", {"key": "acme"})]),
            _message(calls=[("calc__write_note", {"text": "call ACME"})]),
            _answer(answer="noted"),
        )
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=llm.client,
            mcp_servers={"calc": {"command": "unused"}},  # replaced below
            status_logger=status,
            tool_approval_handler=f"{__name__}.approve_all",
        )
        engine._mcp_servers = {
            "calc": type(engine._mcp_servers["calc"])(
                name="calc", server=build_server(notes), side_effect_tools=frozenset({"write_note"})
            )
        }
        APPROVALS.clear()
        result = engine.execute(_workflow(_task("research", [LOOKUP, WRITE_NOTE])), {})

        assert result.success, result.error
        assert result.output == {"answer": "noted"}
        assert notes == ["call ACME"]
        assert APPROVALS[0]["node_id"] == "research"
        assert result.node_results["research"].metadata["tool_calls"] == 2

        run_id = result.metadata["run_id"]
        [node_run] = plain(status.get_node_runs(run_id))
        assert node_run["tool_calls"] == 2
        calls = plain(status.get_tool_calls(run_id))
        assert [(c["tool"], c["status"]) for c in calls] == [
            ("lookup", "succeeded"),
            ("write_note", "succeeded"),
        ]
        assert {c["node_run_id"] for c in calls} == {node_run["node_run_id"]}
        assert plain(status.get_tool_calls(run_id, node_run_id=node_run["node_run_id"])) == calls
        assert "call ACME" not in json.dumps(calls)  # metadata only
        # The run's connections are closed
        assert not any(t.name == "mcp-tools" for t in threading.enumerate())

    def test_tool_list_given_to_the_model_is_recorded(self, notes: List[str]) -> None:
        status = WorkflowStatusLogger()
        llm = ScriptedLLM(_message(calls=[("calc__add", {"a": 1, "b": 2})]), _answer(answer="3"))
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=llm.client,
            mcp_servers={"calc": {"command": "unused"}},  # replaced below
            status_logger=status,
        )
        engine._mcp_servers = {
            "calc": type(engine._mcp_servers["calc"])(name="calc", server=build_server(notes))
        }
        result = engine.execute(_workflow(_task("research", [ADD, LOOKUP])), {})
        assert result.success, result.error

        [node_run] = plain(status.get_node_runs(result.metadata["run_id"]))
        offered = {t["function"]["name"]: t for t in llm.requests[0]["tools"]}
        recorded = {(t["server"], t["tool"]): t["hash"] for t in node_run["tools"]}
        assert set(recorded) == {("calc", "add"), ("calc", "lookup")}
        # The definition the model got, stored once per hash
        snapshot = status.snapshot(recorded[("calc", "add")])
        assert snapshot is not None
        assert json.loads(snapshot) == offered["calc__add"]

    def test_stdio_server_from_config(self) -> None:
        llm = ScriptedLLM(
            _message(calls=[("local__add", {"a": 20, "b": 22})]), _answer(answer="42")
        )
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=llm.client,
            mcp_servers={
                "mcpServers": {
                    "local": {
                        "command": TEST_SERVER[0],
                        "args": TEST_SERVER[1:],
                        "cwd": str(REPO_ROOT),
                    }
                }
            },
        )
        result = engine.execute(_workflow(_task("calc", [{"server": "local", "tool": "add"}])), {})
        assert result.success, result.error
        assert llm.tool_results(1) == ["42"]

    def test_unconfigured_server_fails_before_any_llm_call(self) -> None:
        llm = ScriptedLLM()
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, mcp_servers={"other": {"command": "x"}}
        )
        result = engine.execute(_workflow(_task("research", [LOOKUP])), {})
        assert not result.success
        assert "MCP server 'calc', which is not configured" in result.error
        assert llm.requests == []

    def test_engine_without_mcp_servers(self) -> None:
        result = WorkflowEngine(default_model="gpt-4", llm_client=ScriptedLLM().client).execute(
            _workflow(_task("research", [LOOKUP])), {}
        )
        assert not result.success
        assert "configured: none" in result.error

    def test_unknown_tool_fails_the_node(self, notes: List[str]) -> None:
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=ScriptedLLM().client,
            mcp_servers={"calc": build_server(notes)},
        )
        result = engine.execute(
            _workflow(_task("research", [{"server": "calc", "tool": "nope"}])), {}
        )
        assert not result.success
        assert "has no tool 'nope'" in result.error

    def test_side_effect_tool_without_handler_fails_the_node(self, notes: List[str]) -> None:
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=ScriptedLLM().client,
            mcp_servers={"calc": {"command": "unused", "side_effects": ["write_note"]}},
        )
        engine._mcp_servers["calc"] = type(engine._mcp_servers["calc"])(
            name="calc", server=build_server(notes), side_effect_tools=frozenset({"write_note"})
        )
        result = engine.execute(_workflow(_task("writer", [WRITE_NOTE])), {})
        assert not result.success
        assert "no tool_approval_handler" in result.error

    @pytest.mark.parametrize(
        ("action", "response", "notes_written", "tool_result"),
        [
            ("approve", None, ["call ACME"], "stored note 1"),
            (
                "reject",
                {"reason": "not today"},
                [],
                "Error: the call to 'calc__write_note' was not approved. Reason: not today",
            ),
        ],
    )
    def test_a_person_approves_side_effecting_calls_through_the_store(
        self,
        notes: List[str],
        action: str,
        response: Optional[Dict[str, Any]],
        notes_written: List[str],
        tool_result: str,
    ) -> None:
        """Without a tool_approval_handler, an escalation store asks a person (#173)."""
        store = TinyDBEngine(":memory:")
        escalations = EscalationStore(store, poll_seconds=0.02)
        llm = ScriptedLLM(
            _message(calls=[("calc__write_note", {"text": "call ACME"})]),
            _answer(answer="done"),
        )
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, escalations=escalations
        )
        engine._mcp_servers = {
            "calc": MCPServerConfig(
                name="calc", server=build_server(notes), side_effect_tools=frozenset({"write_note"})
            )
        }
        seen: List[Dict[str, Any]] = []

        def person() -> None:
            while not plain(escalations.query(status="open")):
                time.sleep(0.01)
            escalation = plain(escalations.query(status="open"))[0]
            seen.append(escalation)
            plain(
                escalations.resolve(escalation["escalation_id"], action, response, responder="alex")
            )

        threading.Thread(target=person, daemon=True).start()
        result = engine.execute(_workflow(_task("writer", [WRITE_NOTE])), {})

        assert result.success, result.error
        assert notes == notes_written
        assert llm.tool_results(1)[0].startswith(tool_result)
        assert seen[0]["kind"] == "tool_approval"
        assert seen[0]["context"] == {
            "server": "calc",
            "tool": "write_note",
            "arguments": {"text": "call ACME"},
        }
        assert [a["id"] for a in seen[0]["actions"]] == ["approve", "reject"]

    def test_invalid_engine_configuration(self) -> None:
        with pytest.raises(MCPConfigError):
            WorkflowEngine(
                default_model="gpt-4",
                llm_client=ScriptedLLM().client,
                mcp_servers={"bad name": {"command": "x"}},
            )
        with pytest.raises(MCPConfigError):
            WorkflowEngine(
                default_model="gpt-4",
                llm_client=ScriptedLLM().client,
                tool_approval_handler="nowhere.approve",
            )

    def test_tools_require_a_function_calling_model(self, tmp_path: Path, notes: List[str]) -> None:
        capabilities = SchemaLoader().load_schema("common/enums")["$defs"]["model_capability"][
            "enum"
        ]

        def model(model_id: str, function_calling: float) -> Dict[str, Any]:
            scores = {c: 0.95 for c in capabilities}
            scores["function_calling"] = function_calling
            return {
                "model_id": model_id,
                "basic_info": {"context_window": 128000},
                "capability_scores": scores,
                "domain_tags": ["general"],
                "performance_characteristics": {},
                "constraints": {"max_tokens_limit": 8000},
            }

        db_path = str(tmp_path / "models.db")
        with ModelRegistry(db_path=db_path) as registry:
            registry.add_models([model("no-tools", 0.0), model("tool-caller", 0.95)])

        llm = ScriptedLLM(_answer(answer="ok"))
        engine = WorkflowEngine(
            default_model="gpt-4",
            llm_client=llm.client,
            model_registry_path=db_path,
            mcp_servers={"calc": build_server(notes)},
        )
        node = _task("research", [ADD], model_requirements={})
        result = engine.execute(_workflow(node), {})
        assert result.success, result.error
        assert llm.requests[0]["model"] == "tool-caller"

    def test_schema_rejects_malformed_tool_references(self) -> None:
        engine = WorkflowEngine(default_model="gpt-4", llm_client=ScriptedLLM().client)
        for tools, extra in [
            ([{"server": "calc"}], {}),
            ([{"server": "calc", "tool": "add", "version": 2}], {}),
            ([ADD], {"max_tool_calls": 0}),
            ([ADD], {"max_tool_calls": 101}),
        ]:
            is_valid, errors = engine.validate(_workflow(_task("n", tools, **extra)))
            assert not is_valid, (tools, extra)


@pytest.mark.parametrize("awaited", [True, False])
def test_waiting_too_long_for_a_server_is_a_connection_error(
    monkeypatch: Any, awaited: bool
) -> None:
    """Such as a second node's, behind the first one's attempt: a dry run goes on then."""
    slow = {"command": sys.executable, "args": ["-c", "import time; time.sleep(60)"]}
    monkeypatch.setattr("tyrocraft.core.mcp_tools.CONNECT_TIMEOUT_SECONDS", -4.5)  # 0.5 in all
    monkeypatch.setattr(_Connection, "wait_ready", lambda _: asyncio.sleep(60))
    manager = MCPToolManager(load_mcp_config({"slow": slow}))
    references = [{"server": "slow", "tool": "any"}]

    async def resolve() -> None:
        try:
            await manager.resolve_async(references)
        finally:
            await manager.aclose()

    with pytest.raises(ToolConnectionError, match="Cannot connect to MCP server 'slow' in time"):
        if awaited:
            manager._loop = asyncio.new_event_loop()
            manager._loop.run_until_complete(resolve())
        else:
            with manager:
                manager.resolve(references)


class TestGivenUp:
    """A server that isn't ready in time is given up, and its process ends."""

    @pytest.fixture(params=["never", "late"])
    def slow(
        self, request: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> Iterator[Tuple[Dict[str, MCPServerConfig], Callable[[], List[int]]]]:
        """A server that answers never or after the limit, and the processes started for it."""
        monkeypatch.setattr("tyrocraft.core.mcp_tools.CONNECT_TIMEOUT_SECONDS", 1.0)
        pids = tmp_path / "pids"
        script = (
            "import os, runpy, sys, time\n"
            "with open(sys.argv.pop(), 'a') as f: print(os.getpid(), file=f)\n"
            f"time.sleep({600 if request.param == 'never' else 1.5})\n"
            "runpy.run_module('tyrocraft.tests.mcp_test_server', run_name='__main__')\n"
        )
        entry = {
            "command": sys.executable,
            "args": ["-c", script, str(pids)],
            "cwd": str(REPO_ROOT),
        }

        def started() -> List[int]:
            return [int(pid) for pid in pids.read_text().split()] if pids.exists() else []

        yield load_mcp_config({"slow": entry}), started
        for pid in filter(_alive, started()):
            os.kill(pid, signal.SIGKILL)

    def test_by_a_manager_of_its_own(self, slow: Any) -> None:
        servers, started = slow
        with MCPToolManager(servers) as manager:
            for _ in range(2):
                with pytest.raises(ToolConnectionError, match="'slow': TimeoutError"):
                    manager.list_tools("slow")
        assert len(started()) == 2
        assert not list(filter(_alive, started()))

    def test_while_the_manager_stays_open(self, slow: Any) -> None:
        servers, started = slow
        with MCPToolManager(servers) as manager:
            with pytest.raises(ToolConnectionError):
                manager.list_tools("slow")
            deadline = time.monotonic() + 10
            while (not started() or any(map(_alive, started()))) and time.monotonic() < deadline:
                time.sleep(0.05)
            assert len(started()) == 1
            assert not list(filter(_alive, started()))

    def test_closing_the_manager_while_two_wait_starts_no_other(
        self, slow: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("tyrocraft.core.mcp_tools.CONNECT_TIMEOUT_SECONDS", 30.0)
        servers, started = slow
        servers = {"slow": replace(servers["slow"], args=["-c", HANGS, servers["slow"].args[-1]])}

        async def close_while_waiting() -> Any:
            manager = MCPToolManager(servers, loop=asyncio.get_running_loop())
            references = [{"server": "slow", "tool": "add"}]
            waiting = [asyncio.create_task(manager.resolve_async(references)) for _ in range(2)]
            while not started():  # noqa: ASYNC110 - another process writes it
                await asyncio.sleep(0.05)
            await manager.aclose()
            errors = await asyncio.gather(*waiting, return_exceptions=True)
            return errors, dict(manager._connections)

        errors, connections = asyncio.run(close_while_waiting())
        assert [type(e) for e in errors] == [ToolConnectionError] * 2
        assert all("already closed" in str(e) for e in errors)
        assert not connections and len(started()) == 1
        assert not list(filter(_alive, started()))

    def test_by_the_tool_search(self, slow: Any) -> None:
        servers, started = slow
        with pytest.raises(WorkflowError, match="'slow': TimeoutError"):
            available_tools(servers)
        assert len(started()) == 1
        assert not list(filter(_alive, started()))

    def test_by_the_settings_page(self, slow: Any) -> None:
        servers, started = slow
        ctx: Any = SimpleNamespace(mcp_config=lambda: servers, mcp_servers=None)
        (listed,) = list_mcp_servers(ctx).servers
        assert listed.error == "Cannot connect to MCP server 'slow': TimeoutError: "
        assert len(started()) == 1
        assert not list(filter(_alive, started()))

    def test_by_a_run_and_its_retries(self, slow: Any) -> None:
        servers, started = slow
        node = {
            "node_id": "call",
            "node_type": "tool",
            "dependencies": [],
            "tool_config": {"server": "slow", "tool": "add"},
            "input_mapping": {},
            "output_mapping": {"is_workflow_output": True, "consumed_by": []},
            "error_handling": {"strategy": "retry", "max_retries": 1},
        }

        async def run() -> Any:
            result = await WorkflowEngine(mcp_servers=servers).execute_async(_workflow(node), {})
            # Checked on the run's loop: its end would cancel, and so close, what is left
            return result, list(filter(_alive, started()))

        result, left = asyncio.run(run())
        assert not result.success
        assert "'slow': TimeoutError" in result.error
        assert len(started()) == 2
        assert not left


#: A server that writes its process id to the file it is given, and never answers
HANGS = (
    "import os, sys, time\n"
    "with open(sys.argv[1], 'a') as f: print(os.getpid(), file=f)\n"
    "time.sleep(600)\n"
)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_closing_a_connection_that_was_just_created() -> None:
    async def close() -> None:
        (config,) = load_mcp_config({"calc": build_server([])}).values()
        connection = _Connection(config)
        await connection.close()
        assert connection._task.done()

    asyncio.run(close())


def test_a_connection_that_closes_slowly_may_clean_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tyrocraft.core.mcp_tools.CLOSE_TIMEOUT_SECONDS", 0.2)
    steps: List[str] = []

    async def run(self: Any) -> None:
        self._ready.set_result(None)
        await self._stop.wait()
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.2)
            steps.append("cleaned")

    monkeypatch.setattr(_Connection, "_run", run)
    with MCPToolManager(load_mcp_config({"calc": build_server([])})) as manager:
        assert manager.list_tools("calc") == []
    assert steps == ["cleaned"]

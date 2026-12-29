"""Tests for the Studio's own MCP server at /mcp and the bundled mcp.json that names it."""

import json
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest

pytest.importorskip("mcp")
pytest.importorskip("fastapi")

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from tyrocraft.application import settings as settings_uc  # noqa: E402
from tyrocraft.application.context import MCP_URL_VARIABLE, AppContext  # noqa: E402
from tyrocraft.application.errors import Invalid  # noqa: E402
from tyrocraft.application.project_settings import OWN_MCP_SERVER  # noqa: E402
from tyrocraft.core import (  # noqa: E402
    NodeMemory,
    WorkflowEngine,
    get_workflow_builder_definition,
)
from tyrocraft.core.mcp_tools import MCPConfigError, MCPToolManager  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.mcp_test_server import build_server as build_calc  # noqa: E402
from tyrocraft.tests.test_mcp_tools import (  # noqa: E402
    ScriptedLLM,
    _answer,
    _message,
    _task,
    _workflow,
)
from tyrocraft.tests.test_tool_selection import MODELS, _responder  # noqa: E402
from tyrocraft.tests.test_workflow_build import (  # noqa: E402
    CLARIFIER_OUTPUT,
    scripted_llm,
)

HEADERS = {"accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


@contextmanager
def serving(app: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """The app with its lifespan on a free local port, which the bundled mcp.json names."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{sock.getsockname()[1]}"
    monkeypatch.setenv(MCP_URL_VARIABLE, f"{url}/mcp")
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.02)
        yield url
    finally:
        server.should_exit = True
        thread.join(10)
        assert not thread.is_alive()


def _finished(url: str, run_id: str) -> Dict[str, Any]:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        run: Dict[str, Any] = httpx.get(f"{url}/api/runs/{run_id}").json()
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.05)
    raise AssertionError("still running")


def test_a_run_calls_the_studio_it_runs_in(tmp_path: Path, monkeypatch: Any) -> None:
    workflow = _workflow(_task("ask", [{"server": OWN_MCP_SERVER, "tool": "get_lessons"}]))
    (tmp_path / "ask.json").write_text(json.dumps(workflow))
    llm = ScriptedLLM(_message(calls=[(f"{OWN_MCP_SERVER}__get_lessons", {})]), _answer(answer="1"))
    app = create_app(tmp_path / "s.sqlite", tmp_path, llm_client=llm.client, default_model="m")
    NodeMemory(store=app.state.ctx.run_store()).propose("wf", "a", "Be brief.", "r1")
    with serving(app, monkeypatch) as url:
        body = {"file": "ask.json", "input": {}}
        started = httpx.post(f"{url}/api/runs", json=body)
        assert started.status_code == 202, started.text
        run = _finished(url, started.json()["run_id"])
    assert run["status"] == "succeeded", run["error"]
    assert [(c["server"], c["tool"], c["status"]) for c in run["tool_calls"]] == [
        (OWN_MCP_SERVER, "get_lessons", "succeeded")
    ]
    assert "Be brief." in llm.tool_results(1)[0]


#: A Studio whose worker imports the MCP SDK at once, as with a queued run that calls a tool, and
#: that goes on while the worker is in the middle of it
STARTS_BESIDE_A_WORKER = """
import sys, threading, time
from fastapi.testclient import TestClient
from tyrocraft.application.context import AppContext
from tyrocraft.core import mcp_tools
from tyrocraft.studio import create_app

assert "mcp" not in sys.modules, "imported too early for this test"
failed, threads = [], []

def use_a_tool():
    try:
        mcp_tools._mcp().Client
    except BaseException as e:
        failed.append(repr(e))

def worker(ctx):
    threads.append(threading.Thread(target=use_a_tool))
    threads[-1].start()
    while "mcp" not in sys.modules and threads[-1].is_alive():
        time.sleep(0.0005)

AppContext.worker = worker
with TestClient(create_app(sys.argv[1], schedule_interval_seconds=None)):
    for thread in threads:
        thread.join()
assert threads and not failed, failed
"""


def test_the_studio_starts_while_its_worker_imports_the_sdk(tmp_path: Path) -> None:
    """In a process of its own: here, the SDK is imported already."""
    command = [sys.executable, "-c", STARTS_BESIDE_A_WORKER, str(tmp_path / "s.sqlite")]
    done = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr


def test_websites_are_refused_and_the_setting_switches_it_off(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = create_app(settings_path=tmp_path / "studio.json", store_path=tmp_path / "s.sqlite")
    with serving(app, monkeypatch) as url:

        def status(**headers: str) -> int:
            sent = {**HEADERS, **headers}
            return httpx.post(f"{url}/mcp", json=INITIALIZE, headers=sent).status_code

        assert status() == 200
        assert status(host="studio:8765") == 403  # without a login only this machine
        assert status(origin="http://localhost:6274") == 200
        assert status(origin="http://evil.example") == 403
        assert status(origin="http://evil.example:8765", host="evil.example:8765") == 403
        for value, expected in (("off", 404), (None, 200)):
            saved = httpx.put(f"{url}/api/settings", json={"mcp_server": value})
            assert saved.status_code == 200, saved.text
            assert status() == expected
        wrong = httpx.put(f"{url}/api/settings", json={"mcp_server": "maybe"})
        assert wrong.json()["errors"] == {"mcp_server": "must be on or off"}


class TestConfiguration:
    def test_the_projects_servers_join_the_bundled_one(self, tmp_path: Path) -> None:
        own = tmp_path / "mcp.json"
        own.write_text(json.dumps({"mcpServers": {"crm": {"url": "http://crm/mcp"}}}))
        ctx = AppContext.from_settings(tmp_path / "s.json", mcp_servers=own)
        servers = ctx.mcp_config()
        assert set(servers) == {OWN_MCP_SERVER, "basic-tools", "crm"}
        bundled = servers[OWN_MCP_SERVER]
        assert not bundled.builder and servers["crm"].builder
        assert bundled.has_side_effects("execute_workflow")
        assert not bundled.has_side_effects("propose_lesson_change")

        ctx.settings.mcp_server = "off"
        assert set(ctx.mcp_config()) == {"basic-tools", "crm"}
        own.write_text("{")
        with pytest.raises(MCPConfigError):
            ctx.mcp_config()

    def test_a_server_of_the_same_name_replaces_it(self, tmp_path: Path) -> None:
        servers = {OWN_MCP_SERVER: {"url": "http://elsewhere/mcp"}}
        ctx = AppContext.from_settings(tmp_path / "s.json", mcp_servers=servers)
        assert ctx.mcp_config()[OWN_MCP_SERVER].url == "http://elsewhere/mcp"

    def test_its_side_effects_are_tools_it_has(self, tmp_path: Path) -> None:
        import asyncio

        from tyrocraft.interfaces.client import AsyncLocalClient
        from tyrocraft.mcp_server import build_server

        ctx = AppContext.from_settings(tmp_path / "s.json")
        tools = asyncio.run(build_server(AsyncLocalClient(ctx)).list_tools())
        side_effects = ctx.mcp_config()[OWN_MCP_SERVER].side_effect_tools
        assert side_effects <= {tool.name for tool in tools}

    def test_it_is_not_offered_to_the_workflow_builder(self, tmp_path: Path) -> None:
        listed = settings_uc.list_tools(AppContext.from_settings(tmp_path / "s.json"))
        assert OWN_MCP_SERVER not in {tool.server for tool in listed.tools}
        assert listed.error is None  # nor asked: no Studio runs


class TestBasicTools:
    """The bundled ``basic-tools``, started over stdio as in any project."""

    def test_a_tool_node_calls_them_without_a_model(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("TZ", "Asia/Tokyo")  # passed on: "now" is that of this computer
        monkeypatch.setenv("PATH", "/nowhere")  # nor is a "python" on the PATH needed
        ctx = AppContext.from_settings(tmp_path / "s.json")
        with MCPToolManager(ctx.mcp_config()) as manager:
            (spec,) = manager.resolve([{"server": "basic-tools", "tool": "current_time"}])
            assert manager.call(spec, {}).output()["timezone"] == "Asia/Tokyo"
            assert not spec.side_effects

    def test_a_dry_run_of_the_expense_template_reaches_the_approval(self, tmp_path: Path) -> None:
        file = "prebuilt:templates/expense_approval.json"
        settings = tmp_path / "s.json"
        settings.write_text(json.dumps({"store": f"sqlite:///{tmp_path / 's.sqlite'}"}))
        with TestClient(create_app(settings_path=settings)) as client:
            workflow = client.get(f"/api/workflows/{file}").json()
            example = workflow["definition"]["workflow_input"]["examples"][0]
            body = {"file": file, "input": example, "dry_run": True}
            run_id = client.post("/api/runs", json=body).json()["run_id"]
            for _ in range(600):
                run = client.get(f"/api/runs/{run_id}").json()
                if run["status"] in ("succeeded", "failed"):
                    break
                time.sleep(0.05)
        assert run["status"] == "succeeded", run["error"]
        assert "approve" in {node["node_id"] for node in run["nodes"]}  # 132.94 is over 100

    def test_the_workflow_builder_chooses_them(self, tmp_path: Path) -> None:
        """In a project without servers of its own, and without a running Studio."""
        respond = _responder([["basic-tools/calculate"], []])
        engine = WorkflowEngine(
            llm_client=scripted_llm(get_workflow_builder_definition(), respond),
            default_model="gpt-4",
            mcp_servers=AppContext.from_settings(tmp_path / "s.json").mcp_config(),
        )
        result = engine.build(CLARIFIER_OUTPUT, available_models=MODELS)
        assert result.success, result.error
        nodes = {n["node_id"]: n for n in result.output["workflow_definition"]["nodes"]}
        assert nodes["extract_pain_points"]["agent_component"]["tools"] == [
            {"server": "basic-tools", "tool": "calculate"}
        ]


class TestSwitchedOff:
    def _context(self, tmp_path: Path, *off: str) -> AppContext:
        servers = {"calc": build_calc([]), "bad": {"command": "/no/such/tool"}}
        ctx = AppContext.from_settings(tmp_path / "s.json", mcp_servers=servers)
        ctx.settings.mcp_disabled = list(off)
        return ctx

    def test_what_is_off_is_not_offered(self, tmp_path: Path) -> None:
        ctx = self._context(tmp_path, "bad", "calc/add", "basic-tools", "gone", "calc/gone")
        listed = settings_uc.list_tools(ctx)
        assert listed.error is None  # "bad" is not started
        tools = {tool.tool_id for tool in listed.tools}
        assert "calc/lookup" in tools and "calc/add" not in tools
        assert {tool.server for tool in listed.tools} == {"calc"}

    def test_the_list_has_everything_with_its_own_status(self, tmp_path: Path) -> None:
        ctx = self._context(tmp_path, "calc/add", "basic-tools")
        listed = settings_uc.list_mcp_servers(ctx)
        servers = {s.server: s for s in listed.servers}
        assert set(servers) == {OWN_MCP_SERVER, "basic-tools", "calc", "bad"}
        assert servers["bad"].enabled and "bad" in str(servers["bad"].error)
        assert (servers["basic-tools"].enabled, servers["basic-tools"].tools) == (False, [])
        assert servers["basic-tools"].error is None
        assert servers["calc"].source == "yours" and servers["basic-tools"].source == "bundled"
        enabled = {tool.tool: tool.enabled for tool in servers["calc"].tools}
        assert enabled["lookup"] and not enabled["add"]

    def test_an_unreadable_configuration_is_reported(self, tmp_path: Path) -> None:
        ctx = AppContext.from_settings(
            tmp_path / "s.json", mcp_servers={"a b": {"url": "http://x"}}
        )
        listed = settings_uc.list_mcp_servers(ctx)
        assert listed.servers == [] and "Invalid MCP server name" in str(listed.error)

    @pytest.mark.parametrize(
        "off, problem",
        [
            ("calc", "MCP server 'calc' is switched off in the settings"),
            ("calc/add", "Tool 'add' of MCP server 'calc' is switched off in the settings"),
        ],
    )
    def test_a_workflow_that_names_it_does_not_start(
        self, tmp_path: Path, off: str, problem: str
    ) -> None:
        servers = self._context(tmp_path, off).mcp_config()
        llm = ScriptedLLM(_answer(answer="1"))
        engine = WorkflowEngine(llm_client=llm.client, default_model="m", mcp_servers=servers)
        workflow = _workflow(_task("ask", [{"server": "calc", "tool": "add"}]))
        result = engine.execute(workflow, {})
        assert not result.success and problem in str(result.error)
        llm.client.chat.completions.create.assert_not_called()
        with MCPToolManager(servers) as manager, pytest.raises(MCPConfigError, match=problem):
            manager.resolve([{"server": "calc", "tool": "add"}])

    def test_saving_applies_at_once(self, tmp_path: Path) -> None:
        ctx = AppContext.from_settings(tmp_path / "s.json", settings_path=tmp_path / "studio.json")
        assert settings_uc.list_tools(ctx).tools
        settings_uc.save_settings(ctx, {"store": "s.json", "mcp_disabled": ["basic-tools"]})
        assert settings_uc.list_tools(ctx).tools == []
        with pytest.raises(Invalid) as invalid:
            settings_uc.save_settings(ctx, {"store": "s.json", "mcp_disabled": "calc"})
        assert "mcp_disabled" in str(invalid.value.errors)

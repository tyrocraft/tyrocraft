"""Tests for the Studio's own MCP server at /mcp and the bundled mcp.json that names it."""

import json
import socket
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

from agent_framework.application import settings as settings_uc  # noqa: E402
from agent_framework.application.context import MCP_URL_VARIABLE, AppContext  # noqa: E402
from agent_framework.core import NodeMemory  # noqa: E402
from agent_framework.core.mcp_tools import MCPConfigError  # noqa: E402
from agent_framework.studio import create_app  # noqa: E402
from agent_framework.tests.test_mcp_tools import (  # noqa: E402
    ScriptedLLM,
    _answer,
    _message,
    _task,
    _workflow,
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
    workflow = _workflow(_task("ask", [{"server": "agent-framework", "tool": "get_lessons"}]))
    (tmp_path / "ask.json").write_text(json.dumps(workflow))
    llm = ScriptedLLM(_message(calls=[("agent-framework__get_lessons", {})]), _answer(answer="1"))
    app = create_app(tmp_path / "s.sqlite", tmp_path, llm_client=llm.client, default_model="m")
    NodeMemory(store=app.state.ctx.run_store()).propose("wf", "a", "Be brief.", "r1")
    with serving(app, monkeypatch) as url:
        body = {"file": "ask.json", "input": {}}
        started = httpx.post(f"{url}/api/runs", json=body)
        assert started.status_code == 202, started.text
        run = _finished(url, started.json()["run_id"])
    assert run["status"] == "succeeded", run["error"]
    assert [(c["server"], c["tool"], c["status"]) for c in run["tool_calls"]] == [
        ("agent-framework", "get_lessons", "succeeded")
    ]
    assert "Be brief." in llm.tool_results(1)[0]


def test_websites_are_refused_and_the_setting_switches_it_off(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app = create_app(settings_path=tmp_path / "studio.json", store_path=tmp_path / "s.sqlite")
    with serving(app, monkeypatch) as url:

        def status(**headers: str) -> int:
            sent = {**HEADERS, **headers}
            return httpx.post(f"{url}/mcp", json=INITIALIZE, headers=sent).status_code

        assert status() == 200
        assert status(host="studio:8765") == 200  # a worker or client on another machine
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
        assert set(servers) == {"agent-framework", "crm"}
        bundled = servers["agent-framework"]
        assert not bundled.builder and servers["crm"].builder
        assert bundled.has_side_effects("execute_workflow")
        assert not bundled.has_side_effects("suggest_lesson_change")

        ctx.settings.mcp_server = "off"
        assert set(ctx.mcp_config()) == {"crm"}
        own.write_text("{")
        with pytest.raises(MCPConfigError):
            ctx.mcp_config()

    def test_a_server_of_the_same_name_replaces_it(self, tmp_path: Path) -> None:
        servers = {"agent-framework": {"url": "http://elsewhere/mcp"}}
        ctx = AppContext.from_settings(tmp_path / "s.json", mcp_servers=servers)
        assert ctx.mcp_config()["agent-framework"].url == "http://elsewhere/mcp"

    def test_its_side_effects_are_tools_it_has(self, tmp_path: Path) -> None:
        import asyncio

        from agent_framework.interfaces.client import AsyncLocalClient
        from agent_framework.mcp_server import build_server

        ctx = AppContext.from_settings(tmp_path / "s.json")
        tools = asyncio.run(build_server(AsyncLocalClient(ctx)).list_tools())
        side_effects = ctx.mcp_config()["agent-framework"].side_effect_tools
        assert side_effects <= {tool.name for tool in tools}

    def test_it_is_not_offered_to_the_workflow_builder(self, tmp_path: Path) -> None:
        listed = settings_uc.list_tools(AppContext.from_settings(tmp_path / "s.json"))
        assert (listed.tools, listed.error) == ([], None)  # nor asked: no Studio runs

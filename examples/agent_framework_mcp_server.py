#!/usr/bin/env python3
"""The agent framework's MCP server (``agent-framework mcp``) on the bundled example workflows.

The server's tools list, describe, validate, save, build and run workflows and
follow the runs (see ``agent_framework/mcp_server.py``). This script serves the
bundled examples with a temporary store over stdio, e.g. registered with Claude Code:

    claude mcp add agent-framework -- python /path/to/agent-framework/examples/agent_framework_mcp_server.py

For your own workflows and store, register ``agent-framework mcp --settings
./studio.json`` (or the studio's other flags) instead. Real runs need a model:
with ``OPENAI_BASE_URL`` (and ``OPENAI_MODEL``) set, this script passes them on
as ``--base-url`` and ``--model``; without, only dry runs (``dry_run: true``) start.

See it work without a client (calls the tools in-process, with dry runs):

    python examples/agent_framework_mcp_server.py --demo
"""

import argparse
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from mcp import Client

from agent_framework import cli
from agent_framework.application.context import AppContext
from agent_framework.interfaces.client import AsyncLocalClient
from agent_framework.mcp_server import build_server

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / "agent_framework" / "workflows" / "templates"


def structured(result: Any) -> Any:
    """A tool result's structured content, unwrapped from ``{"result": ...}`` if mcp wrapped it."""
    content = result.structured_content or {}
    return content.get("result", content)


async def call(client: Client, tool: str, **arguments: Any) -> Any:
    """Call a tool and print the call and (the start of) its result."""
    result = await client.call_tool(tool, arguments)
    print(f"\n{tool}({json.dumps(arguments)[:100]}):")
    if result.is_error:
        print("  error:", result.content[0].text)  # type: ignore[union-attr]
        return None
    value = structured(result)
    lines = json.dumps(value, indent=2).splitlines()
    print("\n".join("  " + line for line in lines[:15]))
    if len(lines) > 15:
        print(f"  ... ({len(lines) - 15} more lines)")
    return value


async def finished(client: Client, run_id: str) -> None:
    """Wait for a run (and its build) to finish, then show its status."""
    while True:
        result = await client.call_tool("get_execution_status", {"run_id": run_id})
        status = structured(result)
        build = status["build"] or {}
        if status["status"] not in ("running", "suspended") and build.get("status") != "building":
            break
        await asyncio.sleep(0.1)
    await call(client, "get_execution_status", run_id=run_id)


async def demo(store: str) -> None:
    """get_workflows > get_workflow_definition > execute_workflow > get_execution_status, and more."""
    async with AsyncLocalClient(AppContext.from_settings(store, WORKFLOWS_DIR)) as local:
        async with Client(build_server(local)) as client:
            tools = await client.list_tools()
            print("Tools:", ", ".join(tool.name for tool in tools.tools))
            await call(client, "get_workflows")
            file = "single_task_summary.json"
            given = await call(client, "get_workflow_definition", file=file, type="input")
            started = await call(
                client, "execute_workflow", file=file, workflow_input=given["example"], dry_run=True
            )
            await finished(client, started["run_id"])
            await call(client, "execute_workflow", file=file, workflow_input=given["example"])
            await call(client, "validate_workflow", workflow={"workflow_id": "broken"})
            build = await call(
                client,
                "build_workflow",
                task_name="Summarize support tickets",
                task_description="Summarize a support ticket in three sentences for the team lead.",
                dry_run=True,
            )
            await finished(client, build["run_id"])


def main() -> None:
    parser = argparse.ArgumentParser(description="The agent framework's MCP server, on examples")
    parser.add_argument("--demo", action="store_true", help="call the tools in-process and exit")
    demo_only = parser.parse_args().demo
    with tempfile.TemporaryDirectory() as directory:
        store = str(Path(directory) / "status.json")
        if demo_only:
            asyncio.run(demo(store))
            return
        flags = ["mcp", "--store", store, "--workflows", str(WORKFLOWS_DIR)]
        for flag, variable in (("--base-url", "OPENAI_BASE_URL"), ("--model", "OPENAI_MODEL")):
            if os.environ.get(variable):
                flags += [flag, os.environ[variable]]
        cli.main(flags)  # stdio


if __name__ == "__main__":
    main()

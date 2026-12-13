#!/usr/bin/env python3
"""An MCP server that exposes the agent framework itself to MCP clients.

Tools:

- ``list_workflows``: the bundled example workflows
- ``validate_workflow``: validate a workflow definition, without running it
- ``get_execution_plan``: execution order, parallel groups and critical path
  of the top-level nodes, plus the nodes each container runs
- ``execute_workflow``: run a workflow and return its output and per-node results

A ``workflow`` argument is either the name of a bundled example (e.g.
``support_ticket_triage``) or a complete workflow definition (a JSON object).

Listing, validating and planning need no LLM. Running needs one: with
``OPENAI_BASE_URL`` set, nodes call that OpenAI-compatible server, on the model
``OPENAI_MODEL`` unless a node chooses one (optionally with ``OPENAI_API_KEY`` and a
model registry at ``MODEL_REGISTRY_DB``); without it, a
stand-in answers each node with a minimal valid output (``fake_llm.schema_llm``),
which shows the control flow but not real results.

Run it over stdio, e.g. registered with Claude Code:

    claude mcp add agent-framework -- python /path/to/agent-framework/examples/agent_framework_mcp_server.py

or see it work without a client (calls each tool once, in-process):

    python examples/agent_framework_mcp_server.py --demo
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from fake_llm import schema_llm
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from openai import OpenAI

from agent_framework.core import WorkflowEngine

WORKFLOWS_DIR = Path(__file__).resolve().parents[1] / "agent_framework" / "examples" / "workflows"

Workflow = Union[str, Dict[str, Any]]


def bundled_workflows() -> Dict[str, Path]:
    return {path.stem: path for path in sorted(WORKFLOWS_DIR.glob("*.json"))}


def load_workflow(workflow: Workflow) -> Dict[str, Any]:
    """A workflow definition, from a bundled example name or as given."""
    if isinstance(workflow, dict):
        return workflow
    paths = bundled_workflows()
    path = paths.get(workflow.removesuffix(".json"))
    if path is None:
        raise ToolError(f"no bundled workflow '{workflow}'; available: {', '.join(paths)}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)  # type: ignore[no-any-return]


def create_engine() -> WorkflowEngine:
    base_url = os.environ.get("OPENAI_BASE_URL")
    if not base_url:
        return WorkflowEngine(llm_client=schema_llm(), default_model="local-model")
    client = OpenAI(base_url=base_url, api_key=os.environ.get("OPENAI_API_KEY", "not-needed"))
    return WorkflowEngine(
        llm_client=client,
        model_registry_path=os.environ.get("MODEL_REGISTRY_DB"),
        default_model=os.environ.get("OPENAI_MODEL"),
    )


def build_server() -> MCPServer:
    # MCPServer configures the root logger; at INFO it would log every engine event
    server = MCPServer("agent-framework", log_level="WARNING")

    @server.tool()
    def list_workflows() -> List[Dict[str, Any]]:
        """List the bundled example workflows, with what they do and whether they have example input."""
        workflows = []
        for name, path in bundled_workflows().items():
            with open(path, encoding="utf-8") as f:
                definition = json.load(f)
            workflows.append(
                {
                    "name": name,
                    "workflow_name": definition.get("workflow_name"),
                    "description": definition.get("description"),
                    "execution_strategy": definition.get("execution_strategy"),
                    "nodes": len(definition.get("nodes", [])),
                    "has_example_input": bool(definition["workflow_input"].get("examples")),
                }
            )
        return workflows

    @server.tool()
    def validate_workflow(workflow: Workflow) -> Dict[str, Any]:
        """Validate a workflow (a bundled example name or a definition) without running it."""
        valid, errors = create_engine().validate(load_workflow(workflow))
        return {"valid": valid, "errors": errors}

    @server.tool()
    def get_execution_plan(workflow: Workflow) -> Dict[str, Any]:
        """The execution order, parallel groups and critical path of a workflow, without running it."""
        return create_engine().get_execution_plan(load_workflow(workflow))

    @server.tool()
    def execute_workflow(
        workflow: Workflow, workflow_input: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Run a workflow. Without workflow_input, uses the workflow's first example input."""
        definition = load_workflow(workflow)
        if workflow_input is None:
            examples = definition["workflow_input"].get("examples") or []
            if not examples:
                raise ToolError("this workflow has no example input; pass workflow_input")
            workflow_input = examples[0]
        result = create_engine().execute(definition, workflow_input)
        return {
            "success": result.success,
            "error": result.error,
            "llm": os.environ.get("OPENAI_BASE_URL") or "stand-in (minimal valid outputs)",
            "output": result.output,
            "execution_time_ms": round(result.execution_time_ms),
            "nodes": {
                node_id: {"success": node.success, "error": node.error}
                for node_id, node in result.node_results.items()
            },
        }

    return server


async def demo() -> None:
    """Call each tool once through an in-process MCP client."""
    async with Client(build_server()) as client:
        tools = await client.list_tools()
        print("Tools:", ", ".join(tool.name for tool in tools.tools))
        calls = [
            ("list_workflows", {}),
            ("validate_workflow", {"workflow": "support_ticket_triage"}),
            ("validate_workflow", {"workflow": {"workflow_id": "broken"}}),
            ("get_execution_plan", {"workflow": "parallel_analysis_workflow"}),
            ("execute_workflow", {"workflow": "single_task_summary"}),
            ("execute_workflow", {"workflow": "no_such_workflow"}),
        ]
        for name, arguments in calls:
            result = await client.call_tool(name, arguments)
            print(f"\n{name}({json.dumps(arguments)}):")
            if result.is_error:
                print("  error:", result.content[0].text)  # type: ignore[union-attr]
            else:
                structured = result.structured_content or {}
                text = json.dumps(structured.get("result", structured), indent=2)
                lines = text.splitlines()
                print("\n".join("  " + line for line in lines[:25]))
                if len(lines) > 25:
                    print(f"  ... ({len(lines) - 25} more lines)")


def main() -> None:
    parser = argparse.ArgumentParser(description="The agent framework as an MCP server")
    parser.add_argument("--demo", action="store_true", help="call each tool once and exit")
    if parser.parse_args().demo:
        asyncio.run(demo())
    else:
        build_server().run()  # stdio


if __name__ == "__main__":
    main()

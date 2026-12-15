"""The agent framework as an MCP server: build, store, run and follow workflows.

``agent-framework mcp`` serves it over stdio (or ``--http``: streamable HTTP on
localhost), with the Workflow Studio's settings and flags: the same workflows
(the workflows directory or the store, plus the prebuilt ones), LLM, model
registry and MCP servers. Runs are recorded in the store like runs started in the
Studio, which shows them; human nodes ask in its Inbox. Schedules are left to
the Studio.

The tools call the Studio's HTTP API in-process (:func:`build_server`):

- ``get_workflows``: the stored and prebuilt workflows (``file``, ``workflow_id``,
  ``valid``, ...)
- ``get_workflow_definition(file, type)``: the definition (``full``), or its
  input or output JSON Schema with ``$ref`` resolved (``input`` also gives an
  ``example``)
- ``validate_workflow(workflow)``: errors and execution plan of a definition
- ``save_workflow(file, workflow)``: store a valid definition (never
  overwrites a file; in the store, adds a revision)
- ``build_workflow(task_name, task_description, clarifications)``: build a
  workflow from a task with the prebuilt workflow builder, in the background
- ``execute_workflow(file, workflow_input)``: start a run in the background
- ``get_execution_status(run_id)``: status, output, nodes, open escalations and,
  for a build, the built definition
- ``cancel_execution(run_id)``: cancel a running or suspended run

A tool whose request the Studio refuses fails with the Studio's error.
``dry_run`` answers every task node with the smallest valid output for its
schema: no LLM, placeholder results.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, AsyncIterator, Dict, List, Literal, Optional
from urllib.parse import quote

import httpx2
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.applications import Starlette

#: Who cancels a run through the MCP server, as the run's records say
RESPONDER = "mcp"

Run = Dict[str, Any]


def _task(
    task_name: str, task_description: str, clarifications: List[Dict[str, str]]
) -> Dict[str, Any]:
    """Task clarifier output for a task given outright."""
    return {
        "task_specification": {
            "task_name": task_name,
            "task_description": task_description,
            "clarification_history": clarifications,
        },
        "readiness_assessment": {
            "is_complete": True,
            "completeness_score": 100,
            "confidence": "high",
        },
        "metadata": {
            "conversation_turns": max(1, len(clarifications)),
            "clarification_timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            "clarifier_version": "1.0",
            "total_clarification_time": {"value": 0, "unit": "seconds"},
        },
    }


def _status(run: Run) -> Run:
    """The parts of a Studio run (``/api/runs/{run_id}``) an MCP client acts on."""
    build = run["build"]
    # A build_workflow run's own output is the builder's working; its result is the build
    built_here = bool(build) and build.get("build_run_id") == run["run_id"]
    output = (
        None if built_here else next((p for p in run["payloads"] if p["kind"] == "output"), None)
    )
    return {
        **{
            key: run.get(key)
            for key in (
                "run_id",
                "workflow_id",
                "workflow_file",
                "status",
                "error",
                "started_at",
                "finished_at",
                "duration_ms",
            )
        },
        "output": output["data"] if output else None,
        "output_truncated": bool(output and output["truncated"]),
        "nodes": [
            {key: node.get(key) for key in ("node_id", "node_type", "status", "error")}
            for node in run["nodes"]
        ],
        "escalations": [
            {key: e.get(key) for key in ("escalation_id", "node_id", "status", "reason")}
            for e in run["escalations"]
            if e.get("status") in ("open", "claimed")
        ],
        "build": build
        and {
            key: build.get(key)
            for key in ("status", "workflow_definition", "validation", "error", "build_run_id")
        },
    }


def build_server(app: Starlette) -> MCPServer:
    """An MCP server whose tools call ``app``, a Studio (``create_app()``), in-process.

    Create the app with ``schedule_interval_seconds=None``: a Studio serving the
    same store runs the schedules.
    """
    clients: List[httpx2.AsyncClient] = []

    @asynccontextmanager
    async def lifespan(server: MCPServer) -> AsyncIterator[None]:
        async with app.router.lifespan_context(app):
            transport = httpx2.ASGITransport(app)
            async with httpx2.AsyncClient(transport=transport, base_url="http://studio") as client:
                clients.append(client)
                try:
                    yield
                finally:
                    clients.remove(client)

    async def studio(method: str, path: str, body: Optional[Dict[str, Any]] = None) -> Any:
        response = await clients[-1].request(method, path, json=body)
        document = response.json()
        if response.is_error:
            errors = document.get("errors")
            raise ToolError(document["error"] + (f": {'; '.join(errors)}" if errors else ""))
        return document

    def workflow_path(file: str) -> str:
        return "/api/workflows/" + quote(file, safe="/:")

    # MCPServer configures the root logger; at INFO it would log every engine event
    server = MCPServer("agent-framework", log_level="WARNING", lifespan=lifespan)

    @server.tool()
    async def get_workflows() -> Dict[str, Any]:
        """List the stored workflows, then the prebuilt ones, by file.

        Pass a ``file`` to get_workflow_definition and execute_workflow.
        """
        listing = await studio("GET", "/api/workflows")
        return {"workflows": listing["workflows"]}

    @server.tool()
    async def get_workflow_definition(
        file: str, type: Literal["full", "input", "output"] = "full"
    ) -> Dict[str, Any]:
        """A workflow's definition (``full``), or its input or output JSON Schema.

        ``input`` also gives an ``example`` input to start from: the first
        example, else every property with placeholder values.
        """
        detail = await studio("GET", workflow_path(file))
        if type == "input":
            return {
                "file": file,
                "schema": detail["input_schema"],
                "example": detail["run"]["input"],
            }
        if type == "output":
            return {"file": file, "schema": detail["output_schema"]}
        keys = ("file", "prebuilt", "revision", "definition", "valid", "errors", "plan")
        return {key: detail[key] for key in keys}

    @server.tool()
    async def validate_workflow(workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Validate a workflow definition without storing or running it.

        Gives ``valid``, ``errors``, ``unchecked_references`` (hook and handler
        names only a running engine can check) and, if valid, the execution ``plan``.
        """
        detail = await studio("POST", "/api/validate", workflow)
        keys = ("valid", "errors", "unchecked_references", "plan")
        return {key: detail[key] for key in keys}

    @server.tool()
    async def save_workflow(file: str, workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Store a valid workflow definition as ``file`` (a relative path ending in .json).

        Files are never overwritten; with the store, saving an existing file adds
        a revision. Prebuilt workflows are read-only.
        """
        saved = await studio("POST", workflow_path(file), workflow)
        return {key: saved.get(key) for key in ("file", "revision", "valid", "errors")}

    @server.tool()
    async def build_workflow(
        task_name: str,
        task_description: str,
        clarifications: Optional[List[Dict[str, str]]] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Start building a workflow for a task with the prebuilt workflow builder.

        ``clarifications``: ``{"question", "answer"}`` pairs that pin the task
        down. Returns a ``run_id``: get_execution_status gives the built
        ``workflow_definition`` under ``build`` once its status is
        ``succeeded``; save it with save_workflow.
        """
        task = _task(task_name, task_description, clarifications or [])
        return await studio("POST", "/api/builds", {"task": task, "dry_run": dry_run})  # type: ignore[no-any-return]

    @server.tool()
    async def execute_workflow(
        file: str, workflow_input: Dict[str, Any], dry_run: bool = False
    ) -> Dict[str, Any]:
        """Start a run of a workflow; returns its ``run_id`` at once.

        ``workflow_input`` must match the workflow's input schema
        (get_workflow_definition with ``type="input"``). Follow the run with
        get_execution_status.
        """
        body = {"file": file, "input": workflow_input, "dry_run": dry_run}
        return await studio("POST", "/api/runs", body)  # type: ignore[no-any-return]

    @server.tool()
    async def get_execution_status(run_id: str) -> Dict[str, Any]:
        """A run's ``status`` (running, suspended, succeeded, failed or cancelled) and outcome.

        Also its ``output``, ``nodes``, open ``escalations`` (a suspended run
        waits for a person in the Studio's Inbox) and, for build_workflow, the
        ``build``.
        """
        return _status(await studio("GET", f"/api/runs/{quote(run_id, safe='')}"))

    @server.tool()
    async def cancel_execution(run_id: str) -> Dict[str, Any]:
        """Cancel a running or suspended run, and its open escalations."""
        path = f"/api/runs/{quote(run_id, safe='')}/cancel"
        return await studio("POST", path, {"responder": RESPONDER})  # type: ignore[no-any-return]

    return server

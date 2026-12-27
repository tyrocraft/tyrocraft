"""The agent framework as an MCP server: build, store, run and follow workflows.

The Workflow Studio serves it at ``/mcp`` (:mod:`agent_framework.studio.mcp`), and
``agent-framework mcp`` without a Studio, over stdio (or ``--http``: streamable HTTP on
localhost), with the Workflow Studio's settings and flags: the same workflows
(the workflows directory or the store, plus the prebuilt ones), LLM, model
registry and MCP servers. Runs are recorded in the store like runs started in the
Studio, which shows them; human nodes ask in its Inbox. Schedules are left to
the Studio.

The tools await an :class:`~agent_framework.interfaces.client.AsyncClient`
(:func:`build_server`): an ``AsyncLocalClient`` running the use cases in-process,
or with ``--server URL`` an ``AsyncHttpClient`` calling a running Studio:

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
- ``get_execution_events(run_id, after)``: the run's events (status changes of
  the run, its nodes, escalations and build) after the cursor ``after``, and
  whether it has finished
- ``resume_execution(run_id, file, preview, from_node)``: resume a failed, cancelled or
  abandoned run as a new run, also with a changed version of its workflow or from an
  earlier node
- ``cancel_execution(run_id)``: cancel a running or suspended run
- ``get_runs(workflow_id, status, limit)``: the newest runs, also those started elsewhere
- ``get_workflow_analytics(workflow_id, node_id, last)``: how well a workflow and its nodes
  do; for one node, by model, prompt and lessons, with its most frequent errors
- ``get_recommendations(workflow_id)``: changes the runs' statistics speak for
- ``get_lessons(workflow_id, status)``: what nodes learned from earlier runs, and whether
  it helps
- ``get_decisions(workflow_id, limit)``: what people accepted and declined of what was
  suggested, and how often
- ``propose_lesson(run_id, node_id, lesson)``: suggest a lesson
- ``suggest_lesson_change(lesson_id, action, reason, text, duplicates)``: suggest to reword,
  merge or delete a lesson, or to approve or reject a proposed one
- ``propose_recommendation(workflow_id, node_id, kind, change, reason, system_prompt)``:
  recommend to change a node's system prompt or output schema. Only people decide: no
  tool changes the lessons or prompts in use
- ``get_improvement_targets(scope, limit)``, ``get_improvement_evidence(target_id)`` and
  ``record_improvement_review(target_id, summary)``: what to improve next, what is known
  about it, and that it was reviewed (the prebuilt improvement workflows use them)

A tool whose request the client refuses (an ``ApplicationError``) fails with its
error.
``dry_run`` answers every task node with the smallest valid output for its
schema: no LLM, placeholder results.
"""

import re
from difflib import get_close_matches
from typing import (
    Annotated,
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    List,
    Literal,
    Optional,
    TypeVar,
)

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools import Tool
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from agent_framework.application.errors import ApplicationError, NotFound
from agent_framework.application.models import dump
from agent_framework.application.runs import DRY_RUN_TAG, given_task
from agent_framework.interfaces.client.protocol import AsyncClient

#: Who cancels a run or proposes a lesson through the MCP server, as the records say
RESPONDER = "mcp"

Run = Dict[str, Any]
F = TypeVar("F", bound=Callable[..., Any])

RunStatus = Literal[
    "queued", "running", "suspended", "succeeded", "failed", "cancelled", "abandoned"
]


#: What get_runs returns of a run
_RUN_KEYS = (
    "run_id",
    "workflow_id",
    "version",
    "status",
    "error",
    "tags",
    "started_at",
    "finished_at",
    "duration_ms",
    "nodes_failed",
    "parent_run_id",
    "resumed_from",
)


def _is_dry_run(run: Run) -> bool:
    return DRY_RUN_TAG in (run.get("tags") or [])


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
                "tags",
                "started_at",
                "finished_at",
                "duration_ms",
            )
        },
        "dry_run": _is_dry_run(run),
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


def _proposer(name: Optional[str]) -> str:
    """Who a proposal is recorded to be from: always an MCP client, whatever it calls itself."""
    if name is None:
        return RESPONDER
    if not re.fullmatch(r"[\w-]{1,40}", name):
        raise ToolError("proposed_by takes 1 to 40 letters, digits, - and _")
    return f"{RESPONDER}:{name}"


def tool_error(error: ApplicationError) -> ToolError:
    """The MCP tool error for a refused request: its message, then its individual errors."""
    errors = error.errors
    if isinstance(errors, dict):
        errors = [f"{field}: {problem}" for field, problem in errors.items()]
    return ToolError(error.message + (f": {'; '.join(errors)}" if errors else ""))


#: What a tool does to the project, for clients that ask before a call. Explicit, as a tool
#: without hints counts as destructive. ``open_world_hint``: runs call models and other tools
READS = ToolAnnotations(read_only_hint=True, open_world_hint=False)
ADDS = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
ADDS_OUTSIDE = ADDS.model_copy(update={"open_world_hint": True})
ACTS = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=True)
ACTS_HERE = ACTS.model_copy(update={"open_world_hint": False})


class _StrictTool(Tool):
    """A tool that refuses arguments it doesn't have: the SDK ignores them, so that a
    misspelled ``dry_run`` would start a real run."""

    async def run(self, arguments: Dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        takes = list(self.parameters.get("properties", {}))
        if unknown := [name for name in arguments if name not in takes]:
            raise ToolError(
                f"{self.name} has no argument {', '.join(map(repr, unknown))}; "
                f"it takes: {', '.join(takes) or 'none'}"
            )
        return await super().run(arguments, *args, **kwargs)


def _similar(name: str, known: Iterable[str]) -> str:
    """The end of an error about an unknown ``name``: the closest known ones, else some."""
    known = sorted(set(known))
    choices = get_close_matches(name, known, n=3, cutoff=0.5) or known[:10]
    return f"; did you mean: {', '.join(choices)}" if choices else ""


def build_server(client: AsyncClient) -> MCPServer:
    """An MCP server whose tools call ``client``; the caller closes the client.

    An ``AsyncLocalClient`` never runs schedules: a Studio serving the same store does.
    """

    async def call(operation: Callable[..., Awaitable[BaseModel]], *args: Any) -> Dict[str, Any]:
        """The operation's result as JSON data (``ApplicationError`` as a tool error)."""
        try:
            return dump(await operation(*args))
        except ApplicationError as e:
            raise tool_error(e) from e

    tools: List[Tool] = []

    def tool(title: str, annotations: ToolAnnotations) -> Callable[[F], F]:
        def add(function: F) -> F:
            added = _StrictTool.from_function(function, title=title, annotations=annotations)
            added.parameters["additionalProperties"] = False
            tools.append(added)
            return function

        return add

    async def known_file(
        operation: Callable[..., Awaitable[BaseModel]], *args: Any
    ) -> Dict[str, Any]:
        """:func:`call` with a workflow file first; an unknown one names similar ones."""
        try:
            return dump(await operation(*args))
        except NotFound as e:
            files = [w["file"] for w in (await call(client.list_workflows))["workflows"]]
            if args[0] in files:
                raise tool_error(e) from e
            raise ToolError(e.message + _similar(args[0], files)) from e
        except ApplicationError as e:
            raise tool_error(e) from e

    async def check_workflow(workflow_id: str) -> None:
        """Refuse a ``workflow_id`` that no workflow and no run has."""
        if (await call(client.list_runs, workflow_id, None, 1))["runs"]:
            return
        listed = (await call(client.list_workflows))["workflows"]
        ids = [w["workflow_id"] for w in listed if w.get("workflow_id")]
        if workflow_id not in ids:
            raise ToolError(f"No workflow has the ID '{workflow_id}'{_similar(workflow_id, ids)}")

    @tool("List workflows", READS)
    async def get_workflows() -> Dict[str, Any]:
        """List the stored workflows, then the prebuilt ones, by file.

        Pass a ``file`` to get_workflow_definition and execute_workflow.
        """
        listing = await call(client.list_workflows)
        return {"workflows": listing["workflows"]}

    @tool("Get a workflow's definition", READS)
    async def get_workflow_definition(
        file: str, type: Literal["full", "input", "output"] = "full"
    ) -> Dict[str, Any]:
        """A workflow's definition (``full``), or its input or output JSON Schema.

        ``input`` also gives an ``example`` input to start from: the first
        example, else every property with placeholder values.
        """
        detail = await known_file(client.get_workflow, file)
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

    @tool("Validate a workflow", READS)
    async def validate_workflow(workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Validate a workflow definition without storing or running it.

        Gives ``valid``, ``errors``, ``unchecked_references`` (hook and handler
        names only a running engine can check) and, if valid, the execution ``plan``.
        """
        detail = await call(client.validate_workflow, workflow)
        keys = ("valid", "errors", "unchecked_references", "plan")
        return {key: detail[key] for key in keys}

    @tool("Save a workflow", ADDS)
    async def save_workflow(file: str, workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Store a valid workflow definition as ``file`` (a relative path ending in .json).

        Files are never overwritten; with the store, saving an existing file adds
        a revision. Prebuilt workflows are read-only.
        """
        saved = await call(client.save_workflow, file, workflow)
        return {key: saved.get(key) for key in ("file", "revision", "valid", "errors")}

    @tool("Build a workflow", ADDS_OUTSIDE)
    async def build_workflow(
        task_name: str,
        task_description: str,
        clarifications: Optional[List[Dict[str, str]]] = None,
        dry_run: bool = False,
        without_model: bool = False,
    ) -> Dict[str, Any]:
        """Start building a workflow for a task with the prebuilt workflow builder.

        ``clarifications``: ``{"question", "answer"}`` pairs that pin the task
        down. ``without_model``: build only a workflow that runs without a model (tool
        calls, people and control flow), else fail. Returns a ``run_id``: get_execution_status gives the built
        ``workflow_definition`` under ``build`` once its status is
        ``succeeded``; save it with save_workflow.
        """
        task = given_task(task_name, task_description, clarifications or [])
        return await call(client.start_build, task, dry_run, without_model)

    @tool("Run a workflow", ACTS)
    async def execute_workflow(
        file: str, workflow_input: Dict[str, Any], dry_run: bool = False
    ) -> Dict[str, Any]:
        """Start a run of a workflow; returns its ``run_id`` at once.

        ``workflow_input`` must match the workflow's input schema
        (get_workflow_definition with ``type="input"``). Follow the run with
        get_execution_status.
        """
        return await known_file(client.start_run, file, workflow_input, dry_run)

    @tool("Get a run's status", READS)
    async def get_execution_status(run_id: str) -> Dict[str, Any]:
        """A run's ``status`` (running, suspended, succeeded, failed or cancelled) and outcome.

        Also its ``output``, ``nodes``, open ``escalations`` (a suspended run
        waits for a person in the Studio's Inbox) and, for build_workflow, the
        ``build``. ``dry_run``: no model and no person was asked, the output is a
        placeholder, not a result.
        """
        return _status(await call(client.get_run, run_id))

    @tool("Get a run's events", READS)
    async def get_execution_events(
        run_id: str, after: Annotated[int, Field(ge=0)] = 0
    ) -> Dict[str, Any]:
        """The run's events after ``after`` (an event's ``seq``), oldest first:
        status changes of the run, its nodes, escalations and build. Pass
        ``next_after`` as ``after`` to get only newer ones; ``finished``: no more
        will come."""
        return await call(client.run_events, run_id, after)

    @tool("Resume a run", ACTS)
    async def resume_execution(
        run_id: str,
        file: Optional[str] = None,
        preview: bool = False,
        from_node: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Resume a failed, cancelled or abandoned run where it ended, as a new run;
        returns the new ``run_id`` at once.

        Its finished nodes are not run again. ``warnings`` names tool calls with
        side effects that may be repeated. ``file``: go on with a changed version of
        the workflow (a file with the same ``workflow_id``); changed nodes and those
        after them run again. ``from_node``: an earlier node that runs again, with
        everything after it. ``preview``: start nothing, return each node's ``action``
        (reuse, continue or run) and the ``files`` and ``from_nodes`` to choose from.
        """
        resume = client.resume_plan if preview else client.resume_run
        return await call(resume, run_id, file, from_node)

    @tool("Cancel a run", ACTS_HERE)
    async def cancel_execution(run_id: str) -> Dict[str, Any]:
        """Cancel a running or suspended run, and its open escalations."""
        return await call(client.cancel_run, run_id, RESPONDER)

    @tool("List runs", READS)
    async def get_runs(
        workflow_id: Optional[str] = None,
        status: Optional[RunStatus] = None,
        limit: Annotated[int, Field(ge=1)] = 20,
    ) -> Dict[str, Any]:
        """The newest runs, of all workflows or one, also those started elsewhere.

        ``dry_run``: its output is a placeholder. Pass a ``run_id`` to
        get_execution_status for its nodes and errors.
        """
        if workflow_id is not None:
            await check_workflow(workflow_id)
        listing = await call(client.list_runs, workflow_id, status, limit)
        return {
            "runs": [
                {**{key: run[key] for key in _RUN_KEYS if key in run}, "dry_run": _is_dry_run(run)}
                for run in listing["runs"]
            ]
        }

    @tool("Get a workflow's analytics", READS)
    async def get_workflow_analytics(
        workflow_id: str, node_id: Optional[str] = None, last: Annotated[int, Field(ge=1)] = 200
    ) -> Dict[str, Any]:
        """How well a workflow and each of its nodes did in its ``last`` runs.

        With rates of success, failure and first passes (valid at the first attempt) and
        ``trend``, what got better or worse. With ``node_id``, that node by model, system
        prompt and lessons (``segments``: with its lessons, or without them at random as
        the control group) and its most frequent ``errors``.
        """
        await check_workflow(workflow_id)
        if node_id is not None:
            return await call(client.node_analysis, workflow_id, node_id, last)
        return await call(client.workflow_analytics, workflow_id, None, last)

    @tool("List recommendations", READS)
    async def get_recommendations(workflow_id: Optional[str] = None) -> Dict[str, Any]:
        """Changes to nodes that the statistics of the runs speak for, with their evidence,
        for each workflow that has any or for one.

        For example a mistake that goes on in spite of its lesson, so that the prompt or
        schema should change (propose_recommendation suggests how). Those with a ``source``
        were proposed and wait for a person. ``uses``: every node that still has the prompt
        to change.
        """
        if workflow_id is None:
            items = (await call(client.list_recommendations))["items"]
        else:
            await check_workflow(workflow_id)
            items = [await call(client.workflow_recommendations, workflow_id)]
        return {
            "workflows": [
                {key: item[key] for key in ("workflow_id", "recommendations")}
                for item in items
                if item["recommendations"]
            ]
        }

    @tool("List lessons", READS)
    async def get_lessons(
        workflow_id: Optional[str] = None,
        status: Optional[Literal["active", "proposed", "rejected"]] = None,
    ) -> Dict[str, Any]:
        """The lessons nodes learned from earlier runs, newest first, of all workflows or one.

        ``text`` (or else ``lesson``) is what the node is told. ``count``: runs with the
        mistake; ``clean_runs``: runs in a row without it since; ``injected``: executions
        told the lesson, ``recurred`` of which made the mistake all the same.
        ``current: false``: not used, the node's prompt or schema changed. ``proposed``
        ones wait for a person's approval.
        """
        listing = await call(client.list_lessons, workflow_id, status)
        if workflow_id is not None and not listing["lessons"]:
            await check_workflow(workflow_id)
        return {"lessons": listing["lessons"]}

    @tool("List decisions", READS)
    async def get_decisions(
        workflow_id: Optional[str] = None, limit: Annotated[int, Field(ge=1)] = 50
    ) -> Dict[str, Any]:
        """What people decided on suggested lessons, changes of lessons and recommendations,
        newest first, of all workflows or one.

        Read it before you suggest anything: don't suggest again what was declined
        (``accepted: false``), nor the same in other words. ``rates``: how many of each
        kind from each source were accepted. ``effect``: the node before and after an
        applied recommendation.
        """
        listing = await call(client.list_decisions, workflow_id, limit)
        if workflow_id is not None and not listing["decisions"]:
            await check_workflow(workflow_id)
        return listing

    @tool("Propose a lesson", ADDS)
    async def propose_lesson(
        run_id: str, node_id: str, lesson: str, proposed_by: Optional[str] = None
    ) -> Dict[str, Any]:
        """Propose a lesson for a task node, from what it did in the run ``run_id``.

        It waits in the Studio's Inbox and is not used before a person approves it. Write
        one general instruction to the node (at most 1000 characters) that holds for any
        input, without data of the run. Check get_lessons and get_decisions first; a lesson proposed before
        is returned with its ``status``. ``proposed_by``: a name of yours, for the
        decision log.
        """
        return await call(client.propose_lesson, run_id, node_id, lesson, _proposer(proposed_by))

    @tool("Suggest to change a lesson", ADDS)
    async def suggest_lesson_change(
        lesson_id: str,
        action: Literal["reword", "merge", "delete", "approve", "reject"],
        reason: str,
        text: Optional[str] = None,
        duplicates: Optional[List[str]] = None,
        proposed_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Suggest a change of a lesson (see get_lessons), for a person to accept or decline.

        ``reword``: tell the node ``text`` instead. ``merge``: delete the ``duplicates``
        (lesson IDs of the same node) in favour of this lesson, with ``text`` as words for
        all. ``delete``: it doesn't help or is wrong. ``approve`` (also as ``text``) or
        ``reject``: for a ``proposed`` lesson. ``reason``: the evidence, for the person who
        decides. The lesson's ``suggestion`` shows what became of it; at most one is open
        per lesson, and one that was declined is not suggested again. ``proposed_by``: a
        name of yours, for the decision log.
        """
        proposer = _proposer(proposed_by)
        return await call(
            client.suggest_lesson_change, lesson_id, action, reason, proposer, text, duplicates
        )

    @tool("Propose a recommendation", ADDS)
    async def propose_recommendation(
        workflow_id: str,
        node_id: str,
        kind: Literal["prompt", "schema"],
        change: str,
        reason: str,
        system_prompt: Optional[str] = None,
        proposed_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Recommend to change a task node's system prompt or output schema, for a person to
        apply or dismiss in the Studio.

        For a mistake that a lesson doesn't prevent, or one that every use of a prompt
        shares. ``change``: what to change, in words; ``reason``: the evidence, for the
        person who decides; ``system_prompt``: with ``prompt``, the whole new prompt. No
        data of the runs in any of them. At most one of each kind waits per node; one that
        was dismissed is not recommended again. ``proposed_by``: a name of yours, for the
        decision log.
        """
        return await call(
            client.propose_recommendation,
            workflow_id,
            node_id,
            kind,
            change,
            reason,
            _proposer(proposed_by),
            system_prompt,
        )

    @tool("List what to improve", READS)
    async def get_improvement_targets(
        scope: Literal["workflows", "nodes"] = "workflows",
        limit: Annotated[int, Field(ge=1)] = 20,
    ) -> Dict[str, Any]:
        """The workflows with something to improve since their last review, the weakest first:
        new errors, proposed lessons, or lessons that may say the same.

        ``nodes``: instead the nodes that several workflows use, with the same system prompt
        and output schema. They are left out of the workflows' own reviews.

        Pass a ``target_id`` to get_improvement_evidence, suggest what helps (propose_lesson,
        suggest_lesson_change, propose_recommendation), then record_improvement_review.
        """
        return await call(client.list_improvement_targets, scope, limit)

    @tool("Get evidence for an improvement", READS)
    async def get_improvement_evidence(target_id: str) -> Dict[str, Any]:
        """What is known about a target's nodes, without data of their runs.

        Each of ``nodes`` is a system prompt and output schema with its ``uses`` in
        workflows: the node's rates, with its lessons and without them, the fields and rules of its ``errors``, its
        ``lessons``, open ``recommendations`` and earlier ``decisions``. ``run_id``: its
        latest run, for propose_lesson. ``related``: the uses of the prompt
        with another ``output_schema``.
        """
        return await call(client.improvement_evidence, target_id)

    @tool("Record a review", ADDS)
    async def record_improvement_review(target_id: str, summary: str) -> Dict[str, Any]:
        """Record that you reviewed a target, with a ``summary`` of what you found:
        get_improvement_targets lists it again once there is something new."""
        return await call(client.record_improvement_review, target_id, summary)

    # MCPServer configures the root logger, unless it has handlers (as in the Studio); at INFO
    # it would log every engine event
    return MCPServer("agent-framework", log_level="WARNING", tools=tools)

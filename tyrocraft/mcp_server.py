"""Tyrocraft as an MCP server: build, store, run and follow workflows.

The Workflow Studio serves it at ``/mcp`` (:mod:`tyrocraft.studio.mcp`), and
``tyrocraft mcp`` without a Studio, over stdio (or ``--http``: streamable HTTP on
localhost), with the Workflow Studio's settings and flags: the same workflows
(the workflows directory or the store, plus the prebuilt ones), LLM, model
registry and MCP servers. Runs are recorded in the store like runs started in the
Studio, which shows them; human nodes ask in its Inbox. Schedules are left to
the Studio.

The tools await an :class:`~tyrocraft.interfaces.client.AsyncClient`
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
- ``get_decisions(workflow_id, limit)``: what people decided on suggestions, and how
  often they accepted them
- ``propose_lesson(run_id, node_id, lesson)``: propose a lesson
- ``propose_lesson_change(lesson_id, action, reason, text, duplicates)``: propose to reword,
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

import asyncio
import json
import logging
import re
from dataclasses import dataclass
from difflib import get_close_matches
from functools import partial
from typing import (
    Annotated,
    Any,
    Awaitable,
    Callable,
    Dict,
    FrozenSet,
    Iterable,
    List,
    Literal,
    Optional,
    Sequence,
    Tuple,
    TypeVar,
    Union,
)
from urllib.parse import unquote

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.resources import FunctionResource
from mcp.server.mcpserver.tools import Tool
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_REQUEST, CallToolResult, TextContent, ToolAnnotations
from mcp.types import Tool as MCPTool
from pydantic import BaseModel, Field

from tyrocraft import __version__
from tyrocraft.application.errors import ApplicationError, Forbidden, NotFound, Unauthorized
from tyrocraft.application.groups import DELETED
from tyrocraft.application.models import dump
from tyrocraft.application.runs import DRY_RUN_TAG, given_task
from tyrocraft.interfaces.client.protocol import AsyncClient
from tyrocraft.workflow_guide import TOPICS, guide

logger = logging.getLogger(__name__)

#: Who cancels a run or proposes a lesson through the MCP server, as the records say
RESPONDER: Literal["mcp"] = "mcp"

Run = Dict[str, Any]
F = TypeVar("F", bound=Callable[..., Any])

RunStatus = Literal[
    "queued", "running", "suspended", "succeeded", "failed", "cancelled", "abandoned"
]


#: What get_node_execution says about a node execution itself
_NODE_KEYS = (
    "node_id",
    "node_run_id",
    "node_type",
    "status",
    "error",
    "error_type",
    "rejected",
    "started_at",
    "duration_ms",
    "parent_node_id",
    "loop_iteration",
    "child_run_id",
    "escalation_id",
)

#: What get_node_execution says about a node's requests to the model
_LLM_KEYS = (
    "model",
    "endpoint_host",
    "attempts",
    "llm_attempts",
    "llm_parameters",
    "max_tokens_configured",
    "total_tokens",
    "confidence",
    "validation_errors",
    "correction_errors",
)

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


#: What each parameter is; ``<tool>.<parameter>`` where it differs
PARAMETERS = {
    "action": "What to do with the lesson",
    "after": "Only events after this one's seq (next_after of the last answer)",
    "change": "What to change, in words",
    "clarifications": "Pairs {question, answer} that pin the task down",
    "dry_run": "Try it: no model, nobody is asked, placeholder results",
    "duplicates": "merge: IDs of the lessons that say the same, which are deleted",
    "file": "The workflow's file, as get_workflows lists it",
    "from_node": "An earlier node that runs again, with everything after it",
    "idempotency_key": "A name of yours for this request. Sent again with it, e.g. after a "
    "timeout, it starts nothing new and returns the first run",
    "kind": "What to change: the system prompt or the output schema",
    "last": "Over how many of its latest runs",
    "lesson": "One general instruction to the node, at most 1000 characters",
    "lesson_id": "As in get_lessons",
    "limit": "At most this many",
    "node_id": "A node of the workflow",
    "node_run_id": "As in the nodes of get_execution_status",
    "offset": "Leave out this many (next_offset of the last answer)",
    "output_path": "Only this part of the output, e.g. report.sections[0]",
    "path": "Only this part, e.g. nodes[0].input_mapping",
    "prebuilt": "Also the package's own",
    "preview": "Start nothing, say what would run again",
    "claim": "Claim what the run asks people for the person whose token this is",
    "proposed_by": "A name of yours for the decision log",
    "reason": "The evidence, for the person who decides",
    "replaces": "The content_version (get_workflow_definition) your change is based on",
    "run_id": "As returned when it started, or by get_runs",
    "scope": "Whole workflows, or nodes that several workflows use",
    "search": "Words that all have to occur",
    "status": "Only these",
    "summary": "What you found",
    "system_prompt": "The whole new prompt",
    "target_id": "As in get_improvement_targets",
    "task_description": "What the workflow should do, with what it gets and gives",
    "task_name": "A short name",
    "text": "The lesson's new words",
    "topic": "overview, or one that it lists",
    "type": "The whole definition, or the schema of its input or output",
    "wait_seconds": "Wait up to this long for something new",
    "whole": "Every node at once, however long",
    "without_model": "Only a workflow that runs without a model",
    "workflow": "The definition, a JSON object",
    "workflow_id": "Only of this workflow",
    "workflow_input": "What the workflow gets; it has to fit its input schema",
    "propose_recommendation.workflow_id": "The workflow with the node",
    "get_workflow_analytics.workflow_id": "The workflow",
    "resume_execution.offset": "With preview: leave out this many nodes (next_offset of the last answer)",
    "resume_execution.file": "A changed version of the workflow to go on with",
    "save_workflow.file": "A relative path ending in .json",
    "get_node_execution.path": "Only this part of the data, e.g. input.items[0]",
}

#: Most characters of JSON a tool returns unless asked for more: an answer is part of an agent's
#: context. What is cut off can be fetched, and the answer says how
MAX_RESULT_CHARS = 20_000
#: ... of the context of a question to a person, and of the start of what is cut off
MAX_CONTEXT_CHARS, PREVIEW_CHARS = 4_000, 1_000
#: Most node executions a run's status lists: beyond that the failed ones and the latest
MAX_STATUS_NODES = 100
#: get_execution_events waits at most this long: less than the 30 s after which clients, ours
#: to a Studio included, give up on an answer
MAX_WAIT_SECONDS, WAIT_POLL_SECONDS = 25, 0.5

_STEP = re.compile(r"\.?([^.\[\]]+)|\[(-?\d+)\]|\[(\d*):(\d*)\]")


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str))


def _at(value: Any, path: str) -> Any:
    """The part of ``value`` at ``path``: ``report.sections[0].text[0:5000]`` (a range of a
    list or text)."""
    position = 0
    while position < len(path):
        rest = path[position:].removeprefix(".")
        if isinstance(value, dict) and (key := _dotted_key(value, rest)):
            value, position = value[key], len(path) - len(rest) + len(key)
            continue
        step = _STEP.match(path, position)
        try:
            if step is None:
                raise KeyError
            name, index, start, end = step.groups()
            if name is not None:
                value = value[name]
            elif index is not None:
                value = value[int(index)]
            else:
                value = value[int(start or 0) : int(end) if end else None]
        except (KeyError, IndexError, TypeError):
            here = path[:position] or "the top"
            has = f"; there are: {', '.join(map(str, value))}" if isinstance(value, dict) else ""
            raise ToolError(f"Nothing at {path!r}: it ends at {here}{has}") from None
        position = step.end()
    return value


def _dotted_key(value: Run, path: str) -> Optional[str]:
    """The longest key of ``value`` that ``path`` starts with, if it has a dot or bracket
    itself, as ``report.md``."""
    keys = [k for k in value if path == k or path.startswith((f"{k}.", f"{k}["))]
    key = max(keys, key=len, default="")
    return key if re.search(r"[.\[\]]", key) else None


def _limited(name: str, value: Any, path: Optional[str], limit: int = MAX_RESULT_CHARS) -> Run:
    """``{name: value}``, or for a longer value how to get it: its size, how it begins, and
    the sizes of its parts. ``path``: only that part (:func:`_at`)."""
    if path:
        value = _at(value, path)
    size = _size(value)
    if size <= limit:
        return {name: value, f"{name}_truncated": False}
    items = (
        value.items()
        if isinstance(value, dict)
        else enumerate(value)
        if isinstance(value, list)
        else ()
    )
    prefix = f"{path}." if path and isinstance(value, dict) else path or ""
    parts = {
        f"{prefix}{key}" if isinstance(value, dict) else f"{prefix}[{key}]": _size(part)
        for key, part in items
    }
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return {
        name: None,
        f"{name}_truncated": True,
        f"{name}_size": size,
        f"{name}_preview": text[:PREVIEW_CHARS],
        f"{name}_parts": dict(list(parts.items())[:50]),
    }


def _page(name: str, items: List[Any], offset: int = 0, limit: Optional[int] = None) -> Run:
    """``items`` from ``offset`` on, as many as ``limit`` and the size of an answer allow, with
    ``next_offset`` if there are more."""
    chosen: List[Any] = []
    size = 0
    for item in items[offset : None if limit is None else offset + limit]:
        size += _size(item)
        if chosen and size > MAX_RESULT_CHARS:
            break
        chosen.append(item)
    end = offset + len(chosen)
    return {name: chosen, **({"total": len(items), "next_offset": end} if end < len(items) else {})}


def _question(escalation: Run, studio: Optional[str]) -> Run:
    """What a run asks a person, so that an agent can put it to them; only people answer."""
    keys = ("escalation_id", "node_id", "status", "kind", "title", "message", "timeout_at")
    actions = [
        {key: action.get(key) for key in ("id", "label", "description", "outcome")}
        for action in escalation.get("actions") or []
    ]
    return {
        **{key: escalation.get(key) for key in keys},
        **_limited("context", escalation.get("context"), None, MAX_CONTEXT_CHARS),
        "actions": actions,
        "on_timeout": escalation.get("on_timeout"),
        "approves_calls": [
            {key: call.get(key) for key in ("server", "tool", "arguments")}
            for call in escalation.get("calls") or []
        ],
        "answer_at": f"{studio}/#/escalations/{escalation['escalation_id']}" if studio else None,
    }


def _shown_nodes(nodes: List[Run]) -> List[Run]:
    keys = ("node_id", "node_run_id", "node_type", "status", "error")
    where = ("parent_node_id", "loop_iteration", "child_run_id")
    if len(nodes) > MAX_STATUS_NODES:
        last = len(nodes) - MAX_STATUS_NODES // 2
        nodes = [n for i, n in enumerate(nodes) if i >= last or n.get("status") == "failed"]
        nodes = nodes[-MAX_STATUS_NODES:]
    return [
        {
            **{key: node.get(key) for key in keys},
            **{key: node[key] for key in where if node.get(key) is not None},
        }
        for node in nodes
    ]


def _is_dry_run(run: Run) -> bool:
    return DRY_RUN_TAG in (run.get("tags") or [])


def _status(run: Run, output_path: Optional[str] = None, studio: Optional[str] = None) -> Run:
    """The parts of a Studio run (``/api/runs/{run_id}``) an MCP client acts on."""
    build = run["build"]
    # A build_workflow run's own output is the builder's working; its result is the build
    built_here = bool(build) and build.get("build_run_id") == run["run_id"]
    output = (
        None if built_here else next((p for p in run["payloads"] if p["kind"] == "output"), None)
    )
    built = build.get("workflow_definition") if build else None
    if output and output["truncated"]:  # by the store: the rest is lost
        result = {"output": None, "output_truncated": True, "output_preview": output["preview"]}
    else:
        path = None if built else output_path
        result = _limited("output", output["data"] if output else None, path)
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
        **result,
        "nodes": (nodes := _shown_nodes(run["nodes"])),
        "nodes_omitted": len(run["nodes"]) - len(nodes),
        "escalations": [
            _question(e, studio)
            for e in run["escalations"]
            if e.get("status") in ("open", "claimed")
        ],
        "build": build
        and {
            **{key: build.get(key) for key in ("status", "validation", "error", "build_run_id")},
            **_limited("workflow_definition", built, output_path if built else None),
        },
    }


def _proposer(name: Optional[str]) -> str:
    """Who a suggestion is recorded to be from: always an MCP client, whatever it calls itself."""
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


#: Doesn't tell which: whoever has no role in a group doesn't learn whether it exists
NO_ROLE = (
    "You have no role in this group (any more), your token is limited to another group, "
    "or there is no such group"
)


async def _explained(client: AsyncClient, error: ApplicationError) -> ApplicationError:
    """``error``, or what is behind it: without a role in the group, everything is "Not found".

    Every role may list the workflows, so if that is refused, too, ``error`` isn't about what the
    request named."""
    if not isinstance(error, (NotFound, Forbidden)) or error.message == DELETED:
        return error
    try:
        await client.list_workflows()
    except NotFound as e:
        if e.message == "Not found":
            return NotFound(NO_ROLE)
        if e.message == DELETED:
            return e
        # else e.g. the answer of a server that isn't a Studio
    except (Forbidden, Unauthorized) as e:
        return e
    except Exception as e:  # says nothing about the role
        logger.warning("Can't tell whether the sender still has a role: %s", e)
    return error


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


#: The sets of tools that ``tyrocraft mcp --tools`` and the setting ``mcp_tools`` choose from
TOOL_SETS: Dict[str, FrozenSet[str]] = {
    "run": frozenset(
        ("get_workflows", "get_workflow_definition", "execute_workflow", "get_execution_status")
        + ("get_node_execution", "get_execution_events", "resume_execution", "cancel_execution")
        + ("get_runs",)
    ),
    "author": frozenset(
        ("get_workflows", "get_workflow_definition", "validate_workflow", "save_workflow")
        + ("dry_run_workflow", "get_workflow_guide", "get_available_tools", "get_available_models")
        + ("build_workflow", "get_execution_status", "get_execution_events", "get_node_execution")
    ),
    "improve": frozenset(
        ("get_workflows", "get_workflow_definition", "get_runs", "get_execution_status")
        + ("get_node_execution", "get_workflow_analytics", "get_recommendations", "get_lessons")
        + ("get_decisions", "propose_lesson", "propose_lesson_change", "propose_recommendation")
        + ("get_improvement_targets", "get_improvement_evidence", "record_improvement_review")
    ),
}
READ_ONLY = "read-only"


@dataclass(frozen=True)
class Offer:
    """What a client gets: the tool ``sets`` (none: all), ``read-only`` among them for only those
    tools that change nothing, and ``workflows``, files that are tools of their own."""

    sets: Sequence[str] = ()
    workflows: Sequence[str] = ()

    def has(self, tool: MCPTool) -> bool:
        reads = tool.annotations is not None and bool(tool.annotations.read_only_hint)
        sets = [s for s in self.sets if s != READ_ONLY]
        return (reads or READ_ONLY not in self.sets) and (
            not sets or any(tool.name in TOOL_SETS[s] for s in sets)
        )


class _Server(MCPServer):
    """An MCP server that offers what ``offer()`` says at each request."""

    def __init__(
        self,
        client: AsyncClient,
        offer: Callable[[], Offer],
        studio: Optional[str],
        **options: Any,
    ) -> None:
        super().__init__(**options)
        self._client, self._offer, self._studio = client, offer, studio

    async def list_tools(self) -> List[MCPTool]:
        """The tools of the offer, then its workflows that are valid now."""
        offer = self._offer()
        tools = [tool for tool in await super().list_tools() if offer.has(tool)]
        try:
            workflows = await self._workflow_tools(offer)
        except ApplicationError as e:
            raise MCPError(INVALID_REQUEST, e.message) from e
        return tools + [tool for _, tool in workflows.values()]

    async def _workflow_tools(self, offer: Offer) -> Dict[str, Tuple[str, MCPTool]]:
        """The offer's workflows by the names of their tools, each with its file.

        Raises:
            ApplicationError: The sender's login or role has ended, so that none could be read
        """
        if READ_ONLY in offer.sets:
            return {}
        own = {tool.name for tool in await super().list_tools()}
        found: Dict[str, Tuple[str, MCPTool]] = {}
        may_read = False
        for file in offer.workflows:
            try:
                workflow = dump(await self._client.get_workflow(file))
            except Exception as e:  # deleted since, or unusual: the other tools stay
                if isinstance(e, Unauthorized) or str(e) == DELETED:
                    raise
                if isinstance(e, (NotFound, Forbidden)) and not may_read:
                    if (reason := await _explained(self._client, e)) is not e:
                        raise reason from e
                    may_read = True  # it is about this file: ask only once
                logger.warning("The workflow %s can't be offered as a tool: %s", file, e)
                continue
            name = re.sub(
                r"[^A-Za-z0-9_-]",
                "_",
                str((workflow.get("definition") or {}).get("workflow_id") or ""),
            )[:60]
            name = f"workflow_{name}" if name in own else name
            if not workflow["valid"] or not name or name in found:
                continue
            found[name] = (file, _workflow_tool(name, workflow))
        return found

    async def call_tool(self, name: str, arguments: Dict[str, Any], context: Any = None) -> Any:
        """A tool of the offer, or a workflow."""
        offer = self._offer()
        own = {tool.name: tool for tool in await super().list_tools()}
        if name in own and offer.has(own[name]):
            return await super().call_tool(name, arguments, context)
        try:
            workflows = await self._workflow_tools(offer)
        except ApplicationError as e:
            raise tool_error(e) from e
        if name in workflows:
            file, tool = workflows[name]
            dry_run = _wants_dry_run(name, tool.input_schema, arguments)
            result = await self._run_workflow(file, arguments, dry_run)
            text = json.dumps(result, ensure_ascii=False, default=str)
            content: List[Any] = [TextContent(type="text", text=text)]
            return CallToolResult(content=content, structured_content=result)
        if name not in own and offer.workflows:
            try:  # a lost role hides every workflow: say that, not that the tool doesn't exist
                await self._client.list_workflows()
            except ApplicationError as e:
                raise tool_error(await _explained(self._client, e)) from e
        reason = "isn't offered by this server's settings" if name in own else "doesn't exist"
        raise ToolError(f"The tool {name} {reason}")

    async def _run_workflow(self, file: str, given: Dict[str, Any], dry_run: bool) -> Run:
        """Start it, wait a while, and give its output, what it asks, or how to follow it."""
        started = None
        try:
            started = await self._client.start_run(file, given, dry_run, None, RESPONDER)
            deadline = asyncio.get_running_loop().time() + MAX_WAIT_SECONDS
            while True:
                run = dump(await self._client.get_run(started.run_id))
                late = asyncio.get_running_loop().time() > deadline
                if late or run["status"] not in ("queued", "running"):
                    break
                await asyncio.sleep(WAIT_POLL_SECONDS / 2)
        except ApplicationError as e:
            error = tool_error(await _explained(self._client, e))
            if started is None:
                raise error from e
            lost = f"The run {started.run_id} was started but can't be followed here"
            raise ToolError(f"{lost}: {error}") from e
        status = _status(run, None, self._studio)
        if run["status"] in ("failed", "cancelled"):
            raise ToolError(f"The run {run['run_id']} {run['status']}: {status['error']}")
        keys = ("run_id", "status", "dry_run", *(k for k in status if k.startswith("output")))
        result = {key: status[key] for key in keys if key in status}
        if run["status"] == "suspended":
            result["escalations"] = status["escalations"]
        if run["status"] != "succeeded":
            result["next"] = "Follow it with get_execution_events and get_execution_status"
        return result


#: The argument that every workflow tool has beside its input
DRY_RUN_ARGUMENT = "_dry_run"
_DRY_RUN_FIELD = {"type": "boolean", "description": PARAMETERS["dry_run"]}


#: What says that a schema's fields aren't all in its ``properties``
_COMBINATORS = ("$ref", "allOf", "anyOf", "oneOf")


def _wants_dry_run(name: str, schema: Run, arguments: Dict[str, Any]) -> bool:
    """Whether the call asks for a dry run; takes that argument out of ``arguments``, unless it
    is a field of the workflow itself. Something like it is refused: passed on or ignored, it
    would start a real run."""
    ours = not _declares(schema, DRY_RUN_ARGUMENT)
    for argument in arguments:
        meant = argument.lower().replace("_", "").replace("-", "") == "dryrun"
        if meant and argument != DRY_RUN_ARGUMENT and not _declares(schema, argument):
            hint = f": use '{DRY_RUN_ARGUMENT}'" if ours else ""
            raise ToolError(f"{name} has no argument '{argument}'{hint}")
    if not ours:
        return False
    dry_run = arguments.pop(DRY_RUN_ARGUMENT, False)
    if not isinstance(dry_run, bool):
        raise ToolError(f"'{DRY_RUN_ARGUMENT}' has to be true or false")
    return dry_run


def _declares(schema: Run, name: str) -> bool:
    """Whether an input schema has the field itself, in whichever of its alternatives."""
    seen: List[Any] = []
    todo: List[Any] = [schema]
    while todo:
        part = todo.pop()
        if not isinstance(part, dict) or any(part is known for known in seen):
            continue
        seen.append(part)
        field = (part.get("properties") or {}).get(name)
        if field is not None and field != _DRY_RUN_FIELD:
            return True
        todo += [part.get("then"), part.get("else")]
        todo += [option for key in ("allOf", "anyOf", "oneOf") for option in part.get(key) or []]
        if isinstance(part.get("$ref"), str):
            todo.append(_at_pointer(schema, part["$ref"]))
    return False


def _at_pointer(schema: Run, reference: str) -> Any:
    """What a reference within the schema (``#/$defs/a~1b``) points to, else None."""
    if not reference.startswith("#/"):
        return None
    target: Any = schema
    for part in unquote(reference[2:]).split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(target, list):
            target = target[int(key)] if key.isdigit() and int(key) < len(target) else None
        else:
            target = target.get(key) if isinstance(target, dict) else None
    return target


def _arguments(schema: Run) -> Run:
    """An input schema as that of a tool, which has to say ``"type": "object"`` itself, with the
    argument for a dry run."""
    for _ in range(20):  # a reference at the top: what it refers to
        reference = schema.get("$ref")
        if reference is None:
            break
        target = _at_pointer(schema, str(reference))
        if not isinstance(target, dict):  # the start of the run checks the input in any case
            target = {}
        # As the engine reads it, only the target counts; the rest is for its own references
        rest = {key: value for key, value in schema.items() if key in ("$defs", "definitions")}
        kept = {key: {**value, **target.get(key, {})} for key, value in rest.items()}
        schema = {**target, **kept}
    schema = {**schema, "type": "object", "properties": dict(schema.get("properties") or {})}
    if not _declares(schema, DRY_RUN_ARGUMENT) and not any(k in schema for k in _COMBINATORS):
        # Beside these, an option that allows no other fields would refuse it
        schema["properties"][DRY_RUN_ARGUMENT] = _DRY_RUN_FIELD
    return schema


def _workflow_tool(name: str, workflow: Run) -> MCPTool:
    definition = workflow["definition"]
    schema = _arguments(workflow.get("input_schema") or {})
    own = _declares(schema, DRY_RUN_ARGUMENT)  # then it reaches the workflow, in a real run
    hint = "" if own else f" With {DRY_RUN_ARGUMENT}: true it is only tried."
    return MCPTool(
        name=name,
        title=definition.get("workflow_name") or name,
        description=f"{definition.get('description') or 'Runs this workflow.'}\n\nReturns its "
        f"output; a run that takes longer or waits for a person returns its run_id.{hint}",
        input_schema=schema,
        annotations=ACTS,
    )


def _similar(name: str, known: Iterable[str]) -> str:
    """The end of an error about an unknown ``name``: the closest known ones, else some."""
    known = sorted(set(known))
    choices = get_close_matches(name, known, n=3, cutoff=0.5) or known[:10]
    return f"; did you mean: {', '.join(choices)}" if choices else ""


def _guide_text(topic: str) -> str:
    """A topic of the guide as a resource: its text, then its schema or example."""
    found = guide(topic)
    more = found.get("schema") or found.get("example")
    text = str(found["text"])
    return f"{text}\n\n```json\n{json.dumps(more, indent=2)}\n```\n" if more else text


#: What a client learns when it connects
INSTRUCTIONS = """Runs and builds workflows: steps done by models, tools and people.

Run one: get_workflows, get_workflow_definition (type "input" gives the input's schema and an
example), execute_workflow, then get_execution_events with wait_seconds until it is finished, and
get_execution_status for the output. Try it with dry_run first: it needs no model, asks nobody and
changes nothing, and its output is a placeholder.

A run whose status is suspended waits for a person. Tell them what it asks (escalations in
get_execution_status) and where to answer. Only people answer, and only people decide on proposed
lessons and recommendations.

Write one: get_workflow_guide, get_available_tools, get_available_models; validate_workflow,
dry_run_workflow, save_workflow. Or have it built from a description: build_workflow.

If a run failed: get_execution_status, then get_node_execution of the failed node."""


def build_server(  # noqa: C901
    client: AsyncClient,
    studio: Optional[str] = None,
    offer: Callable[[], Offer] = Offer,
) -> MCPServer:
    """An MCP server whose tools call ``client``; the caller closes the client. ``studio``: the
    address of a Studio on the same runs, where people answer. ``offer``: which tools clients
    get, asked at each request.

    An ``AsyncLocalClient`` never runs schedules: a Studio serving the same store does.
    """

    async def call(operation: Callable[..., Awaitable[BaseModel]], *args: Any) -> Dict[str, Any]:
        """The operation's result as JSON data (``ApplicationError`` as a tool error)."""
        try:
            return dump(await operation(*args))
        except ApplicationError as e:
            raise tool_error(await _explained(client, e)) from e

    tools: List[Tool] = []

    def tool(title: str, annotations: ToolAnnotations) -> Callable[[F], F]:
        def add(function: F) -> F:
            added = _StrictTool.from_function(function, title=title, annotations=annotations)
            added.parameters["additionalProperties"] = False
            for name, parameter in added.parameters.get("properties", {}).items():
                parameter["description"] = (
                    PARAMETERS.get(f"{added.name}.{name}") or PARAMETERS[name]
                )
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
    async def get_workflows(
        search: Optional[str] = None,
        prebuilt: bool = True,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """List the stored workflows, then the prebuilt ones, by file.

        ``search``: only those with these words in their name, ID, file or description.
        ``prebuilt: false`` leaves the package's own out. With ``next_offset`` in the
        answer there are more. Pass a ``file`` to get_workflow_definition and
        execute_workflow.
        """
        listed = (await call(client.list_workflows))["workflows"]
        words = (search or "").lower().split()

        def matches(workflow: Dict[str, Any]) -> bool:
            keys = ("workflow_name", "workflow_id", "file", "description")
            text = " ".join(str(workflow.get(key) or "") for key in keys).lower()
            return (prebuilt or not workflow.get("prebuilt")) and all(w in text for w in words)

        return _page("workflows", [w for w in listed if matches(w)], offset)

    @tool("Get a workflow's definition", READS)
    async def get_workflow_definition(
        file: str,
        type: Literal["full", "input", "output"] = "full",
        path: Optional[str] = None,
    ) -> Dict[str, Any]:
        """A workflow's definition (``full``), or its input or output JSON Schema.

        One of more than 20,000 characters is not returned at once, but with the sizes
        of its parts: read them one by one with ``path``, e.g. ``nodes[0]``.

        ``input`` also gives an ``example`` input to start from: the first
        example, else every property with placeholder values.
        """
        detail = await known_file(client.get_workflow, file)
        if type == "input":
            return {
                "file": file,
                **_limited("schema", detail["input_schema"], path),
                "example": detail["run"]["input"],
            }
        if type == "output":
            return {"file": file, **_limited("schema", detail["output_schema"], path)}
        keys = ("file", "prebuilt", "revision", "content_version", "valid", "errors")
        about = {key: detail[key] for key in keys}
        if detail.get("revision"):
            about |= {key: detail.get(key) for key in ("saved_at", "saved_by")}
        definition = _limited("definition", detail["definition"], path)
        whole = not path and not definition["definition_truncated"]
        return {**about, **definition, **({"plan": detail["plan"]} if whole else {})}

    @tool("Validate a workflow", READS)
    async def validate_workflow(workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Validate a workflow definition without storing or running it.

        Gives ``valid``, ``errors``, ``checks_skipped`` (what waits until those are
        corrected), ``unchecked_references`` (hook and handler names only a running
        engine can check) and, if valid, the execution ``plan`` and ``warnings``, such as
        fields that a mapping reads and no schema declares.
        """
        detail = await call(client.validate_workflow, workflow)
        keys = ("valid", "errors", "checks_skipped", "unchecked_references", "plan")
        found = {key: detail[key] for key in keys}
        return {**found, "warnings": detail["run"]["warnings"]}

    @tool("Save a workflow", ADDS)
    async def save_workflow(
        file: str, workflow: Dict[str, Any], replaces: Optional[str] = None
    ) -> Dict[str, Any]:
        """Store a valid workflow definition as ``file`` (a relative path ending in .json).

        An existing one is only replaced if you say which version of it your change is
        based on, and nobody changed it since. Prebuilt workflows are read-only.
        """
        if replaces is None:
            listed = (await call(client.list_workflows))["workflows"]
            if any(w["file"] == file for w in listed):
                raise ToolError(
                    f"'{file}' exists. To replace it, pass the content_version that "
                    "get_workflow_definition gives as replaces; else choose another name"
                )
        saved = await call(client.save_workflow, file, workflow, replaces, RESPONDER)
        return {key: saved.get(key) for key in ("file", "content_version", "revision", "valid")}

    @tool("Dry-run a definition", ADDS)
    async def dry_run_workflow(
        workflow: Dict[str, Any], workflow_input: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Try a definition without saving it: a dry run, which needs no model, asks nobody
        and calls only tools that are safe to try. Returns its ``run_id`` at once; follow it
        as any run. Its answers are placeholders: it shows whether the steps fit together.
        """
        return await call(client.start_draft_run, workflow, workflow_input, RESPONDER)

    @tool("Read the workflow guide", READS)
    async def get_workflow_guide(topic: str = "overview") -> Dict[str, Any]:
        """How to write a workflow definition: start with the ``overview``, which lists the
        other topics (one per node type, how data flows, ...), each with its JSON schema.
        """
        try:
            return guide(topic)
        except KeyError:
            raise ToolError(
                f"No topic '{topic}'; there are: overview, {', '.join(TOPICS)}"
            ) from None

    @tool("List available tools", READS)
    async def get_available_tools(
        search: Optional[str] = None, offset: Annotated[int, Field(ge=0)] = 0
    ) -> Dict[str, Any]:
        """The tools that a workflow's task and tool nodes may call, with the
        ``input_schema`` of their arguments. ``side_effects``: each call asks a person.
        """
        listed = await call(client.list_tools)
        if listed["error"]:
            raise ToolError(f"The tools can't be listed: {listed['error']}")
        words = (search or "").lower().split()
        found = [
            tool
            for tool in listed["tools"]
            if all(word in f"{tool['tool_id']} {tool['description']}".lower() for word in words)
        ]
        return _page("tools", found, offset)

    @tool("List available models", READS)
    async def get_available_models(offset: Annotated[int, Field(ge=0)] = 0) -> Dict[str, Any]:
        """The models a task node may name (``selected_model``). ``default_model``: the one
        for nodes that name none.
        """
        listed = await call(client.list_models)
        about = {key: listed.get(key) for key in ("default_model", "discovery_error")}
        return {**about, **_page("models", listed["models"], offset)}

    @tool("Build a workflow", ADDS_OUTSIDE)
    async def build_workflow(
        task_name: str,
        task_description: str,
        clarifications: Optional[List[Dict[str, str]]] = None,
        dry_run: bool = False,
        without_model: bool = False,
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Start building a workflow for a task with the prebuilt workflow builder.

        ``clarifications``: ``{"question", "answer"}`` pairs that pin the task
        down. ``without_model``: build only a workflow that runs without a model (tool
        calls, people and control flow), else fail. Returns a ``run_id``: get_execution_status gives the built
        ``workflow_definition`` under ``build`` once its status is
        ``succeeded``; save it with save_workflow.
        """
        task = given_task(task_name, task_description, clarifications or [])
        return await call(
            client.start_build, task, dry_run, without_model, idempotency_key, RESPONDER
        )

    @tool("Run a workflow", ACTS)
    async def execute_workflow(
        file: str,
        workflow_input: Dict[str, Any],
        dry_run: bool = False,
        idempotency_key: Optional[str] = None,
        claim: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Start a run of a workflow; returns its ``run_id`` at once.

        ``workflow_input`` must match the workflow's input schema
        (get_workflow_definition with ``type="input"``). Follow the run with
        get_execution_status. ``claim``: claim what the run asks people for whoever's token
        this is (default: their preference).
        """
        return await known_file(
            client.start_run, file, workflow_input, dry_run, idempotency_key, RESPONDER, claim
        )

    @tool("Get a run's status", READS)
    async def get_execution_status(
        run_id: str, output_path: Optional[str] = None
    ) -> Dict[str, Any]:
        """A run's ``status`` (running, suspended, succeeded, failed or cancelled) and outcome.

        Also its ``output``, ``nodes`` (get_node_execution tells more about one), and
        for build_workflow the ``build``. ``escalations``: what a suspended run asks a
        person. Tell them the question, its context and actions, and where to answer
        (``answer_at``): you can't answer for them.

        An output (or built definition) of more than 20,000 characters is not
        returned at once, but with the sizes of its parts: read them one by one with
        ``output_path``, e.g. ``report.sections[0]`` or ``text[0:15000]``. ``dry_run``: no model and no person was asked, the output is a
        placeholder, not a result.
        """
        return _status(await call(client.get_run, run_id), output_path, studio)

    @tool("Get a node execution", READS)
    async def get_node_execution(
        run_id: str,
        node_run_id: str,
        path: Optional[str] = None,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """One node execution of a run, to find out why it failed or did what it did.

        ``node_run_id`` is in the ``nodes`` of get_execution_status. ``data``: its
        ``input`` and ``output``; more than 20,000 characters are given as the sizes of
        their parts, to read with ``path``, e.g. ``input.items[0]``. ``cut_off``: which of
        them was too large to be stored whole, and is only its beginning. ``llm``: model,
        parameters and attempts, with the errors that made it correct its answer.
        ``tool_calls`` and ``lessons`` as recorded. What the model answered when that
        wasn't valid is not stored.
        """
        node = await call(client.get_node_run, run_id, node_run_id)
        payloads = {p["kind"]: p for p in node.pop("payloads")}
        data = {
            kind: payload["preview"] if payload["truncated"] else payload["data"]
            for kind, payload in payloads.items()
        }
        return {
            **{key: node[key] for key in _NODE_KEYS if node.get(key) is not None},
            **_limited("data", data, path),
            "cut_off": [kind for kind, payload in payloads.items() if payload["truncated"]],
            "llm": {key: node[key] for key in _LLM_KEYS if node.get(key) is not None},
            **_page("tool_calls", node.get("tool_call_records") or [], offset),
            "lessons": node.get("lessons"),
        }

    @tool("Get a run's events", READS)
    async def get_execution_events(
        run_id: str,
        after: Annotated[int, Field(ge=0)] = 0,
        wait_seconds: Annotated[float, Field(ge=0, le=MAX_WAIT_SECONDS)] = 0,
        limit: Annotated[int, Field(ge=1)] = 100,
    ) -> Dict[str, Any]:
        """The run's events after ``after`` (an event's ``seq``), oldest first:
        status changes of the run, its nodes, escalations and build.

        Follow a run without polling: call it with ``wait_seconds`` (up to 25). It
        answers as soon as there is something new, the run has ended or waits for a
        person, or the time is up; then pass ``next_after`` as ``after``. ``finished``:
        no more will come. ``status``: the run's, if it changed.
        """
        deadline = asyncio.get_running_loop().time() + wait_seconds
        while True:
            page = await call(client.run_events, run_id, after)
            left = deadline - asyncio.get_running_loop().time()
            if page["events"] or page["finished"] or left <= 0:
                break
            await asyncio.sleep(min(WAIT_POLL_SECONDS, left))  # no thread or connection is held
        found = _page("events", page["events"], 0, limit)
        cut = found.pop("total", None) is not None
        found.pop("next_offset", None)
        status = [event["status"] for event in found["events"] if event["kind"] == "run"][-1:]
        return {
            **page,
            **found,
            "next_after": found["events"][-1]["seq"] if found["events"] else after,
            "finished": page["finished"] and not cut,
            **({"status": status[0]} if status else {}),
        }

    @tool("Resume a run", ACTS)
    async def resume_execution(
        run_id: str,
        file: Optional[str] = None,
        preview: bool = False,
        from_node: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        offset: Annotated[int, Field(ge=0)] = 0,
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
        if preview:
            plan = await call(client.resume_plan, run_id, file, from_node)
            page = _page("nodes", plan["nodes"], offset)
            # Both lists go on at the same offset, until both are at their end
            end = offset + (len(page["nodes"]) or MAX_STATUS_NODES)
            ways = plan["from_nodes"]
            more = {"next_offset": end} if end < max(len(ways), len(plan["nodes"])) else {}
            return {**plan, **page, "from_nodes": ways[offset:end], **more}
        return await call(client.resume_run, run_id, file, from_node, idempotency_key)

    @tool("Cancel a run", ACTS_HERE)
    async def cancel_execution(run_id: str) -> Dict[str, Any]:
        """Cancel a running or suspended run, and its open escalations."""
        return await call(client.cancel_run, run_id, RESPONDER)

    @tool("List runs", READS)
    async def get_runs(
        workflow_id: Optional[str] = None,
        status: Optional[Union[RunStatus, Literal["rejected"]]] = None,
        limit: Annotated[int, Field(ge=1)] = 20,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """The newest runs, of all workflows or one, also those started elsewhere.

        ``dry_run``: its output is a placeholder. Pass a ``run_id`` to
        get_execution_status for its nodes and errors.
        """
        if workflow_id is not None:
            await check_workflow(workflow_id)
        listing = await call(client.list_runs, workflow_id, status, offset + limit)
        runs = [
            {**{key: run[key] for key in _RUN_KEYS if key in run}, "dry_run": _is_dry_run(run)}
            for run in listing["runs"]
        ]
        return _page("runs", runs, offset)

    @tool("Get a workflow's analytics", READS)
    async def get_workflow_analytics(
        workflow_id: str, node_id: Optional[str] = None, last: Annotated[int, Field(ge=1)] = 200
    ) -> Dict[str, Any]:
        """How well a workflow and each of its nodes did in its ``last`` runs.

        With rates of success, failure and first passes (valid at the first attempt) and
        ``trend``, what got better or worse. With ``node_id``, that node by model, system
        prompt and lessons (``segments``: with its lessons, or without them at random as
        the control group) and its most frequent ``errors``. ``lessons`` says whether
        lessons help, of the workflow or the node.
        """
        await check_workflow(workflow_id)
        if node_id is not None:
            return await call(client.node_analysis, workflow_id, node_id, last)
        found = await call(client.workflow_analytics, workflow_id, None, last)
        nodes = _limited("nodes", found["nodes"], None)
        # Of a workflow with very many nodes: their names, to ask for one by one
        names = {"node_ids": list(found["nodes"])} if nodes["nodes_truncated"] else {}
        history = await call(client.workflow_history, workflow_id, last)
        return {**found, **nodes, **names, "lessons": history.get("lessons")}

    @tool("List recommendations", READS)
    async def get_recommendations(
        workflow_id: Optional[str] = None, offset: Annotated[int, Field(ge=0)] = 0
    ) -> Dict[str, Any]:
        """Changes to nodes that the statistics of the runs speak for, with their evidence,
        for each workflow that has any or for one.

        For example a mistake that goes on in spite of its lesson, so that the prompt or
        schema should change (propose_recommendation proposes how). Those with a ``source``
        were proposed and wait for a person. ``uses``: every node that still has the prompt
        to change.
        """
        if workflow_id is None:
            items = (await call(client.list_recommendations))["items"]
        else:
            await check_workflow(workflow_id)
            items = [await call(client.workflow_recommendations, workflow_id)]
        found = [
            {key: item[key] for key in ("workflow_id", "recommendations")}
            for item in items
            if item["recommendations"]
        ]
        return _page("workflows", found, offset)

    @tool("List lessons", READS)
    async def get_lessons(
        workflow_id: Optional[str] = None,
        status: Optional[Literal["active", "proposed", "rejected"]] = None,
        offset: Annotated[int, Field(ge=0)] = 0,
        limit: Annotated[int, Field(ge=1)] = 50,
    ) -> Dict[str, Any]:
        """The lessons nodes learned from earlier runs, newest first, of all workflows or one.

        ``text`` (or else ``lesson``) is what the node is told. ``count``: runs with the
        mistake; ``clean_runs``: runs in a row without it since; ``injected``: executions
        told the lesson, ``recurred`` of which made the mistake all the same.
        ``current: false``: not used, the node's prompt or schema changed. ``proposed``
        ones wait for a person's approval. With ``next_offset`` there are more.
        """
        listing = await call(client.list_lessons, workflow_id, status)
        if workflow_id is not None and not listing["lessons"]:
            await check_workflow(workflow_id)
        return _page("lessons", listing["lessons"], offset, limit)

    @tool("List decisions", READS)
    async def get_decisions(
        workflow_id: Optional[str] = None,
        limit: Annotated[int, Field(ge=1)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> Dict[str, Any]:
        """What people decided on proposed lessons, lesson changes and recommendations,
        newest first, of all workflows or one.

        Read it before you suggest anything: don't suggest again what was declined
        (``accepted: false``), nor the same in other words. ``rates``: how many of each
        kind from each source were accepted. ``effect``: the node before and after an
        applied recommendation.
        """
        listing = await call(client.list_decisions, workflow_id, offset + limit)
        if workflow_id is not None and not listing["decisions"]:
            await check_workflow(workflow_id)
        return {**listing, **_page("decisions", listing["decisions"], offset)}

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

    @tool("Propose a lesson change", ADDS)
    async def propose_lesson_change(
        lesson_id: str,
        action: Literal["reword", "merge", "delete", "approve", "reject"],
        reason: str,
        text: Optional[str] = None,
        duplicates: Optional[List[str]] = None,
        proposed_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Propose a change of a lesson (see get_lessons), for a person to accept or decline.

        ``reword``: tell the node ``text`` instead. ``merge``: delete the ``duplicates``
        (lesson IDs of the same node) in favour of this lesson, with ``text`` as words for
        all. ``delete``: it doesn't help or is wrong. ``approve`` (also as ``text``) or
        ``reject``: for a ``proposed`` lesson. ``reason``: the evidence, for the person who
        decides. The lesson's ``proposed_change`` shows what became of it; at most one is open
        per lesson, and one that was declined is not proposed again. ``proposed_by``: a
        name of yours, for the decision log.
        """
        proposer = _proposer(proposed_by)
        return await call(
            client.propose_lesson_change, lesson_id, action, reason, proposer, text, duplicates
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
        propose_lesson_change, propose_recommendation), then record_improvement_review.
        """
        return await call(client.list_improvement_targets, scope, limit)

    @tool("Get evidence for an improvement", READS)
    async def get_improvement_evidence(
        target_id: str, offset: Annotated[int, Field(ge=0)] = 0, whole: bool = False
    ) -> Dict[str, Any]:
        """What is known about a target's nodes, without data of their runs.

        Each of ``nodes`` is a system prompt and output schema with its ``uses`` in
        workflows: the node's rates, with its lessons and without them, the fields and rules of its ``errors``, its
        ``lessons``, open ``recommendations`` and earlier ``decisions``. ``run_id``: its
        latest run, for propose_lesson. ``related``: the uses of the prompt
        with another ``output_schema``. With ``next_offset`` there are more nodes;
        ``whole``: all at once, however long.
        """
        evidence = await call(client.improvement_evidence, target_id)
        return evidence if whole else {**evidence, **_page("nodes", evidence["nodes"], offset)}

    @tool("Record a review", ADDS)
    async def record_improvement_review(target_id: str, summary: str) -> Dict[str, Any]:
        """Record that you reviewed a target, with a ``summary`` of what you found:
        get_improvement_targets lists it again once there is something new."""
        return await call(client.record_improvement_review, target_id, summary)

    # MCPServer configures the root logger, unless it has handlers (as in the Studio); at INFO
    # it would log every engine event
    server = _Server(
        client,
        offer,
        studio,
        name="tyrocraft",
        title="Tyrocraft",
        instructions=INSTRUCTIONS,
        version=__version__,
        log_level="WARNING",
        tools=tools,
    )
    for topic, about in {"overview": "how to write a workflow", **guide()["topics"]}.items():
        server.add_resource(
            FunctionResource.from_function(
                partial(_guide_text, topic),
                f"workflow-guide://{topic}",
                name=f"workflow-guide-{topic}",
                title=f"Workflow guide: {about}",
                mime_type="text/markdown",
            )
        )
    return server

"""Workflow Studio: a local web view of workflow runs and definitions, and an Inbox.

The studio reads the runs a :class:`~agent_framework.core.WorkflowStatusLogger`
stored in a file-backed store (TinyDB or SQLite) and shows them in the browser: a run list
with filters and, per run, its workflow graph coloured by node status (see
:mod:`agent_framework.visualization`) plus its node executions and tool calls.
It also shows the workflow definitions in a directory: each one's validation
result, graph and execution plan; and the JSON schemas workflows use.
Needs the ``studio`` extra (``pip install "agent-framework[studio]"``)::

    agent-framework studio --store ./data/status.json --workflows ./workflows

or, in Python, ``create_app(store_path, workflows_dir)`` for any ASGI server.

JSON API (``GET`` unless noted):

- ``/api/runs?workflow_id=&status=&limit=``: runs, most recent first, and the
  workflow IDs of all runs (for filters)
- ``/api/runs/{run_id}``: one run with its ``nodes``, ``tool_calls``, ``build``
  (for a prebuilt ``builds-workflow`` workflow such as *Build a workflow*: the
  ``engine.build()`` that follows it, with ``status`` ``waiting``, ``building``,
  ``succeeded``, ``failed`` or ``skipped``, ``build_run_id``,
  ``workflow_definition`` with its ``graph``, ``validation`` and ``error``; else
  ``null``), ``escalations`` (each with the ``presentation`` of its human node:
  ``form`` or ``chat``),
  ``payloads`` (the run's captured input and output, if the status logger had
  ``capture_payloads`` on; each node lists its own as ``payloads``: ``kind``,
  ``size_bytes`` and ``truncated``, without the data),
  ``diagram`` (Mermaid text), ``graph`` (the same graph as data, see
  :func:`~agent_framework.visualization.to_graph`) and ``workflow_file`` (all
  ``null`` without a matching definition). A node that used agent memory has
  ``memory``: the counts of lessons ``used`` (in its prompt) and ``learned``
- ``/api/runs/{run_id}/nodes/{node_run_id}``: one node execution of the run
  (404 if the run has none with that ID) with its captured ``payloads`` (with
  the data), ``tool_call_records`` and ``lessons``: ``used`` (the lessons put
  in its prompt, as they were then: ``lesson``, the ``node_id`` that learned
  it, its ``count`` of runs, the node ``attempt`` that first got it) and
  ``learned`` (the lessons it recorded), or ``null`` without agent memory
- ``/api/workflows``: the definition files in the workflows directory, then
  the package's prebuilt workflows (``agent_framework/workflows/``, as
  ``prebuilt:<file>``, with ``"prebuilt": true``; listed even without a
  workflows directory, and read-only), each with its ID, name, version, node
  count and validation result
- ``/api/workflows/{file}``: one of those files with its ``definition``,
  ``valid``/``errors``, ``unchecked_references`` (hook and escalation handler
  names, which only the engine that runs the workflow can check), ``diagram``,
  ``schemas`` (the schema files it uses, ``{where, name}``),
  ``graph`` (both ``null`` if the definition is too malformed to draw) and ``plan`` (the execution plan, for a valid definition), and ``prompts``:
  each task node's prompt template (``template``, with a placeholder for its
  input) or why it can't be built (``error``)
  and, for a valid definition, its ``input_schema`` and ``output_schema``
  with ``$ref`` resolved
- ``/api/schemas``: every schema the schema loader can load (your schema
  directories first, then the bundled ones; the first with a name wins), each
  with its ``name``, ``source`` (``yours`` or ``bundled``), ``path``,
  ``shadows`` (a bundled schema has the same name), ``title``,
  ``description``, ``error`` and ``used_by`` (count), and the ``directories``
- ``/api/schemas/{name}``: one of those with its ``raw`` and ``resolved``
  (``$ref`` replaced) forms and ``used_by``: the listed workflow files that
  refer to it, and ``where``
- ``POST /api/validate``: the same for a workflow definition sent as the
  request body (``application/json``, at most 2 MiB); stores nothing
- ``POST /api/runs``: starts a run of a listed workflow file (yours or a
  prebuilt one): ``{"file": ..., "input": {...}, "dry_run": false}`` (as
  ``/api/validate``: ``application/json``, at most 2 MiB). A real run uses the
  ``llm_client`` and ``default_model`` the app was created with (none: 409); a
  dry run answers every task node with the smallest valid output for its schema
  (:class:`~agent_framework.dry_run.DryRunClient`) and is tagged ``dry-run``. Real runs
  get agent memory (:class:`~agent_framework.core.NodeMemory`) in the store's
  ``agent_memories`` collection, as the workflow's ``global_config.memory``
  says; dry runs record no lessons. Nothing starts if
  :meth:`~agent_framework.core.WorkflowEngine.preflight` finds a problem (422
  with the ``errors``): runs get no imported hooks, MCP servers only from
  ``mcp_servers``, and an escalation store on the store (human nodes ask in
  the Inbox). The run
  is recorded in the store with its payloads, in a background thread; the
  response (202) has its ``run_id``. ``/api/workflows/{file}`` says under
  ``run`` whether real runs are ``available``, with which ``model``, and an
  ``input`` to start from (the first example input, else every property of
  the input schema with placeholder values).
- ``POST /api/builds``: builds a workflow from a clarified task,
  ``{"task": <task clarifier output>, "dry_run": false}``, with
  :meth:`~agent_framework.core.WorkflowEngine.build` in a background thread, as
  a recorded run of the prebuilt workflow builder: the response (202) has its
  ``run_id``, and ``/api/runs/{run_id}`` its ``build`` (``build_run_id`` is the
  run's own ID). 422 for a task that isn't task clarifier output or a build that
  fails before its run starts, 409 without a model to build with.
- ``/api/analytics/workflows``: every workflow with counted runs and its KPIs
  (:func:`~agent_framework.core.analytics.analytics_overview`), degrading ones first
- ``/api/analytics/workflows/{workflow_id}/history``: its KPIs over a rolling
  window of 10 runs (:func:`~agent_framework.core.analytics.workflow_history`);
  ``/api/analytics/workflows/{workflow_id}/nodes/{node_id}``: a node's
  executions compared by segment, and its top errors
  (:func:`~agent_framework.core.analytics.node_analysis`). Both take ``?last=``:
  how many runs (default 200), or ``all``
- ``/api/analytics/workflows/{workflow_id}/recommendations?last=``: the
  workflow's recommendations (:mod:`agent_framework.core.recommendations`) over
  200 runs, a number or ``all``, without the dismissed ones (``dismissed``:
  how many), and its Inbox ``item``
- ``/api/recommendations?status=``: the workflows' recommendations Inbox items
  and ``open_count``; ``POST /api/recommendations/{workflow_id}/acknowledge``
  ``{"responder"}`` closes an item until a new recommendation comes, ``POST
  .../dismiss`` ``{"responder", "id"}`` hides one until its evidence moves
- ``/api/analytics/workflows/{workflow_id}``: the workflow's KPIs over its last
  finished runs, all versions (:func:`~agent_framework.core.workflow_analytics`),
  with the analytics settings; ``?last=`` overrides how many runs, ``?run_id=``
  compares a run with them. ``/api/runs/{run_id}`` has the same as ``analytics``
- ``POST /api/runs/{run_id}/cancel``: ``{"responder": ...}`` cancels a
  running or suspended run and its open escalations (202; 409 once finished)
- ``/api/escalations?status=&claimed_by=&unclaimed=1&run_id=&limit=``:
  escalations (``status`` takes a comma-separated list) and ``open_count``;
  suspended runs whose process stopped are marked abandoned first
- ``/api/escalations/{id}``: one escalation with its ``events``, ``run`` and
  the run's ``graph`` and ``diagram``
- ``POST /api/escalations/{id}/claim``, ``/release``, ``/resolve``:
  ``{"responder", "action", "response", "idempotency_key"}`` (404 unknown,
  409 conflict, 422 with the ``errors`` of an invalid response)
- ``/api/schedules``: the schedules (:mod:`agent_framework.core.schedules`)
  and the ``timezone`` new ones default to; ``POST /api/schedules``
  ``{"workflow_file", "cron", "timezone", "input", "overlap", "enabled"}``
  creates one (201), ``GET``/``PUT``/``DELETE /api/schedules/{id}`` reads,
  changes (any of those fields) or deletes one. A schedule is saved only if
  its workflow file is listed and a run of it with ``input`` passes
  preflight (else 404/422), and, unless ``overlap`` is ``allow``, only if it
  comes due no more often than the p95 duration of the workflow's runs (422
  with the ``check``). ``/api/schedules/check?file=&cron=&timezone=``: that
  ``check`` (``interval_seconds``, ``p95_seconds``, ``too_often``). While the
  app runs, a scheduler starts due schedules' runs (tagged ``scheduled``)
- ``POST /api/workflows/{file}``: saves a workflow definition sent as the
  request body into the workflows directory, as sent: only a valid one
  (else 422), only as a new file (an existing one gives 409; nothing is ever
  overwritten), only under a relative ``*.json`` name inside the directory
  that doesn't start with ``prebuilt:`` (else 400); prebuilt workflows are
  never written

Validation is :class:`~agent_framework.core.WorkflowValidator`'s, which
``WorkflowEngine`` uses for ``validate()`` and before ``execute()``; only
hook and escalation handler names are left to the engine that runs the
workflow (``unchecked_references``).

The store and the workflows directory are read afresh for every request, so
runs that another process is recording and files added or changed meanwhile
show up; the UI polls to refresh them.
"""

import json
import logging
import os
import queue
import threading
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import (
    Any,
    AsyncIterator,
    Callable,
    ContextManager,
    Dict,
    Iterable,
    Iterator,
    List,
    Optional,
    Sequence,
    Tuple,
    Union,
    cast,
)
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jsonschema import Draft7Validator
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..core import PREBUILT_WORKFLOWS_DIR
from ..core.agent_component import ChatCompletionsClient
from ..core.agent_memory import NodeMemory
from ..core.analytics import (
    analytics_overview,
    node_analysis,
    workflow_analytics,
    workflow_history,
)
from ..core.assets import (
    AssetCatalog,
    AssetError,
    DirectoryAssets,
    StoreAssets,
    bundled_assets,
    copy_assets,
)
from ..core.dependency_graph import execution_plan
from ..core.escalations import (
    ACTIVE,
    EscalationConflict,
    EscalationNotFound,
    EscalationStore,
    EscalationValidationError,
)
from ..core.log_handler import StoreLogHandler, log_records
from ..core.node_executor import task_prompt_template
from ..core.nosql_engine import (
    NoSQLEngine,
    StoreNotEmpty,
    check_empty,
    copy_store,
    open_store,
    store_file,
    store_problem,
)
from ..core.prompt_loader import PromptLoader
from ..core.recommendations import (
    OPEN,
    acknowledge_recommendations,
    dismiss_recommendation,
    recommendation_item,
    recommendation_items,
    recommendations,
    without_dismissed,
)
from ..core.schedules import (
    Cron,
    CronError,
    ScheduleError,
    Scheduler,
    ScheduleStore,
    local_timezone,
    min_interval_seconds,
)
from ..core.schema_loader import DEFAULT_SCHEMA_DIRECTORY, SchemaLoader
from ..core.schema_resolver import SchemaResolver
from ..core.status_logger import RUNNING, SUSPENDED, WorkflowStatusLogger
from ..core.workflow_engine import WorkflowEngine
from ..core.workflow_validator import WorkflowValidator
from ..dry_run import DryRunClient, full_instance
from ..visualization import input_rejected, node_status, to_graph, to_mermaid
from .settings import SettingsError, StudioSettings, load_settings, save_settings

STATIC_DIR = Path(__file__).resolve().parent / "static"

#: Largest workflow definition POST /api/validate accepts
MAX_VALIDATE_BYTES = 2 * 1024 * 1024

#: Longest wait for a started run to be recorded, before POST /api/runs gives up
RUN_START_TIMEOUT_SECONDS = 30
#: Prebuilt workflows with this tag are followed by WorkflowEngine.build() of their output
BUILDS_WORKFLOW_TAG = "builds-workflow"
#: Where the outcome of such a build is recorded, by the run it follows
BUILDS_COLLECTION = "studio_builds"
#: What the studio's --model is assumed to do when there is no model registry
ASSUMED_MODEL_CAPABILITIES = ("reasoning", "json_output", "instruction_following")
#: How often the studio's scheduler looks for due schedules
SCHEDULE_INTERVAL_SECONDS = 15.0
#: Tag of the runs a schedule started
SCHEDULED_TAG = "scheduled"
#: How the studio addresses the package's prebuilt workflows (PREBUILT_WORKFLOWS_DIR)
PREBUILT_PREFIX = "prebuilt:"

logger = logging.getLogger(__name__)

__all__ = ["create_app", "load_workflows", "scan_workflows"]


def scan_workflows(workflows_dir: Optional[Path]) -> Dict[str, Dict[str, Any]]:
    """The ``*.json`` files in a directory (recursively), by relative path.

    Each entry has ``file`` (the relative path, with ``/``), ``definition``
    (the JSON object, or ``None``) and ``error`` (why the file is not a
    workflow definition: unreadable, not JSON, not an object or no
    ``workflow_id``; else ``None``).
    """
    entries: Dict[str, Dict[str, Any]] = {}
    if workflows_dir is None:
        return entries
    root = Path(workflows_dir)
    for path in sorted(root.rglob("*.json")):
        file = path.relative_to(root).as_posix()
        try:
            entries[file] = {
                "file": file,
                **_classify(json.loads(path.read_text(encoding="utf-8"))),
            }
        except (OSError, ValueError) as e:
            entries[file] = {
                "file": file,
                "definition": None,
                "error": f"Not readable as JSON: {e}",
            }
    return entries


def _classify(document: Any) -> Dict[str, Any]:
    """``definition`` and ``error`` (why it is not a workflow definition) of a JSON document."""
    if not isinstance(document, dict):
        return {"definition": None, "error": "Not a JSON object"}
    if not isinstance(document.get("workflow_id"), str):
        return {"definition": document, "error": "No workflow_id"}
    return {"definition": document, "error": None}


def load_workflows(workflows_dir: Optional[Path]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Workflow definitions in a directory (recursively), by (workflow_id, version).

    Files that are not JSON objects with a ``workflow_id`` are skipped; of
    several files with the same ID and version, the first by path wins.
    """
    return {
        key: entry["definition"]
        for key, entry in _by_id_and_version(scan_workflows(workflows_dir)).items()
    }


def _workflow_files(
    workflows_dir: Optional[Path], stored: Optional[AssetCatalog] = None
) -> Dict[str, Dict[str, Any]]:
    """The workflows directory's files (or ``stored`` ones), then the package's prebuilt workflows.

    Prebuilt ones are keyed ``prebuilt:<file>`` and marked ``prebuilt``; they are
    read-only (saves only go into the workflows directory, or the store). Coming
    second, a file of yours with the same workflow ID and version wins for run
    graphs. A stored workflow's entry also has its ``revision``.
    """
    entries = scan_workflows(workflows_dir) if stored is None else _stored_workflows(stored)
    for file, entry in scan_workflows(PREBUILT_WORKFLOWS_DIR).items():
        key = PREBUILT_PREFIX + file
        entries.setdefault(key, {**entry, "file": key, "prebuilt": True})
    return entries


def _stored_workflows(catalog: AssetCatalog) -> Dict[str, Dict[str, Any]]:
    """The latest version of each workflow in the catalog's store, as scan_workflows lists files."""
    entries: Dict[str, Dict[str, Any]] = {}
    for asset in catalog.backend.list("workflow"):
        try:
            entry = _classify(asset.json())
        except ValueError as e:
            entry = {"definition": None, "error": f"Not readable as JSON: {e}"}
        entries[asset.path] = {"file": asset.path, "revision": asset.revision, **entry}
    return entries


def _by_id_and_version(entries: Dict[str, Dict[str, Any]]) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """Scanned workflow definitions by (workflow_id, version); the first by path wins."""
    found: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for entry in entries.values():
        if entry["error"] is None:
            definition = entry["definition"]
            found.setdefault((definition["workflow_id"], str(definition.get("version"))), entry)
    return found


def unchecked_references(definition: Dict[str, Any]) -> List[Dict[str, str]]:
    """Hook and escalation handler names a definition references.

    The engine that runs the workflow checks them against the functions its
    application registers, which a validator of the definition alone can't see.
    """
    references: List[Dict[str, str]] = []
    hooks = definition.get("hooks")
    for hook, name in (hooks if isinstance(hooks, dict) else {}).items():
        references.append({"where": f"hooks.{hook}", "name": str(name)})
    global_config = definition.get("global_config")
    owners = [
        (
            "global_config.default_error_handling",
            global_config.get("default_error_handling")
            if isinstance(global_config, dict)
            else None,
        )
    ]
    nodes = definition.get("nodes")
    for node in nodes if isinstance(nodes, list) else []:
        if isinstance(node, dict):
            owners.append((f"{node.get('node_id')}.error_handling", node.get("error_handling")))
    for where, handling in owners:
        name = handling.get("escalation_handler") if isinstance(handling, dict) else None
        if name is not None:
            references.append({"where": f"{where}.escalation_handler", "name": str(name)})
    return references


def schema_references(definition: Any) -> List[Dict[str, str]]:
    """The schema files a definition references: ``{"where", "name"}`` each.

    ``name`` is the schema's name for the schema loader (its path in a schema
    directory, without ``.json``); ``where`` starts with the node ID for
    references in a node. File references to prompts are left out.
    """
    references: List[Dict[str, str]] = []

    def visit(value: Any, where: str) -> None:
        if isinstance(value, list):
            for i, item in enumerate(value):
                node_id = (
                    item.get("node_id") if where == "nodes" and isinstance(item, dict) else None
                )
                visit(item, node_id if isinstance(node_id, str) else f"{where}[{i}]")
            return
        if not isinstance(value, dict):
            return
        kind = value.get("source_type")
        target = value.get("file_path") if kind == "file" else value.get("reference")
        if kind in ("file", "reference") and isinstance(target, str):
            name = target.split("#", 1)[0] if kind == "reference" else target
            if kind == "reference" or name.endswith(".json"):  # else a prompt file
                name = name.removeprefix("./").removesuffix(".json")
                if name:
                    references.append({"where": where, "name": name})
            return
        for key, item in value.items():
            visit(item, f"{where}.{key}" if where else key)

    visit(definition, "")
    return references


def _schema_files(loader: SchemaLoader) -> Dict[str, Dict[str, Any]]:
    """Every schema the loader can load, by name, in its search order.

    The first directory with a name wins, as in the loader; ``shadows`` says
    that a later (e.g. bundled) directory has a schema of the same name.
    Files (or symlinks) that lead out of their directory are left out.
    """
    schemas: Dict[str, Dict[str, Any]] = {}
    if not loader.schema_directories:  # from a catalog: the store, then the bundled schemas
        for backend in loader.assets.sources:
            for asset in backend.list("schema"):
                name = asset.path.removesuffix(".json")
                if name in schemas:
                    schemas[name]["shadows"] = True
                    continue
                schemas[name] = _schema_entry(
                    name, "yours" if asset.source == "store" else "bundled", asset.source
                )
                _describe_schema(schemas[name], asset.content)
        return schemas
    for directory in loader.schema_directories:
        source = "bundled" if directory == DEFAULT_SCHEMA_DIRECTORY.resolve() else "yours"
        for path in sorted(directory.rglob("*.json")):
            if not path.resolve().is_relative_to(directory):
                continue
            name = path.relative_to(directory).with_suffix("").as_posix()
            if name in schemas:
                schemas[name]["shadows"] = True
                continue
            entry = _schema_entry(name, source, str(path))
            try:
                _describe_schema(entry, path.read_text(encoding="utf-8"))
            except OSError as e:
                entry["error"] = f"Can't be read: {e}"
            schemas[name] = entry
    return schemas


def _schema_entry(name: str, source: str, path: str) -> Dict[str, Any]:
    return {
        "name": name,
        "source": source,
        "path": path,
        "shadows": False,
        "title": None,
        "description": None,
        "error": None,
    }


def _describe_schema(entry: Dict[str, Any], content: str) -> None:
    """Fill a schema entry's title and description from its content, or its error."""
    try:
        document = json.loads(content)
        if not isinstance(document, dict):
            raise ValueError(f"not a JSON object but {type(document).__name__}")
        for key in ("title", "description"):
            if isinstance(document.get(key), str):
                entry[key] = document[key]
    except ValueError as e:
        entry["error"] = f"Can't be read: {e}"


async def _read_json_body(request: Request) -> Union[bytes, JSONResponse]:
    """The JSON request body, or the error response for a wrong content type, size or JSON.

    JSON only: a cross-site page can't send it without a CORS preflight, which
    the studio doesn't answer. At most ``MAX_VALIDATE_BYTES``.
    """
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        return JSONResponse(
            {"error": "Send the workflow definition as application/json"}, status_code=415
        )
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_VALIDATE_BYTES:
            return JSONResponse(
                {"error": f"Larger than {MAX_VALIDATE_BYTES} bytes"}, status_code=413
            )
    try:
        json.loads(bytes(body))
    except ValueError as e:
        return JSONResponse({"error": f"Not valid JSON: {e}"}, status_code=400)
    return bytes(body)


def _save_path(root: Path, file: str) -> Optional[Path]:
    """Where to save ``file`` inside ``root``, or None if the name may not be used.

    The name must be a relative ``/``-separated path ending in ``.json``,
    without empty, ``.``, ``..`` or hidden (``.``-prefixed) parts or
    backslashes, must not start like a prebuilt workflow's (``prebuilt:``),
    and must resolve inside ``root`` (no symlink out of it).
    """
    parts = file.split("/")
    if (
        "\\" in file
        or file.startswith(PREBUILT_PREFIX)
        or not file.endswith(".json")
        or any(part in ("", ".", "..") or part.startswith(".") for part in parts)
    ):
        return None
    root = root.resolve()
    target = (root / Path(*parts)).resolve()
    return target if target.is_relative_to(root) and target != root else None


def _create_file(target: Path, body: bytes) -> None:
    """Write a new file; raises FileExistsError rather than overwrite one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "xb") as f:  # exclusive: never replaces an existing file
        f.write(body)


def _diagram(
    definition: Dict[str, Any],
    status: Optional[Dict[str, str]] = None,
    rejected: Iterable[str] = (),
) -> Optional[str]:
    """The Mermaid diagram of a definition, or None if it is too malformed to draw."""
    try:
        return to_mermaid(definition, status, rejected)
    except Exception:  # a viewer must show any file, however malformed
        return None


def _graph(
    definition: Dict[str, Any],
    status: Optional[Dict[str, str]] = None,
    rejected: Iterable[str] = (),
) -> Optional[Dict[str, Any]]:
    """The graph of a definition as data, or None if it is too malformed to draw."""
    try:
        return to_graph(definition, status, rejected)
    except Exception:  # as _diagram
        return None


def _presentations(definition: Dict[str, Any]) -> Dict[str, str]:
    """How the run page asks at each human node (``human_config.presentation``)."""
    nodes = definition.get("nodes")
    return {
        node["node_id"]: node["human_config"].get("presentation", "form")
        for node in (nodes if isinstance(nodes, list) else [])
        if isinstance(node, dict) and isinstance(node.get("human_config"), dict)
    }


class _RunLogger(WorkflowStatusLogger):
    """Records a studio run, with payloads, and reports each run ID once recorded.

    ``on_start`` may be replaced between runs of the same engine (the chained
    build of a ``builds-workflow`` run).
    """

    def __init__(self, store: NoSQLEngine, on_start: Callable[[str], None]):
        super().__init__(store=store, capture_payloads=True)
        self.on_start = on_start

    def workflow_started(self, run_id: str, workflow_definition: Dict[str, Any]) -> None:
        try:
            super().workflow_started(run_id, workflow_definition)
        finally:
            self.on_start(run_id)


class _Live:
    """The settings in effect; a save on the Settings page applies to the next request."""

    def __init__(
        self,
        root: Path,
        settings: StudioSettings,
        llm_client: Optional[ChatCompletionsClient],
        inline_mcp: Optional[Dict[str, Any]],
    ):
        self.root, self.llm_client, self._inline_mcp = root, llm_client, inline_mcp
        self.settings = StudioSettings()
        self.apply(settings, keep_client=llm_client is not None)

    def apply(self, settings: StudioSettings, keep_client: bool = False) -> None:
        def path(value: Optional[str]) -> Optional[Path]:
            return settings.resolve(self.root, value)

        endpoint = (settings.base_url, settings.api_key_env)
        if not keep_client and endpoint != (self.settings.base_url, self.settings.api_key_env):
            self.llm_client = _openai_client(settings) if settings.base_url else None
        self.workflows_dir = path(settings.workflows)
        self.schema_dirs: Optional[List[Path]] = [Path(p) for p in map(path, settings.schemas) if p]
        self.prompt_dirs: Optional[List[Path]] = [Path(p) for p in map(path, settings.prompts) if p]
        self.schema_dirs, self.prompt_dirs = self.schema_dirs or None, self.prompt_dirs or None
        self.mcp_servers: Optional[Union[Path, Dict[str, Any]]] = (
            path(settings.mcp) or self._inline_mcp
        )
        self.model_registry_path = settings.resolve_store(self.root, settings.model_registry)
        self.default_model = settings.model
        self.validator = WorkflowValidator(SchemaLoader(self.schema_dirs))
        self.settings = settings


def _openai_client(settings: StudioSettings) -> ChatCompletionsClient:
    from openai import OpenAI

    api_key = os.environ.get(settings.api_key_env) or "not-needed"
    return cast(ChatCompletionsClient, OpenAI(base_url=settings.base_url, api_key=api_key))


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _assumed_models(model: Optional[str]) -> List[Dict[str, Any]]:
    """The studio's one model, for building without a model registry.

    Its capabilities are assumed (no tool calling), so built workflows use no tools.
    """
    if not model:
        return []
    return [
        {
            "model_id": model,
            "model_name": model,
            "provider": "openai-compatible",
            "capabilities": list(ASSUMED_MODEL_CAPABILITIES),
            "context_window": 128000,
            "max_tokens_limit": 8000,
        }
    ]


# The studio run executing in this context (parallel nodes copy it): a run's log
# handler keeps only its own records while other runs execute in other threads
_studio_run: ContextVar[Optional[object]] = ContextVar("studio_run", default=None)


def _execute(run: Callable[[], None], store: NoSQLEngine, log_level: Optional[str] = None) -> None:
    """Call ``run`` (``_execute_run`` or ``_execute_build``) in a background thread.

    With ``log_level``, the run's log records from that level up, of any logger,
    are stored with it (``StoreLogHandler``), as are those of the build that follows.
    """
    if log_level is None:
        return run()
    marker = object()
    _studio_run.set(marker)
    handler = StoreLogHandler(store, level=log_level)
    handler.addFilter(lambda record: _studio_run.get() is marker)
    root = logging.getLogger()
    if root.getEffectiveLevel() > handler.level:  # else the root logger drops them first
        root.setLevel(handler.level)
    root.addHandler(handler)
    try:
        run()
    finally:
        root.removeHandler(handler)


def _execute_run(
    engine: WorkflowEngine,
    run_logger: "_RunLogger",
    definition: Dict[str, Any],
    workflow_input: Any,
    build_models: Optional[List[Dict[str, Any]]] = None,
) -> None:
    """Run a workflow; the engine records the outcome.

    With ``build_models`` (a prebuilt ``builds-workflow`` workflow), the run gets
    a record in ``BUILDS_COLLECTION`` as it starts (``waiting``). If it succeeds,
    ``engine.build()`` of its output, the clarified task, follows as a run of its
    own (``building``, then ``succeeded`` or ``failed``); otherwise the record
    says why nothing was built (``skipped``). ``[]`` means the engine's model
    registry.
    """
    store = run_logger.store
    run_ids: List[str] = []
    report = run_logger.on_start

    def on_start(run_id: str) -> None:
        if not run_ids and build_models is not None:  # before anyone can read the run
            store.insert(
                BUILDS_COLLECTION, {"run_id": run_id, "status": "waiting", "build_run_id": None}
            )
        run_ids.append(run_id)
        report(run_id)

    run_logger.on_start = on_start
    error: Optional[str] = None
    try:
        result = engine.execute(definition, workflow_input)
    except Exception as e:  # recorded as a failed run by the engine's status logger
        logger.exception("Studio run of workflow %s failed", definition.get("workflow_id"))
        result = None
        error = str(e)
    if build_models is None or not run_ids:
        return

    def record(update: Dict[str, Any]) -> None:
        store.update(BUILDS_COLLECTION, {"run_id": run_ids[0]}, update)

    if result is None or not result.success:
        reason = error if result is None else result.error
        record({"status": "skipped", "error": f"Nothing was built: the run failed ({reason})"})
        return
    record({"status": "building", "started_at": _now()})
    run_logger.on_start = lambda build_run_id: record({"build_run_id": build_run_id})
    record({**_build(engine, result.output, build_models), "finished_at": _now()})


def _build(
    engine: WorkflowEngine, task: Dict[str, Any], build_models: List[Dict[str, Any]]
) -> Dict[str, Any]:
    """``engine.build()`` of a clarified task: the outcome for its ``BUILDS_COLLECTION`` record."""
    try:
        built = engine.build(task, available_models=build_models or None)
    except Exception as e:  # no models, unreachable MCP servers, ...
        logger.exception("Studio build failed")
        return {"status": "failed", "error": str(e)}
    output = built.output or {}
    return {
        "status": "succeeded" if built.success else "failed",
        "workflow_definition": output.get("workflow_definition"),
        "validation": output.get("validation"),
        "error": built.error,
    }


def _execute_build(
    engine: WorkflowEngine,
    run_logger: "_RunLogger",
    task: Dict[str, Any],
    build_models: List[Dict[str, Any]],
    refused: Callable[[str], None],
) -> None:
    """Build a workflow from a clarified task (``POST /api/builds``) as a run of its own.

    The builder's run gets a ``BUILDS_COLLECTION`` record keyed by its own run ID
    (``building``, then ``succeeded`` or ``failed``), as a ``builds-workflow`` run's
    chained build does. If the build fails before its run starts, ``refused``
    gets the error instead of ``run_logger.on_start`` a run ID.
    """
    store, report = run_logger.store, run_logger.on_start
    run_ids: List[str] = []

    def on_start(run_id: str) -> None:
        if not run_ids:  # before anyone can read the run
            store.insert(
                BUILDS_COLLECTION,
                {
                    "run_id": run_id,
                    "status": "building",
                    "build_run_id": run_id,
                    "started_at": _now(),
                },
            )
            run_ids.append(run_id)
            report(run_id)

    run_logger.on_start = on_start
    outcome = _build(engine, task, build_models)
    if not run_ids:
        refused(outcome.get("error") or "The build did not start")
        return
    store.update(BUILDS_COLLECTION, {"run_id": run_ids[0]}, {**outcome, "finished_at": _now()})


class _RunRefused(Exception):
    """A run can't start: the HTTP status and body to answer with."""

    def __init__(self, status_code: int, body: Dict[str, Any]):
        super().__init__(body["error"])
        self.status_code, self.body = status_code, body


def create_app(
    store_path: Optional[Union[str, Path]] = None,
    workflows_dir: Optional[Path] = None,
    schema_dirs: Optional[Sequence[Path]] = None,
    prompt_dirs: Optional[Sequence[Path]] = None,
    llm_client: Optional[ChatCompletionsClient] = None,
    default_model: Optional[str] = None,
    mcp_servers: Optional[Union[str, Path, Dict[str, Any]]] = None,
    model_registry_path: Optional[Union[str, Path]] = None,
    base_url: Optional[str] = None,
    settings_path: Optional[Path] = None,
    assets: Optional[str] = None,
    schedule_interval_seconds: Optional[float] = SCHEDULE_INTERVAL_SECONDS,
) -> Starlette:
    """The studio as an ASGI app.

    Args:
        store_path: The store a ``WorkflowStatusLogger`` writes to, a location
            :func:`~agent_framework.core.nosql_engine.open_store` opens (TinyDB
            file, SQLite file or ``sqlite:///path``); without it, the settings'
            ``store``. Read once: a store saved on the Settings page applies
            after a restart
        workflows_dir: Directory with workflow definition files, to show them
            and to draw each run's graph (matched by ``workflow_id`` and
            ``version``)
        schema_dirs: Your schema directories, searched before the bundled
            schemas, as your engine's ``schema_dirs``
        prompt_dirs: Your prompt directories, searched before the bundled
            prompts, as your engine's ``prompt_dirs``
        llm_client: The client for runs started in the studio (``POST
            /api/runs``); without one only dry runs can be started
        default_model: The engine's ``default_model`` for those runs
        mcp_servers: MCP servers whose tools those runs may call (the engine's
            ``mcp_servers``); a person approves side-effecting calls in the Inbox
        model_registry_path: Model registry the builder of a ``builds-workflow``
            run (*Build a workflow*) chooses models from; without it, only
            ``default_model``, assumed to call no tools
        base_url: OpenAI-compatible endpoint to build the run client from, when
            ``llm_client`` is not given
        settings_path: The ``studio.json`` the Settings page reads and saves.
            Its values apply where the arguments above are not given (they
            override it until the next save); relative paths in it are
            relative to its directory. Without it, settings are read-only.
        assets: Where workflows, schemas and prompts live: ``"files"`` (the
            directories above; default) or ``"store"`` (the store, versioned,
            with the bundled ones as fallback; saves add a revision)
        schedule_interval_seconds: How often the scheduler looks for due
            schedules (``/api/schedules``) while the app runs; None: it
            doesn't run on its own (``app.state.scheduler.tick()`` does)

    Raises:
        SettingsError: The settings file can't be read, or with the arguments
            names paths that don't exist, or no store is given
    """

    def absolute(value: Optional[Union[str, Path]]) -> Optional[str]:
        return str(Path(value).resolve()) if value is not None else None

    def absolute_store(value: Optional[Union[str, Path]]) -> Optional[str]:
        return None if value is None else StudioSettings().resolve_store(Path.cwd(), str(value))

    overrides: Dict[str, Any] = {  # the arguments given, e.g. command-line flags
        "workflows": absolute(workflows_dir),
        "schemas": [absolute(d) for d in schema_dirs or []],
        "prompts": [absolute(d) for d in prompt_dirs or []],
        "mcp": absolute(mcp_servers) if isinstance(mcp_servers, (str, Path)) else None,
        "store": absolute_store(store_path),
        "model_registry": absolute_store(model_registry_path),
        "base_url": base_url,
        "model": default_model,
        "assets": assets,
    }
    # The fields a saved value replaces at once; not the store, which a
    # flag sets again at the restart a new store needs
    overridden = sorted(k for k, v in overrides.items() if v not in (None, []) and k != "store")
    root = settings_path.resolve().parent if settings_path else Path.cwd()
    initial = (load_settings(settings_path) if settings_path else StudioSettings()).merged(
        overrides
    )
    if settings_path and (problems := initial.problems(root)):
        raise SettingsError(problems)
    store = initial.resolve_store(root, initial.store)
    if store is None:
        raise SettingsError({"store": "not set: pass a store or set one in the settings"})
    inline_mcp = mcp_servers if isinstance(mcp_servers, dict) else None
    live = _Live(root, initial, llm_client, inline_mcp)
    # The store runs started here write to: one instance, opened on the first
    # run, whose lock serializes all writes of this process.
    run_stores: List[NoSQLEngine] = []
    run_stores_guard = threading.Lock()

    def run_store() -> NoSQLEngine:
        with run_stores_guard:
            if not run_stores:
                run_stores.append(open_store(store, auto_create_dir=False))
            return run_stores[0]

    @contextmanager
    def status() -> Iterator[WorkflowStatusLogger]:
        # A fresh store per request: TinyDB caches query results per instance
        # and would not see runs another process records meanwhile. Reads wait
        # for this process's run writes, so they never see a half-written file.
        writing: ContextManager[Any] = run_stores[0].transaction() if run_stores else nullcontext()
        with writing, open_store(store, auto_create_dir=False) as reading:
            yield WorkflowStatusLogger(store=reading)

    @contextmanager
    def escalations() -> Iterator[EscalationStore]:
        """The escalation store for changes, on the store studio runs write to.

        In a transaction, refreshed first, so it sees what other processes
        wrote; waiting runs of this process wake at once.
        """
        store = run_store()
        with store.transaction():
            store.refresh()
            yield EscalationStore(store)

    def catalog() -> Optional[AssetCatalog]:
        """The project's assets when they live in the store, else None (directories)."""
        if live.settings.assets != "store":
            return None
        engine = run_store()
        engine.refresh()  # see what other processes saved
        return AssetCatalog(StoreAssets(engine), [bundled_assets()])

    def schema_loader(assets: Optional[AssetCatalog] = None) -> SchemaLoader:
        """A fresh schema loader (files and stored assets may change)."""
        assets = assets or catalog()
        return SchemaLoader(assets=assets) if assets else SchemaLoader(live.schema_dirs)

    def prompt_loader(assets: Optional[AssetCatalog] = None) -> PromptLoader:
        assets = assets or catalog()
        return PromptLoader(assets=assets) if assets else PromptLoader(live.prompt_dirs)

    def workflow_files() -> Dict[str, Dict[str, Any]]:
        return _workflow_files(live.workflows_dir, catalog())

    def list_runs(request: Request) -> JSONResponse:
        params = request.query_params
        limit = params.get("limit", "")
        with status() as logger:
            runs = logger.query(
                workflow_id=params.get("workflow_id") or None,
                status=params.get("status") or None,
                limit=int(limit) if limit.isdigit() else None,
            )
            workflow_ids = sorted({run["workflow_id"] for run in logger.query()})
        return JSONResponse({"runs": runs, "workflow_ids": workflow_ids})

    def analytics_options(last: Optional[int] = None) -> Dict[str, Any]:
        """The analytics settings as options of workflow_analytics (unset: its defaults)."""
        settings = live.settings
        options: Dict[str, Any] = {
            "last": last or settings.analytics_last_runs,
            "min_executions": settings.degradation_min_executions,
        }
        if settings.degradation_delta is not None:
            options["delta"] = settings.degradation_delta / 100
        return {k: v for k, v in options.items() if v is not None}

    def recommendation_options() -> Dict[str, Any]:
        """The trend thresholds as options of recommendations (unset: their defaults)."""
        options = analytics_options()
        options.pop("last", None)  # recommendations look at 200 runs, not the baseline's
        return options

    def analytics(
        logger: WorkflowStatusLogger,
        workflow_id: str,
        run_id: Optional[str] = None,
        last: Optional[int] = None,
    ) -> Dict[str, Any]:
        """The workflow's KPIs over its last runs, with the analytics settings."""
        return workflow_analytics(logger, workflow_id, run_id=run_id, **analytics_options(last))

    def history_range(request: Request) -> Union[Optional[int], JSONResponse]:
        """``?last=`` of the analytics page: a number of runs, ``all`` (None) or 200."""
        last = request.query_params.get("last", "200")
        if last == "all":
            return None
        if last.isdigit() and int(last) >= 1:
            return int(last)
        return JSONResponse(
            {"error": "last must be a whole number from 1, or all"}, status_code=400
        )

    def get_analytics_overview(request: Request) -> JSONResponse:
        """Every workflow with counted runs and its KPIs, degrading ones first, and how many
        recommendations its Inbox item holds."""
        with status() as logger:
            rows = analytics_overview(logger, **analytics_options())
            items = {i["workflow_id"]: i for i in recommendation_items(logger)}
        for row in rows:
            row["recommendations"] = len(
                items.get(row["workflow_id"], {}).get("recommendations") or []
            )
        return JSONResponse({"workflows": rows})

    def get_workflow_recommendations(request: Request) -> JSONResponse:
        """The workflow's recommendations over ``?last=`` runs, without the dismissed ones."""
        last = history_range(request)
        if isinstance(last, JSONResponse):
            return last
        workflow_id = request.path_params["workflow_id"]
        options = recommendation_options()
        with status() as logger:
            found = recommendations(logger, workflow_id, last=last, **options)
            item = recommendation_item(logger, workflow_id)
        shown = without_dismissed(
            found,
            (item or {}).get("dismissed") or {},
            **({"delta": options["delta"]} if "delta" in options else {}),
        )
        return JSONResponse(
            {
                "workflow_id": workflow_id,
                "last": last,
                "recommendations": shown,
                "dismissed": len(found) - len(shown),
                "item": item,
            }
        )

    def list_recommendations(request: Request) -> JSONResponse:
        """The workflows' recommendations Inbox items (``?status=open,acknowledged,closed``)."""
        with status() as logger:
            items = recommendation_items(logger, request.query_params.get("status"))
            open_count = len(recommendation_items(logger, OPEN))
        return JSONResponse({"items": items, "open_count": open_count})

    async def recommendation_action(request: Request) -> JSONResponse:
        """POST acknowledge ``{"responder"}`` or dismiss ``{"responder", "id"}``."""
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        document = json.loads(body)
        responder = document.get("responder") if isinstance(document, dict) else None
        if not isinstance(responder, str) or not responder.strip():
            return JSONResponse({"error": "A responder name is required"}, status_code=422)
        workflow_id, verb = request.path_params["workflow_id"], request.path_params["verb"]
        if verb not in ("acknowledge", "dismiss"):
            return JSONResponse({"error": f"Unknown action '{verb}'"}, status_code=404)

        def act() -> JSONResponse:
            with escalations() as store:
                logger = WorkflowStatusLogger(store=store.store)
                try:
                    if verb == "acknowledge":
                        return JSONResponse(
                            acknowledge_recommendations(logger, workflow_id, responder)
                        )
                    value = document.get("value")
                    return JSONResponse(
                        dismiss_recommendation(
                            logger,
                            workflow_id,
                            str(document.get("id")),
                            responder,
                            value if isinstance(value, (int, float)) else None,
                        )
                    )
                except KeyError:
                    return JSONResponse(
                        {"error": f"No such recommendation of '{workflow_id}'"}, status_code=404
                    )

        return await run_in_threadpool(act)

    def get_analytics_history(request: Request) -> JSONResponse:
        """A workflow's KPIs over a rolling window of runs (``?last=``: 200, a number or all)."""
        last = history_range(request)
        if isinstance(last, JSONResponse):
            return last
        with status() as logger:
            result = workflow_history(logger, request.path_params["workflow_id"], last=last)
        return JSONResponse(result)

    def get_node_analysis(request: Request) -> JSONResponse:
        """A node's executions compared by segment, and its top errors (``?last=`` as history)."""
        last = history_range(request)
        if isinstance(last, JSONResponse):
            return last
        with status() as logger:
            result = node_analysis(
                logger, request.path_params["workflow_id"], request.path_params["node_id"], last
            )
        return JSONResponse(result)

    def get_analytics(request: Request) -> JSONResponse:
        """KPIs of a workflow (all versions) over its last runs; ``run_id``: compare a run."""
        params = request.query_params
        last = params.get("last")
        if last is not None and not (last.isdigit() and int(last) >= 1):
            return JSONResponse({"error": "last must be a whole number from 1"}, status_code=400)
        with status() as logger:
            result = analytics(
                logger,
                request.path_params["workflow_id"],
                params.get("run_id"),
                int(last) if last is not None else None,
            )
        return JSONResponse(result)

    def get_node_run(request: Request) -> JSONResponse:
        run_id, node_run_id = request.path_params["run_id"], request.path_params["node_run_id"]
        with status() as logger:
            node = logger.get_node_run(run_id, node_run_id)
            if node is None:
                return JSONResponse(
                    {"error": f"No node execution '{node_run_id}' in run '{run_id}'"},
                    status_code=404,
                )
            node["payloads"] = logger.get_payloads(run_id, node_run_id)
            node["tool_call_records"] = logger.get_tool_calls(run_id, node_run_id)
            memory = logger.get_node_memory(run_id, node_run_id)
        node["lessons"] = (
            {"used": memory["used"], "learned": memory["learned"], "attempts": memory["attempts"]}
            if memory
            else None
        )
        return JSONResponse(node)

    def get_run(request: Request) -> JSONResponse:
        run_id = request.path_params["run_id"]
        with status() as logger:
            run = logger.get_run(run_id)
            if run is None:
                return JSONResponse({"error": f"No run '{run_id}'"}, status_code=404)
            run["tool_calls"] = logger.get_tool_calls(run_id)
            run["logs"] = log_records(logger.store, run_id)  # from a StoreLogHandler, if any
            # The run's own payloads; a node's come with its node execution
            payloads = logger.get_payloads(run_id)
            run["payloads"] = [p for p in payloads if p["node_run_id"] is None]
            for node in run["nodes"]:
                node["payloads"] = [
                    {k: p[k] for k in ("kind", "size_bytes", "truncated")}
                    for p in payloads
                    if p["node_run_id"] == node["node_run_id"]
                ]
            run["escalations"] = EscalationStore(logger.store).query(run_id=run_id)
            run["build"] = logger.store.find_one(BUILDS_COLLECTION, {"run_id": run_id})
            run["analytics"] = analytics(logger, run["workflow_id"], run_id)
        entry = _by_id_and_version(workflow_files()).get(
            (run["workflow_id"], str(run.get("version")))
        )
        run["workflow_file"] = entry["file"] if entry else None
        statuses, rejected = node_status(run["nodes"]), input_rejected(run["nodes"])
        run["diagram"] = _diagram(entry["definition"], statuses, rejected) if entry else None
        run["graph"] = _graph(entry["definition"], statuses, rejected) if entry else None
        presentations = _presentations(entry["definition"]) if entry else {}
        for escalation in run["escalations"]:
            escalation["presentation"] = presentations.get(escalation.get("node_id"), "form")
        built = (run["build"] or {}).get("workflow_definition")
        if built:
            run["build"]["graph"] = _graph(built)
        return JSONResponse(run)

    def validator() -> WorkflowValidator:
        assets = catalog()
        return WorkflowValidator(schema_loader(assets)) if assets else live.validator

    def validate(
        entry: Dict[str, Any], checker: Optional[WorkflowValidator] = None
    ) -> Tuple[bool, List[str]]:
        if entry["error"] is not None:
            return False, [entry["error"]]
        return (checker or validator()).validate(entry["definition"])

    def list_workflows(request: Request) -> JSONResponse:
        workflows = []
        checker = validator()
        for entry in workflow_files().values():
            definition = entry["definition"] or {}
            nodes = definition.get("nodes")
            valid, errors = validate(entry, checker)
            workflows.append(
                {
                    "file": entry["file"],
                    "prebuilt": entry.get("prebuilt", False),
                    "revision": entry.get("revision"),
                    "workflow_id": definition.get("workflow_id"),
                    "workflow_name": definition.get("workflow_name"),
                    "version": definition.get("version"),
                    "node_count": len(nodes) if isinstance(nodes, list) else None,
                    "valid": valid,
                    "error_count": len(errors),
                }
            )
        directory = str(live.workflows_dir) if live.workflows_dir is not None else None
        stored = live.settings.assets == "store"
        return JSONResponse(
            {"directory": None if stored else directory, "store": stored, "workflows": workflows}
        )

    def describe(entry: Dict[str, Any]) -> Dict[str, Any]:
        definition = entry["definition"]
        valid, errors = validate(entry)
        return {
            "definition": definition,
            "valid": valid,
            "errors": errors,
            "unchecked_references": unchecked_references(definition) if definition else [],
            "schemas": schema_references(definition) if definition else [],
            "diagram": _diagram(definition) if definition else None,
            "graph": _graph(definition) if definition else None,
            "plan": execution_plan(definition) if valid else None,
            "prompts": prompt_templates(definition) if definition else {},
        }

    def prompt_templates(definition: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
        """Each task node's prompt template, or why it can't be built.

        Fresh loaders per request, so edits to prompt and schema files show up.
        """
        assets = catalog()
        resolver = SchemaResolver(schema_loader(assets), prompt_loader(assets))
        templates: Dict[str, Dict[str, str]] = {}
        nodes = definition.get("nodes")
        for node in nodes if isinstance(nodes, list) else []:
            if not (
                isinstance(node, dict)
                and node.get("node_type", "task") == "task"
                and isinstance(node.get("node_id"), str)
                and isinstance(node.get("agent_component"), dict)
            ):
                continue
            try:
                templates[node["node_id"]] = {
                    "template": task_prompt_template(node, definition, resolver)
                }
            except Exception as e:  # shown on the page instead of the template
                templates[node["node_id"]] = {"error": str(e)}
        return templates

    def get_workflow(request: Request) -> JSONResponse:
        file = request.path_params["file"]
        entry = workflow_files().get(file)  # only listed files
        if entry is None:
            return JSONResponse({"error": f"No workflow file '{file}'"}, status_code=404)
        detail = describe(entry)
        run = {
            "available": live.llm_client is not None,
            "model": live.default_model,
            "input": example_input(entry["definition"]) if detail["valid"] else None,
        }
        prebuilt = entry.get("prebuilt", False)
        schemas = (
            SchemaResolver(schema_loader(catalog())).resolve_workflow_schemas(entry["definition"])
            if detail["valid"]
            else {}
        )
        return JSONResponse(
            {
                "file": file,
                "prebuilt": prebuilt,
                "revision": entry.get("revision"),
                **detail,
                "input_schema": schemas.get("input_schema"),
                "output_schema": schemas.get("output_schema"),
                "run": run,
            }
        )

    def schema_uses() -> Dict[str, List[Dict[str, Any]]]:
        """Schema name -> where the listed workflow files (yours, then prebuilt) use it."""
        uses: Dict[str, List[Dict[str, Any]]] = {}
        for entry in workflow_files().values():
            definition = entry["definition"]
            if not isinstance(definition, dict):
                continue
            for reference in schema_references(definition):
                uses.setdefault(reference["name"], []).append(
                    {
                        "file": entry["file"],
                        "prebuilt": entry.get("prebuilt", False),
                        "workflow_id": definition.get("workflow_id"),
                        "workflow_name": definition.get("workflow_name"),
                        "where": reference["where"],
                    }
                )
        return uses

    def list_schemas(request: Request) -> JSONResponse:
        loader = schema_loader()  # fresh per request: files may change
        uses = schema_uses()
        schemas = [
            {**entry, "used_by": len(uses.get(name, []))}
            for name, entry in _schema_files(loader).items()
        ]
        directories = [
            {
                "path": str(directory),
                "source": "bundled" if directory == DEFAULT_SCHEMA_DIRECTORY.resolve() else "yours",
            }
            for directory in loader.schema_directories
        ] or [{"path": "store", "source": "yours"}, {"path": "bundled", "source": "bundled"}]
        return JSONResponse({"directories": directories, "schemas": schemas})

    def get_schema(request: Request) -> JSONResponse:
        name = request.path_params["name"].removesuffix(".json")
        loader = schema_loader()
        entry = _schema_files(loader).get(name)  # only listed files
        if entry is None:
            return JSONResponse({"error": f"No schema '{name}'"}, status_code=404)
        raw: Any = None
        resolved: Any = None
        error = entry["error"]
        if error is None:
            try:
                raw = loader.load_schema(name)
                resolved = loader.get_resolved_schema(name)
            except Exception as e:  # shown on the page: a schema the engine can't use
                error = str(e)
        return JSONResponse(
            {
                **entry,
                "error": error,
                "raw": raw,
                "resolved": resolved,
                "used_by": schema_uses().get(name, []),
            }
        )

    def example_input(definition: Dict[str, Any]) -> Any:
        """The first example input, else one with every property of the input schema."""
        examples = definition["workflow_input"].get("examples")
        if examples:
            return examples[0]
        resolver = SchemaResolver(schema_loader())
        return full_instance(resolver.resolve_workflow_schemas(definition).get("input_schema"))

    async def post_validate(request: Request) -> JSONResponse:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        # Validation is CPU work: keep it off the event loop
        return JSONResponse(await run_in_threadpool(describe, _classify(json.loads(body))))

    async def save_workflow(request: Request) -> JSONResponse:
        if live.settings.assets == "store":
            return await save_stored_workflow(request)
        if live.workflows_dir is None:
            return JSONResponse({"error": "No workflows directory to save to"}, status_code=404)
        file = request.path_params["file"]
        target = _save_path(Path(live.workflows_dir), file)
        if target is None:
            return JSONResponse(
                {
                    "error": f"'{file}' is not a file name inside the workflows directory: "
                    "use a relative path ending in .json, without '..' or hidden parts"
                },
                status_code=400,
            )
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        detail = await run_in_threadpool(describe, _classify(json.loads(body)))
        if not detail["valid"]:
            return JSONResponse(
                {"error": "Only a valid workflow can be saved", "errors": detail["errors"]},
                status_code=422,
            )
        try:
            await run_in_threadpool(_create_file, target, body)
        except FileExistsError:
            return JSONResponse(
                {"error": f"'{file}' already exists; the studio never overwrites files"},
                status_code=409,
            )
        return JSONResponse({"file": file, **detail}, status_code=201)

    async def save_stored_workflow(request: Request) -> JSONResponse:
        """Save a valid workflow to the store: a new revision if the file exists."""
        file = request.path_params["file"]
        if file.startswith(PREBUILT_PREFIX):
            return JSONResponse({"error": "Prebuilt workflows are read-only"}, status_code=400)
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        detail = await run_in_threadpool(describe, _classify(json.loads(body)))
        if not detail["valid"]:
            return JSONResponse(
                {"error": "Only a valid workflow can be saved", "errors": detail["errors"]},
                status_code=422,
            )
        assets = catalog()
        assert assets is not None
        try:
            saved = await run_in_threadpool(assets.save, "workflow", file, body.decode("utf-8"))
        except AssetError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse({"file": file, "revision": saved.revision, **detail}, status_code=201)

    def asset_history(request: Request) -> JSONResponse:
        """Every stored version of a workflow, schema or prompt, oldest first."""
        kind, path = request.path_params["kind"], request.path_params["path"]
        assets = catalog()
        if assets is None:
            return JSONResponse({"error": "Assets are kept as files: no versions"}, status_code=404)
        try:
            versions = assets.history(kind, path)
        except AssetError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        if not versions:
            return JSONResponse({"error": f"No stored {kind} {path}"}, status_code=404)
        return JSONResponse(
            {
                "kind": kind,
                "path": path,
                "versions": [
                    {
                        "revision": v.revision,
                        "hash": v.hash,
                        "created_at": v.created_at,
                        "created_by": v.created_by,
                        "content": v.content,
                    }
                    for v in versions
                ],
            }
        )

    def run_engine(dry_run: bool, run_logger: Optional["_RunLogger"] = None) -> WorkflowEngine:
        """An engine for a run started here (with ``run_logger``) or for its preflight."""
        client: Optional[ChatCompletionsClient] = DryRunClient() if dry_run else live.llm_client
        if client is None:
            raise _RunRefused(
                409,
                {
                    "error": "No model configured: start the studio with --base-url "
                    "(and --model), or start a dry run"
                },
            )
        return WorkflowEngine(
            llm_client=client,
            default_model="dry-run" if dry_run else live.default_model,
            status_logger=run_logger,
            assets=(assets := catalog()),
            schema_dirs=None if assets else live.schema_dirs,
            prompt_dirs=None if assets else live.prompt_dirs,
            escalations=EscalationStore(run_store()),
            mcp_servers=live.mcp_servers,
            model_registry_path=str(live.model_registry_path) if live.model_registry_path else None,
            # Lessons from real runs only: a dry run's placeholder outputs teach nothing
            memory=None if dry_run or run_logger is None else NodeMemory(store=run_store()),
            recommendations=recommendation_options(),
        )

    def checked_workflow(
        file: str, workflow_input: Dict[str, Any], engine: WorkflowEngine
    ) -> Dict[str, Any]:
        """The listed workflow file's entry, if a run of it with this input can start."""
        entry = workflow_files().get(file)  # only listed files
        if entry is None:
            raise _RunRefused(404, {"error": f"No workflow file '{file}'"})
        errors = (
            [entry["error"]]
            if entry["error"] is not None
            else engine.preflight(entry["definition"], workflow_input)
        )
        if errors:
            raise _RunRefused(422, {"error": "The run can't start", "errors": errors})
        return entry

    def begin_run(
        file: str, workflow_input: Dict[str, Any], dry_run: bool, tags: Sequence[str] = ()
    ) -> str:
        """Start a run of a listed workflow file in a background thread; its run ID.

        Raises:
            _RunRefused: No model, no such file, or preflight problems
        """
        run_ids: queue.Queue[str] = queue.Queue()
        run_logger = _RunLogger(run_store(), run_ids.put)
        engine = run_engine(dry_run, run_logger)
        entry = checked_workflow(file, workflow_input, engine)
        definition = entry["definition"]
        build_models = None
        if entry.get("prebuilt") and BUILDS_WORKFLOW_TAG in (definition.get("tags") or []):
            model = "dry-run" if dry_run else live.default_model
            build_models = [] if live.model_registry_path else _assumed_models(model)
        # Recorded with the run: dry runs' placeholder outputs are recognised, scheduled runs found
        tags = [*tags, *(["dry-run"] if dry_run else [])]
        if tags:
            definition = {**definition, "tags": [*definition.get("tags", []), *tags]}

        def run() -> None:
            _execute_run(engine, run_logger, definition, workflow_input, build_models)

        threading.Thread(
            target=_execute,
            args=(run, run_logger.store, live.settings.log_level),
            name=f"studio-run-{file}",
            daemon=True,
        ).start()
        return run_ids.get(timeout=RUN_START_TIMEOUT_SECONDS)

    async def start_run(request: Request) -> JSONResponse:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        document = json.loads(body)
        if not (
            isinstance(document, dict)
            and isinstance(document.get("file"), str)
            and isinstance(document.get("input", {}), dict)
            and isinstance(document.get("dry_run", False), bool)
        ):
            return JSONResponse(
                {"error": 'Send {"file": "<workflow file>", "input": {...}, "dry_run": false}'},
                status_code=400,
            )
        try:
            run_id = await run_in_threadpool(
                begin_run,
                document["file"],
                document.get("input", {}),
                document.get("dry_run", False),
            )
        except _RunRefused as e:
            return JSONResponse(e.body, status_code=e.status_code)
        return JSONResponse({"run_id": run_id}, status_code=202)

    def interval_check(file: str, cron: Any, timezone: Any) -> Dict[str, Any]:
        """How often a schedule of ``file`` would run, against the p95 duration of its runs.

        ``interval_seconds``: the shortest time between two runs (None: invalid
        cron or time zone, or fewer than two runs); ``p95_seconds``: the p95
        duration of the workflow's last counted runs (None: too few);
        ``too_often``: the first is shorter than the second.
        """
        entry = workflow_files().get(file) or {}
        workflow_id = (entry.get("definition") or {}).get("workflow_id")
        p95 = None
        if isinstance(workflow_id, str):
            with status() as logger:
                kpis = workflow_analytics(logger, workflow_id, **analytics_options())
            p95_ms = kpis["workflow"]["duration_ms"]["p95"]
            p95 = p95_ms / 1000 if p95_ms is not None else None
        try:
            zone = ZoneInfo(timezone or local_timezone())
            interval = min_interval_seconds(Cron(cron), zone, datetime.now(UTC))
        except (CronError, ValueError, ZoneInfoNotFoundError):
            interval = None
        too_often = interval is not None and p95 is not None and interval < p95
        return {"interval_seconds": interval, "p95_seconds": p95, "too_often": too_often}

    def save_schedule(document: Any, schedule_id: Optional[str] = None) -> JSONResponse:
        """Create (no ``schedule_id``) or change a schedule, after checking it can run."""
        editable = ("workflow_file", "cron", "timezone", "input", "overlap", "enabled")
        if not isinstance(document, dict) or set(document) - set(editable):
            return JSONResponse(
                {"error": f"Send a JSON object with some of: {', '.join(editable)}"},
                status_code=400,
            )
        store = run_store()
        with store.transaction():
            store.refresh()
            schedules = ScheduleStore(store)
            current = schedules.get(schedule_id) if schedule_id else {}
            if current is None:
                return JSONResponse({"error": f"No schedule '{schedule_id}'"}, status_code=404)
            merged = {"input": {}, "overlap": "skip", "timezone": None, **current, **document}
            if not isinstance(merged.get("workflow_file"), str) or not isinstance(
                merged["input"], dict
            ):
                return JSONResponse(
                    {"error": "workflow_file (a workflow file) and input (an object) are required"},
                    status_code=422,
                )
            try:
                entry = checked_workflow(merged["workflow_file"], merged["input"], run_engine(True))
            except _RunRefused as e:
                return JSONResponse(e.body, status_code=e.status_code)
            check = interval_check(merged["workflow_file"], merged.get("cron"), merged["timezone"])
            if check["too_often"] and merged["overlap"] != "allow":
                return JSONResponse(
                    {
                        "error": f"Runs every {check['interval_seconds']:g}s, but its runs take "
                        f"up to {check['p95_seconds']:g}s (p95): choose a longer interval, "
                        "or allow overlapping runs",
                        "check": check,
                    },
                    status_code=422,
                )
            fields = {k: merged[k] for k in editable if k in merged}
            fields["workflow_id"] = entry["definition"]["workflow_id"]
            try:
                if schedule_id:
                    saved = schedules.update(schedule_id, fields)
                else:
                    saved = schedules.create(**fields)
            except ScheduleError as e:
                return JSONResponse({"error": str(e)}, status_code=422)
        return JSONResponse({**saved, "check": check}, status_code=200 if schedule_id else 201)

    def list_schedules(request: Request) -> JSONResponse:
        """Every schedule, and the time zone new ones default to."""
        with status() as logger:
            found = ScheduleStore(logger.store).list()
        return JSONResponse({"schedules": found, "timezone": local_timezone()})

    def check_schedule(request: Request) -> JSONResponse:
        """``?file=&cron=&timezone=``: interval_check, for the form's hint."""
        params = request.query_params
        result = interval_check(
            params.get("file", ""), params.get("cron", ""), params.get("timezone")
        )
        return JSONResponse(result)

    def get_schedule(request: Request) -> JSONResponse:
        with status() as logger:
            found = ScheduleStore(logger.store).get(request.path_params["schedule_id"])
        if found is None:
            return JSONResponse({"error": "No such schedule"}, status_code=404)
        return JSONResponse(found)

    async def post_schedule(request: Request) -> JSONResponse:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        return await run_in_threadpool(save_schedule, json.loads(body))

    async def put_schedule(request: Request) -> JSONResponse:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        return await run_in_threadpool(
            save_schedule, json.loads(body), request.path_params["schedule_id"]
        )

    def delete_schedule(request: Request) -> JSONResponse:
        store = run_store()
        with store.transaction():
            store.refresh()
            deleted = ScheduleStore(store).delete(request.path_params["schedule_id"])
        if not deleted:
            return JSONResponse({"error": "No such schedule"}, status_code=404)
        return JSONResponse({"deleted": True})

    def run_active(run_id: str) -> bool:
        run = WorkflowStatusLogger(store=run_store()).get_run(run_id, include_nodes=False)
        return run is not None and run.get("status") in (RUNNING, SUSPENDED)

    def launch_scheduled(schedule: Dict[str, Any]) -> str:
        return begin_run(schedule["workflow_file"], schedule["input"], False, [SCHEDULED_TAG])

    def list_escalations(request: Request) -> JSONResponse:
        params = request.query_params
        with escalations() as store:
            store.mark_abandoned()  # runs whose process stopped while they waited
        statuses = [s for s in params.get("status", "").split(",") if s] or None
        limit = params.get("limit", "")
        with status() as logger:
            store = EscalationStore(logger.store)
            found = store.query(
                status=statuses,
                run_id=params.get("run_id") or None,
                claimed_by=params.get("claimed_by") or None,
                unclaimed=params.get("unclaimed") == "1",
                limit=int(limit) if limit.isdigit() else None,
            )
            open_count = len(store.query(status=ACTIVE))
        return JSONResponse({"escalations": found, "open_count": open_count})

    def get_escalation(request: Request) -> JSONResponse:
        escalation_id = request.path_params["escalation_id"]
        with escalations() as store:
            store.mark_abandoned()
        with status() as logger:
            store = EscalationStore(logger.store)
            escalation = store.get(escalation_id)
            if escalation is None:
                return JSONResponse({"error": f"No escalation '{escalation_id}'"}, status_code=404)
            escalation["events"] = store.events(escalation_id)
            run = logger.get_run(escalation["run_id"])
        escalation["run"] = run and {k: v for k, v in run.items() if k != "nodes"}
        entry = (
            _by_id_and_version(workflow_files()).get((run["workflow_id"], str(run.get("version"))))
            if run
            else None
        )
        escalation["workflow_file"] = entry["file"] if entry else None
        statuses = node_status(run["nodes"]) if run else {}
        rejected = input_rejected(run["nodes"]) if run else set()
        escalation["graph"] = _graph(entry["definition"], statuses, rejected) if entry else None
        escalation["diagram"] = _diagram(entry["definition"], statuses, rejected) if entry else None
        return JSONResponse(escalation)

    async def act_on_escalation(request: Request) -> JSONResponse:
        """POST claim, release or resolve: ``{"responder", "action"?, "response"?, "idempotency_key"?}``."""
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        document = json.loads(body)
        if not isinstance(document, dict):
            return JSONResponse({"error": "Send a JSON object"}, status_code=400)
        escalation_id = request.path_params["escalation_id"]
        verb = request.path_params["verb"]
        if verb not in ("claim", "release", "resolve"):
            return JSONResponse({"error": f"Unknown action '{verb}'"}, status_code=404)

        def act() -> Dict[str, Any]:
            with escalations() as store:
                responder = document.get("responder", "")
                if verb == "claim":
                    return store.claim(escalation_id, responder)
                if verb == "release":
                    return store.release(escalation_id, responder)
                return store.resolve(
                    escalation_id,
                    document.get("action", ""),
                    document.get("response"),
                    responder,
                    document.get("idempotency_key"),
                )

        try:
            return JSONResponse(await run_in_threadpool(act))
        except EscalationNotFound as e:
            return JSONResponse({"error": str(e)}, status_code=404)
        except EscalationConflict as e:
            return JSONResponse({"error": str(e)}, status_code=409)
        except EscalationValidationError as e:
            return JSONResponse({"error": str(e), "errors": e.errors}, status_code=422)

    def begin_build(task: Dict[str, Any], dry_run: bool) -> str:
        """Start a build of a workflow from a clarified task in a background thread; its run ID.

        Raises:
            _RunRefused: No model, a task that isn't task clarifier output, or the
                build failed before its run started (no models, MCP servers)
        """
        errors = [
            error.message
            for error in Draft7Validator(
                SchemaLoader().get_resolved_schema("task_clarifier_output_schema")
            ).iter_errors(task)
        ]
        if errors:
            raise _RunRefused(422, {"error": "Not a clarified task", "errors": errors})
        started: queue.Queue[Union[str, _RunRefused]] = queue.Queue()
        run_logger = _RunLogger(run_store(), started.put)
        engine = run_engine(dry_run, run_logger)
        model = "dry-run" if dry_run else live.default_model
        build_models = [] if live.model_registry_path else _assumed_models(model)
        if not (build_models or live.model_registry_path):
            raise _RunRefused(
                409, {"error": "No models to build with: set a model or a model registry"}
            )

        def build() -> None:
            _execute_build(
                engine,
                run_logger,
                task,
                build_models,
                lambda error: started.put(_RunRefused(422, {"error": error})),
            )

        threading.Thread(
            target=_execute,
            args=(build, run_logger.store, live.settings.log_level),
            name="studio-build",
            daemon=True,
        ).start()
        outcome = started.get(timeout=RUN_START_TIMEOUT_SECONDS)
        if isinstance(outcome, _RunRefused):
            raise outcome
        return outcome

    async def start_build(request: Request) -> JSONResponse:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        document = json.loads(body)
        if not (
            isinstance(document, dict)
            and isinstance(document.get("task"), dict)
            and isinstance(document.get("dry_run", False), bool)
        ):
            return JSONResponse(
                {"error": 'Send {"task": {<task clarifier output>}, "dry_run": false}'},
                status_code=400,
            )
        try:
            run_id = await run_in_threadpool(
                begin_build, document["task"], document.get("dry_run", False)
            )
        except _RunRefused as e:
            return JSONResponse(e.body, status_code=e.status_code)
        return JSONResponse({"run_id": run_id}, status_code=202)

    async def cancel_run(request: Request) -> JSONResponse:
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        document = json.loads(body)
        responder = document.get("responder") if isinstance(document, dict) else None
        if not isinstance(responder, str) or not responder.strip():
            return JSONResponse({"error": "A responder name is required"}, status_code=422)
        run_id = request.path_params["run_id"]

        def cancel() -> JSONResponse:
            with escalations() as store:
                run = store.store.find_one(store.runs_collection, {"run_id": run_id})
                if run is None:
                    return JSONResponse({"error": f"No run '{run_id}'"}, status_code=404)
                if run.get("status") not in ("running", "suspended"):
                    return JSONResponse(
                        {"error": f"Run '{run_id}' is {run.get('status')}: nothing to cancel"},
                        status_code=409,
                    )
                cancelled = store.cancel_run(run_id, responder)
            return JSONResponse({"run_id": run_id, "escalations_cancelled": cancelled}, 202)

        return await run_in_threadpool(cancel)

    def settings_view() -> Dict[str, Any]:
        settings = live.settings
        return {
            "file": str(settings_path) if settings_path else None,
            "editable": settings_path is not None,
            "root": str(root),
            "store": store,
            # differs from "store" once another store is saved: it applies after a restart
            "store_after_restart": live.settings.resolve_store(root, live.settings.store) or store,
            "settings": settings.to_dict(),
            "overridden": overridden,
            "problems": settings.problems(root),
            "api_key_set": bool(os.environ.get(settings.api_key_env)),
        }

    def get_settings(request: Request) -> JSONResponse:
        return JSONResponse(settings_view())

    def browse(request: Request) -> JSONResponse:
        """The folders (and, with ``files=1``, files) in ``path``, for the Settings page's picker.

        Names only, never contents; relative paths are relative to the settings file's folder.
        """
        params = request.query_params
        directory = (root / Path(params.get("path") or ".").expanduser()).resolve()
        if not directory.is_dir():
            return JSONResponse({"error": f"No folder at {directory}"}, status_code=404)
        folders: List[str] = []
        files: List[str] = []
        try:
            for child in sorted(directory.iterdir(), key=lambda c: c.name.lower()):
                if child.name.startswith("."):
                    continue
                if child.is_dir():
                    folders.append(child.name)
                elif params.get("files") == "1" and child.is_file():
                    files.append(child.name)
        except OSError as e:
            return JSONResponse({"error": f"Can't list {directory}: {e.strerror}"}, status_code=403)
        relative = os.path.relpath(directory, root)
        return JSONResponse(
            {
                "path": str(directory),
                "relative": None if relative.startswith("..") else relative,
                "parent": str(directory.parent) if directory.parent != directory else None,
                "home": str(Path.home()),
                "folders": folders,
                "files": files,
            }
        )

    async def save_settings_(request: Request) -> JSONResponse:
        """PUT the whole settings object: checked, written to the file, applied at once."""
        if settings_path is None:
            return JSONResponse(
                {"error": "The studio was started without a settings file"}, status_code=409
            )
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        try:
            settings = StudioSettings.from_dict(json.loads(body))
            if live.settings.assets == "store" and settings.assets != "store":
                # Switching to files: default to the folders ``assets export`` writes
                settings = await run_in_threadpool(settings.with_asset_folders, root)
            if problems := settings.problems(root):
                raise SettingsError(problems)
        except SettingsError as e:
            return JSONResponse({"error": str(e), "errors": e.errors}, status_code=422)
        await run_in_threadpool(save_settings, settings_path, settings)
        live.apply(settings)
        overridden.clear()  # the file now holds what is in effect
        return JSONResponse(settings_view())

    def copy_project_assets(document: Any) -> JSONResponse:
        """Copy the latest assets between the store and folders, for the Settings page.

        ``direction`` ``export`` writes every stored asset into the folders
        (created; a file at the same path is replaced), ``import`` saves the
        folders' files in the store (a revision only where the content changed).
        ``workflows``, ``schemas`` and ``prompts`` are as in the settings,
        relative to the settings file's folder; empty ones mean ``workflows``,
        ``schemas`` and ``prompts`` there. With ``dry_run`` nothing is copied:
        the counts and the files an export would replace are returned.
        """
        if not isinstance(document, dict) or document.get("direction") not in ("export", "import"):
            return JSONResponse(
                {"error": 'direction must be "export" or "import"'}, status_code=400
            )
        exporting = document["direction"] == "export"
        names = {"workflow": "workflows", "schema": "schemas", "prompt": "prompts"}
        folders: Dict[str, List[Path]] = {}
        for kind, name in names.items():
            value = document.get(name)
            values = [value] if isinstance(value, str) else value or []
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                return JSONResponse(
                    {"error": f"{name} must be a path or a list of paths"}, status_code=400
                )
            folders[kind] = [root / Path(v).expanduser() for v in values if v.strip()] or [
                root / name
            ]
        if not exporting:
            missing = {
                names[k]: f"no directory at {d}"
                for k, ds in folders.items()
                for d in ds
                if not d.is_dir()
            }
            if missing:
                return JSONResponse(
                    {"error": "Missing folders", "errors": missing}, status_code=422
                )
        engine = run_store()
        engine.refresh()  # see what other processes saved
        stored = StoreAssets(engine)
        files = DirectoryAssets({k: ds[:1] if exporting else ds for k, ds in folders.items()})
        source, target = (stored, files) if exporting else (files, stored)
        replaced: List[str] = []
        try:
            if document.get("dry_run"):
                copied = {kind: len(source.list(kind)) for kind in names}
                if exporting:
                    for kind in names:
                        for asset in stored.list(kind):
                            existing = files.get(kind, asset.path)
                            if existing and existing.hash != asset.hash:
                                replaced.append(str(folders[kind][0] / asset.path))
            else:
                if exporting:  # all three, so the settings can name them
                    for kind_folders in folders.values():
                        kind_folders[0].mkdir(parents=True, exist_ok=True)
                author = None if exporting else document.get("author")
                copied = copy_assets(source, target, author=author)
        except AssetError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        return JSONResponse(
            {
                "direction": document["direction"],
                "dry_run": bool(document.get("dry_run")),
                "copied": copied,
                "replaced": replaced,
                "folders": {names[k]: [str(d) for d in ds] for k, ds in folders.items()},
                "store": store,
            }
        )

    def copy_to_store(document: Any) -> JSONResponse:
        """Copy everything in the status store to ``target``, an empty or new store
        (``copy_store``), for the Settings page when the store changes. ``target``
        is as in the settings, relative to the settings file's folder. With
        ``dry_run`` nothing is copied (nor created): the documents per collection
        are returned, or 422 if the target can't take them."""
        target = document.get("target") if isinstance(document, dict) else None
        if not isinstance(target, str) or not target.strip():
            return JSONResponse({"error": "target must be a store location"}, status_code=400)
        location = StudioSettings().resolve_store(root, target.strip())
        assert location is not None
        problem = store_problem(location, creatable=True)
        if (
            not problem
            and Path(store_file(location)).resolve() == Path(store_file(store)).resolve()
        ):
            problem = "it is the store in use"
        if problem:
            return JSONResponse({"error": f"Target store: {problem}"}, status_code=422)
        source = run_store()
        source.refresh()  # see what other processes wrote
        try:
            if document.get("dry_run"):
                with source.transaction():
                    copied = {c: n for c in source.list_collections() if (n := source.count(c))}
                if Path(store_file(location)).is_file():
                    with open_store(location, auto_create_dir=False) as existing:
                        check_empty(existing)
            else:
                with open_store(location, auto_create_dir=False) as new:
                    copied = copy_store(source, new)
        except StoreNotEmpty as e:
            return JSONResponse({"error": str(e)}, status_code=422)
        return JSONResponse(
            {
                "dry_run": bool(document.get("dry_run")),
                "copied": copied,
                "source": store,
                "target": location,
            }
        )

    async def settings_action(
        request: Request, action: Callable[[Any], JSONResponse]
    ) -> JSONResponse:
        """Run ``action`` on the JSON body, for the Settings page; 409 without a settings file."""
        if settings_path is None:
            return JSONResponse(
                {"error": "The studio was started without a settings file"}, status_code=409
            )
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        try:
            document = json.loads(body)
        except ValueError:
            return JSONResponse({"error": "The body is not JSON"}, status_code=400)
        return await run_in_threadpool(action, document)

    async def copy_assets_(request: Request) -> JSONResponse:
        return await settings_action(request, copy_project_assets)

    async def copy_store_(request: Request) -> JSONResponse:
        return await settings_action(request, copy_to_store)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        scheduler = Scheduler(
            ScheduleStore(run_store()),
            launch_scheduled,
            run_active,
            interval_seconds=schedule_interval_seconds or 0,
        )
        app.state.scheduler = scheduler
        if schedule_interval_seconds is not None:
            scheduler.start()
        yield
        scheduler.stop()
        for store in run_stores:
            store.close()
        run_stores.clear()  # the app may start again

    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/api/runs", list_runs),
            Route("/api/runs", start_run, methods=["POST"]),
            Route("/api/builds", start_build, methods=["POST"]),
            Route("/api/runs/{run_id}", get_run),
            Route("/api/runs/{run_id}/nodes/{node_run_id}", get_node_run),
            Route("/api/runs/{run_id}/cancel", cancel_run, methods=["POST"]),
            Route("/api/analytics/workflows", get_analytics_overview),
            Route("/api/analytics/workflows/{workflow_id}", get_analytics),
            Route("/api/analytics/workflows/{workflow_id}/history", get_analytics_history),
            Route(
                "/api/analytics/workflows/{workflow_id}/recommendations",
                get_workflow_recommendations,
            ),
            Route("/api/recommendations", list_recommendations),
            Route(
                "/api/recommendations/{workflow_id}/{verb:str}",
                recommendation_action,
                methods=["POST"],
            ),
            Route("/api/analytics/workflows/{workflow_id}/nodes/{node_id}", get_node_analysis),
            Route("/api/escalations", list_escalations),
            Route("/api/escalations/{escalation_id}", get_escalation),
            Route(
                "/api/escalations/{escalation_id}/{verb:str}",
                act_on_escalation,
                methods=["POST"],
            ),
            Route("/api/schedules", list_schedules),
            Route("/api/schedules", post_schedule, methods=["POST"]),
            Route("/api/schedules/check", check_schedule),
            Route("/api/schedules/{schedule_id}", get_schedule),
            Route("/api/schedules/{schedule_id}", put_schedule, methods=["PUT"]),
            Route("/api/schedules/{schedule_id}", delete_schedule, methods=["DELETE"]),
            Route("/api/settings", get_settings),
            Route("/api/browse", browse),
            Route("/api/settings", save_settings_, methods=["PUT"]),
            Route("/api/assets/copy", copy_assets_, methods=["POST"]),
            Route("/api/store/copy", copy_store_, methods=["POST"]),
            Route("/api/workflows", list_workflows),
            Route("/api/assets/{kind}/history/{path:path}", asset_history),
            Route("/api/schemas", list_schemas),
            Route("/api/schemas/{name:path}", get_schema),
            Route("/api/validate", post_validate, methods=["POST"]),
            Route("/api/workflows/{file:path}", get_workflow),
            Route("/api/workflows/{file:path}", save_workflow, methods=["POST"]),
            Mount("/", StaticFiles(directory=STATIC_DIR, html=True)),
        ],
    )

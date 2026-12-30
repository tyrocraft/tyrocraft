"""Workflow Studio: a local web view of workflow runs and definitions, and an Inbox.

The studio reads the runs a :class:`~tyrocraft.core.WorkflowStatusLogger`
stored in a file-backed store (TinyDB or SQLite) and shows them in the browser: a run list
with filters and, per run, its workflow graph coloured by node status (see
:mod:`tyrocraft.visualization`) plus its node executions and tool calls.
It also shows the workflow definitions in a directory: each one's validation
result, graph and execution plan; and the JSON schemas workflows use.
Needs the ``studio`` extra (``pip install -e ".[studio]"`` in a checkout)::

    tyrocraft studio --store ./data/status.sqlite --workflows ./workflows

or, in Python, ``create_app(store_path, workflows_dir)`` for any ASGI server.

JSON API (``GET`` unless noted):

- ``/api/runs?workflow_id=&status=&limit=&route=``: runs, most recent first, and the
  workflow IDs of all runs (for filters); with ``route=true`` each run's nodes, in the
  order they first ran, with their type and status
- ``/api/runs/{run_id}``: one run with its ``nodes``, ``tool_calls``, ``build``
  (for a run of the prebuilt workflow builder, or of one whose workflow node runs
  it such as *Clarify and build a workflow*: the builder run's ``status``
  ``building``, ``succeeded`` or ``failed``, ``build_run_id``,
  ``workflow_definition`` with its ``graph``, ``validation`` and ``error``; else
  ``null``), ``children`` (the runs its workflow nodes run), ``escalations`` (each with the ``presentation`` of its human node:
  ``form`` or ``chat``),
  ``payloads`` (the run's captured input and output, if the status logger had
  ``capture_payloads`` on; each node lists its own as ``payloads``: ``kind``,
  ``size_bytes`` and ``truncated``, without the data),
  ``diagram`` (Mermaid text), ``graph`` (the same graph as data, see
  :func:`~tyrocraft.visualization.to_graph`) and ``workflow_file`` (all
  ``null`` without a matching definition). A node that used agent memory has
  ``memory``: the counts of lessons ``used`` (in its prompt) and ``learned``
- ``/api/runs/{run_id}/nodes/{node_run_id}``: one node execution of the run
  (404 if the run has none with that ID) with its captured ``payloads`` (with
  the data), ``tool_call_records`` and ``lessons``: ``used`` (the lessons put
  in its prompt, as they were then: ``lesson``, the ``node_id`` that learned
  it, its ``count`` of runs, the node ``attempt`` that first got it) and
  ``learned`` (the lessons it recorded), or ``null`` without agent memory
- ``/api/workflows``: the definition files in the workflows directory, then
  the package's prebuilt workflows (``tyrocraft/workflows/``, as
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
- ``/api/workflows/{file}/export?mode=stored|self_contained``: one of those
  files as an attachment, as saved or with its schema and prompt references
  inlined (:func:`~tyrocraft.application.workflow_export.inline_references`);
  422 with the ``errors`` if some resolve to nothing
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
  prebuilt one): ``{"file": ..., "input": {...}, "dry_run": false}``, or a
  dry run of an unsaved definition tagged ``draft``:
  ``{"definition": {...}, "input": {...}, "dry_run": true}`` (as
  ``/api/validate``: ``application/json``, at most 2 MiB). A real run uses the
  ``llm_client`` and ``default_model`` the app was created with (none: 409 if
  the workflow has a task node, which needs a model); a
  dry run answers every task node with the smallest valid output for its schema
  (:class:`~tyrocraft.dry_run.DryRunClient`) and is tagged ``dry-run``. Real runs
  get agent memory (:class:`~tyrocraft.core.NodeMemory`) in the store's
  ``agent_memories`` collection, as the workflow's ``global_config.memory``
  says; dry runs record no lessons. Nothing starts if
  :meth:`~tyrocraft.core.WorkflowEngine.preflight` finds a problem (422
  with the ``errors``): runs get no imported hooks, MCP servers only from
  ``mcp_servers``, and an escalation store on the store (human nodes ask in
  the Inbox). The run
  is recorded in the store with its payloads, in a background thread; the
  response (202) has its ``run_id``. ``/api/workflows/{file}`` says under
  ``run`` whether it ``needs_model`` and real runs are ``available``, with which ``model``, and an
  ``input`` to start from (the first example input, else every property of
  the input schema with placeholder values).
- ``POST /api/builds``: builds a workflow from a clarified task,
  ``{"task": <task clarifier output>, "dry_run": false}``, as a run of the
  prebuilt workflow builder (``{"task_clarifier_output": task}``): the response (202) has its
  ``run_id``, and ``/api/runs/{run_id}`` its ``build`` (``build_run_id`` is the
  run's own ID). 422 for a task that isn't task clarifier output or a build that
  fails before its run starts, 409 without a model to build with.
- ``/api/analytics/workflows``: every workflow with counted runs and its KPIs
  (:func:`~tyrocraft.core.analytics.analytics_overview`), degrading ones first
- ``/api/analytics/workflows/{workflow_id}/history``: its KPIs over a rolling
  window of 10 runs (:func:`~tyrocraft.core.analytics.workflow_history`);
  ``/api/analytics/workflows/{workflow_id}/nodes/{node_id}``: a node's
  executions compared by segment, and its top errors
  (:func:`~tyrocraft.core.analytics.node_analysis`). Both take ``?last=``:
  how many runs (default 200), or ``all``, and say whether ``lessons`` help
- ``/api/analytics/workflows/{workflow_id}/recommendations?last=``: the
  workflow's recommendations (:mod:`tyrocraft.core.recommendations`) over
  200 runs, a number or ``all``, without the dismissed ones (``dismissed``:
  how many), and its Inbox ``item``
- ``/api/recommendations?status=``: the workflows' recommendations Inbox items
  and ``open_count``; ``POST /api/recommendations/{workflow_id}/acknowledge``
  ``{"responder"}`` closes an item until a new recommendation comes, ``POST
  .../dismiss`` ``{"responder", "id"}`` hides one until its evidence moves
- ``/api/lessons?workflow_id=&status=``: the lessons of the agent memory with
  their effect, how many wait for approval (``proposed_count``) and how many of
  an earlier format are left (``old_count``; ``DELETE /api/lessons/old``);
  ``POST /api/lessons`` ``{"run_id", "node_id", "lesson", "proposed_by"}`` proposes one;
  ``POST /api/lessons/{id}/changes`` ``{"action", "reason", "proposed_by",
  "text", "duplicates"}`` proposes a change, which ``POST
  .../changes/{id}/accept|decline`` ``{"responder", "text"}`` decides on;
  ``status=waiting`` lists what waits for a person (``waiting_count``);
  ``POST /api/lessons/{id}/approve|reject`` ``{"responder", "text"}``, ``PUT
  /api/lessons/{id}`` ``{"text", "pinned"}`` and ``DELETE /api/lessons/{id}``
- ``/api/analytics/workflows/{workflow_id}``: the workflow's KPIs over its last
  finished runs, all versions (:func:`~tyrocraft.core.workflow_analytics`),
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
- ``/api/schedules``: the schedules (:mod:`tyrocraft.runtime.scheduler`)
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
- ``/mcp``: the framework's MCP server (:mod:`.mcp`), unless the setting
  ``mcp_server`` is ``off``
- ``POST /api/workflows/{file}``: saves a workflow definition sent as the
  request body into the workflows directory, as sent: only a valid one
  (else 422), only as a new file (an existing one gives 409; nothing is ever
  overwritten), only under a relative ``*.json`` name inside the directory
  that doesn't start with ``prebuilt:`` (else 400); prebuilt workflows are
  never written

Validation is :class:`~tyrocraft.core.WorkflowValidator`'s, which
``WorkflowEngine`` uses for ``validate()`` and before ``execute()``; only
hook and escalation handler names are left to the engine that runs the
workflow (``unchecked_references``).

The store and the workflows directory are read afresh for every request, so
runs that another process is recording and files added or changed meanwhile
show up; the UI polls to refresh them.
"""

import logging
from contextlib import asynccontextmanager
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Sequence, Union

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

from ..application import events as events_uc
from ..application import schedules as schedules_uc
from ..application.context import AppContext
from ..application.logs import project_context
from ..application.workflows import load_workflows, scan_workflows
from ..core.agent_component import ChatCompletionsClient
from ..interfaces.api import create_api
from ..interfaces.api.base import MAX_BODY_BYTES as MAX_VALIDATE_BYTES
from ..interfaces.api.base import error_response
from ..interfaces.guard import HostGuard, LoginGuard, ProxyLogin
from ..runtime.scheduler import Scheduler, ScheduleStore
from .mcp import McpEndpoint

STATIC_DIR = Path(__file__).resolve().parent / "static"

SCHEDULE_INTERVAL_SECONDS = 15.0
logger = logging.getLogger(__name__)

__all__ = [
    "MAX_VALIDATE_BYTES",
    "create_app",
    "error_response",
    "load_workflows",
    "scan_workflows",
]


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
    run_worker: bool = True,
    allowed_hosts: Sequence[str] = (),
    *,
    login: bool = True,
    trusted_proxies: Sequence[str] = (),
    user_header: Optional[str] = None,
) -> FastAPI:
    """The studio as an ASGI app: the API (:mod:`tyrocraft.interfaces.api`) and the UI.

    Args:
        store_path: The store a ``WorkflowStatusLogger`` writes to, a location
            :func:`~tyrocraft.core.nosql_engine.open_store` opens (SQLite
            file, ``sqlite:///path`` or TinyDB file); without it, the settings'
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
            /api/runs``); without one only dry runs and workflows
            without task nodes can be started
        default_model: The engine's ``default_model`` for those runs
        mcp_servers: MCP servers whose tools those runs may call, beside the
            framework's own (the engine's ``mcp_servers``); a person approves side-effecting calls in the Inbox
        model_registry_path: Model registry the workflow builder (e.g. in
            *Clarify and build a workflow*) chooses models from, with those
            ``base_url`` serves; without either, only ``default_model``, assumed
            to call no tools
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
        run_worker: Execute queued runs in this process: a worker
            (:mod:`tyrocraft.runtime.worker`) starts with the app, and
            on the first run started without the app's lifespan. False: runs
            wait for ``tyrocraft worker`` processes on the same store
        allowed_hosts: Host names the Studio may be opened under, besides ``localhost``
            and IP addresses, e.g. behind a reverse proxy
        login: Ask for a login (a browser's session, or a personal token). Off: whoever uses
            this machine may do everything, and requests from elsewhere are refused
        trusted_proxies: Addresses of proxies that log people in and pass their names in
            ``user_header``. The ASGI server must not change the address of the connection
            (uvicorn: ``proxy_headers=False``)
        user_header: The header with the name, e.g. ``Remote-User``

    Raises:
        SettingsError: The settings file can't be read, or with the arguments
            names paths that don't exist, or no store is given
        ValueError: ``trusted_proxies`` or ``user_header`` can't be used
    """

    ctx = AppContext.from_settings(
        store_path,
        workflows_dir,
        schema_dirs,
        prompt_dirs,
        llm_client,
        default_model,
        mcp_servers,
        model_registry_path,
        base_url,
        settings_path,
        assets,
    )
    ctx.run_worker = run_worker
    ctx.login = login
    mcp = McpEndpoint(ctx)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        def start(project: AppContext) -> Scheduler:
            """Start what a project does by itself: its log, schedules and worker."""
            project.start_logs()
            scheduler = Scheduler(
                ScheduleStore(project.run_store()),
                partial(schedules_uc.launch_scheduled, project),
                partial(schedules_uc.run_active, project),
                interval_seconds=schedule_interval_seconds or 0,
                maintenance=partial(events_uc.prune_events_due, project),
                context=project_context(project),
            )
            if schedule_interval_seconds is not None:
                schedules_uc.ship_schedules(project)
                scheduler.start()
            project.run_worker = ctx.run_worker  # the server's, which may end or have ended before
            if project.run_worker:  # also picks up runs queued while no worker ran
                project.worker()
            return scheduler

        ctx.run_worker, app.state.stopping = run_worker, False  # the app may have stopped before
        # The MCP SDK, before a worker starts: its modules import each other in a circle, which
        # fails if a run imports it while mcp.running() imports one of its submodules
        await run_in_threadpool(import_module, "mcp")
        # Opening the store and stopping threads block: keep them off the event loop
        scheduler = app.state.scheduler = await run_in_threadpool(start, ctx)
        await run_in_threadpool(ctx.groups.start, lambda project: start(project).stop)
        async with mcp.running():
            yield
        await run_in_threadpool(scheduler.stop)
        await run_in_threadpool(ctx.close)  # the app may start again

    app = create_api(ctx, lifespan)
    app.router.routes.append(Route("/mcp", mcp))
    app.add_middleware(LoginGuard, ctx=ctx)
    if trusted_proxies or user_header:
        if not login:
            raise ValueError("without a login, nobody would look at the user of a proxy")
        ProxyLogin(app, trusted_proxies, user_header)  # says now what is wrong with them
        app.add_middleware(ProxyLogin, proxies=trusted_proxies, header=user_header)
    app.add_middleware(HostGuard, names=allowed_hosts, exempt={"/mcp"})  # it checks Origin
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True))
    return app

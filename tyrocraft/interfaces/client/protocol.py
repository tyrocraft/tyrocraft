"""The ``Client`` protocol: every Studio operation, whether in-process or remote.

The CLI and the MCP server depend only on :class:`Client` / :class:`AsyncClient`
(ADR 0001, decision 2). Each operation is declared once, in :class:`Operations`:
a function of the operation's arguments that returns its :class:`Call` — the use
case to run in-process (``local``) and the REST request that does the same
(``method``, ``path``, ``params``, ``body``). ``@operation`` turns it into a
method of every client: :meth:`Client.send` (or the awaited
:meth:`AsyncClient.send`) performs the call. ``LocalClient`` runs ``local`` on its
context, ``AsyncLocalClient`` does so in a worker thread, ``HttpClient`` and
``AsyncHttpClient`` send the request and parse the response into ``model``.
mypy types ``client.x`` as ``Callable[P, M]`` on a :class:`Client` and as a
coroutine function on an :class:`AsyncClient` (``Operation.__get__`` overloads).

Conventions every operation follows:

- Named as its use case function, taking its arguments without ``ctx``.
  Defaults are those of the REST API.
- Results are the use cases' Pydantic models (:mod:`tyrocraft.application.models`),
  the REST API's response bodies: ``start_run`` and ``start_build`` return
  ``RunAccepted`` (``run_id``), as the API's 202. ``models.dump`` gives their JSON data.
- Failures raise :mod:`tyrocraft.application.errors`
  (``ApplicationError`` subclasses) with the message, ``errors`` and
  ``details`` the API puts in its error body.
- ``close()`` releases what the client holds (store handles, connections).

A new operation: its use case, one ``@operation`` here, its route (and a
``commands.COMMANDS`` row for the CLI); see ``docs/ARCHITECTURE.md``.
"""

import functools
import json
from dataclasses import dataclass, replace
from typing import (
    Any,
    Callable,
    Coroutine,
    Dict,
    Generic,
    List,
    Literal,
    Mapping,
    Optional,
    ParamSpec,
    Type,
    TypeVar,
    Union,
    overload,
)
from urllib.parse import quote

from pydantic import BaseModel

from tyrocraft.application import access as access_uc
from tyrocraft.application import activity as activity_uc
from tyrocraft.application import analytics as analytics_uc
from tyrocraft.application import assets as assets_uc
from tyrocraft.application import bpmn as bpmn_uc
from tyrocraft.application import escalations as escalations_uc
from tyrocraft.application import evaluations as evaluations_uc
from tyrocraft.application import events as events_uc
from tyrocraft.application import groups as groups_uc
from tyrocraft.application import improvement as improvement_uc
from tyrocraft.application import learning as learning_uc
from tyrocraft.application import lessons as lessons_uc
from tyrocraft.application import logs as logs_uc
from tyrocraft.application import models
from tyrocraft.application import runs as runs_uc
from tyrocraft.application import schedules as schedules_uc
from tyrocraft.application import settings as settings_uc
from tyrocraft.application import workflows as workflows_uc
from tyrocraft.application.context import AppContext

#: A JSON object passed to an operation (a run input, a clarified task)
Record = Dict[str, Any]

Params = Dict[str, Any]
M = TypeVar("M", bound=BaseModel)
P = ParamSpec("P")


@dataclass(frozen=True)
class Call(Generic[M]):
    """One operation with its arguments: ``local`` runs it on an :class:`AppContext`;
    over HTTP it is ``method`` ``path`` with ``params`` (None ones left out), ``body``
    sent as JSON or ``content`` as JSON text verbatim, answered by a ``model``; for a
    ``download``, the response is a file, its name and text the model's ``name`` and ``content``."""

    local: Callable[[AppContext], M]
    model: Type[M]
    method: str
    path: str
    params: Optional[Params] = None
    body: Any = None
    content: Optional[str] = None
    download: bool = False
    operation: str = ""  # its name, in the table of roles


class Operation(Generic[P, M]):
    """An operation declared by ``request`` (its arguments -> its :class:`Call`), as a
    method of every client: the client's ``send`` of the call."""

    def __init__(self, request: Callable[P, Call[M]]) -> None:
        self.request: Callable[P, Call[M]] = getattr(request, "__func__", request)

    @overload
    def __get__(self, client: None, owner: Any) -> Callable[P, Call[M]]: ...

    @overload
    def __get__(self, client: "Client", owner: Any) -> Callable[P, M]: ...

    @overload
    def __get__(self, client: "AsyncClient", owner: Any) -> Callable[P, Coroutine[Any, Any, M]]: ...

    def __get__(self, client: Any, owner: Any) -> Any:
        if client is None:  # on the class: the declaration (signature, hints, docstring)
            return self.request
        request = self.request

        def operation(*args: Any, **kwargs: Any) -> Any:
            return client.send(replace(request(*args, **kwargs), operation=request.__name__))

        return functools.update_wrapper(operation, request)


operation = Operation


def _segment(value: str, path: bool = False) -> str:
    """``value`` quoted for a URL path: one segment, or (``path``) several separated
    by ``/``. Dot segments are escaped so that they reach the server unresolved."""
    parts = value.split("/") if path else [value]
    return "/".join(
        part.replace(".", "%2E") if part in (".", "..") else quote(part, safe="") for part in parts
    )


def _last(last: Optional[int]) -> str:
    """``?last=`` of the analytics windows: a number of runs, or ``all`` for None."""
    return "all" if last is None else str(last)


def _save_workflow(
    ctx: AppContext,
    file: str,
    document: Union[str, Mapping[str, Any]],
    replaces: Optional[str],
    author: Optional[str],
) -> models.SavedWorkflow:
    workflows_uc.check_save_target(ctx, file)  # name problems before body problems
    text = document if isinstance(document, str) else json.dumps(document, indent=2)
    return workflows_uc.save_workflow(ctx, file, text.encode("utf-8"), replaces, author)


def _start_run(ctx: AppContext, body: Record) -> models.RunAccepted:
    return runs_uc.start_requested(ctx, models.StartRunRequest.model_validate(body))


def _start_build(ctx: AppContext, body: Record) -> models.RunAccepted:
    return runs_uc.build_requested(ctx, models.StartBuildRequest.model_validate(body))


def _save_settings(ctx: AppContext, document: Any, replaces: Optional[str]) -> models.SettingsView:
    settings_uc.check_editable(ctx)
    return settings_uc.save_settings(ctx, document, replaces=replaces)


def _given(**fields: Any) -> Record:
    """The fields that have a value."""
    return {name: value for name, value in fields.items() if value}


class Operations:
    """Every Studio operation, declared once. See the module docstring."""

    # Workflows and schemas (application/workflows.py)

    @operation
    @staticmethod
    def list_workflows() -> Call[models.WorkflowList]:
        """``GET /api/workflows``: the workflow catalog."""
        return Call(
            lambda ctx: workflows_uc.list_workflows(ctx),
            models.WorkflowList,
            "GET",
            "/api/workflows",
        )

    @operation
    @staticmethod
    def get_workflow(file: str) -> Call[models.WorkflowDetail]:
        """``GET /api/workflows/{file}``: one workflow's description. Raises ``NotFound``."""
        return Call(
            lambda ctx: workflows_uc.get_workflow(ctx, file),
            models.WorkflowDetail,
            "GET",
            f"/api/workflows/{_segment(file, path=True)}",
        )

    @operation
    @staticmethod
    def validate_workflow(document: Any) -> Call[models.WorkflowDescription]:
        """``POST /api/validate``: ``{"valid", "errors", ...}`` of a workflow definition."""
        return Call(
            lambda ctx: workflows_uc.validate_workflow(ctx, document),
            models.WorkflowDescription,
            "POST",
            "/api/validate",
            content=json.dumps(document),
        )

    @operation
    @staticmethod
    def save_workflow(
        file: str,
        document: Union[str, Mapping[str, Any]],
        replaces: Optional[str] = None,
        author: Optional[str] = None,
    ) -> Call[models.SavedWorkflow]:
        """``POST /api/workflows/{file}``: save a valid workflow (JSON text kept verbatim,
        or an object). ``replaces``: overwrite the file, if this is still its
        ``content_version``; ``author``: recorded with a store revision. Raises ``BadRequest``, ``NotFound``, ``Invalid``, ``Conflict``."""
        text = document if isinstance(document, str) else json.dumps(document, indent=2)
        return Call(
            lambda ctx: _save_workflow(ctx, file, document, replaces, author),
            models.SavedWorkflow,
            "POST",
            f"/api/workflows/{_segment(file, path=True)}",
            {"replaces": replaces, "author": author},
            content=text,
        )

    @operation
    @staticmethod
    def export_workflow(
        file: str, mode: models.ExportMode = "stored"
    ) -> Call[models.WorkflowExport]:
        """``GET /api/workflows/{file}/export``: a workflow file to download, as stored or
        self-contained (schema and prompt references inlined), or a diagram: ``bpmn``
        (with the self-contained definition, to import anywhere) or ``bpmn_diagram``. Raises ``NotFound``,
        ``BadRequest``, ``Invalid`` (references that resolve to nothing)."""
        return Call(
            lambda ctx: workflows_uc.export_workflow(ctx, file, mode),
            models.WorkflowExport,
            "GET",
            f"/api/workflows/{_segment(file, path=True)}/export",
            params={"mode": mode},
            download=True,
        )

    @operation
    @staticmethod
    def list_schemas() -> Call[models.SchemaList]:
        """``GET /api/schemas``: every schema, and where it's used."""
        return Call(
            lambda ctx: workflows_uc.list_schemas(ctx), models.SchemaList, "GET", "/api/schemas"
        )

    @operation
    @staticmethod
    def get_schema(name: str) -> Call[models.SchemaDetail]:
        """``GET /api/schemas/{name}``: one schema. Raises ``NotFound``."""
        return Call(
            lambda ctx: workflows_uc.get_schema(ctx, name),
            models.SchemaDetail,
            "GET",
            f"/api/schemas/{_segment(name, path=True)}",
        )

    @operation
    @staticmethod
    def asset_history(kind: str, path: str) -> Call[models.AssetHistory]:
        """``GET /api/assets/{kind}/history/{path}``: every stored version.
        Raises ``NotFound``, ``BadRequest``."""
        return Call(
            lambda ctx: workflows_uc.asset_history(ctx, kind, path),
            models.AssetHistory,
            "GET",
            f"/api/assets/{_segment(kind)}/history/{_segment(path, path=True)}",
        )

    # Runs and builds (application/runs.py)

    @operation
    @staticmethod
    def list_runs(
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
        finished_after: Optional[str] = None,
    ) -> Call[models.RunList]:
        """``GET /api/runs``: ``{"runs", "workflow_ids"}``, most recent first
        (``finished_after``: only runs that ended after this UTC ISO time)."""
        params = {
            "workflow_id": workflow_id,
            "status": status,
            "limit": limit,
            "finished_after": finished_after,
        }
        return Call(
            lambda ctx: runs_uc.list_runs(
                ctx, workflow_id, status, limit, finished_after=finished_after
            ),
            models.RunList,
            "GET",
            "/api/runs",
            params,
        )

    @operation
    @staticmethod
    def get_run(run_id: str) -> Call[models.Run]:
        """``GET /api/runs/{run_id}``: a run with its nodes. Raises ``NotFound``."""
        return Call(
            lambda ctx: runs_uc.get_run(ctx, run_id),
            models.Run,
            "GET",
            f"/api/runs/{_segment(run_id)}",
        )

    @operation
    @staticmethod
    def get_node_run(run_id: str, node_run_id: str) -> Call[models.NodeRun]:
        """``GET /api/runs/{run_id}/nodes/{node_run_id}``. Raises ``NotFound``."""
        return Call(
            lambda ctx: runs_uc.get_node_run(ctx, run_id, node_run_id),
            models.NodeRun,
            "GET",
            f"/api/runs/{_segment(run_id)}/nodes/{_segment(node_run_id)}",
        )

    @operation
    @staticmethod
    def start_draft_run(
        definition: Record,
        workflow_input: Optional[Record] = None,
        started_by: Optional[Literal["mcp"]] = None,
    ) -> Call[models.RunAccepted]:
        """``POST /api/runs``: ``{"run_id"}`` of a dry run of an unsaved definition, started
        in the background. Raises ``Invalid``."""
        body = {"definition": definition, "input": workflow_input or {}, "dry_run": True}
        body.update(_given(started_by=started_by))
        return Call(
            lambda ctx: _start_run(ctx, body),
            models.RunAccepted,
            "POST",
            "/api/runs",
            body=body,
        )

    @operation
    @staticmethod
    def start_run(
        file: str,
        workflow_input: Optional[Record] = None,
        dry_run: bool = False,
        idempotency_key: Optional[str] = None,
        started_by: Optional[Literal["mcp"]] = None,
        claim: Optional[bool] = None,
    ) -> Call[models.RunAccepted]:
        """``POST /api/runs``: ``{"run_id"}`` of a run started in the background; the one
        started before (``repeated``) with an ``idempotency_key`` that was used already.
        Raises ``Unavailable``, ``NotFound``, ``Invalid``, ``Conflict`` (the key was used
        for something else). ``claim``: claim the run's requests for whoever starts it."""
        body = {"file": file, "input": workflow_input or {}, "dry_run": dry_run}
        body.update(_given(idempotency_key=idempotency_key, started_by=started_by))
        body.update({} if claim is None else {"claim": claim})
        return Call(
            lambda ctx: _start_run(ctx, body),
            models.RunAccepted,
            "POST",
            "/api/runs",
            body=body,
        )

    @operation
    @staticmethod
    def start_build(
        task: Record,
        dry_run: bool = False,
        without_model: bool = False,
        idempotency_key: Optional[str] = None,
        started_by: Optional[Literal["mcp"]] = None,
        claim: Optional[bool] = None,
    ) -> Call[models.RunAccepted]:
        """``POST /api/builds``: ``{"run_id"}`` of a build from a clarified task.
        ``without_model``: it fails unless the workflow can run without a model.
        ``idempotency_key``: as for ``start_run``. Raises ``Unavailable``, ``Invalid``."""
        body = {"task": task, "dry_run": dry_run, "without_model": without_model}
        body.update(_given(idempotency_key=idempotency_key, started_by=started_by))
        body.update({} if claim is None else {"claim": claim})
        return Call(
            lambda ctx: _start_build(ctx, body),
            models.RunAccepted,
            "POST",
            "/api/builds",
            body=body,
        )

    @operation
    @staticmethod
    def read_bpmn(
        xml: str, calls: Optional[Dict[str, Optional[str]]] = None
    ) -> Call[models.BpmnContent]:
        """``POST /api/bpmn``: the steps a workflow built from a BPMN file will have, and what
        it will lack. ``calls``: the workflow file that a call activity runs, by its ID (None:
        leave it out), if not the offered one with the called ID. Raises ``Invalid``."""
        return Call(
            lambda ctx: bpmn_uc.read_bpmn(ctx, xml, calls),
            models.BpmnContent,
            "POST",
            "/api/bpmn",
            body={"xml": xml, "calls": calls or {}},
        )

    @operation
    @staticmethod
    def build_bpmn(
        xml: str,
        leave_out: bool = False,
        clarify: bool = False,
        dry_run: bool = False,
        without_model: bool = False,
        calls: Optional[Dict[str, Optional[str]]] = None,
    ) -> Call[models.RunAccepted]:
        """``POST /api/bpmn/builds``: ``{"run_id"}`` of a build from a BPMN file, which must
        have no elements that can't be converted unless ``leave_out``. ``clarify`` asks for
        what the file leaves open in a conversation first. ``without_model``: it fails
        unless the workflow can run without a model. ``calls``: as for ``read_bpmn``. Raises
        ``Unavailable``, ``Invalid``."""
        return Call(
            lambda ctx: models.RunAccepted(
                run_id=bpmn_uc.build_bpmn(
                    ctx, xml, leave_out, clarify, dry_run, without_model, calls
                )
            ),
            models.RunAccepted,
            "POST",
            "/api/bpmn/builds",
            body={
                "xml": xml,
                "calls": calls or {},
                "leave_out": leave_out,
                "clarify": clarify,
                "dry_run": dry_run,
                "without_model": without_model,
            },
        )

    @operation
    @staticmethod
    def resume_plan(
        run_id: str, file: Optional[str] = None, from_node: Optional[str] = None
    ) -> Call[models.ResumePlan]:
        """``GET /api/runs/{run_id}/resume``: what ``resume_run`` would reuse and run
        again, and the workflow files (``files``) and earlier nodes (``from_nodes``) it can
        go on with.
        Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: runs_uc.resume_plan(ctx, run_id, file, from_node),
            models.ResumePlan,
            "GET",
            f"/api/runs/{_segment(run_id)}/resume",
            params={"file": file, "from_node": from_node},
        )

    @operation
    @staticmethod
    def resume_run(
        run_id: str,
        file: Optional[str] = None,
        from_node: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        claim: Optional[bool] = None,
    ) -> Call[models.RunResumed]:
        """``POST /api/runs/{run_id}/resume``: ``{"run_id", "resumed_from", "warnings"}`` of
        a new run that goes on where a failed, cancelled or abandoned one ended, with
        the workflow it ran or a changed version of it (a listed ``file``);
        ``from_node`` (one of the plan's ``from_nodes``) and everything after it run again.
        Raises ``NotFound``, ``Conflict``, ``Unavailable``, ``Invalid``."""
        body = _given(file=file, from_node=from_node, idempotency_key=idempotency_key)
        body.update({} if claim is None else {"claim": claim})
        return Call(
            lambda ctx: runs_uc.resume_requested(
                ctx, run_id, models.ResumeRequest.model_validate(body)
            ),
            models.RunResumed,
            "POST",
            f"/api/runs/{_segment(run_id)}/resume",
            body=body,
        )

    @operation
    @staticmethod
    def cancel_run(run_id: str, responder: Any) -> Call[models.RunCancelled]:
        """``POST /api/runs/{run_id}/cancel``. Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: runs_uc.cancel_run(ctx, run_id, responder),
            models.RunCancelled,
            "POST",
            f"/api/runs/{_segment(run_id)}/cancel",
            body={"responder": responder},
        )

    # Event log (application/events.py)

    @operation
    @staticmethod
    def events(after: int = 0, limit: int = 100) -> Call[models.EventPage]:
        """``GET /api/event-log``: every run's events after ``after``, oldest first, at
        most ``limit``: ``{"events", "next_after"}`` (the next page's ``after``)."""
        return Call(
            lambda ctx: events_uc.events(ctx, after, limit),
            models.EventPage,
            "GET",
            "/api/event-log",
            {"after": after, "limit": limit},
        )

    @operation
    @staticmethod
    def run_events(run_id: str, after: int = 0) -> Call[models.RunEventPage]:
        """``GET /api/runs/{run_id}/event-log``: the run's events after ``after``:
        ``{"run_id", "events", "next_after", "finished"}``. Raises ``NotFound``."""
        return Call(
            lambda ctx: events_uc.run_events(ctx, run_id, after),
            models.RunEventPage,
            "GET",
            f"/api/runs/{_segment(run_id)}/event-log",
            {"after": after},
        )

    # Stored log (application/logs.py)

    @operation
    @staticmethod
    def logs(
        before: Optional[int] = None,
        after: Optional[int] = None,
        level: Optional[str] = None,
        source: Optional[str] = None,
        workflow_id: Optional[str] = None,
        q: Optional[str] = None,
        limit: int = 100,
    ) -> Call[models.LogPage]:
        """``GET /api/logs``: the latest log records, or those before or after a cursor,
        oldest first, at most ``limit`` (up to 200): from ``level`` up, written in ``runs`` or
        outside them (``source`` ``process``), of a workflow's runs, containing ``q``."""
        return Call(
            lambda ctx: logs_uc.logs(ctx, before, after, level, source, workflow_id, q, limit),
            models.LogPage,
            "GET",
            "/api/logs",
            {
                "before": before,
                "after": after,
                "level": level,
                "source": source,
                "workflow_id": workflow_id,
                "q": q,
                "limit": limit,
            },
        )

    # Analytics and recommendations (application/analytics.py)

    @operation
    @staticmethod
    def analytics_overview() -> Call[models.AnalyticsOverview]:
        """``GET /api/analytics/workflows``: every workflow with runs and its KPIs."""
        return Call(
            lambda ctx: analytics_uc.analytics_overview(ctx),
            models.AnalyticsOverview,
            "GET",
            "/api/analytics/workflows",
        )

    @operation
    @staticmethod
    def workflow_analytics(
        workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> Call[models.WorkflowAnalytics]:
        """``GET /api/analytics/workflows/{id}``: KPIs (``last``: the settings' window)."""
        return Call(
            lambda ctx: analytics_uc.workflow_analytics(ctx, workflow_id, run_id, last),
            models.WorkflowAnalytics,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}",
            {"run_id": run_id, "last": last},
        )

    @operation
    @staticmethod
    def workflow_history(
        workflow_id: str, last: Optional[int] = 200
    ) -> Call[models.WorkflowHistory]:
        """``GET .../{id}/history``: KPIs over a rolling window (``last`` None: all runs)."""
        return Call(
            lambda ctx: analytics_uc.workflow_history(ctx, workflow_id, last),
            models.WorkflowHistory,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/history",
            {"last": _last(last)},
        )

    @operation
    @staticmethod
    def node_analysis(
        workflow_id: str, node_id: str, last: Optional[int] = 200
    ) -> Call[models.NodeAnalysis]:
        """``GET .../{id}/nodes/{node_id}``: a node's executions by segment, top errors."""
        return Call(
            lambda ctx: analytics_uc.node_analysis(ctx, workflow_id, node_id, last),
            models.NodeAnalysis,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/nodes/{_segment(node_id)}",
            {"last": _last(last)},
        )

    @operation
    @staticmethod
    def workflow_recommendations(
        workflow_id: str, last: Optional[int] = 200
    ) -> Call[models.WorkflowRecommendations]:
        """``GET .../{id}/recommendations``: recommendations without the dismissed ones."""
        return Call(
            lambda ctx: analytics_uc.workflow_recommendations(ctx, workflow_id, last),
            models.WorkflowRecommendations,
            "GET",
            f"/api/analytics/workflows/{_segment(workflow_id)}/recommendations",
            {"last": _last(last)},
        )

    @operation
    @staticmethod
    def list_recommendations(status: Optional[str] = None) -> Call[models.RecommendationList]:
        """``GET /api/recommendations``: Inbox items (``status``: comma-separated)."""
        return Call(
            lambda ctx: analytics_uc.list_recommendations(ctx, status),
            models.RecommendationList,
            "GET",
            "/api/recommendations",
            {"status": status},
        )

    @operation
    @staticmethod
    def acknowledge(workflow_id: str, responder: Any) -> Call[models.RecommendationItem]:
        """``POST /api/recommendations/{id}/acknowledge``. Raises ``Invalid``, ``NotFound``."""
        return Call(
            lambda ctx: analytics_uc.acknowledge(ctx, workflow_id, responder),
            models.RecommendationItem,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/acknowledge",
            body={"responder": responder},
        )

    @operation
    @staticmethod
    def dismiss(
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> Call[models.RecommendationItem]:
        """``POST /api/recommendations/{id}/dismiss``. Raises ``Invalid``, ``NotFound``."""
        return Call(
            lambda ctx: analytics_uc.dismiss(
                ctx,
                workflow_id,
                recommendation_id,
                responder,
                value,
            ),
            models.RecommendationItem,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/dismiss",
            body={"responder": responder, "id": recommendation_id, "value": value},
        )

    @operation
    @staticmethod
    def mark_applied(
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> Call[models.RecommendationItem]:
        """``POST /api/recommendations/{id}/mark-applied``: the change was made. Raises
        ``Invalid``, ``NotFound``."""
        return Call(
            lambda ctx: analytics_uc.mark_applied(
                ctx, workflow_id, recommendation_id, responder, value
            ),
            models.RecommendationItem,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/mark-applied",
            body={"responder": responder, "id": recommendation_id, "value": value},
        )

    @operation
    @staticmethod
    def apply_prompt(
        workflow_id: str,
        recommendation_id: str,
        prompt_file: str,
        responder: Any,
        nodes: Optional[List[Dict[str, str]]] = None,
        overwrite: bool = False,
    ) -> Call[models.PromptApplied]:
        """``POST /api/recommendations/{id}/apply``: save a recommended prompt in the asset
        store and use it in the nodes that have the old one. Raises ``Invalid``,
        ``NotFound``, ``BadRequest``, ``Conflict``."""
        return Call(
            lambda ctx: analytics_uc.apply_prompt(
                ctx, workflow_id, recommendation_id, prompt_file, responder, nodes, overwrite
            ),
            models.PromptApplied,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}/apply",
            body={
                "responder": responder,
                "id": recommendation_id,
                "prompt_file": prompt_file,
                "nodes": nodes,
                "overwrite": overwrite,
            },
        )

    @operation
    @staticmethod
    def propose_recommendation(
        workflow_id: str,
        node_id: str,
        kind: str,
        change: str,
        reason: str,
        proposed_by: Any,
        system_prompt: Optional[str] = None,
    ) -> Call[models.RecommendationItem]:
        """``POST /api/recommendations/{id}``: recommend a change of a node's system prompt
        or output schema. Raises ``Invalid``, ``NotFound``, ``Conflict``."""
        return Call(
            lambda ctx: analytics_uc.propose_recommendation(
                ctx, workflow_id, node_id, kind, change, reason, proposed_by, system_prompt
            ),
            models.RecommendationItem,
            "POST",
            f"/api/recommendations/{_segment(workflow_id)}",
            body={
                "node_id": node_id,
                "kind": kind,
                "change": change,
                "reason": reason,
                "proposed_by": proposed_by,
                "system_prompt": system_prompt,
            },
        )

    @operation
    @staticmethod
    def learning_report(names: bool = False) -> Call[models.LearningReport]:
        """``GET /api/analytics/learning``: whether learning works in this project, without
        names unless asked for."""
        return Call(
            lambda ctx: learning_uc.learning_report(ctx, names),
            models.LearningReport,
            "GET",
            "/api/analytics/learning",
            {"names": names},
        )

    @operation
    @staticmethod
    def list_decisions(
        workflow_id: Optional[str] = None, limit: int = 50
    ) -> Call[models.DecisionList]:
        """``GET /api/decisions``: what people decided on lessons and recommendations, and
        the acceptance rates."""
        return Call(
            lambda ctx: analytics_uc.list_decisions(ctx, workflow_id, limit),
            models.DecisionList,
            "GET",
            "/api/decisions",
            {"workflow_id": workflow_id, "limit": limit},
        )

    @operation
    @staticmethod
    def show_again(
        workflow_id: str, about: str, kind: str, source: str, responder: Any
    ) -> Call[models.DecisionList]:
        """``POST /api/decisions/show-again``: show the held back suggestions of a source in
        the Inbox again (``about``, ``kind`` and ``source`` as the acceptance rates have
        them). Raises ``Invalid``, ``Conflict``."""
        return Call(
            lambda ctx: analytics_uc.show_again(ctx, workflow_id, about, kind, source, responder),
            models.DecisionList,
            "POST",
            "/api/decisions/show-again",
            body={
                "workflow_id": workflow_id,
                "about": about,
                "kind": kind,
                "source": source,
                "responder": responder,
            },
        )

    # Improvement (application/improvement.py)

    @operation
    @staticmethod
    def list_improvement_targets(
        scope: str = "workflows", limit: int = 20
    ) -> Call[models.ImprovementTargetList]:
        """``GET /api/improvement/targets``: the workflows (``scope`` ``nodes``: the nodes
        several workflows use) with something to improve since their last review, the
        weakest first. Raises ``BadRequest``."""
        return Call(
            lambda ctx: improvement_uc.list_improvement_targets(ctx, scope, limit),
            models.ImprovementTargetList,
            "GET",
            "/api/improvement/targets",
            {"scope": scope, "limit": limit},
        )

    @operation
    @staticmethod
    def improvement_evidence(target_id: str) -> Call[models.ImprovementEvidence]:
        """``GET /api/improvement/targets/{id}``: what is known about its nodes, without
        data of the runs. Raises ``NotFound``."""
        return Call(
            lambda ctx: improvement_uc.improvement_evidence(ctx, target_id),
            models.ImprovementEvidence,
            "GET",
            f"/api/improvement/targets/{_segment(target_id)}",
        )

    @operation
    @staticmethod
    def record_improvement_review(target_id: str, summary: str) -> Call[models.ImprovementReview]:
        """``POST /api/improvement/targets/{id}/review``: it was reviewed, and is listed
        again once there is something new. Raises ``NotFound``, ``Invalid``."""
        return Call(
            lambda ctx: improvement_uc.record_improvement_review(ctx, target_id, summary),
            models.ImprovementReview,
            "POST",
            f"/api/improvement/targets/{_segment(target_id)}/review",
            body={"summary": summary},
        )

    # Escalations (application/escalations.py)

    @operation
    @staticmethod
    def list_escalations(
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> Call[models.EscalationList]:
        """``GET /api/escalations``: ``{"escalations", "open_count"}``."""
        params = {
            "status": ",".join(status) if status else None,
            "run_id": run_id,
            "claimed_by": claimed_by,
            "unclaimed": "1" if unclaimed else None,
            "limit": limit,
        }
        return Call(
            lambda ctx: escalations_uc.list_escalations(
                ctx,
                status,
                run_id,
                claimed_by,
                unclaimed,
                limit,
            ),
            models.EscalationList,
            "GET",
            "/api/escalations",
            params,
        )

    @operation
    @staticmethod
    def get_escalation(escalation_id: str) -> Call[models.EscalationDetail]:
        """``GET /api/escalations/{id}``: with events, run and graph. Raises ``NotFound``."""
        return Call(
            lambda ctx: escalations_uc.get_escalation(ctx, escalation_id),
            models.EscalationDetail,
            "GET",
            f"/api/escalations/{_segment(escalation_id)}",
        )

    @operation
    @staticmethod
    def act_on_escalation(
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
        holder: Optional[str] = None,
    ) -> Call[models.Escalation]:
        """``POST /api/escalations/{id}/{verb}``: claim, release, resolve or take-over
        (from ``holder``).
        Raises ``NotFound``, ``Invalid``, ``Conflict``."""
        body = {
            "responder": responder,
            "action": action,
            "response": response,
            "idempotency_key": idempotency_key,
            **({} if holder is None else {"holder": holder}),
        }
        return Call(
            lambda ctx: escalations_uc.act_on_escalation(
                ctx,
                escalation_id,
                verb,
                responder,
                action,
                response,
                idempotency_key,
                holder,
            ),
            models.Escalation,
            "POST",
            f"/api/escalations/{_segment(escalation_id)}/{_segment(verb)}",
            body=body,
        )

    # Schedules (application/schedules.py)

    @operation
    @staticmethod
    def list_schedules() -> Call[models.ScheduleList]:
        """``GET /api/schedules``: every schedule and the default time zone."""
        return Call(
            lambda ctx: schedules_uc.list_schedules(ctx),
            models.ScheduleList,
            "GET",
            "/api/schedules",
        )

    @operation
    @staticmethod
    def get_schedule(schedule_id: str) -> Call[models.Schedule]:
        """``GET /api/schedules/{id}``. Raises ``NotFound``."""
        return Call(
            lambda ctx: schedules_uc.get_schedule(ctx, schedule_id),
            models.Schedule,
            "GET",
            f"/api/schedules/{_segment(schedule_id)}",
        )

    @operation
    @staticmethod
    def check_schedule(file: str, cron: Any, timezone: Any = None) -> Call[models.ScheduleCheck]:
        """``GET /api/schedules/check``: the interval check, for a form's hint."""
        params = {"file": file, "cron": cron, "timezone": timezone}
        return Call(
            lambda ctx: schedules_uc.check_schedule(ctx, file, cron, timezone),
            models.ScheduleCheck,
            "GET",
            "/api/schedules/check",
            params,
        )

    @operation
    @staticmethod
    def create_schedule(document: Any) -> Call[models.SavedSchedule]:
        """``POST /api/schedules``. Raises ``BadRequest``, ``Invalid``."""
        return Call(
            lambda ctx: schedules_uc.create_schedule(ctx, document),
            models.SavedSchedule,
            "POST",
            "/api/schedules",
            content=json.dumps(document),
        )

    @operation
    @staticmethod
    def update_schedule(schedule_id: str, document: Any) -> Call[models.SavedSchedule]:
        """``PUT /api/schedules/{id}``. Raises ``BadRequest``, ``NotFound``, ``Invalid``."""
        return Call(
            lambda ctx: schedules_uc.update_schedule(ctx, schedule_id, document),
            models.SavedSchedule,
            "PUT",
            f"/api/schedules/{_segment(schedule_id)}",
            content=json.dumps(document),
        )

    @operation
    @staticmethod
    def delete_schedule(schedule_id: str) -> Call[models.Deleted]:
        """``DELETE /api/schedules/{id}``. Raises ``NotFound``."""
        return Call(
            lambda ctx: schedules_uc.delete_schedule(ctx, schedule_id),
            models.Deleted,
            "DELETE",
            f"/api/schedules/{_segment(schedule_id)}",
        )

    # Evaluations of the bundled cases (application/evaluations.py)

    @operation
    @staticmethod
    def list_evaluations() -> Call[models.EvaluationList]:
        """``GET /api/analytics/evaluations``: newest first, with the cases to choose from."""
        return Call(
            evaluations_uc.list_evaluations,
            models.EvaluationList,
            "GET",
            "/api/analytics/evaluations",
        )

    @operation
    @staticmethod
    def get_evaluation(
        evaluation_id: str, compare: Optional[str] = None
    ) -> Call[models.EvaluationDetail]:
        """``GET /api/analytics/evaluations/{id}``, with its report, once it has ended.
        Raises ``NotFound``."""
        return Call(
            lambda ctx: evaluations_uc.get_evaluation(ctx, evaluation_id, compare),
            models.EvaluationDetail,
            "GET",
            f"/api/analytics/evaluations/{_segment(evaluation_id)}",
            {"compare": compare},
        )

    @operation
    @staticmethod
    def start_evaluation(
        runs: int,
        cases: Optional[List[str]] = None,
        model: Optional[str] = None,
        repeat: int = 3,
        kind: str = "lessons",
    ) -> Call[models.EvaluationItem]:
        """``POST /api/analytics/evaluations``; ``runs`` confirms the most runs that it takes.
        Raises ``Unavailable``, ``NotFound``, ``Invalid``, ``Conflict``."""
        return Call(
            lambda ctx: evaluations_uc.start_evaluation(ctx, runs, cases, model, repeat, kind),
            models.EvaluationItem,
            "POST",
            "/api/analytics/evaluations",
            body={
                "runs": runs,
                "cases": cases,
                "model": model,
                "repeat": repeat,
                "kind": kind,
            },
        )

    @operation
    @staticmethod
    def continue_evaluation(evaluation_id: str, runs: int) -> Call[models.EvaluationItem]:
        """``POST /api/analytics/evaluations/{id}/continue``: what is missing of a failed or
        cancelled one; ``runs`` confirms how many are left at most.
        Raises ``NotFound``, ``Invalid``, ``Unavailable``, ``Conflict``."""
        return Call(
            lambda ctx: evaluations_uc.continue_evaluation(ctx, evaluation_id, runs),
            models.EvaluationItem,
            "POST",
            f"/api/analytics/evaluations/{_segment(evaluation_id)}/continue",
            body={"runs": runs},
        )

    @operation
    @staticmethod
    def cancel_evaluation(evaluation_id: str) -> Call[models.EvaluationItem]:
        """``POST /api/analytics/evaluations/{id}/cancel``: stop after the run in
        progress.
        Raises ``NotFound``, ``Conflict``."""
        return Call(
            lambda ctx: evaluations_uc.cancel_evaluation(ctx, evaluation_id),
            models.EvaluationItem,
            "POST",
            f"/api/analytics/evaluations/{_segment(evaluation_id)}/cancel",
            body={},
        )

    @operation
    @staticmethod
    def delete_evaluation(evaluation_id: str) -> Call[models.Deleted]:
        """``DELETE /api/analytics/evaluations/{id}``. Raises ``NotFound``, ``Conflict``."""
        return Call(
            lambda ctx: evaluations_uc.delete_evaluation(ctx, evaluation_id),
            models.Deleted,
            "DELETE",
            f"/api/analytics/evaluations/{_segment(evaluation_id)}",
        )

    # Lessons of the agent memory (application/lessons.py)

    @operation
    @staticmethod
    def list_lessons(
        workflow_id: Optional[str] = None, status: Optional[str] = None
    ) -> Call[models.MemoryLessonList]:
        """``GET /api/lessons``: what nodes learned (``status``: active, proposed,
        rejected or waiting for a person). Raises ``BadRequest``."""
        return Call(
            lambda ctx: lessons_uc.list_lessons(ctx, workflow_id, status),
            models.MemoryLessonList,
            "GET",
            "/api/lessons",
            {"workflow_id": workflow_id, "status": status},
        )

    @operation
    @staticmethod
    def propose_lesson(
        run_id: str, node_id: str, lesson: str, proposed_by: Any
    ) -> Call[models.MemoryLesson]:
        """``POST /api/lessons``: propose a lesson for a task node, from what it did in a run,
        for a person to approve. Raises ``NotFound``, ``Invalid``."""
        return Call(
            lambda ctx: lessons_uc.propose_lesson(ctx, run_id, node_id, lesson, proposed_by),
            models.MemoryLesson,
            "POST",
            "/api/lessons",
            body={
                "run_id": run_id,
                "node_id": node_id,
                "lesson": lesson,
                "proposed_by": proposed_by,
            },
        )

    @operation
    @staticmethod
    def review_lesson(
        lesson_id: str, verb: str, responder: Any, text: Optional[str] = None
    ) -> Call[models.MemoryLesson]:
        """``POST /api/lessons/{id}/approve|reject``: decide on a proposed lesson (``text``:
        in other words). Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: lessons_uc.review_lesson(ctx, lesson_id, verb, responder, text),
            models.MemoryLesson,
            "POST",
            f"/api/lessons/{_segment(lesson_id)}/{_segment(verb)}",
            body={"responder": responder, "text": text},
        )

    @operation
    @staticmethod
    def propose_lesson_change(
        lesson_id: str,
        action: str,
        reason: str,
        proposed_by: Any,
        text: Optional[str] = None,
        duplicates: Optional[List[str]] = None,
    ) -> Call[models.MemoryLesson]:
        """``POST /api/lessons/{id}/changes``: propose to reword, merge, delete, approve or
        reject a lesson, for a person to decide. Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: lessons_uc.propose_lesson_change(
                ctx, lesson_id, action, reason, proposed_by, text, duplicates
            ),
            models.MemoryLesson,
            "POST",
            f"/api/lessons/{_segment(lesson_id)}/changes",
            body={
                "action": action,
                "reason": reason,
                "proposed_by": proposed_by,
                "text": text,
                "duplicates": duplicates,
            },
        )

    @operation
    @staticmethod
    def review_lesson_change(
        lesson_id: str,
        change_id: str,
        verb: str,
        responder: Any,
        text: Optional[str] = None,
    ) -> Call[models.MemoryLesson]:
        """``POST /api/lessons/{id}/changes/{id}/accept|decline``: decide on a lesson
        change (``text``: other words). Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: lessons_uc.review_lesson_change(
                ctx, lesson_id, change_id, verb, responder, text
            ),
            models.MemoryLesson,
            "POST",
            f"/api/lessons/{_segment(lesson_id)}/changes/{_segment(change_id)}/{_segment(verb)}",
            body={"responder": responder, "text": text},
        )

    @operation
    @staticmethod
    def change_lesson(
        lesson_id: str, text: Optional[str] = None, pinned: Optional[bool] = None
    ) -> Call[models.MemoryLesson]:
        """``PUT /api/lessons/{id}``: reword, pin or unpin a lesson in use. Raises
        ``NotFound``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: lessons_uc.change_lesson(ctx, lesson_id, text, pinned),
            models.MemoryLesson,
            "PUT",
            f"/api/lessons/{_segment(lesson_id)}",
            body={"text": text, "pinned": pinned},
        )

    @operation
    @staticmethod
    def delete_lesson(lesson_id: str) -> Call[models.DeletedLessons]:
        """``DELETE /api/lessons/{id}``. Raises ``NotFound``."""
        return Call(
            lambda ctx: lessons_uc.delete_lesson(ctx, lesson_id),
            models.DeletedLessons,
            "DELETE",
            f"/api/lessons/{_segment(lesson_id)}",
        )

    @operation
    @staticmethod
    def delete_old_lessons(workflow_id: Optional[str] = None) -> Call[models.DeletedLessons]:
        """``DELETE /api/lessons/old``: delete the lessons of the first format, which may
        quote output values and are never used."""
        return Call(
            lambda ctx: lessons_uc.delete_old_lessons(ctx, workflow_id),
            models.DeletedLessons,
            "DELETE",
            "/api/lessons/old",
            {"workflow_id": workflow_id},
        )

    # Settings and browse (application/settings.py)

    @operation
    @staticmethod
    def get_settings() -> Call[models.SettingsView]:
        """``GET /api/settings``: the settings, where they come from, their problems."""
        return Call(
            lambda ctx: settings_uc.get_settings(ctx), models.SettingsView, "GET", "/api/settings"
        )

    @operation
    @staticmethod
    def save_settings(
        document: Any, send_key: bool = False, replaces: Optional[str] = None
    ) -> Call[models.SettingsView]:
        """``PUT /api/settings``: check, keep and apply the whole settings object.
        ``send_key``: the API key may go to a new server in ``base_url``
        (``api_key_withheld``: it doesn't get it yet). ``replaces``: the ``version`` that the
        change is based on. Raises ``Conflict`` (no settings file, or somebody else changed
        them), ``Invalid`` (per-field ``errors``), ``Forbidden``."""
        return Call(
            lambda ctx: _save_settings(ctx, document, replaces),
            models.SettingsView,
            "PUT",
            "/api/settings",
            {"send_key": "1" if send_key else None, "replaces": replaces},
            content=json.dumps(document),
        )

    @operation
    @staticmethod
    def export_settings() -> Call[models.SettingsExport]:
        """``GET /api/settings/export``: the settings to take to another project."""
        return Call(
            lambda ctx: settings_uc.export_settings(ctx),
            models.SettingsExport,
            "GET",
            "/api/settings/export",
        )

    @operation
    @staticmethod
    def import_settings(document: Any) -> Call[models.SettingsView]:
        """``POST /api/settings/import``: take over exported settings; those left out stay as
        they are. Raises as ``save_settings``."""
        return Call(
            lambda ctx: settings_uc.import_settings(ctx, document),
            models.SettingsView,
            "POST",
            "/api/settings/import",
            content=json.dumps(document),
        )

    @operation
    @staticmethod
    def list_models(refresh: bool = False) -> Call[models.ModelList]:
        """``GET /api/models``: the models of the model registry and the base URL
        (``refresh``: ask the server again)."""
        return Call(
            lambda ctx: settings_uc.list_models(ctx, refresh),
            models.ModelList,
            "GET",
            "/api/models",
            {"refresh": "1" if refresh else None},
        )

    @operation
    @staticmethod
    def list_tools() -> Call[models.ToolList]:
        """``GET /api/tools``: the tools of the MCP servers."""
        return Call(lambda ctx: settings_uc.list_tools(ctx), models.ToolList, "GET", "/api/tools")

    @operation
    @staticmethod
    def list_mcp_servers() -> Call[models.McpServerList]:
        """``GET /api/mcp-servers``: the MCP servers, their tools and what is switched off."""
        return Call(
            lambda ctx: settings_uc.list_mcp_servers(ctx),
            models.McpServerList,
            "GET",
            "/api/mcp-servers",
        )

    @operation
    @staticmethod
    def list_builder_workflows() -> Call[models.BuilderWorkflowList]:
        """``GET /api/builder-workflows``: the workflows the builder may use as steps, or could."""
        return Call(
            lambda ctx: settings_uc.list_builder_workflows(ctx),
            models.BuilderWorkflowList,
            "GET",
            "/api/builder-workflows",
        )

    @operation
    @staticmethod
    def extra_checks() -> Call[models.ExtraCheckEstimate]:
        """``GET /api/extra-checks``: how many cases extra checks of the limits would pick from."""
        return Call(
            lambda ctx: analytics_uc.extra_checks(ctx),
            models.ExtraCheckEstimate,
            "GET",
            "/api/extra-checks",
        )

    @operation
    @staticmethod
    def browse(path: Optional[str] = None, files: bool = False) -> Call[models.Browse]:
        """``GET /api/browse``: folder (and file) names. Raises ``NotFound``, ``Forbidden``."""
        return Call(
            lambda ctx: settings_uc.browse(ctx, path, files),
            models.Browse,
            "GET",
            "/api/browse",
            {"path": path, "files": "1" if files else None},
        )

    # Copy assets and stores (application/assets.py)

    @operation
    @staticmethod
    def copy_assets(
        direction: Any,
        workflows: Any = None,
        schemas: Any = None,
        prompts: Any = None,
        dry_run: bool = False,
        author: Optional[str] = None,
        kinds: Optional[List[str]] = None,
    ) -> Call[models.AssetsCopied]:
        """``POST /api/assets/copy``: ``export`` or ``import`` the latest assets
        (only ``kinds``: ``workflow``, ``schema``, ``prompt``; default all).
        Raises ``BadRequest``, ``Invalid``."""
        body = {
            "direction": direction,
            "workflows": workflows,
            "schemas": schemas,
            "prompts": prompts,
            "dry_run": dry_run,
            "author": author,
            "kinds": kinds,
        }
        return Call(
            lambda ctx: assets_uc.copy_assets(
                ctx,
                direction,
                workflows,
                schemas,
                prompts,
                dry_run=dry_run,
                author=author,
                kinds=kinds,
            ),
            models.AssetsCopied,
            "POST",
            "/api/assets/copy",
            body=body,
        )

    @operation
    @staticmethod
    def copy_store(
        target: Any, dry_run: bool = False, with_groups: bool = False
    ) -> Call[models.StoreCopied]:
        """``POST /api/store/copy``: copy everything to an empty or new store; ``with_groups``: the
        users, tokens and groups too. Raises ``BadRequest``, ``Conflict``, ``Invalid``,
        ``Unavailable``."""
        copy = groups_uc.copy_server if with_groups else assets_uc.copy_store
        return Call(
            lambda ctx: copy(ctx, target, dry_run),
            models.StoreCopied,
            "POST",
            "/api/store/copy",
            # Only if asked for: a Studio of an earlier version doesn't know it
            body={
                "target": target,
                "dry_run": dry_run,
                **({"with_groups": True} if with_groups else {}),
            },
        )

    # Users, roles and tokens (application/access.py)

    @operation
    @staticmethod
    def list_users() -> Call[models.UserList]:
        """``GET /api/users``: every user with their roles."""
        return Call(lambda ctx: access_uc.list_users(ctx), models.UserList, "GET", "/api/users")

    @operation
    @staticmethod
    def list_members() -> Call[models.MemberList]:
        """``GET /api/members``: who has which role in the group."""
        return Call(
            lambda ctx: access_uc.list_members(ctx), models.MemberList, "GET", "/api/members"
        )

    @operation
    @staticmethod
    def add_user(
        name: str, role: Optional[str] = None, expires: Optional[str] = None
    ) -> Call[models.NewUser]:
        """``POST /api/users``: add a user, with a first token that is only shown now.
        Raises ``BadRequest``, ``Conflict``."""
        return Call(
            lambda ctx: access_uc.add_user(ctx, name, role, expires),
            models.NewUser,
            "POST",
            "/api/users",
            # Only if given: a Studio of an earlier version doesn't take null
            body={
                "name": name,
                "role": role,
                **({"expires": expires} if expires is not None else {}),
            },
        )

    @operation
    @staticmethod
    def set_role(name: str, role: str) -> Call[models.User]:
        """``PUT /api/users/{name}/role``: the user's role in the group (``none``: take it
        away), or ``super_admin``. Raises ``BadRequest``, ``NotFound``, ``Forbidden``,
        ``Conflict``."""
        return Call(
            lambda ctx: access_uc.set_role(ctx, name, role),
            models.User,
            "PUT",
            f"/api/users/{_segment(name)}/role",
            body={"role": role},
        )

    @operation
    @staticmethod
    def disable_user(name: str) -> Call[models.User]:
        """``PUT /api/users/{name}/disabled``: lock a user out. Raises ``NotFound``,
        ``Conflict``."""
        return Call(
            lambda ctx: access_uc.disable_user(ctx, name),
            models.User,
            "PUT",
            f"/api/users/{_segment(name)}/disabled",
            body={"disabled": True},
        )

    @operation
    @staticmethod
    def enable_user(name: str) -> Call[models.User]:
        """``PUT /api/users/{name}/disabled``: let a disabled user in again. Raises
        ``NotFound``."""
        return Call(
            lambda ctx: access_uc.enable_user(ctx, name),
            models.User,
            "PUT",
            f"/api/users/{_segment(name)}/disabled",
            body={"disabled": False},
        )

    @operation
    @staticmethod
    def remove_user(name: str) -> Call[models.Deleted]:
        """``DELETE /api/users/{name}``: delete a user with their tokens. Raises ``NotFound``,
        ``Conflict``."""
        return Call(
            lambda ctx: access_uc.remove_user(ctx, name),
            models.Deleted,
            "DELETE",
            f"/api/users/{_segment(name)}",
        )

    @operation
    @staticmethod
    def login_link(name: str) -> Call[models.LoginLink]:
        """``POST /api/login-links``: a link that logs the user in once, for a few
        minutes. Raises ``NotFound``."""
        return Call(
            lambda ctx: access_uc.login_link(ctx, name),
            models.LoginLink,
            "POST",
            "/api/login-links",
            body={"name": name},
        )

    @operation
    @staticmethod
    def access_changes(limit: int = 100) -> Call[models.AccessChanges]:
        """``GET /api/access-changes``: who changed which user, role or token; newest first."""
        return Call(
            lambda ctx: access_uc.access_changes(ctx, limit),
            models.AccessChanges,
            "GET",
            "/api/access-changes",
            {"limit": limit},
        )

    @operation
    @staticmethod
    def login_activity(user: Optional[str] = None, limit: int = 100) -> Call[models.LoginActivity]:
        """``GET /api/logins``: where somebody's tokens and logins were used, and what may
        be somebody else's doing. Raises ``NotFound``, ``Forbidden``."""
        return Call(
            lambda ctx: activity_uc.login_activity(ctx, user, limit),
            models.LoginActivity,
            "GET",
            "/api/logins",
            {"user": user, "limit": limit},
        )

    @operation
    @staticmethod
    def activity_seen(until: str) -> Call[models.LoginActivity]:
        """``POST /api/logins/seen``: the caller knows what ``login_activity`` warned of,
        ``until`` that answer. Raises ``BadRequest``, ``Unauthorized``."""
        return Call(
            lambda ctx: activity_uc.activity_seen(ctx, until),
            models.LoginActivity,
            "POST",
            "/api/logins/seen",
            body={"until": until},
        )

    @operation
    @staticmethod
    def end_login(login_id: str) -> Call[models.Deleted]:
        """``DELETE /api/logins/{login_id}``: log a browser out. Raises ``NotFound``."""
        return Call(
            lambda ctx: activity_uc.end_login(ctx, login_id),
            models.Deleted,
            "DELETE",
            f"/api/logins/{_segment(login_id)}",
        )

    @operation
    @staticmethod
    def list_tokens(user: Optional[str] = None) -> Call[models.TokenList]:
        """``GET /api/tokens``: personal tokens, without the secrets. Raises ``NotFound``,
        ``Forbidden``."""
        return Call(
            lambda ctx: access_uc.list_tokens(ctx, user),
            models.TokenList,
            "GET",
            "/api/tokens",
            {"user": user},
        )

    @operation
    @staticmethod
    def create_token(
        name: str,
        user: Optional[str] = None,
        expires: Optional[str] = None,
        only_group: Optional[str] = None,
        max_role: Optional[str] = None,
        only_from: Optional[List[str]] = None,
    ) -> Call[models.NewToken]:
        """``POST /api/tokens``: a personal token, only shown now, perhaps limited to a group,
        a highest role and some addresses. Raises ``BadRequest``, ``NotFound``, ``Forbidden``."""
        return Call(
            lambda ctx: access_uc.create_token(
                ctx, name, user, expires, only_group, max_role, only_from
            ),
            models.NewToken,
            "POST",
            "/api/tokens",
            body={
                "name": name,
                "user": user,
                **({"expires": expires} if expires is not None else {}),
                "only_group": only_group,
                "max_role": max_role,
                # An earlier server refuses it, but works without
                **({"only_from": only_from} if only_from is not None else {}),
            },
        )

    @operation
    @staticmethod
    def revoke_token(token_id: str, stop_runs: bool = False) -> Call[models.TokenRevoked]:
        """``DELETE /api/tokens/{token_id}``: make a token invalid, with those
        made with it, and with ``stop_runs`` stop their runs. Raises ``NotFound``."""
        return Call(
            lambda ctx: access_uc.revoke_token(ctx, token_id, stop_runs),
            models.TokenRevoked,
            "DELETE",
            f"/api/tokens/{_segment(token_id)}",
            None if stop_runs is False else {"stop_runs": stop_runs},
        )

    @operation
    @staticmethod
    def token_runs(token_id: str) -> Call[models.TokenRuns]:
        """``GET /api/tokens/{token_id}/runs``: the unfinished runs started with a token,
        or with those made with it. Raises ``NotFound``."""
        return Call(
            lambda ctx: access_uc.token_runs(ctx, token_id),
            models.TokenRuns,
            "GET",
            f"/api/tokens/{_segment(token_id)}/runs",
        )

    @operation
    @staticmethod
    def token_changes(user: Optional[str] = None, limit: int = 20) -> Call[models.AccessChanges]:
        """``GET /api/tokens/changes``: who changed somebody's tokens, login links and
        roles; newest first. Raises ``NotFound``, ``Forbidden``."""
        return Call(
            lambda ctx: access_uc.token_changes(ctx, user, limit),
            models.AccessChanges,
            "GET",
            "/api/tokens/changes",
            {"user": user, "limit": limit},
        )

    # Groups (application/groups.py)

    @operation
    @staticmethod
    def list_groups() -> Call[models.GroupList]:
        """``GET /api/groups``: the caller's groups, and how many requests wait in each."""
        return Call(lambda ctx: groups_uc.list_groups(ctx), models.GroupList, "GET", "/api/groups")

    @operation
    @staticmethod
    def create_group(name: str) -> Call[models.Group]:
        """``POST /api/groups``: a group with a project of its own. Raises ``BadRequest``,
        ``Conflict``, ``Unavailable``."""
        return Call(
            lambda ctx: groups_uc.create_group(ctx, name),
            models.Group,
            "POST",
            "/api/groups",
            body={"name": name},
        )

    @operation
    @staticmethod
    def rename_group(name: str, new_name: str) -> Call[models.Group]:
        """``PUT /api/groups/{name}``. Raises ``NotFound``, ``BadRequest``, ``Conflict``."""
        return Call(
            lambda ctx: groups_uc.rename_group(ctx, name, new_name),
            models.Group,
            "PUT",
            f"/api/groups/{_segment(name)}",
            body={"name": new_name},
        )

    @operation
    @staticmethod
    def delete_group(name: str, confirm: str) -> Call[models.Deleted]:
        """``POST /api/groups/{name}/delete``: stop its runs and delete all its data;
        ``confirm``: its name once more. Raises ``NotFound``, ``BadRequest``, ``Conflict``."""
        return Call(
            lambda ctx: groups_uc.delete_group(ctx, name, confirm),
            models.Deleted,
            "POST",
            f"/api/groups/{_segment(name)}/delete",
            body={"confirm": confirm},
        )

    @operation
    @staticmethod
    def copy_workflow(
        file: str, to_group: str, name: Optional[str] = None
    ) -> Call[models.SavedWorkflow]:
        """``POST /api/workflow-copies``: copy a workflow to another group, where the caller is
        creator. Raises ``NotFound``, ``Forbidden``, ``Conflict``, ``Invalid``."""
        return Call(
            lambda ctx: groups_uc.copy_workflow(ctx, file, to_group, name),
            models.SavedWorkflow,
            "POST",
            "/api/workflow-copies",
            body={"file": file, "to_group": to_group, "name": name},
        )


class Client(Operations):
    """Every Studio operation, synchronous: ``client.get_run(run_id)``."""

    def send(self, call: Call[M]) -> M:
        """The result of ``call``."""
        raise NotImplementedError

    def close(self) -> None:
        """Release what the client holds."""
        raise NotImplementedError


class AsyncClient(Operations):
    """Every Studio operation as a coroutine: ``await client.get_run(run_id)``."""

    async def send(self, call: Call[M]) -> M:
        """The result of ``call``."""
        raise NotImplementedError

    async def close(self) -> None:
        """Release what the client holds."""
        raise NotImplementedError

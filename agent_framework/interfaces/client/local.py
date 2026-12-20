"""``LocalClient`` and ``AsyncLocalClient``: the
:class:`~agent_framework.interfaces.client.protocol.Client` and
:class:`~agent_framework.interfaces.client.protocol.AsyncClient` protocols over
the use cases in-process, on an
:class:`~agent_framework.application.context.AppContext`."""

import json
from functools import partial
from typing import (
    Any,
    Callable,
    Concatenate,
    Coroutine,
    List,
    Mapping,
    Optional,
    ParamSpec,
    TypeVar,
    Union,
)

import anyio.to_thread
from pydantic import BaseModel

from agent_framework.application import analytics as analytics_uc
from agent_framework.application import assets as assets_uc
from agent_framework.application import escalations as escalations_uc
from agent_framework.application import events as events_uc
from agent_framework.application import models
from agent_framework.application import runs as runs_uc
from agent_framework.application import schedules as schedules_uc
from agent_framework.application import settings as settings_uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.interfaces.client.protocol import Record

M = TypeVar("M", bound=BaseModel)
P = ParamSpec("P")


def _save_workflow(
    ctx: AppContext, file: str, document: Union[str, Mapping[str, Any]]
) -> models.SavedWorkflow:
    workflows_uc.check_save_target(ctx, file)  # name problems before body problems
    text = document if isinstance(document, str) else json.dumps(document, indent=2)
    return workflows_uc.save_workflow(ctx, file, text.encode("utf-8"))


def _start_run(
    ctx: AppContext, file: str, workflow_input: Optional[Record], dry_run: bool
) -> models.RunAccepted:
    return models.RunAccepted(run_id=runs_uc.start_run(ctx, file, workflow_input or {}, dry_run))


def _start_build(ctx: AppContext, task: Record, dry_run: bool) -> models.RunAccepted:
    return models.RunAccepted(run_id=runs_uc.start_build(ctx, task, dry_run))


def _save_settings(ctx: AppContext, document: Any) -> models.SettingsView:
    settings_uc.check_editable(ctx)
    return settings_uc.save_settings(ctx, document)


class LocalClient:
    """Every Studio operation, run in this process on ``ctx`` (no server, no starlette).

    Args:
        ctx: The application context; :meth:`close` closes it
    """

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def __enter__(self) -> "LocalClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.ctx.close()

    # Workflows and schemas

    def list_workflows(self) -> models.WorkflowList:
        return workflows_uc.list_workflows(self.ctx)

    def get_workflow(self, file: str) -> models.WorkflowDetail:
        return workflows_uc.get_workflow(self.ctx, file)

    def validate_workflow(self, document: Any) -> models.WorkflowDescription:
        return workflows_uc.validate_workflow(self.ctx, document)

    def save_workflow(
        self, file: str, document: Union[str, Mapping[str, Any]]
    ) -> models.SavedWorkflow:
        return _save_workflow(self.ctx, file, document)

    def list_schemas(self) -> models.SchemaList:
        return workflows_uc.list_schemas(self.ctx)

    def get_schema(self, name: str) -> models.SchemaDetail:
        return workflows_uc.get_schema(self.ctx, name)

    def asset_history(self, kind: str, path: str) -> models.AssetHistory:
        return workflows_uc.asset_history(self.ctx, kind, path)

    # Runs and builds

    def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> models.RunList:
        return runs_uc.list_runs(self.ctx, workflow_id, status, limit)

    def get_run(self, run_id: str) -> models.Run:
        return runs_uc.get_run(self.ctx, run_id)

    def get_node_run(self, run_id: str, node_run_id: str) -> models.NodeRun:
        return runs_uc.get_node_run(self.ctx, run_id, node_run_id)

    def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> models.RunAccepted:
        return _start_run(self.ctx, file, workflow_input, dry_run)

    def start_build(self, task: Record, dry_run: bool = False) -> models.RunAccepted:
        return _start_build(self.ctx, task, dry_run)

    def cancel_run(self, run_id: str, responder: Any) -> models.RunCancelled:
        return runs_uc.cancel_run(self.ctx, run_id, responder)

    # Event log

    def events(self, after: int = 0, limit: int = events_uc.EVENTS_LIMIT) -> models.EventPage:
        return events_uc.events(self.ctx, after, limit)

    def run_events(self, run_id: str, after: int = 0) -> models.RunEventPage:
        return events_uc.run_events(self.ctx, run_id, after)

    # Analytics and recommendations

    def analytics_overview(self) -> models.AnalyticsOverview:
        return analytics_uc.analytics_overview(self.ctx)

    def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> models.WorkflowAnalytics:
        return analytics_uc.workflow_analytics(self.ctx, workflow_id, run_id, last)

    def workflow_history(
        self, workflow_id: str, last: Optional[int] = 200
    ) -> models.WorkflowHistory:
        return analytics_uc.workflow_history(self.ctx, workflow_id, last)

    def node_analysis(
        self, workflow_id: str, node_id: str, last: Optional[int] = 200
    ) -> models.NodeAnalysis:
        return analytics_uc.node_analysis(self.ctx, workflow_id, node_id, last)

    def workflow_recommendations(
        self, workflow_id: str, last: Optional[int] = 200
    ) -> models.WorkflowRecommendations:
        return analytics_uc.workflow_recommendations(self.ctx, workflow_id, last)

    def list_recommendations(self, status: Optional[str] = None) -> models.RecommendationList:
        return analytics_uc.list_recommendations(self.ctx, status)

    def acknowledge(self, workflow_id: str, responder: Any) -> models.RecommendationItem:
        return analytics_uc.acknowledge(self.ctx, workflow_id, responder)

    def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> models.RecommendationItem:
        return analytics_uc.dismiss(
            self.ctx,
            workflow_id,
            recommendation_id,
            responder,
            value,
        )

    # Escalations

    def list_escalations(
        self,
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> models.EscalationList:
        return escalations_uc.list_escalations(
            self.ctx,
            status,
            run_id,
            claimed_by,
            unclaimed,
            limit,
        )

    def get_escalation(self, escalation_id: str) -> models.EscalationDetail:
        return escalations_uc.get_escalation(self.ctx, escalation_id)

    def act_on_escalation(
        self,
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> models.Escalation:
        return escalations_uc.act_on_escalation(
            self.ctx,
            escalation_id,
            verb,
            responder,
            action,
            response,
            idempotency_key,
        )

    # Schedules

    def list_schedules(self) -> models.ScheduleList:
        return schedules_uc.list_schedules(self.ctx)

    def get_schedule(self, schedule_id: str) -> models.Schedule:
        return schedules_uc.get_schedule(self.ctx, schedule_id)

    def check_schedule(self, file: str, cron: Any, timezone: Any = None) -> models.ScheduleCheck:
        return schedules_uc.check_schedule(self.ctx, file, cron, timezone)

    def create_schedule(self, document: Any) -> models.SavedSchedule:
        return schedules_uc.create_schedule(self.ctx, document)

    def update_schedule(self, schedule_id: str, document: Any) -> models.SavedSchedule:
        return schedules_uc.update_schedule(self.ctx, schedule_id, document)

    def delete_schedule(self, schedule_id: str) -> models.Deleted:
        return schedules_uc.delete_schedule(self.ctx, schedule_id)

    # Settings and browse

    def get_settings(self) -> models.SettingsView:
        return settings_uc.get_settings(self.ctx)

    def save_settings(self, document: Any) -> models.SettingsView:
        return _save_settings(self.ctx, document)

    def browse(self, path: Optional[str] = None, files: bool = False) -> models.Browse:
        return settings_uc.browse(self.ctx, path, files)

    # Copy assets and stores

    def copy_assets(
        self,
        direction: Any,
        workflows: Any = None,
        schemas: Any = None,
        prompts: Any = None,
        dry_run: bool = False,
        author: Optional[str] = None,
        kinds: Optional[List[str]] = None,
    ) -> models.AssetsCopied:
        return assets_uc.copy_assets(
            self.ctx,
            direction,
            workflows,
            schemas,
            prompts,
            dry_run=dry_run,
            author=author,
            kinds=kinds,
        )

    def copy_store(self, target: Any, dry_run: bool = False) -> models.StoreCopied:
        return assets_uc.copy_store(self.ctx, target, dry_run)


def _threaded(
    method: Callable[Concatenate[LocalClient, P], M],
) -> Callable[Concatenate["AsyncLocalClient", P], Coroutine[Any, Any, M]]:
    """``method`` of the :class:`LocalClient` as a coroutine, run in a worker thread."""

    async def operation(self: "AsyncLocalClient", *args: P.args, **kwargs: P.kwargs) -> M:
        return await anyio.to_thread.run_sync(partial(method, self.client, *args, **kwargs))

    operation.__name__ = operation.__qualname__ = method.__name__
    operation.__doc__ = method.__doc__
    return operation


class AsyncLocalClient:
    """Every Studio operation as a coroutine, run in this process on ``ctx``.

    The use cases are synchronous (store and file I/O): each call runs a
    :class:`LocalClient` method in a worker thread (``anyio.to_thread``), as the
    REST API's routes do.

    Args:
        ctx: The application context; :meth:`close` closes it
    """

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.client = LocalClient(ctx)

    async def __aenter__(self) -> "AsyncLocalClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await anyio.to_thread.run_sync(self.ctx.close)

    list_workflows = _threaded(LocalClient.list_workflows)
    get_workflow = _threaded(LocalClient.get_workflow)
    validate_workflow = _threaded(LocalClient.validate_workflow)
    save_workflow = _threaded(LocalClient.save_workflow)
    list_schemas = _threaded(LocalClient.list_schemas)
    get_schema = _threaded(LocalClient.get_schema)
    asset_history = _threaded(LocalClient.asset_history)
    list_runs = _threaded(LocalClient.list_runs)
    get_run = _threaded(LocalClient.get_run)
    get_node_run = _threaded(LocalClient.get_node_run)
    start_run = _threaded(LocalClient.start_run)
    start_build = _threaded(LocalClient.start_build)
    cancel_run = _threaded(LocalClient.cancel_run)
    events = _threaded(LocalClient.events)
    run_events = _threaded(LocalClient.run_events)
    analytics_overview = _threaded(LocalClient.analytics_overview)
    workflow_analytics = _threaded(LocalClient.workflow_analytics)
    workflow_history = _threaded(LocalClient.workflow_history)
    node_analysis = _threaded(LocalClient.node_analysis)
    workflow_recommendations = _threaded(LocalClient.workflow_recommendations)
    list_recommendations = _threaded(LocalClient.list_recommendations)
    acknowledge = _threaded(LocalClient.acknowledge)
    dismiss = _threaded(LocalClient.dismiss)
    list_escalations = _threaded(LocalClient.list_escalations)
    get_escalation = _threaded(LocalClient.get_escalation)
    act_on_escalation = _threaded(LocalClient.act_on_escalation)
    list_schedules = _threaded(LocalClient.list_schedules)
    get_schedule = _threaded(LocalClient.get_schedule)
    check_schedule = _threaded(LocalClient.check_schedule)
    create_schedule = _threaded(LocalClient.create_schedule)
    update_schedule = _threaded(LocalClient.update_schedule)
    delete_schedule = _threaded(LocalClient.delete_schedule)
    get_settings = _threaded(LocalClient.get_settings)
    save_settings = _threaded(LocalClient.save_settings)
    browse = _threaded(LocalClient.browse)
    copy_assets = _threaded(LocalClient.copy_assets)
    copy_store = _threaded(LocalClient.copy_store)

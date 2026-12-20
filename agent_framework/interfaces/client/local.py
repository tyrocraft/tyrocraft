"""``LocalClient`` and ``AsyncLocalClient``: the
:class:`~agent_framework.interfaces.client.protocol.Client` and
:class:`~agent_framework.interfaces.client.protocol.AsyncClient` protocols over
the use cases in-process, on an
:class:`~agent_framework.application.context.AppContext`."""

import json
from functools import partial
from typing import Any, Awaitable, Callable, Generic, List, Mapping, Optional, TypeVar, Union

import anyio.to_thread

from agent_framework.application import analytics as analytics_uc
from agent_framework.application import assets as assets_uc
from agent_framework.application import escalations as escalations_uc
from agent_framework.application import events as events_uc
from agent_framework.application import runs as runs_uc
from agent_framework.application import schedules as schedules_uc
from agent_framework.application import settings as settings_uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.interfaces.client.protocol import Record

R = TypeVar("R")
UseCase = Callable[..., Record]


def _save_workflow(ctx: AppContext, file: str, document: Union[str, Mapping[str, Any]]) -> Record:
    workflows_uc.check_save_target(ctx, file)  # name problems before body problems
    text = document if isinstance(document, str) else json.dumps(document, indent=2)
    return workflows_uc.save_workflow(ctx, file, text.encode("utf-8"))


def _start_run(
    ctx: AppContext, file: str, workflow_input: Optional[Record], dry_run: bool
) -> Record:
    return {"run_id": runs_uc.start_run(ctx, file, workflow_input or {}, dry_run)}


def _start_build(ctx: AppContext, task: Record, dry_run: bool) -> Record:
    return {"run_id": runs_uc.start_build(ctx, task, dry_run)}


def _save_settings(ctx: AppContext, document: Any) -> Record:
    settings_uc.check_editable(ctx)
    return settings_uc.save_settings(ctx, document)


class _LocalOperations(Generic[R]):
    """Every operation as ``self._call(use_case, *args)``, which runs ``use_case(ctx, *args)``."""

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def _call(self, use_case: UseCase, *args: Any, **kwargs: Any) -> R:
        raise NotImplementedError

    # Workflows and schemas

    def list_workflows(self) -> R:
        return self._call(workflows_uc.list_workflows)

    def get_workflow(self, file: str) -> R:
        return self._call(workflows_uc.get_workflow, file)

    def validate_workflow(self, document: Any) -> R:
        return self._call(workflows_uc.validate_workflow, document)

    def save_workflow(self, file: str, document: Union[str, Mapping[str, Any]]) -> R:
        return self._call(_save_workflow, file, document)

    def list_schemas(self) -> R:
        return self._call(workflows_uc.list_schemas)

    def get_schema(self, name: str) -> R:
        return self._call(workflows_uc.get_schema, name)

    def asset_history(self, kind: str, path: str) -> R:
        return self._call(workflows_uc.asset_history, kind, path)

    # Runs and builds

    def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> R:
        return self._call(runs_uc.list_runs, workflow_id, status, limit)

    def get_run(self, run_id: str) -> R:
        return self._call(runs_uc.get_run, run_id)

    def get_node_run(self, run_id: str, node_run_id: str) -> R:
        return self._call(runs_uc.get_node_run, run_id, node_run_id)

    def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> R:
        return self._call(_start_run, file, workflow_input, dry_run)

    def start_build(self, task: Record, dry_run: bool = False) -> R:
        return self._call(_start_build, task, dry_run)

    def cancel_run(self, run_id: str, responder: Any) -> R:
        return self._call(runs_uc.cancel_run, run_id, responder)

    # Event log

    def events(self, after: int = 0, limit: int = events_uc.EVENTS_LIMIT) -> R:
        return self._call(events_uc.events, after, limit)

    def run_events(self, run_id: str, after: int = 0) -> R:
        return self._call(events_uc.run_events, run_id, after)

    # Analytics and recommendations

    def analytics_overview(self) -> R:
        return self._call(analytics_uc.analytics_overview)

    def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> R:
        return self._call(analytics_uc.workflow_analytics, workflow_id, run_id, last)

    def workflow_history(self, workflow_id: str, last: Optional[int] = 200) -> R:
        return self._call(analytics_uc.workflow_history, workflow_id, last)

    def node_analysis(self, workflow_id: str, node_id: str, last: Optional[int] = 200) -> R:
        return self._call(analytics_uc.node_analysis, workflow_id, node_id, last)

    def workflow_recommendations(self, workflow_id: str, last: Optional[int] = 200) -> R:
        return self._call(analytics_uc.workflow_recommendations, workflow_id, last)

    def list_recommendations(self, status: Optional[str] = None) -> R:
        return self._call(analytics_uc.list_recommendations, status)

    def acknowledge(self, workflow_id: str, responder: Any) -> R:
        return self._call(analytics_uc.acknowledge, workflow_id, responder)

    def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> R:
        return self._call(analytics_uc.dismiss, workflow_id, recommendation_id, responder, value)

    # Escalations

    def list_escalations(
        self,
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> R:
        return self._call(
            escalations_uc.list_escalations, status, run_id, claimed_by, unclaimed, limit
        )

    def get_escalation(self, escalation_id: str) -> R:
        return self._call(escalations_uc.get_escalation, escalation_id)

    def act_on_escalation(
        self,
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> R:
        return self._call(
            escalations_uc.act_on_escalation,
            escalation_id,
            verb,
            responder,
            action,
            response,
            idempotency_key,
        )

    # Schedules

    def list_schedules(self) -> R:
        return self._call(schedules_uc.list_schedules)

    def get_schedule(self, schedule_id: str) -> R:
        return self._call(schedules_uc.get_schedule, schedule_id)

    def check_schedule(self, file: str, cron: Any, timezone: Any = None) -> R:
        return self._call(schedules_uc.check_schedule, file, cron, timezone)

    def create_schedule(self, document: Any) -> R:
        return self._call(schedules_uc.create_schedule, document)

    def update_schedule(self, schedule_id: str, document: Any) -> R:
        return self._call(schedules_uc.update_schedule, schedule_id, document)

    def delete_schedule(self, schedule_id: str) -> R:
        return self._call(schedules_uc.delete_schedule, schedule_id)

    # Settings and browse

    def get_settings(self) -> R:
        return self._call(settings_uc.get_settings)

    def save_settings(self, document: Any) -> R:
        return self._call(_save_settings, document)

    def browse(self, path: Optional[str] = None, files: bool = False) -> R:
        return self._call(settings_uc.browse, path, files)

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
    ) -> R:
        return self._call(
            assets_uc.copy_assets,
            direction,
            workflows,
            schemas,
            prompts,
            dry_run=dry_run,
            author=author,
            kinds=kinds,
        )

    def copy_store(self, target: Any, dry_run: bool = False) -> R:
        return self._call(assets_uc.copy_store, target, dry_run)


class LocalClient(_LocalOperations[Record]):
    """Every Studio operation, run in this process on ``ctx`` (no server, no starlette).

    Args:
        ctx: The application context; :meth:`close` closes it
    """

    def __enter__(self) -> "LocalClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.ctx.close()

    def _call(self, use_case: UseCase, *args: Any, **kwargs: Any) -> Record:
        return use_case(self.ctx, *args, **kwargs)


class AsyncLocalClient(_LocalOperations[Awaitable[Record]]):
    """Every Studio operation as a coroutine, run in this process on ``ctx``.

    The use cases are synchronous (store and file I/O): each call runs in a
    worker thread (``anyio.to_thread``), as the REST API's routes do.

    Args:
        ctx: The application context; :meth:`close` closes it
    """

    async def __aenter__(self) -> "AsyncLocalClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await anyio.to_thread.run_sync(self.ctx.close)

    async def _call(self, use_case: UseCase, *args: Any, **kwargs: Any) -> Record:
        return await anyio.to_thread.run_sync(partial(use_case, self.ctx, *args, **kwargs))

"""``LocalClient``: the :class:`~agent_framework.interfaces.client.protocol.Client`
protocol over the use cases in-process, on an
:class:`~agent_framework.application.context.AppContext`."""

import json
from typing import Any, List, Mapping, Optional, Union

from agent_framework.application import analytics as analytics_uc
from agent_framework.application import assets as assets_uc
from agent_framework.application import escalations as escalations_uc
from agent_framework.application import runs as runs_uc
from agent_framework.application import schedules as schedules_uc
from agent_framework.application import settings as settings_uc
from agent_framework.application import workflows as workflows_uc
from agent_framework.application.context import AppContext
from agent_framework.interfaces.client.protocol import Record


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

    def list_workflows(self) -> Record:
        return workflows_uc.list_workflows(self.ctx)

    def get_workflow(self, file: str) -> Record:
        return workflows_uc.get_workflow(self.ctx, file)

    def validate_workflow(self, document: Any) -> Record:
        return workflows_uc.validate_workflow(self.ctx, document)

    def save_workflow(self, file: str, document: Union[str, Mapping[str, Any]]) -> Record:
        workflows_uc.check_save_target(self.ctx, file)  # name problems before body problems
        text = document if isinstance(document, str) else json.dumps(document, indent=2)
        return workflows_uc.save_workflow(self.ctx, file, text.encode("utf-8"))

    def list_schemas(self) -> Record:
        return workflows_uc.list_schemas(self.ctx)

    def get_schema(self, name: str) -> Record:
        return workflows_uc.get_schema(self.ctx, name)

    def asset_history(self, kind: str, path: str) -> Record:
        return workflows_uc.asset_history(self.ctx, kind, path)

    # Runs and builds

    def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Record:
        return runs_uc.list_runs(self.ctx, workflow_id, status, limit)

    def get_run(self, run_id: str) -> Record:
        return runs_uc.get_run(self.ctx, run_id)

    def get_node_run(self, run_id: str, node_run_id: str) -> Record:
        return runs_uc.get_node_run(self.ctx, run_id, node_run_id)

    def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> Record:
        return {"run_id": runs_uc.start_run(self.ctx, file, workflow_input or {}, dry_run)}

    def start_build(self, task: Record, dry_run: bool = False) -> Record:
        return {"run_id": runs_uc.start_build(self.ctx, task, dry_run)}

    def cancel_run(self, run_id: str, responder: Any) -> Record:
        return runs_uc.cancel_run(self.ctx, run_id, responder)

    # Analytics and recommendations

    def analytics_overview(self) -> Record:
        return analytics_uc.analytics_overview(self.ctx)

    def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> Record:
        return analytics_uc.workflow_analytics(self.ctx, workflow_id, run_id, last)

    def workflow_history(self, workflow_id: str, last: Optional[int] = 200) -> Record:
        return analytics_uc.workflow_history(self.ctx, workflow_id, last)

    def node_analysis(self, workflow_id: str, node_id: str, last: Optional[int] = 200) -> Record:
        return analytics_uc.node_analysis(self.ctx, workflow_id, node_id, last)

    def workflow_recommendations(self, workflow_id: str, last: Optional[int] = 200) -> Record:
        return analytics_uc.workflow_recommendations(self.ctx, workflow_id, last)

    def list_recommendations(self, status: Optional[str] = None) -> Record:
        return analytics_uc.list_recommendations(self.ctx, status)

    def acknowledge(self, workflow_id: str, responder: Any) -> Record:
        return analytics_uc.acknowledge(self.ctx, workflow_id, responder)

    def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> Record:
        return analytics_uc.dismiss(self.ctx, workflow_id, recommendation_id, responder, value)

    # Escalations

    def list_escalations(
        self,
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> Record:
        return escalations_uc.list_escalations(
            self.ctx, status, run_id, claimed_by, unclaimed, limit
        )

    def get_escalation(self, escalation_id: str) -> Record:
        return escalations_uc.get_escalation(self.ctx, escalation_id)

    def act_on_escalation(
        self,
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> Record:
        return escalations_uc.act_on_escalation(
            self.ctx, escalation_id, verb, responder, action, response, idempotency_key
        )

    # Schedules

    def list_schedules(self) -> Record:
        return schedules_uc.list_schedules(self.ctx)

    def get_schedule(self, schedule_id: str) -> Record:
        return schedules_uc.get_schedule(self.ctx, schedule_id)

    def check_schedule(self, file: str, cron: Any, timezone: Any = None) -> Record:
        return schedules_uc.check_schedule(self.ctx, file, cron, timezone)

    def create_schedule(self, document: Any) -> Record:
        return schedules_uc.create_schedule(self.ctx, document)

    def update_schedule(self, schedule_id: str, document: Any) -> Record:
        return schedules_uc.update_schedule(self.ctx, schedule_id, document)

    def delete_schedule(self, schedule_id: str) -> Record:
        return schedules_uc.delete_schedule(self.ctx, schedule_id)

    # Settings and browse

    def get_settings(self) -> Record:
        return settings_uc.get_settings(self.ctx)

    def save_settings(self, document: Any) -> Record:
        settings_uc.check_editable(self.ctx)
        return settings_uc.save_settings(self.ctx, document)

    def browse(self, path: Optional[str] = None, files: bool = False) -> Record:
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
    ) -> Record:
        return assets_uc.copy_assets(
            self.ctx, direction, workflows, schemas, prompts, dry_run=dry_run, author=author
        )

    def copy_store(self, target: Any, dry_run: bool = False) -> Record:
        return assets_uc.copy_store(self.ctx, target, dry_run)

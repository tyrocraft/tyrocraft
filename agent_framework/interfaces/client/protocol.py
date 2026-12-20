"""The ``Client`` protocol: every Studio operation, whether in-process or remote.

The CLI and the MCP server depend only on this protocol (ADR 0001, decision 2).
:class:`~agent_framework.interfaces.client.local.LocalClient` runs the use cases
of :mod:`agent_framework.application` in-process; an ``HttpClient`` calls the
Studio REST API.

Conventions every implementation follows:

- One method per use case, named as the use case function, taking its
  arguments without ``ctx``. Defaults are those of the REST API.
- Results are the use cases' Pydantic models (:mod:`agent_framework.application.models`),
  the REST API's response bodies: ``start_run`` and ``start_build`` return
  ``RunAccepted`` (``run_id``), as the API's 202. ``models.dump`` gives their JSON data.
- Failures raise :mod:`agent_framework.application.errors`
  (``ApplicationError`` subclasses) with the message, ``errors`` and
  ``details`` the API puts in its error body.
- ``close()`` releases what the client holds (store handles, connections).

:class:`Client` is synchronous; :class:`AsyncClient` has the same operations as
coroutines (declared twice, as Python can't derive one from the other) (``await client.get_run(run_id)``, ``await client.close()``), for
callers on an event loop such as the MCP server.
"""

from typing import Any, Dict, List, Mapping, Optional, Protocol, Union, runtime_checkable

from agent_framework.application import models

#: A JSON object passed to an operation (a run input, a clarified task)
Record = Dict[str, Any]


class Operations(Protocol):
    """Every Studio operation, synchronous. See the module docstring for the conventions."""

    # Workflows and schemas (application/workflows.py)

    def list_workflows(self) -> models.WorkflowList:
        """``GET /api/workflows``: the workflow catalog."""
        ...

    def get_workflow(self, file: str) -> models.WorkflowDetail:
        """``GET /api/workflows/{file}``: one workflow's description. Raises ``NotFound``."""
        ...

    def validate_workflow(self, document: Any) -> models.WorkflowDescription:
        """``POST /api/validate``: ``{"valid", "errors", ...}`` of a workflow definition."""
        ...

    def save_workflow(
        self, file: str, document: Union[str, Mapping[str, Any]]
    ) -> models.SavedWorkflow:
        """``POST /api/workflows/{file}``: save a valid workflow (JSON text kept verbatim,
        or an object). Raises ``BadRequest``, ``NotFound``, ``Invalid``, ``Conflict``."""
        ...

    def list_schemas(self) -> models.SchemaList:
        """``GET /api/schemas``: every schema, and where it's used."""
        ...

    def get_schema(self, name: str) -> models.SchemaDetail:
        """``GET /api/schemas/{name}``: one schema. Raises ``NotFound``."""
        ...

    def asset_history(self, kind: str, path: str) -> models.AssetHistory:
        """``GET /api/assets/{kind}/history/{path}``: every stored version.
        Raises ``NotFound``, ``BadRequest``."""
        ...

    # Runs and builds (application/runs.py)

    def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> models.RunList:
        """``GET /api/runs``: ``{"runs", "workflow_ids"}``, most recent first."""
        ...

    def get_run(self, run_id: str) -> models.Run:
        """``GET /api/runs/{run_id}``: a run with its nodes. Raises ``NotFound``."""
        ...

    def get_node_run(self, run_id: str, node_run_id: str) -> models.NodeRun:
        """``GET /api/runs/{run_id}/nodes/{node_run_id}``. Raises ``NotFound``."""
        ...

    def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> models.RunAccepted:
        """``POST /api/runs``: ``{"run_id"}`` of a run started in the background.
        Raises ``Unavailable``, ``NotFound``, ``Invalid``."""
        ...

    def start_build(self, task: Record, dry_run: bool = False) -> models.RunAccepted:
        """``POST /api/builds``: ``{"run_id"}`` of a build from a clarified task.
        Raises ``Unavailable``, ``Invalid``."""
        ...

    def cancel_run(self, run_id: str, responder: Any) -> models.RunCancelled:
        """``POST /api/runs/{run_id}/cancel``. Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        ...

    # Event log (application/events.py)

    def events(self, after: int = 0, limit: int = 100) -> models.EventPage:
        """``GET /api/event-log``: every run's events after ``after``, oldest first, at
        most ``limit``: ``{"events", "next_after"}`` (the next page's ``after``)."""
        ...

    def run_events(self, run_id: str, after: int = 0) -> models.RunEventPage:
        """``GET /api/runs/{run_id}/event-log``: the run's events after ``after``:
        ``{"run_id", "events", "next_after", "finished"}``. Raises ``NotFound``."""
        ...

    # Analytics and recommendations (application/analytics.py)

    def analytics_overview(self) -> models.AnalyticsOverview:
        """``GET /api/analytics/workflows``: every workflow with runs and its KPIs."""
        ...

    def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> models.WorkflowAnalytics:
        """``GET /api/analytics/workflows/{id}``: KPIs (``last``: the settings' window)."""
        ...

    def workflow_history(
        self, workflow_id: str, last: Optional[int] = 200
    ) -> models.WorkflowHistory:
        """``GET .../{id}/history``: KPIs over a rolling window (``last`` None: all runs)."""
        ...

    def node_analysis(
        self, workflow_id: str, node_id: str, last: Optional[int] = 200
    ) -> models.NodeAnalysis:
        """``GET .../{id}/nodes/{node_id}``: a node's executions by segment, top errors."""
        ...

    def workflow_recommendations(
        self, workflow_id: str, last: Optional[int] = 200
    ) -> models.WorkflowRecommendations:
        """``GET .../{id}/recommendations``: recommendations without the dismissed ones."""
        ...

    def list_recommendations(self, status: Optional[str] = None) -> models.RecommendationList:
        """``GET /api/recommendations``: Inbox items (``status``: comma-separated)."""
        ...

    def acknowledge(self, workflow_id: str, responder: Any) -> models.RecommendationItem:
        """``POST /api/recommendations/{id}/acknowledge``. Raises ``Invalid``, ``NotFound``."""
        ...

    def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> models.RecommendationItem:
        """``POST /api/recommendations/{id}/dismiss``. Raises ``Invalid``, ``NotFound``."""
        ...

    # Escalations (application/escalations.py)

    def list_escalations(
        self,
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> models.EscalationList:
        """``GET /api/escalations``: ``{"escalations", "open_count"}``."""
        ...

    def get_escalation(self, escalation_id: str) -> models.EscalationDetail:
        """``GET /api/escalations/{id}``: with events, run and graph. Raises ``NotFound``."""
        ...

    def act_on_escalation(
        self,
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> models.Escalation:
        """``POST /api/escalations/{id}/{verb}``: claim, release or resolve.
        Raises ``NotFound``, ``Invalid``, ``Conflict``."""
        ...

    # Schedules (application/schedules.py)

    def list_schedules(self) -> models.ScheduleList:
        """``GET /api/schedules``: every schedule and the default time zone."""
        ...

    def get_schedule(self, schedule_id: str) -> models.Schedule:
        """``GET /api/schedules/{id}``. Raises ``NotFound``."""
        ...

    def check_schedule(self, file: str, cron: Any, timezone: Any = None) -> models.ScheduleCheck:
        """``GET /api/schedules/check``: the interval check, for a form's hint."""
        ...

    def create_schedule(self, document: Any) -> models.SavedSchedule:
        """``POST /api/schedules``. Raises ``BadRequest``, ``Invalid``."""
        ...

    def update_schedule(self, schedule_id: str, document: Any) -> models.SavedSchedule:
        """``PUT /api/schedules/{id}``. Raises ``BadRequest``, ``NotFound``, ``Invalid``."""
        ...

    def delete_schedule(self, schedule_id: str) -> models.Deleted:
        """``DELETE /api/schedules/{id}``. Raises ``NotFound``."""
        ...

    # Settings and browse (application/settings.py)

    def get_settings(self) -> models.SettingsView:
        """``GET /api/settings``: the settings, where they come from, their problems."""
        ...

    def save_settings(self, document: Any) -> models.SettingsView:
        """``PUT /api/settings``: check, write and apply the whole settings object.
        Raises ``Conflict`` (no settings file), ``Invalid`` (per-field ``errors``)."""
        ...

    def browse(self, path: Optional[str] = None, files: bool = False) -> models.Browse:
        """``GET /api/browse``: folder (and file) names. Raises ``NotFound``, ``Forbidden``."""
        ...

    # Copy assets and stores (application/assets.py)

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
        """``POST /api/assets/copy``: ``export`` or ``import`` the latest assets
        (only ``kinds``: ``workflow``, ``schema``, ``prompt``; default all).
        Raises ``BadRequest``, ``Invalid``."""
        ...

    def copy_store(self, target: Any, dry_run: bool = False) -> models.StoreCopied:
        """``POST /api/store/copy``: copy everything to an empty or new store.
        Raises ``BadRequest``, ``Invalid``."""
        ...


class AsyncOperations(Protocol):
    """The :class:`Operations` as coroutines (``tests/test_client_local.py`` keeps them alike)."""

    # Workflows and schemas (application/workflows.py)

    async def list_workflows(self) -> models.WorkflowList: ...

    async def get_workflow(self, file: str) -> models.WorkflowDetail: ...

    async def validate_workflow(self, document: Any) -> models.WorkflowDescription: ...

    async def save_workflow(
        self, file: str, document: Union[str, Mapping[str, Any]]
    ) -> models.SavedWorkflow: ...

    async def list_schemas(self) -> models.SchemaList: ...

    async def get_schema(self, name: str) -> models.SchemaDetail: ...

    async def asset_history(self, kind: str, path: str) -> models.AssetHistory: ...

    # Runs and builds (application/runs.py)

    async def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> models.RunList: ...

    async def get_run(self, run_id: str) -> models.Run: ...

    async def get_node_run(self, run_id: str, node_run_id: str) -> models.NodeRun: ...

    async def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> models.RunAccepted: ...

    async def start_build(self, task: Record, dry_run: bool = False) -> models.RunAccepted: ...

    async def cancel_run(self, run_id: str, responder: Any) -> models.RunCancelled: ...

    # Event log (application/events.py)

    async def events(self, after: int = 0, limit: int = 100) -> models.EventPage: ...

    async def run_events(self, run_id: str, after: int = 0) -> models.RunEventPage: ...

    # Analytics and recommendations (application/analytics.py)

    async def analytics_overview(self) -> models.AnalyticsOverview: ...

    async def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> models.WorkflowAnalytics: ...

    async def workflow_history(
        self, workflow_id: str, last: Optional[int] = 200
    ) -> models.WorkflowHistory: ...

    async def node_analysis(
        self, workflow_id: str, node_id: str, last: Optional[int] = 200
    ) -> models.NodeAnalysis: ...

    async def workflow_recommendations(
        self, workflow_id: str, last: Optional[int] = 200
    ) -> models.WorkflowRecommendations: ...

    async def list_recommendations(
        self, status: Optional[str] = None
    ) -> models.RecommendationList: ...

    async def acknowledge(self, workflow_id: str, responder: Any) -> models.RecommendationItem: ...

    async def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> models.RecommendationItem: ...

    # Escalations (application/escalations.py)

    async def list_escalations(
        self,
        status: Optional[List[str]] = None,
        run_id: Optional[str] = None,
        claimed_by: Optional[str] = None,
        unclaimed: bool = False,
        limit: Optional[int] = None,
    ) -> models.EscalationList: ...

    async def get_escalation(self, escalation_id: str) -> models.EscalationDetail: ...

    async def act_on_escalation(
        self,
        escalation_id: str,
        verb: str,
        responder: str = "",
        action: str = "",
        response: Any = None,
        idempotency_key: Optional[str] = None,
    ) -> models.Escalation: ...

    # Schedules (application/schedules.py)

    async def list_schedules(self) -> models.ScheduleList: ...

    async def get_schedule(self, schedule_id: str) -> models.Schedule: ...

    async def check_schedule(
        self, file: str, cron: Any, timezone: Any = None
    ) -> models.ScheduleCheck: ...

    async def create_schedule(self, document: Any) -> models.SavedSchedule: ...

    async def update_schedule(self, schedule_id: str, document: Any) -> models.SavedSchedule: ...

    async def delete_schedule(self, schedule_id: str) -> models.Deleted: ...

    # Settings and browse (application/settings.py)

    async def get_settings(self) -> models.SettingsView: ...

    async def save_settings(self, document: Any) -> models.SettingsView: ...

    async def browse(self, path: Optional[str] = None, files: bool = False) -> models.Browse: ...

    # Copy assets and stores (application/assets.py)

    async def copy_assets(
        self,
        direction: Any,
        workflows: Any = None,
        schemas: Any = None,
        prompts: Any = None,
        dry_run: bool = False,
        author: Optional[str] = None,
        kinds: Optional[List[str]] = None,
    ) -> models.AssetsCopied: ...

    async def copy_store(self, target: Any, dry_run: bool = False) -> models.StoreCopied: ...


@runtime_checkable
class Client(Operations, Protocol):
    """Every Studio operation, synchronous."""

    def close(self) -> None:
        """Release what the client holds."""
        ...


@runtime_checkable
class AsyncClient(AsyncOperations, Protocol):
    """Every Studio operation, as a coroutine."""

    async def close(self) -> None:
        """Release what the client holds."""
        ...

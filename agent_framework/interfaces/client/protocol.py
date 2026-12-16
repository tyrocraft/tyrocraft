"""The ``Client`` protocol: every Studio operation, whether in-process or remote.

The CLI and the MCP server depend only on this protocol (ADR 0001, decision 2).
:class:`~agent_framework.interfaces.client.local.LocalClient` runs the use cases
of :mod:`agent_framework.application` in-process; an ``HttpClient`` calls the
Studio REST API.

Conventions every implementation follows:

- One method per use case, named as the use case function, taking its
  arguments without ``ctx``. Defaults are those of the REST API.
- Results are the REST API response bodies (plain JSON data), unchanged:
  ``start_run`` and ``start_build`` return ``{"run_id"}``, as the API's 202.
- Failures raise :mod:`agent_framework.application.errors`
  (``ApplicationError`` subclasses) with the message, ``errors`` and
  ``details`` the API puts in its error body.
- ``close()`` releases what the client holds (store handles, connections).
"""

from typing import Any, Dict, List, Mapping, Optional, Protocol, Union, runtime_checkable

Record = Dict[str, Any]


@runtime_checkable
class Client(Protocol):
    """Every Studio operation; see the module docstring for the conventions."""

    # Workflows and schemas (application/workflows.py)

    def list_workflows(self) -> Record:
        """``GET /api/workflows``: the workflow catalog."""
        ...

    def get_workflow(self, file: str) -> Record:
        """``GET /api/workflows/{file}``: one workflow's description. Raises ``NotFound``."""
        ...

    def validate_workflow(self, document: Any) -> Record:
        """``POST /api/validate``: ``{"valid", "errors", ...}`` of a workflow definition."""
        ...

    def save_workflow(self, file: str, document: Union[str, Mapping[str, Any]]) -> Record:
        """``POST /api/workflows/{file}``: save a valid workflow (JSON text kept verbatim,
        or an object). Raises ``BadRequest``, ``NotFound``, ``Invalid``, ``Conflict``."""
        ...

    def list_schemas(self) -> Record:
        """``GET /api/schemas``: every schema, and where it's used."""
        ...

    def get_schema(self, name: str) -> Record:
        """``GET /api/schemas/{name}``: one schema. Raises ``NotFound``."""
        ...

    def asset_history(self, kind: str, path: str) -> Record:
        """``GET /api/assets/{kind}/history/{path}``: every stored version.
        Raises ``NotFound``, ``BadRequest``."""
        ...

    # Runs and builds (application/runs.py)

    def list_runs(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Record:
        """``GET /api/runs``: ``{"runs", "workflow_ids"}``, most recent first."""
        ...

    def get_run(self, run_id: str) -> Record:
        """``GET /api/runs/{run_id}``: a run with its nodes. Raises ``NotFound``."""
        ...

    def get_node_run(self, run_id: str, node_run_id: str) -> Record:
        """``GET /api/runs/{run_id}/nodes/{node_run_id}``. Raises ``NotFound``."""
        ...

    def start_run(
        self, file: str, workflow_input: Optional[Record] = None, dry_run: bool = False
    ) -> Record:
        """``POST /api/runs``: ``{"run_id"}`` of a run started in the background.
        Raises ``Unavailable``, ``NotFound``, ``Invalid``."""
        ...

    def start_build(self, task: Record, dry_run: bool = False) -> Record:
        """``POST /api/builds``: ``{"run_id"}`` of a build from a clarified task.
        Raises ``Unavailable``, ``Invalid``."""
        ...

    def cancel_run(self, run_id: str, responder: Any) -> Record:
        """``POST /api/runs/{run_id}/cancel``. Raises ``NotFound``, ``Conflict``, ``Invalid``."""
        ...

    # Analytics and recommendations (application/analytics.py)

    def analytics_overview(self) -> Record:
        """``GET /api/analytics/workflows``: every workflow with runs and its KPIs."""
        ...

    def workflow_analytics(
        self, workflow_id: str, run_id: Optional[str] = None, last: Optional[int] = None
    ) -> Record:
        """``GET /api/analytics/workflows/{id}``: KPIs (``last``: the settings' window)."""
        ...

    def workflow_history(self, workflow_id: str, last: Optional[int] = 200) -> Record:
        """``GET .../{id}/history``: KPIs over a rolling window (``last`` None: all runs)."""
        ...

    def node_analysis(self, workflow_id: str, node_id: str, last: Optional[int] = 200) -> Record:
        """``GET .../{id}/nodes/{node_id}``: a node's executions by segment, top errors."""
        ...

    def workflow_recommendations(self, workflow_id: str, last: Optional[int] = 200) -> Record:
        """``GET .../{id}/recommendations``: recommendations without the dismissed ones."""
        ...

    def list_recommendations(self, status: Optional[str] = None) -> Record:
        """``GET /api/recommendations``: Inbox items (``status``: comma-separated)."""
        ...

    def acknowledge(self, workflow_id: str, responder: Any) -> Record:
        """``POST /api/recommendations/{id}/acknowledge``. Raises ``Invalid``, ``NotFound``."""
        ...

    def dismiss(
        self,
        workflow_id: str,
        recommendation_id: str,
        responder: Any,
        value: Optional[float] = None,
    ) -> Record:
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
    ) -> Record:
        """``GET /api/escalations``: ``{"escalations", "open_count"}``."""
        ...

    def get_escalation(self, escalation_id: str) -> Record:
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
    ) -> Record:
        """``POST /api/escalations/{id}/{verb}``: claim, release or resolve.
        Raises ``NotFound``, ``Invalid``, ``Conflict``."""
        ...

    # Schedules (application/schedules.py)

    def list_schedules(self) -> Record:
        """``GET /api/schedules``: every schedule and the default time zone."""
        ...

    def get_schedule(self, schedule_id: str) -> Record:
        """``GET /api/schedules/{id}``. Raises ``NotFound``."""
        ...

    def check_schedule(self, file: str, cron: Any, timezone: Any = None) -> Record:
        """``GET /api/schedules/check``: the interval check, for a form's hint."""
        ...

    def create_schedule(self, document: Any) -> Record:
        """``POST /api/schedules``. Raises ``BadRequest``, ``Invalid``."""
        ...

    def update_schedule(self, schedule_id: str, document: Any) -> Record:
        """``PUT /api/schedules/{id}``. Raises ``BadRequest``, ``NotFound``, ``Invalid``."""
        ...

    def delete_schedule(self, schedule_id: str) -> Record:
        """``DELETE /api/schedules/{id}``. Raises ``NotFound``."""
        ...

    # Settings and browse (application/settings.py)

    def get_settings(self) -> Record:
        """``GET /api/settings``: the settings, where they come from, their problems."""
        ...

    def save_settings(self, document: Any) -> Record:
        """``PUT /api/settings``: check, write and apply the whole settings object.
        Raises ``Conflict`` (no settings file), ``Invalid`` (per-field ``errors``)."""
        ...

    def browse(self, path: Optional[str] = None, files: bool = False) -> Record:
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
    ) -> Record:
        """``POST /api/assets/copy``: ``export`` or ``import`` the latest assets.
        Raises ``BadRequest``, ``Invalid``."""
        ...

    def copy_store(self, target: Any, dry_run: bool = False) -> Record:
        """``POST /api/store/copy``: copy everything to an empty or new store.
        Raises ``BadRequest``, ``Invalid``."""
        ...

    def close(self) -> None:
        """Release what the client holds."""
        ...

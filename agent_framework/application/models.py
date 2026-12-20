"""Pydantic models of the request and response bodies of the use cases.

They are the REST API's contract (``interfaces/api``) and its OpenAPI
description. Request bodies the API checked by hand before (``start_run``,
``start_build``) are validated with them (strict: no coercion, as before);
the others describe the body and the use case still checks it, so the error
messages stay the same.

The response models describe the use cases' dicts in the OpenAPI description
(``interfaces/api/base.returns``); the API still sends the dicts as they are, so
the bodies stay byte-identical (key order, ``None`` values, extra keys). Store
records (runs, nodes, escalations, schedules, events) allow extra keys; keys
that are not always present are optional. ``tests/test_api_models.py`` checks
real responses against them.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

#: A JSON object without a fixed shape (a workflow definition, a JSON Schema, ...)
Object = Dict[str, Any]

__all__ = [
    "AcknowledgeRequest",
    "AnalyticsOverview",
    "AssetHistory",
    "AssetsCopied",
    "Browse",
    "CancelRequest",
    "CopyAssetsRequest",
    "CopyStoreRequest",
    "Deleted",
    "DismissRequest",
    "Escalation",
    "EscalationActionRequest",
    "EscalationDetail",
    "EscalationList",
    "Event",
    "EventPage",
    "NodeAnalysis",
    "NodeRun",
    "RecommendationItem",
    "RecommendationList",
    "Run",
    "RunAccepted",
    "RunCancelled",
    "RunEventPage",
    "RunList",
    "RunSummary",
    "SavedSchedule",
    "SavedWorkflow",
    "Schedule",
    "ScheduleCheck",
    "ScheduleList",
    "ScheduleRequest",
    "SchemaDetail",
    "SchemaList",
    "SettingsView",
    "StartBuildRequest",
    "StartRunRequest",
    "StoreCopied",
    "WorkflowAnalytics",
    "WorkflowDescription",
    "WorkflowDetail",
    "WorkflowHistory",
    "WorkflowList",
    "WorkflowRecommendations",
]


class StartRunRequest(BaseModel):
    """``POST /api/runs``: run a listed workflow file."""

    model_config = ConfigDict(strict=True)

    file: str = Field(description="A listed workflow file (yours or prebuilt:<file>)")
    input: Dict[str, Any] = Field(default_factory=dict, description="The workflow input")
    dry_run: bool = Field(False, description="Answer task nodes with minimal valid output")


class StartBuildRequest(BaseModel):
    """``POST /api/builds``: build a workflow from a clarified task."""

    model_config = ConfigDict(strict=True)

    task: Dict[str, Any] = Field(description="Task clarifier output")
    dry_run: bool = False


class RunAccepted(BaseModel):
    """The 202 answer to a started run or build."""

    run_id: str


class CancelRequest(BaseModel):
    """``POST /api/runs/{run_id}/cancel``."""

    responder: Optional[str] = Field(None, description="Who cancels (required)")


class AcknowledgeRequest(BaseModel):
    """``POST /api/recommendations/{workflow_id}/acknowledge``."""

    responder: Optional[str] = None


class DismissRequest(BaseModel):
    """``POST /api/recommendations/{workflow_id}/dismiss``."""

    responder: Optional[str] = None
    id: str = Field(description="The recommendation ID")
    value: Optional[float] = Field(None, description="The evidence value it was dismissed at")


class EscalationActionRequest(BaseModel):
    """``POST /api/escalations/{id}/claim|release|resolve``."""

    responder: str = ""
    action: str = Field("", description="The resolving action (resolve)")
    response: Any = Field(None, description="The response the action's schema asks for")
    idempotency_key: Optional[str] = None


class ScheduleRequest(BaseModel):
    """``POST /api/schedules`` (``workflow_file`` and ``cron`` required) and ``PUT`` (any field)."""

    workflow_file: Optional[str] = None
    cron: Optional[str] = None
    timezone: Optional[str] = None
    input: Optional[Dict[str, Any]] = None
    overlap: Optional[str] = Field(None, description="skip or allow")
    enabled: Optional[bool] = None


class CopyAssetsRequest(BaseModel):
    """``POST /api/assets/copy``: copy the latest assets between the store and folders."""

    direction: Optional[str] = Field(None, description="export or import")
    workflows: Optional[str] = None
    schemas: Optional[str] = None
    prompts: Optional[str] = None
    dry_run: bool = False
    author: Optional[str] = None
    kinds: Optional[List[str]] = Field(None, description="workflow, schema, prompt; default all")


class CopyStoreRequest(BaseModel):
    """``POST /api/store/copy``: copy the status store to an empty or new store."""

    target: Optional[str] = None
    dry_run: bool = False


# --- Responses -------------------------------------------------------------


class Record(BaseModel):
    """A store record: the listed keys and any others the record holds."""

    model_config = ConfigDict(extra="allow")


class RunSummary(Record):
    """A run record (without its nodes)."""

    run_id: str
    workflow_id: str
    workflow_name: Optional[str] = None
    version: Optional[str] = None
    status: str = Field(description="queued, running, suspended, succeeded, failed, ...")
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_ms: Optional[float] = None
    error: Optional[str] = None


class RunList(BaseModel):
    """``GET /api/runs``."""

    runs: List[RunSummary]
    workflow_ids: List[str] = Field(description="The workflow IDs of all runs (for filters)")


class Run(RunSummary):
    """``GET /api/runs/{run_id}``: a run with everything the run page shows."""

    nodes: List[Object]
    tool_calls: List[Object]
    logs: List[Object]
    payloads: List[Object] = Field(description="The run's own payloads (a node's: on the node)")
    escalations: List[Object]
    build: Optional[Object] = Field(description="The build record of a build run")
    analytics: Object
    workflow_file: Optional[str] = Field(description="None when not in the catalog")
    diagram: Optional[str]
    graph: Optional[Object]


class NodeRun(Record):
    """``GET /api/runs/{run_id}/nodes/{node_run_id}``: one node execution."""

    node_run_id: str
    run_id: str
    node_id: str
    status: str
    payloads: List[Object]
    tool_call_records: List[Object]
    lessons: Optional[Object] = Field(description="used, learned and attempts, if any")


class RunCancelled(BaseModel):
    """``POST /api/runs/{run_id}/cancel`` (202)."""

    run_id: str
    escalations_cancelled: int


class WorkflowSummary(Record):
    """A listed workflow file."""

    file: str
    workflow_id: Optional[str] = None
    workflow_name: Optional[str] = None
    version: Optional[str] = None
    prebuilt: bool = False
    revision: Optional[int] = None
    valid: bool
    error_count: int = 0
    node_count: int = 0


class WorkflowList(BaseModel):
    """``GET /api/workflows``."""

    directory: Optional[str] = Field(description="The workflows folder (None: stored assets)")
    store: bool = Field(description="Workflows come from the store's assets")
    workflows: List[WorkflowSummary]


class WorkflowDescription(BaseModel):
    """``POST /api/validate``: a definition with its validation, graph, plan and prompts."""

    definition: Optional[Object] = Field(description="None when not a JSON object")
    valid: bool
    errors: List[str]
    unchecked_references: List[Object]
    schemas: List[Object] = Field(description="The schemas it references (name, where)")
    diagram: Optional[str]
    graph: Optional[Object]
    plan: Optional[Object] = Field(description="The execution plan of a valid definition")
    prompts: Dict[str, Any]


class WorkflowDetail(WorkflowDescription):
    """``GET /api/workflows/{file}``: a listed file described, with how to run it."""

    file: str
    prebuilt: bool
    revision: Optional[int]
    input_schema: Optional[Object]
    output_schema: Optional[Object]
    run: Object = Field(description="available, model and an example input")


class SavedWorkflow(WorkflowDescription):
    """``POST /api/workflows/{file}`` (201): the saved file described."""

    file: str
    revision: Optional[int] = Field(None, description="The stored revision (store assets)")


class SchemaList(BaseModel):
    """``GET /api/schemas``."""

    directories: List[Object]
    schemas: List[Object]


class SchemaDetail(BaseModel):
    """``GET /api/schemas/{name}``."""

    name: str
    source: str
    path: str
    shadows: bool
    title: Optional[str]
    description: Optional[str]
    error: Optional[str]
    raw: Optional[Object]
    resolved: Optional[Object]
    used_by: List[Object]


class AssetHistory(BaseModel):
    """``GET /api/assets/{kind}/history/{path}``: the stored revisions of an asset."""

    kind: str
    path: str
    versions: List[Object]


class Escalation(Record):
    """An escalation record (``POST /api/escalations/{id}/claim|release|resolve``)."""

    escalation_id: str
    kind: str
    status: str
    run_id: str
    node_id: Optional[str] = None
    actions: List[Object]
    resolution: Optional[Object] = None


class EscalationList(BaseModel):
    """``GET /api/escalations``."""

    escalations: List[Escalation]
    open_count: int


class EscalationDetail(Escalation):
    """``GET /api/escalations/{id}``: with its events, run and workflow graph."""

    events: List[Object]
    run: Optional[Object] = Field(description="The run without its nodes")
    workflow_file: Optional[str]
    graph: Optional[Object]
    diagram: Optional[str]


class ScheduleCheck(BaseModel):
    """``GET /api/schedules/check``: whether a cron runs more often than the workflow takes."""

    interval_seconds: Optional[float]
    p95_seconds: Optional[float] = Field(description="The workflow's p95 duration, if known")
    too_often: bool


class Schedule(Record):
    """``GET /api/schedules/{id}``: a schedule record."""

    schedule_id: str
    workflow_file: str
    workflow_id: Optional[str] = None
    cron: str
    timezone: str
    input: Object
    overlap: str
    enabled: bool
    next_run_at: Optional[str] = None
    last_run_at: Optional[str] = None
    last_run_id: Optional[str] = None
    last_outcome: Optional[str] = None
    last_error: Optional[str] = None


class SavedSchedule(Schedule):
    """``POST /api/schedules`` (201), ``PUT /api/schedules/{id}``: with its check."""

    check: ScheduleCheck


class ScheduleList(BaseModel):
    """``GET /api/schedules``."""

    schedules: List[Schedule]
    timezone: str = Field(description="The local time zone")


class Deleted(BaseModel):
    """``DELETE /api/schedules/{id}``."""

    deleted: bool


class SettingsView(BaseModel):
    """``GET|PUT /api/settings``: the settings file, its values and their problems."""

    file: str
    editable: bool
    root: str
    store: str
    store_after_restart: str
    settings: Object
    overridden: List[str]
    problems: Dict[str, Any]
    api_key_set: bool


class Browse(BaseModel):
    """``GET /api/browse``: a folder's subfolders (and files)."""

    path: str
    relative: str
    parent: Optional[str]
    home: str
    folders: List[str]
    files: List[str]


class AssetsCopied(BaseModel):
    """``POST /api/assets/copy``."""

    direction: str
    dry_run: bool
    copied: Dict[str, Any]
    replaced: List[Any]
    folders: Dict[str, List[str]]
    store: str


class StoreCopied(BaseModel):
    """``POST /api/store/copy``."""

    dry_run: bool
    copied: Dict[str, int]
    source: str
    target: str


class AnalyticsOverview(BaseModel):
    """``GET /api/analytics/workflows``: one row per workflow."""

    workflows: List[Object]


class WorkflowAnalytics(BaseModel):
    """``GET /api/analytics/workflows/{workflow_id}``."""

    workflow_id: str
    workflow_name: Optional[str]
    last_run_at: Optional[str]
    last: Optional[int]
    runs: int
    abandoned: int
    versions: List[Object]
    workflow: Object
    nodes: Dict[str, Any]
    run: Optional[Object] = Field(description="One run's marks (with ?run_id=)")


class WorkflowHistory(BaseModel):
    """``GET /api/analytics/workflows/{workflow_id}/history``."""

    workflow_id: str
    workflow_name: Optional[str]
    last: Optional[int]
    runs: int
    window: int
    versions: List[Object]
    workflow: List[Object]
    nodes: List[Object]


class NodeAnalysis(BaseModel):
    """``GET /api/analytics/workflows/{workflow_id}/nodes/{node_id}``."""

    workflow_id: str
    node_id: str
    last: Optional[int]
    runs: int
    executions: int
    segments: Object
    errors: List[Any]


class RecommendationItem(Record):
    """A recommendations Inbox item
    (``POST /api/recommendations/{workflow_id}/acknowledge|dismiss``)."""

    workflow_id: str
    status: str
    recommendations: List[Object]
    dismissed: Dict[str, Any]
    acknowledged_ids: List[str]


class RecommendationList(BaseModel):
    """``GET /api/recommendations``."""

    items: List[RecommendationItem]
    open_count: int


class WorkflowRecommendations(BaseModel):
    """``GET /api/analytics/workflows/{workflow_id}/recommendations``."""

    workflow_id: str
    last: Optional[int]
    recommendations: List[Object]
    dismissed: int = Field(description="How many are hidden as dismissed")
    item: Optional[RecommendationItem]


class Event(Record):
    """An event-log entry; ``kind`` run, node, escalation or build add their fields."""

    seq: int
    kind: str
    run_id: Optional[str]
    status: Optional[str]
    at: str


class EventPage(BaseModel):
    """``GET /api/event-log``."""

    events: List[Event]
    next_after: int = Field(description="The cursor for the next page")


class RunEventPage(EventPage):
    """``GET /api/runs/{run_id}/event-log``."""

    run_id: str
    finished: bool = Field(description="The run had finished before these events were read")

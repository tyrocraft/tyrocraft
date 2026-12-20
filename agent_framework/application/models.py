"""Pydantic models of the use cases' requests and results (ADR 0001, decision 1).

Use cases return these models, nested items included; the clients return the
same models (``HttpClient`` parses the API's bodies into them) and the REST API
validates its responses against them (``response_model``), so they are its
OpenAPI contract. Request bodies the API checked by hand before (``start_run``,
``start_build``) are validated with them (strict: no coercion, as before); the
others describe the body and the use case still checks it, so the error
messages stay the same.

Bodies stay as they were: a model remembers the keys it was built from and
their order, and :func:`dump` (also the API's ``response_model_exclude_unset``)
gives back only those. Store records (runs, nodes, escalations, schedules,
events) allow extra keys; keys that are not always present are optional.
Numbers that may be whole are :data:`Number`, so ``1`` doesn't become ``1.0``.
``tests/test_api_models.py`` checks real responses against them.
"""

from typing import Any, Dict, List, Optional, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SerializerFunctionWrapHandler,
    ValidatorFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from .project_settings import StudioSettings

#: A JSON object without a fixed shape (a JSON Schema, a node's output, ...)
Object = Dict[str, Any]
#: A JSON number: whole numbers stay ``int``
Number = Union[int, float]


class Model(BaseModel):
    """A model that serializes its keys in the order it was built with."""

    _keys: Optional[List[str]] = PrivateAttr(None)

    @model_validator(mode="wrap")
    @classmethod
    def _remember_keys(cls, data: Any, handler: ValidatorFunctionWrapHandler) -> Any:
        model = handler(data)
        if isinstance(data, dict) and isinstance(model, Model):
            model._keys = list(data)
        return model

    # No return annotation: it would replace the model's JSON Schema
    @model_serializer(mode="wrap")
    def _in_order(self, handler: SerializerFunctionWrapHandler):  # type: ignore[no-untyped-def]
        data = handler(self)
        if not self._keys or not isinstance(data, dict):
            return data
        order = {key: i for i, key in enumerate(self._keys)}
        return dict(sorted(data.items(), key=lambda item: order.get(item[0], len(order))))


def dump(model: BaseModel) -> Dict[str, Any]:
    """``model`` as JSON data: the keys it was built with, in their order."""
    return model.model_dump(mode="json", exclude_unset=True)


__all__ = [
    "AcknowledgeRequest",
    "AnalyticsOverview",
    "AssetHistory",
    "AssetRef",
    "AssetVersion",
    "AssetsCopied",
    "Browse",
    "BuildRecord",
    "CancelRequest",
    "Comparison",
    "CopyAssetsRequest",
    "CopyStoreRequest",
    "Deleted",
    "DismissRequest",
    "ErrorGroup",
    "Escalation",
    "EscalationAction",
    "EscalationActionRequest",
    "EscalationDetail",
    "EscalationEvent",
    "EscalationList",
    "Event",
    "EventPage",
    "Graph",
    "GraphEdge",
    "GraphNode",
    "HistoryPoint",
    "Lessons",
    "LogRecord",
    "Model",
    "NodeAnalysis",
    "NodeHistory",
    "NodeKpis",
    "NodeRun",
    "Number",
    "Object",
    "OverviewRow",
    "Payload",
    "Plan",
    "Recommendation",
    "RecommendationItem",
    "RecommendationList",
    "Record",
    "Reference",
    "Resolution",
    "Run",
    "RunAccepted",
    "RunCancelled",
    "RunEventPage",
    "RunForm",
    "RunList",
    "RunMarks",
    "RunNode",
    "RunSummary",
    "SavedSchedule",
    "SavedWorkflow",
    "Schedule",
    "ScheduleCheck",
    "ScheduleList",
    "ScheduleRequest",
    "SchemaDetail",
    "SchemaDirectory",
    "SchemaList",
    "SchemaSummary",
    "SchemaUse",
    "Segment",
    "SegmentAnalysis",
    "SettingsView",
    "Spread",
    "StartBuildRequest",
    "StartRunRequest",
    "StoreCopied",
    "ToolCall",
    "Trend",
    "VersionStart",
    "WorkflowAnalytics",
    "WorkflowDescription",
    "WorkflowDetail",
    "WorkflowHistory",
    "WorkflowKpis",
    "WorkflowList",
    "WorkflowRecommendations",
    "WorkflowSummary",
    "dump",
]


class StartRunRequest(Model):
    """``POST /api/runs``: run a listed workflow file."""

    model_config = ConfigDict(strict=True)

    file: str = Field(description="A listed workflow file (yours or prebuilt:<file>)")
    input: Dict[str, Any] = Field(default_factory=dict, description="The workflow input")
    dry_run: bool = Field(False, description="Answer task nodes with minimal valid output")


class StartBuildRequest(Model):
    """``POST /api/builds``: build a workflow from a clarified task."""

    model_config = ConfigDict(strict=True)

    task: Dict[str, Any] = Field(description="Task clarifier output")
    dry_run: bool = False


class RunAccepted(Model):
    """The 202 answer to a started run or build."""

    run_id: str


class CancelRequest(Model):
    """``POST /api/runs/{run_id}/cancel``."""

    responder: Optional[str] = Field(None, description="Who cancels (required)")


class AcknowledgeRequest(Model):
    """``POST /api/recommendations/{workflow_id}/acknowledge``."""

    responder: Optional[str] = None


class DismissRequest(Model):
    """``POST /api/recommendations/{workflow_id}/dismiss``."""

    responder: Optional[str] = None
    id: str = Field(description="The recommendation ID")
    value: Optional[float] = Field(None, description="The evidence value it was dismissed at")


class EscalationActionRequest(Model):
    """``POST /api/escalations/{id}/claim|release|resolve``."""

    responder: str = ""
    action: str = Field("", description="The resolving action (resolve)")
    response: Any = Field(None, description="The response the action's schema asks for")
    idempotency_key: Optional[str] = None


class ScheduleRequest(Model):
    """``POST /api/schedules`` (``workflow_file`` and ``cron`` required) and ``PUT`` (any field)."""

    workflow_file: Optional[str] = None
    cron: Optional[str] = None
    timezone: Optional[str] = None
    input: Optional[Dict[str, Any]] = None
    overlap: Optional[str] = Field(None, description="skip or allow")
    enabled: Optional[bool] = None


class CopyAssetsRequest(Model):
    """``POST /api/assets/copy``: copy the latest assets between the store and folders."""

    direction: Optional[str] = Field(None, description="export or import")
    workflows: Optional[str] = None
    schemas: Optional[str] = None
    prompts: Optional[str] = None
    dry_run: bool = False
    author: Optional[str] = None
    kinds: Optional[List[str]] = Field(None, description="workflow, schema, prompt; default all")


class CopyStoreRequest(Model):
    """``POST /api/store/copy``: copy the status store to an empty or new store."""

    target: Optional[str] = None
    dry_run: bool = False


# --- Responses -------------------------------------------------------------
#
# Workflow definitions, JSON Schemas, run inputs and node outputs stay ``Object``:
# they are documents with JSON Schemas of their own, not records of the framework.


class Record(Model):
    """A store record: the listed keys and any others the record holds."""

    model_config = ConfigDict(extra="allow")


class GraphNode(Record):
    """A node of a :class:`Graph`."""

    id: str
    kind: str
    label: str
    marker: Optional[str] = None
    node_id: Optional[str] = None
    parent: Optional[str] = None
    status: Optional[str] = None


class GraphEdge(Record):
    """An edge of a :class:`Graph`."""

    source: str
    target: str
    kind: str
    label: Optional[str] = None
    status: Optional[str] = None


class Graph(Model):
    """A workflow drawn as nodes and edges, with run statuses if any."""

    nodes: List[GraphNode]
    edges: List[GraphEdge]


# Analytics


class Spread(Model):
    """The median and 95th percentile of some values (None: too few)."""

    p50: Optional[Number] = None
    p95: Optional[Number] = None


class Trend(Model):
    """A rate that moved between the earlier and the recent runs."""

    metric: str
    recent: Number
    earlier: Number
    direction: str = Field(description="better or worse")


class WorkflowKpis(Record):
    """A workflow's KPIs over its counted runs."""

    success_rate: Optional[Number] = None
    duration_ms: Spread = Field(default_factory=Spread)
    tokens: Spread = Field(default_factory=Spread)
    trend: List[Trend] = Field(default_factory=list)


class NodeKpis(Record):
    """A node's KPIs over its executions in the counted runs (rates None: too few)."""

    executions: int
    failure_rate: Optional[Number] = None
    skip_rate: Optional[Number] = None
    escalation_rate: Optional[Number] = None
    first_pass_rate: Optional[Number] = None
    mean_llm_attempts: Optional[Number] = None
    llm_attempts: Spread = Field(default_factory=Spread)
    correction_rate: Optional[Number] = None
    cap_rate: Optional[Number] = None
    human_review_rate: Optional[Number] = None
    mean_confidence: Optional[Number] = None
    duration_ms: Spread = Field(default_factory=Spread)
    tokens: Spread = Field(default_factory=Spread)
    tool_calls: int = 0
    tool_error_rate: Optional[Number] = None
    trend: List[Trend] = Field(default_factory=list)


class VersionStart(Record):
    """Where a workflow version starts among the counted runs."""

    version: Optional[str] = None
    since: Optional[str] = None
    runs: Optional[int] = None
    index: Optional[int] = None


class RunMarks(Record):
    """One run's KPI marks (``?run_id=``): where it is above the p95."""

    run_id: str


class WorkflowAnalytics(Model):
    """``GET /api/analytics/workflows/{workflow_id}``."""

    workflow_id: str
    workflow_name: Optional[str]
    last_run_at: Optional[str]
    last: Optional[int]
    runs: int
    abandoned: int
    versions: List[VersionStart]
    workflow: WorkflowKpis
    nodes: Dict[str, NodeKpis]
    run: Optional[RunMarks] = Field(description="One run's marks (with ?run_id=)")


class OverviewRow(Record):
    """One workflow with runs, with its KPIs."""

    workflow_id: str
    workflow_name: Optional[str] = None
    runs: int
    last: Optional[int] = None
    last_run_at: Optional[str] = None
    success_rate: Optional[Number] = None
    trend: List[Trend] = Field(default_factory=list)
    duration_ms: Spread = Field(default_factory=Spread)
    tokens: Spread = Field(default_factory=Spread)
    degrading_nodes: List[str] = Field(default_factory=list)
    recommendations: int = Field(0, description="How many open recommendations")


class AnalyticsOverview(Model):
    """``GET /api/analytics/workflows``: one row per workflow."""

    workflows: List[OverviewRow]


class HistoryPoint(Record):
    """KPIs of one window of runs (a node's add its execution KPIs)."""

    index: int
    run_id: Optional[str] = None
    started_at: Optional[str] = None
    success_rate: Optional[Number] = None
    first_pass_rate: Optional[Number] = None
    duration_p95: Optional[Number] = None
    tokens: Optional[Number] = None


class NodeHistory(Model):
    """A node's KPIs per window."""

    node_id: str
    points: List[HistoryPoint]


class WorkflowHistory(Model):
    """``GET /api/analytics/workflows/{workflow_id}/history``."""

    workflow_id: str
    workflow_name: Optional[str]
    last: Optional[int]
    runs: int
    window: int
    versions: List[VersionStart]
    workflow: List[HistoryPoint]
    nodes: List[NodeHistory]


class Segment(Record):
    """A node's KPIs for one value of a dimension (a model, a prompt, ...)."""

    value: Any = None
    label: str


class Comparison(Record):
    """Executions that differ in one dimension only, by segment."""

    held: Dict[str, Any] = Field(description="The settings they share")
    executions: int
    segments: List[Segment]
    latest: Any = Field(None, description="The newest execution's value")


class SegmentAnalysis(Model):
    """The comparisons along one dimension."""

    dimension: str
    comparisons: List[Comparison]
    not_comparable: int


class ErrorGroup(Record):
    """A group of similar errors of a node's executions."""

    executions: int
    share: Number


class NodeAnalysis(Model):
    """``GET /api/analytics/workflows/{workflow_id}/nodes/{node_id}``."""

    workflow_id: str
    node_id: str
    last: Optional[int]
    runs: int
    executions: int
    segments: Dict[str, SegmentAnalysis]
    errors: List[ErrorGroup]


class Recommendation(Record):
    """A recommended change to a node, with its evidence."""

    id: str
    kind: str
    node_id: Optional[str] = None
    title: str
    detail: Optional[str] = None
    value: Optional[Number] = None
    evidence: Optional[Object] = None
    action: Optional[Object] = Field(None, description="The change to make, if any")


class RecommendationItem(Record):
    """A recommendations Inbox item
    (``POST /api/recommendations/{workflow_id}/acknowledge|dismiss``)."""

    workflow_id: str
    status: str
    recommendations: List[Recommendation]
    dismissed: Dict[str, Any] = Field(description="The evidence value each was dismissed at")
    acknowledged_ids: List[str]
    opened_at: Optional[str] = None
    updated_at: Optional[str] = None


class RecommendationList(Model):
    """``GET /api/recommendations``."""

    items: List[RecommendationItem]
    open_count: int


class WorkflowRecommendations(Model):
    """``GET /api/analytics/workflows/{workflow_id}/recommendations``."""

    workflow_id: str
    last: Optional[int]
    recommendations: List[Recommendation]
    dismissed: int = Field(description="How many are hidden as dismissed")
    item: Optional[RecommendationItem]


# Escalations


class EscalationAction(Record):
    """What a person can answer an escalation with."""

    id: str
    label: Optional[str] = None
    outcome: Optional[str] = None
    response_schema: Optional[Object] = Field(None, description="The response's JSON Schema")


class Resolution(Record):
    """How an escalation was resolved."""

    action: str
    outcome: Optional[str] = None
    response: Any = None
    responder: Optional[str] = None
    resolved_at: Optional[str] = None
    idempotency_key: Optional[str] = None


class Escalation(Record):
    """An escalation record (``POST /api/escalations/{id}/claim|release|resolve``)."""

    escalation_id: str
    kind: str
    severity: Optional[str] = None
    title: Optional[str] = None
    message: Optional[str] = None
    workflow_id: Optional[str] = None
    version: Optional[str] = None
    run_id: str
    node_id: Optional[str] = None
    node_run_id: Optional[str] = None
    context: Optional[Object] = None
    actions: List[EscalationAction]
    status: str
    created_at: Optional[str] = None
    timeout_at: Optional[str] = None
    on_timeout: Optional[str] = None
    claimed_by: Optional[str] = None
    claimed_at: Optional[str] = None
    resolution: Optional[Resolution] = None
    presentation: Optional[str] = Field(None, description="How a run page asks (on a run)")


class EscalationList(Model):
    """``GET /api/escalations``."""

    escalations: List[Escalation]
    open_count: int


class EscalationEvent(Record):
    """An entry of an escalation's history."""

    escalation_id: str
    event: str
    by: Optional[str] = None
    at: str
    data: Object = Field(default_factory=dict)


# Runs


class AssetRef(Record):
    """An asset a run used, at the revision it used."""

    kind: str
    path: str
    hash: Optional[str] = None
    revision: Optional[int] = None
    source: Optional[str] = None


class RunSummary(Record):
    """A run record (without its nodes)."""

    run_id: str
    workflow_id: str
    workflow_name: Optional[str] = None
    version: Optional[str] = None
    execution_strategy: Optional[str] = None
    tags: List[str] = Field(default_factory=list)
    status: str = Field(description="queued, running, suspended, succeeded, failed, ...")
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_ms: Optional[Number] = None
    nodes_executed: Optional[int] = None
    nodes_failed: Optional[int] = None
    error: Optional[str] = None
    assets: Optional[List[AssetRef]] = None


class RunList(Model):
    """``GET /api/runs``."""

    runs: List[RunSummary]
    workflow_ids: List[str] = Field(description="The workflow IDs of all runs (for filters)")


class Payload(Record):
    """A recorded input or output (on a run page: only kind, size and truncation)."""

    kind: str
    size_bytes: Optional[int] = None
    truncated: bool = False
    run_id: Optional[str] = None
    node_run_id: Optional[str] = None
    node_id: Optional[str] = None
    data: Any = None
    preview: Any = None
    recorded_at: Optional[str] = None


class ToolCall(Record):
    """One MCP tool call of a node."""

    tool_call_id: Optional[str] = None
    run_id: Optional[str] = None
    node_run_id: Optional[str] = None
    node_id: Optional[str] = None
    server: Optional[str] = None
    tool: Optional[str] = None
    status: Optional[str] = None
    error_type: Optional[str] = None
    duration_ms: Optional[Number] = None
    called_at: Optional[str] = None


class LogRecord(Record):
    """A log record a run stored."""

    logged_at: str
    level: str
    logger: Optional[str] = None
    message: str
    run_id: Optional[str] = None
    node_run_id: Optional[str] = None
    module: Optional[str] = None
    line: Optional[int] = None
    exception: Optional[str] = None


class RunNode(Record):
    """A node execution of a run."""

    node_run_id: str
    run_id: str
    workflow_id: Optional[str] = None
    node_id: str
    node_type: Optional[str] = None
    parent_node_id: Optional[str] = None
    loop_iteration: Optional[int] = None
    status: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_ms: Optional[Number] = None
    attempts: Optional[int] = None
    error: Optional[str] = None
    error_type: Optional[str] = None
    model: Optional[str] = None
    total_tokens: Optional[int] = None
    escalation_id: Optional[str] = None
    payloads: List[Payload] = Field(default_factory=list)


class BuildRecord(Record):
    """The build record of a build run (``builds-workflow``)."""

    run_id: str
    status: str = Field(description="waiting, building, succeeded or failed")
    build_run_id: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    workflow_definition: Optional[Object] = None
    validation: Optional[Object] = None
    error: Optional[str] = None
    graph: Optional[Graph] = Field(None, description="The built workflow, drawn")


class Run(RunSummary):
    """``GET /api/runs/{run_id}``: a run with everything the run page shows."""

    nodes: List[RunNode]
    tool_calls: List[ToolCall]
    logs: List[LogRecord]
    payloads: List[Payload] = Field(description="The run's own payloads (a node's: on the node)")
    escalations: List[Escalation]
    build: Optional[BuildRecord] = Field(description="The build record of a build run")
    analytics: WorkflowAnalytics
    workflow_file: Optional[str] = Field(description="None when not in the catalog")
    diagram: Optional[str]
    graph: Optional[Graph]


class Lessons(Model):
    """What a node execution's memory used and learned."""

    used: Any = None
    learned: Any = None
    attempts: Any = None


class NodeRun(RunNode):
    """``GET /api/runs/{run_id}/nodes/{node_run_id}``: one node execution."""

    payloads: List[Payload]
    tool_call_records: List[ToolCall]
    lessons: Optional[Lessons] = Field(description="used, learned and attempts, if any")


class RunCancelled(Model):
    """``POST /api/runs/{run_id}/cancel`` (202)."""

    run_id: str
    escalations_cancelled: int


class EscalationDetail(Escalation):
    """``GET /api/escalations/{id}``: with its events, run and workflow graph."""

    events: List[EscalationEvent]
    run: Optional[RunSummary] = Field(description="The run without its nodes")
    workflow_file: Optional[str]
    graph: Optional[Graph]
    diagram: Optional[str]


# Workflows, schemas and assets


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
    node_count: Optional[int] = None


class WorkflowList(Model):
    """``GET /api/workflows``."""

    directory: Optional[str] = Field(description="The workflows folder (None: stored assets)")
    store: bool = Field(description="Workflows come from the store's assets")
    workflows: List[WorkflowSummary]


class Reference(Record):
    """A name a definition uses (a schema, a hook) and where."""

    name: str
    where: str


class Plan(Record):
    """The execution plan of a valid definition."""

    workflow_id: Optional[str] = None
    execution_strategy: Optional[str] = None
    execution_order: List[str] = Field(default_factory=list)
    parallel_groups: List[List[str]] = Field(default_factory=list)
    root_nodes: List[str] = Field(default_factory=list)
    leaf_nodes: List[str] = Field(default_factory=list)
    output_nodes: List[str] = Field(default_factory=list)
    critical_path: List[str] = Field(default_factory=list)
    contained_nodes: Dict[str, List[str]] = Field(default_factory=dict)
    total_nodes: Optional[int] = None


class WorkflowDescription(Model):
    """``POST /api/validate``: a definition with its validation, graph, plan and prompts."""

    definition: Optional[Object] = Field(description="None when not a JSON object")
    valid: bool
    errors: List[str]
    unchecked_references: List[Reference] = Field(
        description="Hook and handler names only a running engine can check"
    )
    schemas: List[Reference] = Field(description="The schemas it references")
    diagram: Optional[str]
    graph: Optional[Graph]
    plan: Optional[Plan] = Field(description="The execution plan of a valid definition")
    prompts: Dict[str, Any]


class RunForm(Model):
    """How to run a listed workflow."""

    available: bool
    model: Optional[str] = None
    input: Optional[Object] = Field(None, description="An example input")


class WorkflowDetail(WorkflowDescription):
    """``GET /api/workflows/{file}``: a listed file described, with how to run it."""

    file: str
    prebuilt: bool
    revision: Optional[int]
    input_schema: Optional[Object]
    output_schema: Optional[Object]
    run: RunForm = Field(description="available, model and an example input")


class SavedWorkflow(WorkflowDescription):
    """``POST /api/workflows/{file}`` (201): the saved file described."""

    file: str
    revision: Optional[int] = Field(None, description="The stored revision (store assets)")


class SchemaDirectory(Model):
    """A folder schemas are read from."""

    path: str
    source: str


class SchemaSummary(Record):
    """A listed schema."""

    name: str
    source: str
    path: str
    shadows: bool
    title: Optional[str] = None
    description: Optional[str] = None
    error: Optional[str] = None
    used_by: int = Field(0, description="How many workflows use it")


class SchemaList(Model):
    """``GET /api/schemas``."""

    directories: List[SchemaDirectory]
    schemas: List[SchemaSummary]


class SchemaUse(Record):
    """A workflow that uses a schema, and where."""

    file: str
    prebuilt: bool = False
    workflow_id: Optional[str] = None
    workflow_name: Optional[str] = None
    where: str


class SchemaDetail(Model):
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
    used_by: List[SchemaUse]


class AssetVersion(Record):
    """A stored revision of an asset."""

    revision: Optional[int]
    hash: str
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    content: str


class AssetHistory(Model):
    """``GET /api/assets/{kind}/history/{path}``: the stored revisions of an asset."""

    kind: str
    path: str
    versions: List[AssetVersion]


# Schedules


class ScheduleCheck(Model):
    """``GET /api/schedules/check``: whether a cron runs more often than the workflow takes."""

    interval_seconds: Optional[Number]
    p95_seconds: Optional[Number] = Field(description="The workflow's p95 duration, if known")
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
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class SavedSchedule(Schedule):
    """``POST /api/schedules`` (201), ``PUT /api/schedules/{id}``: with its check."""

    check: ScheduleCheck


class ScheduleList(Model):
    """``GET /api/schedules``."""

    schedules: List[Schedule]
    timezone: str = Field(description="The local time zone")


class Deleted(Model):
    """``DELETE /api/schedules/{id}``."""

    deleted: bool


class SettingsView(Model):
    """``GET|PUT /api/settings``: the settings file, its values and their problems."""

    file: Optional[str] = Field(description="None: started without a settings file")
    editable: bool
    root: str
    store: str
    store_after_restart: str
    settings: StudioSettings
    overridden: List[str]
    problems: Dict[str, str] = Field(description="Why a setting can't be used, by setting")
    api_key_set: bool


class Browse(Model):
    """``GET /api/browse``: a folder's subfolders (and files)."""

    path: str
    relative: Optional[str] = Field(description="None: outside the project root")
    parent: Optional[str]
    home: str
    folders: List[str]
    files: List[str]


class AssetsCopied(Model):
    """``POST /api/assets/copy``."""

    direction: str
    dry_run: bool
    copied: Dict[str, int] = Field(description="Assets copied per kind")
    replaced: List[str] = Field(description="Files an export replaces")
    folders: Dict[str, List[str]]
    store: str


class StoreCopied(Model):
    """``POST /api/store/copy``."""

    dry_run: bool
    copied: Dict[str, int]
    source: str
    target: str


class Event(Record):
    """An event-log entry; ``kind`` run, node, escalation or build add their fields."""

    seq: int
    kind: str
    run_id: Optional[str]
    status: Optional[str]
    at: str


class EventPage(Model):
    """``GET /api/event-log``."""

    events: List[Event]
    next_after: int = Field(description="The cursor for the next page")


class RunEventPage(EventPage):
    """``GET /api/runs/{run_id}/event-log``."""

    run_id: str
    finished: bool = Field(description="The run had finished before these events were read")

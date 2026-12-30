"""Pydantic models of the use cases' requests and results (ADR 0001, decision 1).

Use cases return these models, nested items included; the clients return the
same models (``HttpClient`` parses the API's bodies into them) and the REST API
validates its responses against them (``response_model``), so they are its
OpenAPI contract. Every request body has a model (``*Request``, ``*Document``)
the API validates it with (``api.base.request_model``); a body it refuses gets
the error the API gave before. Fields the use case checks further (a responder
name, a cron expression) stay loose, so their messages stay the same; workflow
definitions and settings are free-form documents (``RootModel[Any]``).

Store records (:mod:`tyrocraft.core.records`) are re-exported here.
Bodies stay as they were: a model remembers the keys it was built from and
their order, and :func:`dump` (also the API's ``response_model_exclude_unset``)
gives back only those. Store records (runs, nodes, escalations, schedules,
events) allow extra keys; keys that are not always present are optional.
Numbers that may be whole are :data:`Number`, so ``1`` doesn't become ``1.0``.
``tests/test_api_models.py`` checks real responses against them.
"""

from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import ConfigDict, Field, RootModel

from ..core.records import (
    AssetRef,
    Decision,
    Escalation,
    EscalationAction,
    EscalationEvent,
    Event,
    Lessons,
    LogRecord,
    Model,
    NodeMemory,
    Number,
    Object,
    Payload,
    PromptUse,
    Recommendation,
    RecommendationItem,
    Record,
    Resolution,
    RunNode,
    RunRecord,
    RunSummary,
    Schedule,
    ToolCall,
    dump,
)
from .project_settings import StudioSettings

__all__ = [
    "ImprovementEvidence",
    "ImprovementNode",
    "ImprovementReview",
    "ImprovementReviewRequest",
    "ImprovementTarget",
    "ImprovementTargetList",
    "AcceptanceRate",
    "AcknowledgeRequest",
    "AnalyticsOverview",
    "AssetHistory",
    "AssetRef",
    "AssetVersion",
    "AssetsCopied",
    "Browse",
    "BuilderWorkflow",
    "BuilderWorkflowList",
    "ListedDecision",
    "ListedModel",
    "ListedTool",
    "NodeRates",
    "ModelList",
    "ToolList",
    "BuildRecord",
    "CancelRequest",
    "Comparison",
    "CopyAssetsRequest",
    "CopyStoreRequest",
    "Decision",
    "DecisionEffect",
    "DecisionList",
    "Deleted",
    "ApplyPromptRequest",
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
    "LogEntry",
    "LogPage",
    "LogRecord",
    "Model",
    "NodeAnalysis",
    "NodeHistory",
    "NodeKpis",
    "NodeMemory",
    "NodeRun",
    "Number",
    "Object",
    "OverviewRow",
    "Payload",
    "Plan",
    "PromptUse",
    "Recommendation",
    "RecommendationItem",
    "PromptApplied",
    "PromptNode",
    "ProposeRecommendationRequest",
    "RecommendationList",
    "Record",
    "Reference",
    "Resolution",
    "Run",
    "RunAccepted",
    "RunCancelled",
    "RunEventPage",
    "RunForm",
    "ListedRun",
    "RouteStop",
    "RunList",
    "ResumeRequest",
    "RunResumed",
    "RunMarks",
    "RunNode",
    "RunRecord",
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
    "SettingsDocument",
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
    "WorkflowDocument",
    "WorkflowHistory",
    "WorkflowKpis",
    "WorkflowList",
    "WorkflowRecommendations",
    "WorkflowSummary",
    "dump",
]


_IDEMPOTENCY_KEY: Any = Field(
    None,
    min_length=1,
    max_length=200,
    description="A name for this request: sent again with it, it starts nothing new",
)


class StartRunRequest(Model):
    """``POST /api/runs``: run a listed workflow file, or dry-run an unsaved definition."""

    model_config = ConfigDict(strict=True, extra="forbid")

    file: Optional[str] = Field(
        None, description="A listed workflow file (yours or prebuilt:<file>)"
    )
    definition: Optional[Dict[str, Any]] = Field(
        None, description="Instead of file: an unsaved definition (dry runs only)"
    )
    input: Dict[str, Any] = Field(default_factory=dict, description="The workflow input")
    dry_run: bool = Field(False, description="Answer task nodes with minimal valid output")
    idempotency_key: Optional[str] = _IDEMPOTENCY_KEY
    claim: Optional[bool] = Field(
        None,
        description="Claim the requests of the run, and of runs its nodes start, for whoever "
        "starts it; default: their preference",
    )
    started_by: Optional[Literal["mcp"]] = Field(None, description="Recorded as a tag of the run")


class StartBuildRequest(Model):
    """``POST /api/builds``: build a workflow from a clarified task."""

    model_config = ConfigDict(strict=True, extra="forbid")

    task: Dict[str, Any] = Field(description="Task clarifier output")
    dry_run: bool = False
    without_model: bool = Field(
        False, description="Fail unless the workflow can run without a model"
    )
    idempotency_key: Optional[str] = _IDEMPOTENCY_KEY
    claim: Optional[bool] = Field(
        None,
        description="Claim the requests of the run, and of runs its nodes start, for whoever "
        "starts it; default: their preference",
    )
    started_by: Optional[Literal["mcp"]] = Field(None, description="Recorded as a tag of the run")


class ReadBpmnRequest(Model):
    """``POST /api/bpmn``: read a BPMN file."""

    model_config = ConfigDict(strict=True)

    xml: str = Field(description="The BPMN 2.0 file's text")
    calls: Dict[str, Optional[str]] = Field(
        default_factory=dict,
        description="The workflow file that a call activity runs, by the element's ID; null: "
        "leave the call out. Others run the offered workflow whose workflow_id is their "
        "calledElement",
    )


class BuildBpmnRequest(ReadBpmnRequest):
    """``POST /api/bpmn/builds``: build a workflow from a BPMN file."""

    leave_out: bool = Field(False, description="Build without the elements that can't be converted")
    clarify: bool = Field(False, description="Ask for what the file leaves open first, in a chat")
    dry_run: bool = False
    without_model: bool = Field(
        False, description="Fail unless the workflow can run without a model"
    )


class BpmnStep(Model):
    """A step of a workflow to build: a task, or control flow around tasks."""

    id: str
    type: str = Field(
        description="task, workflow (an existing one), or a control flow type of the plan"
    )
    description: str


class BpmnCall(Model):
    """A call activity of a BPMN file (``BpmnContent``)."""

    id: str = Field(description="The element's ID in the file")
    name: str
    called: str = Field(description="The called process's ID (calledElement; empty without one)")
    workflow: Optional[str] = Field(None, description="The file it runs; null: it is left out")
    problem: Optional[str] = Field(None, description="Why no workflow was found for it")


class BpmnWorkflow(Model):
    """A workflow that a call activity may run (``BpmnContent``)."""

    file: str
    workflow_name: str


class BpmnContent(Model):
    """What a workflow built from a BPMN file will have and what it will lack."""

    name: str = Field(description="The process's name (empty without one)")
    steps: List[BpmnStep]
    execution_plan: Dict[str, Any] = Field(
        description="The workflow builder's plan (empty with a workflow)"
    )
    workflow: Optional[Dict[str, Any]] = Field(
        None, description="The definition in an exported file whose diagram wasn't changed"
    )
    unsupported: List[str] = Field(description="What the workflow will lack")
    warnings: List[str] = Field(description="What works differently from the diagram")
    questions: List[str] = Field(description="What the file leaves open")
    calls: List[BpmnCall] = Field(default_factory=list, description="The call activities")
    workflows: List[BpmnWorkflow] = Field(
        default_factory=list,
        description="If there are calls: the workflows they may run (setting builder_workflows)",
    )


class RunAccepted(Model):
    """The 202 answer to a started run or build."""

    run_id: str
    repeated: bool = Field(
        default=False, description="Started before, by a request with the same idempotency_key"
    )


class RunResumed(RunAccepted):
    """The 202 answer to a resumed run: the new run."""

    resumed_from: str
    warnings: List[str] = Field(
        default_factory=list,
        description="Tool calls with side effects that the resumed run may repeat",
    )


class ResumeRequest(Model):
    """``POST /api/runs/{run_id}/resume``: an empty object, or what to do otherwise."""

    model_config = ConfigDict(extra="forbid")

    file: Optional[str] = Field(
        None, description="A listed file with the run's workflow_id (default: what the run ran)"
    )
    from_node: Optional[str] = Field(
        None, description="One of the plan's from_nodes: runs again, with everything after it"
    )
    claim: Optional[bool] = Field(
        None,
        description="Claim the requests of the run, and of runs its nodes start, for whoever "
        "starts it; default: their preference",
    )
    idempotency_key: Optional[str] = _IDEMPOTENCY_KEY


class ResumeFile(Model):
    """A listed workflow file a run can be resumed with."""

    file: str
    version: Optional[str]


class ResumeNode(Model):
    """What happens to a node when the run is resumed."""

    node_id: str
    action: str = Field(
        description="reuse (its result), continue (a container or child run that goes on) or run"
    )
    reason: str
    parent: Optional[str] = Field(None, description="The group, loop or branch node it is in")
    iterations: Optional[int] = Field(None, description="Finished iterations a loop keeps")
    nodes: Optional[List["ResumeNode"]] = Field(None, description="Those of its child run")


class ResumePlan(Model):
    """``GET /api/runs/{run_id}/resume``: what resuming the run would do."""

    run_id: str
    file: Optional[str] = Field(description="The file it would go on with, None: what the run ran")
    version: Optional[str]
    files: List[ResumeFile] = Field(description="The listed files with the run's workflow_id")
    from_node: Optional[str] = Field(description="The node chosen to resume from")
    from_nodes: List[str] = Field(
        description="The nodes it can be resumed from, as paths: 'review/1/draft' is node "
        "draft in iteration 1 (the second) of loop review"
    )
    nodes: List[ResumeNode] = Field(description="In run order")
    warnings: List[str] = Field(description="Tool calls with side effects that may be repeated")


class CancelRequest(Model):
    """``POST /api/runs/{run_id}/cancel``."""

    responder: Optional[str] = Field(None, description="Who cancels (required)")


class AcknowledgeRequest(Model):
    """``POST /api/recommendations/{workflow_id}/acknowledge``."""

    responder: Optional[str] = None


class DismissRequest(Model):
    """``POST /api/recommendations/{workflow_id}/mark-applied|dismiss``."""

    responder: Optional[str] = None
    id: str = Field(description="The recommendation ID")
    value: Optional[Number] = Field(None, description="The evidence value it was dismissed at")


class PromptNode(Model):
    """A task node that gets a recommended prompt."""

    workflow_id: str
    node_id: str


class ApplyPromptRequest(Model):
    """``POST /api/recommendations/{workflow_id}/apply``."""

    responder: Optional[str] = None
    id: str = Field(description="The recommendation ID")
    prompt_file: str = Field(description="Where to save the new prompt, e.g. answer/system.md")
    nodes: Optional[List[PromptNode]] = Field(
        None, description="Which of its uses to change; default: those with the same output schema"
    )
    overwrite: bool = Field(False, description="Change the prompt if there is one at that path")


class ShowAgainRequest(Model):
    """``POST /api/decisions/show-again``: an acceptance rate that is ``held_back``."""

    workflow_id: str
    about: str = Field(description="lesson, lesson_change or recommendation")
    kind: str
    source: str
    responder: Optional[str] = None


class ProposeRecommendationRequest(Model):
    """``POST /api/recommendations/{workflow_id}``."""

    node_id: str = Field(description="A task node that ran in the workflow")
    kind: str = Field(description="prompt (the system prompt) or schema (the output schema)")
    change: str = Field(description="What to change, in words, at most 1000 characters")
    reason: str = Field(description="The evidence, for the person who decides")
    proposed_by: Optional[str] = None
    system_prompt: Optional[str] = Field(None, description="The whole new prompt (prompt)")


class EscalationActionRequest(Model):
    """``POST /api/escalations/{id}/claim|release|resolve|take-over``."""

    model_config = ConfigDict(extra="forbid")

    responder: str = ""
    action: str = Field("", description="The resolving action (resolve)")
    response: Any = Field(None, description="The response the action's schema asks for")
    idempotency_key: Optional[str] = None
    holder: Optional[str] = Field(
        None, description="Who holds it, as you last saw it (take-over): 409 if that changed"
    )


class ScheduleRequest(Model):
    """``POST /api/schedules`` (``workflow_file`` and ``cron`` required) and ``PUT`` (any field)."""

    model_config = ConfigDict(extra="forbid")

    workflow_file: Optional[str] = None
    cron: Optional[str] = None
    timezone: Optional[str] = None
    input: Optional[Dict[str, Any]] = None
    overlap: Optional[str] = Field(None, description="skip or allow")
    enabled: Optional[bool] = None


class CopyAssetsRequest(Model):
    """``POST /api/assets/copy``: copy the latest assets between the store and folders."""

    direction: Optional[str] = Field(None, description="export or import")
    workflows: Union[str, List[str], None] = Field(None, description="A path or a list of paths")
    schemas: Union[str, List[str], None] = None
    prompts: Union[str, List[str], None] = None
    dry_run: bool = False
    author: Optional[str] = None
    kinds: Optional[List[str]] = Field(None, description="workflow, schema, prompt; default all")


class WorkflowDocument(RootModel[Any]):
    """A workflow definition (a JSON object; ``POST /api/validate`` describes anything)."""


class SettingsDocument(RootModel[Any]):
    """``PUT /api/settings``: the whole settings object."""


class CopyStoreRequest(Model):
    """``POST /api/store/copy``: copy the status store to an empty or new store."""

    target: Optional[str] = None
    dry_run: bool = False
    with_groups: bool = Field(False, description="Users, tokens and the groups' projects too")


# --- Responses -------------------------------------------------------------
#
# Workflow definitions, JSON Schemas, run inputs and node outputs stay ``Object``:
# they are documents with JSON Schemas of their own, not records of the framework.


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

    success_rate: Optional[Number] = Field(
        None, description="Succeeded of the runs that no person rejected"
    )
    rejection_rate: Optional[Number] = Field(None, description="Rejected by a person, of all runs")
    duration_ms: Spread = Field(default_factory=Spread)
    tokens: Spread = Field(default_factory=Spread)
    trend: List[Trend] = Field(default_factory=list)


class NodeKpis(Record):
    """A node's KPIs over its executions in the counted runs (rates None: too few)."""

    executions: int
    failure_rate: Optional[Number] = Field(None, description="Without rejections by a person")
    rejection_rate: Optional[Number] = None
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
    node_type: str
    points: List[HistoryPoint]


class LessonsGroup(Model):
    """One of the two groups whose first-pass rates are compared."""

    executions: int
    first_pass_rate: Number = Field(description="Weighted, if several settings are compared")


class LessonsEffect(Record):
    """Whether lessons help: executions with them against the control group without."""

    answer: Optional[str] = Field(
        description="help, harm, no_difference, not_enough, or null: see reason"
    )
    title: str
    text: str = Field(description="The answer with its numbers, or why there is none")
    reason: Optional[str] = Field(None, description="Why there is no answer, such as memory_off")
    difference: Optional[Number] = Field(
        None, description="Of the first-pass rates: with lessons minus without (0.1: 10 points)"
    )
    interval: Optional[List[Number]] = Field(None, description="Its confidence interval")
    certainty: Optional[Number] = Field(None, description="Of the interval, such as 0.95")
    margin: Optional[Number] = Field(None, description="A smaller difference doesn't matter")
    with_lessons: Optional[LessonsGroup] = None
    control: Optional[LessonsGroup] = None
    more_executions: Optional[int] = Field(
        None, description="With not_enough: roughly how many more it takes"
    )
    comparisons: Optional[int] = Field(None, description="How many settings are compared")
    not_comparable: Optional[int] = Field(
        None, description="Executions left out: the other group had none with their settings"
    )
    steps: Optional[Dict[str, List[str]]] = Field(
        None, description="Of several nodes, those with a clear answer alone: help and harm"
    )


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
    lessons: Optional[LessonsEffect] = Field(None, description="Whether lessons help")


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
    lessons: Optional[LessonsEffect] = Field(None, description="Whether the node's lessons help")


class MergedLesson(Record):
    """A lesson that a lesson change would delete in favour of another one."""

    lesson_id: str
    text: str


class LessonChange(Record):
    """A proposed change of a lesson; nothing follows from it before a person accepts it."""

    change_id: str
    status: str = Field(description="open (waits for a person), accepted or declined")
    action: str = Field(description="reword, merge, delete, approve or reject")
    text: Optional[str] = Field(None, description="The lesson's new words, if any")
    duplicates: List[MergedLesson] = Field(description="Merged into the lesson, then deleted")
    reason: str
    proposed_by: Optional[str] = None
    proposed_at: str
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None


class MemoryLesson(Record):
    """A lesson of the agent memory (``GET /api/lessons``)."""

    lesson_id: str
    workflow_id: str
    node_id: str
    status: str = Field(description="active, proposed (waits for approval) or rejected")
    lesson: str = Field(description="As learned; identifies the mistake")
    text: Optional[str] = Field(None, description="What prompts get instead, as a person wrote it")
    pinned: bool = Field(
        description="Always used first, whatever the node's prompt and schema, and never retired; "
        "given to the control group too"
    )
    approved: Optional[bool] = Field(
        None,
        description="Proposed and approved: used whatever the node's prompt and schema, never "
        "retired, and measured with the control group",
    )
    current: Optional[bool] = Field(
        None, description="Whether it holds for the node's latest prompt and schema (in a list)"
    )
    clean_runs: Optional[int] = Field(
        None, description="Runs in a row without the mistake (in a list)"
    )
    count: int = Field(description="Runs with the mistake")
    injected: int = Field(description="Executions with the lesson in their prompt")
    recurred: int = Field(description="Those that made the mistake all the same")
    first_seen: str
    last_seen: str
    last_run_id: str
    node_run_id: Optional[str] = None
    proposed_by: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    proposed_change: Optional[LessonChange] = Field(None, description="The latest, if any")


class MemoryLessonList(Model):
    """``GET /api/lessons``."""

    lessons: List[MemoryLesson]
    proposed_count: int = Field(description="How many wait for approval")
    waiting_count: int = Field(
        description="Those, and lessons with an open change, but not what is held back"
    )
    old_count: int = Field(
        description="Lessons of the first format: they may quote output values and are never used"
    )


class ProposeLessonRequest(Model):
    """``POST /api/lessons``."""

    run_id: str = Field(description="The run that shows what the lesson is about")
    node_id: str = Field(description="A task node that ran in it")
    lesson: str = Field(description="What to tell the node, at most 1000 characters")
    proposed_by: Optional[str] = None


class LessonReviewRequest(Model):
    """``POST /api/lessons/{id}/approve|reject`` and ``.../changes/{id}/accept|decline``."""

    responder: Optional[str] = None
    text: Optional[str] = Field(None, description="The lesson in other words (approve, accept)")


class ProposeLessonChangeRequest(Model):
    """``POST /api/lessons/{id}/changes``."""

    action: str = Field(description="reword, merge, delete, approve or reject")
    reason: str = Field(description="Why, for the person who decides")
    proposed_by: Optional[str] = None
    text: Optional[str] = Field(None, description="New words (reword; merge and approve: optional)")
    duplicates: Optional[List[str]] = Field(
        None, description="IDs of the node's lessons to merge into this one (merge)"
    )


class LessonChangeRequest(Model):
    """``PUT /api/lessons/{id}``."""

    text: Optional[str] = None
    pinned: Optional[bool] = None


class DeletedLessons(Model):
    """``DELETE /api/lessons/{id}``, ``DELETE /api/lessons/old``."""

    deleted: int


class RecommendationList(Model):
    """``GET /api/recommendations``."""

    items: List[RecommendationItem]
    open_count: int


class WorkflowRecommendations(Model):
    """``GET /api/analytics/workflows/{workflow_id}/recommendations``."""

    workflow_id: str
    last: Optional[int]
    recommendations: List[Recommendation]
    dismissed: int = Field(description="How many are hidden as dismissed or applied")
    item: Optional[RecommendationItem]


class PromptApplied(Model):
    """``POST /api/recommendations/{workflow_id}/apply``: what was saved."""

    prompt_file: str
    revision: Optional[int] = Field(description="The prompt's revision in the store")
    workflows: List[str] = Field(description="The workflow files that got a new revision")
    applied: bool = Field(description="Recorded as applied: no node has the old prompt any more")


class NodeRates(Model):
    """How well a node did in some runs."""

    executions: int
    answered: Optional[int] = Field(
        None, description="The executions with answers of a model, which first_pass_rate is of"
    )
    first_pass_rate: Optional[Number]
    failure_rate: Optional[Number]
    timed_runs: Optional[int] = Field(
        None, description="Of a `speed` recommendation: the runs that `run_ms` is from"
    )
    run_ms: Optional[Number] = Field(
        None, description="The median duration of the whole succeeded runs among them"
    )


class DecisionEffect(Model):
    """A node before and after a person applied a recommendation for it."""

    before: NodeRates
    after: NodeRates


class ListedDecision(Decision):
    """A decision of the log."""

    effect: Optional[DecisionEffect] = Field(None, description="Of an applied recommendation")


class AcceptanceRate(Model):
    """How many suggestions of one kind from one source people accepted."""

    about: str
    kind: str
    source: str
    decisions: int
    accepted: int
    rate: Number
    held_back: bool = Field(
        False,
        description="Whether the Inbox holds back its suggestions, as people declined the last "
        "ones (only for the decisions of one workflow)",
    )


class DecisionList(Model):
    """``GET /api/decisions``."""

    decisions: List[ListedDecision]
    total: int = Field(description="How many there are, listed or not")
    rates: List[AcceptanceRate]


class LearningUsage(Model):
    """How long and how much a project has used agent memory."""

    weeks: int = Field(description="Calendar weeks (UTC) in which steps ran with memory")
    first: Optional[str] = Field(description="The first day")
    last: Optional[str] = Field(description="The latest day")
    executions: int = Field(description="Of steps with memory, in real runs")
    runs: int
    workflows: int


class ImprovementEffects(Model):
    """What came of the applied recommendations: first answers valid more often, or less."""

    applied: int
    better: int
    worse: int
    similar: int
    too_early: int = Field(description="Too few runs before or after")
    other: int = Field(description="About something else, such as speed or limits")


class SourceAcceptance(Model):
    """How many suggestions of one kind of source people accepted."""

    source: str = Field(description="rules, mcp:improvement, mcp (any other client) or person")
    title: str
    decisions: int
    accepted: int
    rate: Optional[Number]


class LearningCriterion(Model):
    """One criterion for calling learning proven."""

    text: str
    value: str
    met: Optional[bool] = Field(description="null: a project's store can't tell")


class WorkflowLearning(Model):
    """The answers for one workflow."""

    workflow_id: str
    weeks: int
    lessons: LessonsEffect
    decisions: int


class LearningReport(Model):
    """``GET /api/analytics/learning``: does learning work in this project?"""

    reported_at: str
    version: str
    usage: LearningUsage
    lessons: LessonsEffect
    improvements: ImprovementEffects
    decisions: List[SourceAcceptance]
    criteria: List[LearningCriterion]
    workflows: Optional[List[WorkflowLearning]] = Field(description="Only if asked for (names)")
    markdown: str = Field(description="The report as text, to share")


class StartEvaluationRequest(Model):
    """``POST /api/analytics/evaluations``."""

    model_config = ConfigDict(strict=True, extra="forbid")

    runs: int = Field(description="Confirms the most runs that it takes: another number is refused")
    cases: Optional[List[str]] = Field(None, description="Names of bundled cases; default: all")
    model: Optional[str] = Field(None, description="Default: the project's")
    repeat: int = Field(3, description="How often each test case runs on both sides")
    kind: str = Field("lessons", description="What to evaluate: lessons or improvements")


class ContinueEvaluationRequest(Model):
    """``POST /api/analytics/evaluations/{evaluation_id}/continue``."""

    model_config = ConfigDict(strict=True, extra="forbid")

    runs: int = Field(description="Confirms the most runs that are left (total - done)")


class CancelEvaluationRequest(Model):
    """``POST /api/analytics/evaluations/{evaluation_id}/cancel``: an empty object."""

    model_config = ConfigDict(extra="forbid")


class EvaluationItem(Model):
    """An evaluation and how far it is."""

    evaluation_id: str
    status: str = Field(description="queued, running, succeeded, failed or cancelled")
    cancelling: bool = Field(description="It stops after the run in progress")
    created_at: str
    finished_at: Optional[str]
    started_by: str
    kind: str = Field(description="What it evaluates: lessons or improvements")
    model: str
    cases: List[str]
    repeat: int
    done: int = Field(description="Runs with an answer of the model")
    total: int = Field(description="The most runs that it takes")
    doing: Optional[str]
    error: Optional[str]
    title: Optional[str] = Field(description="The answer in words, once there is a report")


class EvaluationDetail(EvaluationItem):
    """``GET /api/analytics/evaluations/{evaluation_id}``."""

    report: Optional[Object]
    markdown: Optional[str] = Field(description="The report as text")


class EvaluationCases(Model):
    """A bundled workflow with its cases."""

    name: str
    title: str
    training: int
    test: int


class EvaluationList(Model):
    """``GET /api/analytics/evaluations``."""

    evaluations: List[EvaluationItem]
    cases: List[EvaluationCases]
    model: Optional[str] = Field(description="The project's; null: none is configured")
    repeat: int = Field(description="The default")
    max_repeat: int


# Improvement


class ImprovementNode(Model):
    """A node of an improvement target."""

    workflow_id: str
    node_id: str


class ImprovementTarget(Model):
    """What an improvement workflow reviews: the task nodes of a workflow, or the uses of a
    node that several workflows share."""

    target_id: str
    nodes: List[ImprovementNode]
    first_pass_rate: Number = Field(description="The lowest of its nodes")
    last_run_at: str
    reviewed_at: Optional[str] = Field(None, description="The last review, if any")


class ImprovementTargetList(Model):
    """``GET /api/improvement/targets``."""

    targets: List[ImprovementTarget]
    total: int = Field(description="How many are due, listed or not")


class ImprovementEvidence(Model):
    """``GET /api/improvement/targets/{target_id}``."""

    target_id: str
    nodes: List[Object] = Field(
        description="Each system prompt and output schema with its uses: the node's rates, "
        "errors, lessons, open recommendations and earlier decisions; and the related "
        "uses of the prompt with another output schema"
    )


class ImprovementReviewRequest(Model):
    """``POST /api/improvement/targets/{target_id}/review``."""

    summary: str = Field(description="What was found, at most 1000 characters")


class ImprovementReview(Record):
    """That a target was reviewed."""

    target_id: str
    reviewed_at: str
    summary: str


# Escalations


class EscalationList(Model):
    """``GET /api/escalations``."""

    escalations: List[Escalation]
    open_count: int


# Runs


class RouteStop(Model):
    """A node on a run's way: one that ran several times counts once, with the status the graph shows."""

    node_id: str
    node_type: str
    status: str


class ListedRun(RunSummary):
    """A run of the run list."""

    route: Optional[List[RouteStop]] = Field(
        None, description="Its nodes in the order they first ran (only with ``route=true``)"
    )


class RunCounts(Model):
    """How many runs there are by status; ``failed`` without those a person ``rejected``."""

    all: int
    queued: int
    running: int
    suspended: int
    succeeded: int
    failed: int
    rejected: int
    cancelled: int
    abandoned: int


class LastDay(Model):
    """The runs started in the last 24 hours, dry runs left out."""

    runs: int
    succeeded: int
    failed: int
    rejected: int
    p95_ms: Optional[Number] = Field(description="Of the finished runs' durations")


class RunsOverview(Model):
    """Figures over all runs (or all of a workflow), whatever part of them is listed."""

    counts: RunCounts
    real_counts: RunCounts = Field(description="Dry runs left out")
    last_day: LastDay


class RunList(Model):
    """``GET /api/runs``."""

    runs: List[ListedRun]
    workflow_ids: List[str] = Field(description="The workflow IDs of all runs (for filters)")
    overview: Optional[RunsOverview] = Field(None, description="Only with ``overview=true``")
    total: Optional[int] = Field(
        None, description="How many runs match, with ``limit``, whatever part of them is listed"
    )


class BuildRecord(Record):
    """The workflow a run builds: its workflow builder run's outcome (``GET /api/runs/{run_id}``)."""

    run_id: str
    status: str = Field(description="building, succeeded or failed")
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
    escalations: List[Escalation] = Field(
        description="The run's escalations, then those of the runs its workflow nodes run "
        "and the answered ones of the runs it resumes"
    )
    children: List[RunSummary] = Field(
        default_factory=list, description="The runs its workflow nodes run (parent_run_id)"
    )
    resumable: bool = Field(
        False, description="Ended without success and its checkpoints are kept: it can be resumed"
    )
    resume_warnings: List[str] = Field(
        default_factory=list,
        description="Tool calls with side effects that resuming the run may repeat",
    )
    build: Optional[BuildRecord] = Field(description="The build record of a build run")
    analytics: WorkflowAnalytics
    workflow_file: Optional[str] = Field(description="None when not in the catalog")
    diagram: Optional[str]
    graph: Optional[Graph]
    input_schema: Optional[Object] = Field(
        None, description="Of its workflow, to show the captured payloads as a form"
    )
    output_schema: Optional[Object] = None
    may_act: Optional[bool] = Field(
        None, description="False: the group's setting runs_of_others keeps the caller from acting"
    )


class NodeRun(RunNode):
    """``GET /api/runs/{run_id}/nodes/{node_run_id}``: one node execution."""

    payloads: List[Payload]
    input_schema: Optional[Object] = Field(
        None, description="Of a task node, to show the captured payloads as a form"
    )
    output_schema: Optional[Object] = None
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
    may_act: Optional[bool] = Field(
        None, description="False: the group's setting runs_of_others keeps the caller from acting"
    )


class WorkflowSummary(Record):
    """A listed workflow file."""

    file: str
    workflow_id: Optional[str] = None
    workflow_name: Optional[str] = None
    description: Optional[str] = None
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
    checks_skipped: List[str] = Field(
        default_factory=list,
        description="What wasn't checked because of the errors: more may follow",
    )
    unchecked_references: List[Reference] = Field(
        description="Hook and handler names only a running engine can check"
    )
    schemas: List[Reference] = Field(description="The schemas it references")
    diagram: Optional[str]
    graph: Optional[Graph]
    plan: Optional[Plan] = Field(description="The execution plan of a valid definition")
    prompts: Dict[str, Any]
    run: Optional["RunForm"] = Field(None, description="available, model and an example input")


class RunForm(Model):
    """How to run a listed workflow."""

    available: bool = Field(
        description="Whether a real run can start: a model is configured or none is needed"
    )
    needs_model: bool = Field(
        True, description="It, or a workflow it runs, has a task node; others run without a model"
    )
    model: Optional[str] = None
    input: Optional[Object] = Field(None, description="An example input")
    warnings: List[str] = Field(
        default_factory=list,
        description="Task nodes whose selected_model neither the model registry nor the "
        "server lists (they may be served elsewhere), and workflow nodes whose workflow can't "
        "be loaded or isn't the version or has other schemas than they pin",
    )


WorkflowDescription.model_rebuild()  # run: RunForm, defined after it


class WorkflowDetail(WorkflowDescription):
    """``GET /api/workflows/{file}``: a listed file described, with how to run it."""

    file: str
    prebuilt: bool
    content_version: Optional[str] = Field(
        None, description="Of the file or revision: what a save that replaces it has to name"
    )
    revision: Optional[int]
    saved_at: Optional[str] = Field(None, description="When the revision was saved")
    saved_by: Optional[str] = Field(None, description="Its author, if one was given")
    input_schema: Optional[Object]
    output_schema: Optional[Object]
    run: RunForm = Field(description="available, model and an example input")


#: What :class:`WorkflowExport` has: the file as saved, with its references inlined, or as BPMN
#: with or without the definition in it
ExportMode = Literal["stored", "self_contained", "bpmn", "bpmn_diagram"]


class WorkflowExport(Model):
    """``GET /api/workflows/{file}/export``: a workflow file to download (the API sends
    ``content`` as an attachment named ``name``)."""

    name: str = Field(description="The file name to save it as")
    content: str = Field(description="The JSON text (the file as saved, or self-contained) or BPMN")


class SavedWorkflow(WorkflowDescription):
    """``POST /api/workflows/{file}`` (201): the saved file described."""

    file: str
    revision: Optional[int] = Field(None, description="The stored revision (store assets)")
    content_version: Optional[str] = Field(
        None, description="What a save that replaces it has to name"
    )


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
    problem: Optional[str] = Field(None, description="Of the time zone or the cron expression")
    next_runs: List[str] = Field(description="The next three")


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
    root: Optional[str] = Field(description="This and other paths: null unless super admin")
    store: Optional[str]
    store_after_restart: Optional[str]
    settings: StudioSettings
    overridden: List[str]
    problems: Dict[str, str] = Field(description="Why a setting can't be used, by setting")
    api_key_set: bool
    api_key_withheld: bool = Field(
        False, description="The base URL's server gets no key until the Studio is restarted"
    )
    locked: List[str] = Field(default_factory=list, description="Settings this caller can't change")
    warnings: Dict[str, str] = Field(description="What should change, by setting")
    version: str = Field(description="Of the settings, to save a change of them only if it fits")


class SettingsExport(Model):
    """``GET /api/settings/export``: the settings of the project, without the server's."""

    settings: Dict[str, Any]


class ListedModel(Model):
    """A model of the model registry or the server (``ModelList``)."""

    model_id: str
    source: Literal["registry", "discovered", "both"]
    capabilities: List[str]
    context_window: Optional[int] = None
    loaded: Optional[bool] = Field(None, description="None: the server doesn't say")


class ModelList(Model):
    """``GET /api/models``: the models of the model registry, then those the base URL
    lists that it lacks."""

    models: List[ListedModel]
    default_model: Optional[str]
    discovered_from: Optional[str] = Field(description="The base URL asked; None: none")
    discovery_error: Optional[str] = Field(description="Why the server's models are missing")


class ListedTool(Model):
    """A tool of the studio's MCP servers (``ToolList``)."""

    tool_id: str = Field(description="'<server>/<tool>'")
    server: str
    tool: str
    description: str
    parameters: List[str]
    side_effects: bool
    input_schema: Optional[Object] = Field(None, description="Of its arguments")


class ToolList(Model):
    """``GET /api/tools``: the tools of the MCP servers, the choices for a field marked
    ``"x-available": "tools"``."""

    tools: List[ListedTool]
    error: Optional[str] = Field(None, description="Why the servers' tools are missing")


class McpTool(Model):
    """A tool of an MCP server (``McpServer``)."""

    tool: str
    description: str
    side_effects: bool
    classified: bool = Field(
        True, description="False: neither mcp.json nor the server says if it has side effects"
    )
    enabled: bool


class McpServer(Model):
    """An MCP server of the project and its tools (``McpServerList``)."""

    server: str
    source: Literal["bundled", "yours"]
    builder: bool = Field(description="Whether the workflow builder may choose its tools")
    timeout_seconds: float = Field(description="How long a call of its tools may take")
    enabled: bool
    tools: List[McpTool] = Field(description="Empty while the server is off: it isn't asked")
    error: Optional[str] = Field(None, description="Why its tools are missing")


class McpServerList(Model):
    """``GET /api/mcp-servers``: every MCP server workflows may use, switched off or not."""

    servers: List[McpServer]
    error: Optional[str] = Field(None, description="Why the configuration can't be read")


class BuilderWorkflow(Model):
    """A workflow that the workflow builder may use as a step, or could (``BuilderWorkflowList``)."""

    file: str
    workflow_name: Optional[str] = None
    description: Optional[str] = None
    offered: bool = Field(description="Whether the setting builder_workflows names it")
    problem: Optional[str] = Field(
        None, description="Why it can't be offered; a build fails while it is"
    )


class BuilderWorkflowList(Model):
    """``GET /api/builder-workflows``: every listed workflow and those the setting names."""

    workflows: List[BuilderWorkflow]


class ExtraCheckStep(Model):
    """A step whose limit extra checks would check."""

    workflow_id: str
    workflow_name: Optional[str] = None
    node_id: str
    cases_per_week: float = Field(description="Cases that its limit asked nobody about")


class ExtraCheckEstimate(Model):
    """``GET /api/extra-checks``: how many cases extra checks would pick from. A share of 5%
    asks a person about 5% of them, up to the most a week."""

    days: int = Field(description="The days that the numbers are from, 30 at most")
    cases_per_week: float = Field(description="Of all steps together")
    steps: List[ExtraCheckStep] = Field(description="Those that had any, with the most cases first")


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
    users: Optional[Dict[str, int]] = Field(
        None, description="What was copied of the users' store, with ``with_groups``"
    )
    groups: Optional[Dict[str, Dict[str, int]]] = Field(
        None, description="What was copied of each group, with ``with_groups``"
    )


class LogEntry(LogRecord):
    """A log record with the workflow and node of its run, if any."""

    seq: int
    workflow_id: Optional[str] = None
    workflow_name: Optional[str] = None
    node_id: Optional[str] = None


class LogPage(Model):
    """``GET /api/logs``: log records, oldest first."""

    records: List[LogEntry]
    next_after: int = Field(description="The cursor for what is logged next")
    next_before: Optional[int] = Field(
        description="The cursor for older records; null if there are none, or on a page after a cursor"
    )
    stored_level: Optional[str] = Field(
        description="The level the log is stored from now; null if it isn't stored"
    )


class EventPage(Model):
    """``GET /api/event-log``."""

    events: List[Event]
    next_after: int = Field(description="The cursor for the next page")


class RunEventPage(EventPage):
    """``GET /api/runs/{run_id}/event-log``."""

    run_id: str
    finished: bool = Field(description="The run had finished before these events were read")


class User(Model):
    """A person who may log in, and their role in each group."""

    name: str
    super_admin: bool = Field(description="May do everything, in every group")
    groups: Dict[str, str] = Field(description="The role by group")
    disabled: bool
    created_at: str


class UserList(Model):
    """``GET /api/users``."""

    users: List[User]


class Member(Model):
    """A user with a role in a group."""

    name: str
    role: str
    disabled: bool


class MemberList(Model):
    """``GET /api/members``."""

    group: str
    members: List[Member]


class Token(Model):
    """A personal token, without the secret."""

    token_id: str
    name: str = Field(description="What it is for")
    user: str
    created_at: str
    last_used_at: Optional[str] = Field(description="UTC, to within a few minutes")
    expires_at: Optional[str] = Field(description="UTC; null: never")
    only_group: Optional[str] = Field(description="The one group it works in; null: all")
    max_role: Optional[str] = Field(description="The most it may do; null: what the user may")
    made_with: Optional[str] = Field(
        None, description="The ID of the token it was made with: it ends with that one"
    )
    only_from: Optional[List[str]] = Field(
        None, description="The IP addresses and networks it works from; null: all"
    )


class NewToken(Token):
    """A token that was just created: the only time that its secret is shown."""

    token: str


class TokenList(Model):
    """``GET /api/tokens``."""

    tokens: List[Token]
    max_days: Optional[int] = Field(
        None, description="For how long a new one can be valid (max_token_days); null: no limit"
    )
    login_ends_at: Optional[str] = Field(
        None,
        description="When the token ends that the caller is logged in with, and new ones of their "
        "own at the latest; null: that doesn't limit them",
    )


class NewUser(Model):
    """``POST /api/users``."""

    user: User
    token: NewToken


class TokenRevoked(Deleted):
    """``DELETE /api/tokens/{id}``."""

    also_ended: int = Field(0, description="How many tokens ended with it, made with it")
    runs_stopped: Optional[int] = Field(
        None, description="Its runs that were told to stop (stop_runs); null: as runs_active"
    )
    runs_active: Optional[int] = Field(
        None,
        description="Runs started with those tokens that go on, with the rights of the user; "
        "null: the server is of an earlier version, which doesn't know",
    )
    problem: Optional[str] = Field(None, description="Why there may be more runs than these")


class TokenRun(Model):
    """An unfinished run that was started with a token."""

    run_id: str
    group: str
    workflow_name: Optional[str] = None
    status: str
    started_at: Optional[str] = Field(None, description="UTC")


class TokenRuns(Model):
    """``GET /api/tokens/{id}/runs``."""

    runs: List[TokenRun]
    others: int = Field(0, description="Further ones, in groups where the caller has no role")
    problem: Optional[str] = Field(None, description="Why there may be more runs than these")


class LoginPlace(Model):
    """Where a token or a login was used."""

    kind: str = Field(description="token, login (a browser's) or proxy (it logged the user in)")
    login_id: str = Field(description="The ID of the token or login")
    name: Optional[str] = Field(None, description="The token's name")
    ended: bool = Field(False, description="The token or login has ended")
    address: Optional[str] = Field(
        None, description="IP address, of IPv6 the network; null: not known"
    )
    program: str = Field(description="What it said that it is: anybody can say anything")
    more: bool = Field(False, description="Several further places, counted together")
    first_at: str = Field(description="UTC")
    last_at: str = Field(description="UTC, to within a few minutes")
    refused: int = Field(0, description="Requests from there that weren't allowed")
    new: bool = Field(False, description="The address wasn't seen before the last days")
    here: bool = Field(False, description="This request comes from that address")


class BrowserLogin(Model):
    """A browser in which somebody is logged in."""

    login_id: str
    here: bool = Field(False, description="It is the one that asks")
    program: Optional[str] = Field(None, description="As of its latest use, like the address")
    address: Optional[str] = None
    token: Optional[str] = Field(None, description="The name of the token with which it ends")
    created_at: str = Field(description="UTC")
    last_used_at: str = Field(description="UTC, to within a few minutes")


class LoginWarning(Model):
    """Something that may be somebody else's doing."""

    kind: str = Field(
        description="created, ended (still used after its end), elsewhere (used where it doesn't "
        "work) or refused"
    )
    token_id: str
    at: str = Field(description="UTC")
    text: str


class LoginActivity(Model):
    """``GET /api/logins``, ``POST /api/logins/seen``."""

    user: str
    warnings: List[LoginWarning]
    logins: List[BrowserLogin]
    places: List[LoginPlace] = Field(description="The latest first")
    total: int = Field(description="How many places there are, beyond those listed")
    address: Optional[str] = Field(None, description="Where this request comes from")
    until: str = Field(description="When this was put together, for POST /api/logins/seen")


class AccessChange(Model):
    """A change of a user, role or token."""

    at: str
    by: str
    change: str


class AccessChanges(Model):
    """``GET /api/access-changes``, ``GET /api/tokens/changes``: newest first."""

    changes: List[AccessChange]
    total: int = Field(description="How many there are, beyond those listed")


class _Strict(Model):
    """A request in which a misspelled field is refused, not ignored."""

    model_config = ConfigDict(extra="forbid")


class AddUserRequest(_Strict):
    """``POST /api/users``."""

    name: Any
    role: Optional[str] = None
    expires: Union[int, str, None] = Field(
        default=None,
        description="Days until the first token expires, or never; null: 90, or max_token_days if "
        "that is less",
    )


class RoleRequest(_Strict):
    """``PUT /api/users/{name}/role``."""

    role: str = Field(description="viewer, runner, creator, admin, super_admin or none")


class DisabledRequest(_Strict):
    """``PUT /api/users/{name}/disabled``."""

    disabled: bool


class CreateTokenRequest(_Strict):
    """``POST /api/tokens``."""

    name: Any
    user: Optional[str] = None
    expires: Union[int, str, None] = Field(
        default=None, description="Days, or never; null: 90, or max_token_days if that is less"
    )
    only_group: Optional[str] = None
    max_role: Optional[str] = None
    only_from: Optional[List[str]] = Field(
        default=None, description="IP addresses and networks; null: those of one's login"
    )


class LoginLink(Model):
    """A link that logs a user in once."""

    user: str
    path: str = Field(description="What to add to the Studio's address")
    expires_at: str
    made_with: Optional[str] = Field(
        None,
        description="The ID of the user's token it was made with: the login ends with that one",
    )


class SeenRequest(_Strict):
    """``POST /api/logins/seen``."""

    until: str = Field(description="That of the answer in which the warnings were")


class LoginLinkRequest(_Strict):
    """``POST /api/login-links``."""

    name: str


class LoginRequest(_Strict):
    """``POST /api/session``: a personal token, or the code of a one-time link."""

    token: Optional[str] = None
    code: Optional[str] = None


class Session(Model):
    """``GET /api/session``: who is logged in; ``name`` is null if nobody is."""

    login: bool = Field(description="Whether this Studio asks for a login")
    name: Optional[str]
    role: Optional[str] = Field(description="In this group, with the limits of the login")
    super_admin: bool
    groups: Dict[str, str] = Field(description="The role by group")
    limited: bool = Field(description="Logged in with a limited token")
    by_proxy: bool = Field(False, description="Logged in by the proxy in front of the Studio")
    runs_of_others: str = Field(
        "act", description="What they may do with runs that others started: act, view or hidden"
    )
    claim_requests: bool = Field(
        False, description="Claim the requests of runs they start, unless they say otherwise"
    )
    back_up_key: Optional[str] = Field(
        None,
        description="Where the key of the encrypted store is, for a super admin who didn't say yet "
        "that they have a copy",
    )


class PreferencesRequest(_Strict):
    """``PUT /api/session``: what the user wants by default. What is left out stays."""

    claim_requests: Optional[bool] = None
    key_backed_up: Optional[bool] = Field(
        None, description="They have a copy of the store's key: don't remind them any more"
    )


class Group(Model):
    """A group, and what the caller is in it."""

    name: str
    group_id: str
    role: str
    open_count: int = Field(description="Requests that wait there, as the caller sees them")
    problem: Optional[str] = Field(description="Why its project can't be used")


class GroupList(Model):
    """``GET /api/groups``: the groups in which the caller has a role."""

    groups: List[Group]


class GroupRequest(_Strict):
    """``POST /api/groups``, ``PUT /api/groups/{name}``."""

    name: str


class DeleteGroupRequest(_Strict):
    """``POST /api/groups/{name}/delete``."""

    confirm: str = Field(description="The group's name")


class CopyWorkflowRequest(_Strict):
    """``POST /api/workflow-copies``."""

    file: str
    to_group: str
    name: Optional[str] = Field(None, description="The file there; default: as here")

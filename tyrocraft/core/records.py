"""The store's records as Pydantic models (ADR 0001, decision 5).

The stores in :mod:`tyrocraft.core` read and write these models (no ORM:
the store stays a document store; its adapters validate a document when reading
it and dump a model when writing it). :mod:`tyrocraft.application.models`
re-exports them as part of the use cases' contract.

A model remembers the keys it was built from and their order, and :func:`dump`
gives back only those, so documents and bodies keep their shape. Records allow
extra keys (older or newer documents load unchanged); keys that are not always
present are optional. Numbers that may be whole are :data:`Number`, so ``1``
doesn't become ``1.0``.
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

#: A JSON object without a fixed shape (a JSON Schema, a node's output, ...)
Object = Dict[str, Any]

#: A JSON number: whole numbers stay ``int``
Number = Union[int, float]

#: ``error_cause`` of a node execution lost when its worker stopped (the run goes on in another)
WORKER_STOPPED = "WorkerStopped"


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


class Record(Model):
    """A store record: the listed keys and any others the record holds."""

    model_config = ConfigDict(extra="allow")


class PromptUse(Model):
    """A task node that has a certain system prompt, in its workflow's newest version."""

    workflow_id: str
    node_id: str
    file: str = Field(description="The workflow's file")
    prompt_file: Optional[str] = Field(description="Where the prompt is from; null: inline")
    same_schema: bool = Field(
        description="Whether its output schema is that of the node the recommendation is for"
    )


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
    source: Optional[str] = Field(None, description="Who proposed it, if not a rule: see Decision")
    reason: Optional[str] = Field(None, description="Why it was proposed")
    system_prompt: Optional[str] = Field(None, description="The system prompt proposed, if any")
    replaces: Optional[str] = Field(None, description="The hash of the system prompt to change")
    uses: Optional[List[PromptUse]] = Field(
        None, description="With replaces: every node that still has that prompt"
    )
    save_as: Optional[str] = Field(
        None, description="With uses, if it can be applied to them: a path for the new prompt"
    )
    proposed_at: Optional[str] = None


class RecommendationItem(Record):
    """A recommendations Inbox item
    (``POST /api/recommendations/{workflow_id}/acknowledge|mark-applied|dismiss``)."""

    workflow_id: str
    status: str
    recommendations: List[Recommendation]
    proposed: Optional[List[Recommendation]] = Field(
        None, description="Those of them that were proposed, not found by the rules"
    )
    dismissed: Dict[str, Any] = Field(
        description="Those hidden: the evidence value each was dismissed or (accepted) applied at"
    )
    acknowledged_ids: List[str]
    opened_at: Optional[str] = None
    updated_at: Optional[str] = None


class Decision(Record):
    """What a person decided on a suggestion to improve a workflow."""

    decision_id: str
    at: str
    about: str = Field(description="lesson, lesson_change or recommendation")
    kind: str = Field(
        description="lesson: lesson; lesson_change: its action; recommendation: its kind"
    )
    source: str = Field(description="Who proposed it: rules, person, mcp or mcp:<name>")
    accepted: bool
    by: Optional[str] = None
    workflow_id: str
    node_id: Optional[str] = None
    item_id: str = Field(description="The lesson's or the recommendation's ID")
    lesson: Optional[str] = Field(None, description="The lesson it was about, as it was")
    text: Optional[str] = Field(None, description="The words suggested, or the recommendation")
    reason: Optional[str] = Field(None, description="Why it was suggested")
    value: Optional[Number] = Field(None, description="The recommendation's evidence value")


class EscalationAction(Record):
    """What a person can answer an escalation with."""

    id: str
    label: Optional[str] = None
    outcome: Optional[str] = None
    response_schema: Optional[Object] = Field(None, description="The response's JSON Schema")
    approves: Optional[List[str]] = Field(None, description="Nodes whose shown calls it approves")


class ApprovedCall(Record):
    """A tool node's call that an escalation shows, for its actions that approve it."""

    node_id: str
    server: Optional[str] = None
    tool: Optional[str] = None
    arguments: Optional[Object] = Field(None, description="None: not known when it was asked")
    used_at: Optional[str] = Field(None, description="When the node used the approval")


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
    calls: List[ApprovedCall] = Field(default_factory=list)
    status: str
    created_at: Optional[str] = None
    timeout_at: Optional[str] = None
    on_timeout: Optional[str] = None
    claimed_by: Optional[str] = None
    claimed_at: Optional[str] = None
    resolution: Optional[Resolution] = None
    presentation: Optional[str] = Field(None, description="How a run page asks (on a run)")
    control: bool = Field(False, description="Asked only as a random check of a condition's limit")
    checked_field: Optional[str] = Field(
        None,
        description="The empty field for which the node rejects without asking (auto_reject): "
        "asked as a random check of that",
    )


class EscalationEvent(Record):
    """An entry of an escalation's history."""

    escalation_id: str
    event: str
    by: Optional[str] = None
    at: str
    data: Object = Field(default_factory=dict)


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
    dry_run: Optional[bool] = Field(
        default=None, description="True for a dry run; absent for a real one"
    )
    status: str = Field(description="queued, running, suspended, succeeded, failed, ...")
    started_by: Optional[str] = Field(
        default=None, description="The user who started it; absent for a schedule, or without login"
    )
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    duration_ms: Optional[Number] = None
    nodes_executed: Optional[int] = None
    nodes_failed: Optional[int] = None
    error: Optional[str] = None
    rejected: Optional[bool] = Field(
        default=None, description="A failed run: whether it ended because a person rejected it"
    )
    assets: Optional[List[AssetRef]] = None
    parent_run_id: Optional[str] = Field(
        default=None, description="The run whose workflow node runs this one"
    )
    parent_node_id: Optional[str] = None
    resumed_from: Optional[str] = Field(
        default=None, description="The failed, cancelled or abandoned run this one resumes"
    )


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
    error_type: Optional[str] = Field(
        None,
        description="timeout, tool_error (the tool's own), ToolConnectionError, "
        "invalid_arguments or not_approved",
    )
    timeout_seconds: Optional[float] = Field(None, description="The limit that a timeout reached")
    side_effects: Optional[bool] = Field(
        None, description="Whether the tool changes something, if known"
    )
    duration_ms: Optional[Number] = None
    called_at: Optional[str] = None
    escalation_id: Optional[str] = Field(None, description="Where a person approved or rejected it")
    approved_by: Optional[str] = None
    unattended: Optional[bool] = Field(None, description="True: a project setting allowed it")


class LogRecord(Record):
    """A stored log record; ``seq`` numbers them in the order they were stored."""

    seq: Optional[int] = None  # none on records stored before they were numbered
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
    rejected: Optional[bool] = Field(default=None, description="It failed by a person's decision")
    model: Optional[str] = None
    total_tokens: Optional[int] = None
    escalation_id: Optional[str] = None
    child_run_id: Optional[str] = Field(default=None, description="A workflow node's run")
    payloads: List[Payload] = Field(default_factory=list)


class RunRecord(RunSummary):
    """A run record; ``nodes`` (its node executions) only when asked for."""

    nodes: List[RunNode] = Field(default_factory=list)


class Lessons(Model):
    """What a node execution's memory used and learned."""

    used: Any = None
    learned: Any = None
    attempts: Any = None
    group: Optional[str] = Field(None, description="lessons, control or null (none to get)")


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
    last_error: Optional[str] = Field(None, description="Why it failed, was skipped or waits")
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    catch_up: bool = Field(False, description="Start a run missed while no scheduler ran")
    bundled: Optional[str] = Field(None, description="Which of the shipped schedules it is")


class Event(Record):
    """An event-log entry; ``kind`` run, node or escalation add their fields."""

    seq: int
    kind: str
    run_id: Optional[str]
    status: Optional[str]
    at: str


class NodeMemory(Record):
    """The agent memory of a node execution: the lessons it used and learned."""

    run_id: str
    node_run_id: str
    node_id: Optional[str] = None
    used: List[Object] = Field(default_factory=list)
    learned: List[str] = Field(default_factory=list)
    attempts: int = 0
    group: Optional[str] = None
    share: Optional[float] = None
    fingerprint: Optional[str] = None
    recorded_at: Optional[str] = None

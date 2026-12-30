"""Workflow status logging.

:class:`WorkflowStatusLogger` records the status of every workflow run and of
every node execution, including nodes run inside groups, loops, switches and
conditionals. Each event is

- stored as a document in a :class:`~tyrocraft.core.nosql_engine.NoSQLEngine`
  (TinyDB in memory by default; pass a file-backed or other engine to keep the
  history), so runs can be queried afterwards, and
- emitted as a Python ``logging`` record on the ``tyrocraft.status``
  logger, with the stored document attached as ``record.status_event``.

Records hold metadata only (status, timings, attempts, errors, model,
endpoint host, token counts, a task node's confidence and whether it needs human review), never workflow input, node inputs or node outputs. MCP tool calls are
recorded the same way (server, tool, outcome, duration, argument and result
sizes), never their arguments or results. With agent memory, a node execution
also records the lessons its prompt got and those it learned
(:meth:`WorkflowStatusLogger.node_memory`): lessons are about the execution
process, but they are text from validation errors, which can quote parts of an
output. A task node execution's record also holds what its last LLM request
was built from (:meth:`WorkflowStatusLogger.node_request`): the LLM parameters
as sent, the validation errors its prompt quoted on a retry and those of its
response (which can likewise quote output), and hashes of its system prompt
and of the MCP tool definitions it was offered.

With ``capture_payloads=True`` (off by default) the logger also records the
workflow input and output and each node execution's input (a task node's,
after ``input_mapping``) and output, in a separate collection: values of keys
named in ``redact_keys`` are replaced by ``"[redacted]"`` at any depth, a
payload larger than ``max_payload_bytes`` of JSON is stored truncated, and
payloads stay until :meth:`WorkflowStatusLogger.purge_payloads` removes them.

Example:
    >>> from tyrocraft.core import WorkflowEngine, WorkflowStatusLogger
    >>> from tyrocraft.core.nosql_engine import open_store
    >>> status = WorkflowStatusLogger(store=open_store("./data/status.sqlite"))
    >>> engine = WorkflowEngine(llm_client=client, status_logger=status)
    >>> result = engine.execute(workflow, workflow_input)
    >>> run = status.get_run(result.metadata["run_id"])
    >>> failed = status.query(workflow_id="feedback_pipeline", status="failed")
"""

import asyncio
import json
import logging
import uuid
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

from .agent_memory import lesson_text
from .events import CLAIM, STARTED_WITH, STARTER, record_event
from .nosql_engine import NoSQLEngine, open_store
from .records import NodeMemory, Payload, RunNode, RunRecord, RunSummary, ToolCall
from .workflow_exceptions import RejectedError, is_rejection, root_cause

if TYPE_CHECKING:
    from .assets import Asset
    from .node_executor import NodeExecutionResult

STATUS_LOGGER_NAME = "tyrocraft.status"

RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
SKIPPED = "skipped"
# Human-in-the-loop (see tyrocraft.core.escalations): a run waiting for a
# person, a node waiting for one, a run that was cancelled, and a suspended
# run whose process stopped
SUSPENDED = "suspended"
WAITING = "waiting"
CANCELLED = "cancelled"
#: A run recorded before it starts, waiting for a worker (``workflow_queued``)
QUEUED = "queued"
ABANDONED = "abandoned"

#: The tag of a dry run; its record also has ``dry_run``, which a store query can filter on
DRY_RUN_TAG = "dry-run"

# Execution context of the node being started: the container node running it
# and the iteration of the nearest enclosing loop. Context variables keep this
# correct when nodes run in parallel threads (see WorkflowEngine).
current_parent_node: ContextVar[Optional[str]] = ContextVar("current_parent_node", default=None)
current_loop_iteration: ContextVar[Optional[int]] = ContextVar(
    "current_loop_iteration", default=None
)
# The checkpoint path of the node now running (core.checkpoints.path_key): the
# top-level node, then each enclosing container and loop iteration
current_path: ContextVar[Tuple[str, ...]] = ContextVar("current_path", default=())
# The node execution record of the node now running (links tool calls to it)
current_node_run_id: ContextVar[Optional[str]] = ContextVar("current_node_run_id", default=None)
# The workflow run now executing (links log records to it; see StoreLogHandler)
current_run_id: ContextVar[Optional[str]] = ContextVar("current_run_id", default=None)

_internal_log = logging.getLogger(__name__)


def _now() -> str:
    """Current UTC time as an ISO 8601 string (sortable as text)."""
    return datetime.now(UTC).isoformat()


def _iso(value: Union[str, datetime]) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat()
    return value


def _public(document: Dict[str, Any]) -> Dict[str, Any]:
    """A stored document without the store's own bookkeeping fields (_created_at, ...)."""
    return {k: v for k, v in document.items() if not k.startswith("_")}


def _flagged(run: Dict[str, Any]) -> Dict[str, Any]:
    """A run record, with ``dry_run`` if it is tagged as one (a real run has no such field)."""
    return {**run, "dry_run": True} if DRY_RUN_TAG in run["tags"] else run


#: Keys whose values captured payloads never store (matched case-insensitively)
DEFAULT_REDACT_KEYS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "access_token",
    "refresh_token",
    "private_key",
    "credential",
    "credentials",
)
REDACTED = "[redacted]"
#: Largest captured payload stored whole, in bytes of JSON
DEFAULT_MAX_PAYLOAD_BYTES = 1_000_000


def _redact(value: Any, keys: frozenset[str]) -> Any:
    """A copy of a JSON value with the values of the given keys replaced, at any depth."""
    if isinstance(value, dict):
        return {
            k: REDACTED if str(k).lower() in keys else _redact(v, keys) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, keys) for item in value]
    return value


def _duration_ms(started_at: str, finished_at: str) -> float:
    delta = datetime.fromisoformat(finished_at) - datetime.fromisoformat(started_at)
    return round(delta.total_seconds() * 1000, 3)


def was_rejected(node: Dict[str, Any]) -> bool:
    """Whether a failed node execution failed by a person's decision."""
    return node.get("status") == FAILED and (
        bool(node.get("rejected")) or node.get("error_cause") == RejectedError.__name__
    )


class WorkflowStatusLogger:
    """Records workflow and node execution status in a store and as log records.

    Args:
        store: NoSQL engine for the status documents (default: in-memory TinyDB)
        logger: Python logger for the status records
            (default: ``logging.getLogger("tyrocraft.status")``)
        runs_collection: Collection holding one document per workflow run
        nodes_collection: Collection holding one document per node execution
        tool_calls_collection: Collection holding one document per MCP tool call
        capture_payloads: Also record workflow and node inputs and outputs
            (default: off; metadata only)
        redact_keys: Keys whose values captured payloads store as
            ``"[redacted]"``, case-insensitively and at any depth (default:
            ``DEFAULT_REDACT_KEYS``)
        max_payload_bytes: Captured payloads larger than this (bytes of JSON)
            are stored truncated (default: 1 MB)
        payloads_collection: Collection holding one document per captured payload
        record_assets: Record on each run the version (hash, revision) of the
            workflow, schemas and prompts it used, and keep their content in
            ``snapshots_collection``, once per hash (default: on)
        snapshots_collection: Collection holding one document per asset content
        memory_collection: Collection holding, per node execution that used
            agent memory, the lessons in its prompt and the lessons it recorded
    """

    def __init__(
        self,
        store: Optional[NoSQLEngine] = None,
        logger: Optional[logging.Logger] = None,
        runs_collection: str = "workflow_runs",
        nodes_collection: str = "workflow_node_runs",
        tool_calls_collection: str = "workflow_tool_calls",
        capture_payloads: bool = False,
        redact_keys: Iterable[str] = DEFAULT_REDACT_KEYS,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        payloads_collection: str = "workflow_payloads",
        record_assets: bool = True,
        snapshots_collection: str = "asset_snapshots",
        memory_collection: str = "workflow_node_memory",
    ):
        self.store = store if store is not None else open_store()
        self.logger = logger or logging.getLogger(STATUS_LOGGER_NAME)
        self.runs_collection = runs_collection
        self.nodes_collection = nodes_collection
        self.tool_calls_collection = tool_calls_collection
        self.capture_payloads = capture_payloads
        self.redact_keys = frozenset(key.lower() for key in redact_keys)
        self.max_payload_bytes = max_payload_bytes
        self.payloads_collection = payloads_collection
        self.record_assets = record_assets
        self.snapshots_collection = snapshots_collection
        self.memory_collection = memory_collection

    # ------------------------------------------------------------------ events

    def workflow_queued(
        self,
        run_id: str,
        workflow_definition: Dict[str, Any],
        resumed_from: Optional[str] = None,
        started_by: Optional[Tuple[str, Optional[str]]] = None,
        claim: Optional[Dict[str, Any]] = None,
        token_id: Optional[str] = None,
    ) -> None:
        """Record a run that waits for a worker to start it (``workflow_started``);
        ``resumed_from``: the run it resumes; ``started_by``: ID and name of the user
        (``events.SCHEDULE`` and None for a schedule);
        ``claim``: for whom the requests of the run are claimed (``EscalationStore.may_claim``);
        ``token_id``: the personal token with which it was started."""
        record = _flagged({**self._run_record(run_id, workflow_definition), "status": QUEUED})
        if resumed_from is not None:
            record["resumed_from"] = resumed_from
        if started_by is not None:
            record[STARTER], name = started_by
            if name is not None:
                record["started_by"] = name
        if claim is not None:
            record[CLAIM] = claim
        if token_id is not None:
            record[STARTED_WITH] = token_id
        with self.store.transaction():
            self.store.insert(self.runs_collection, record)
            record_event(self.store, "run", run_id, QUEUED)

    def workflow_started(
        self,
        run_id: str,
        workflow_definition: Dict[str, Any],
        parent: Optional[Tuple[str, str]] = None,
        resumed_from: Optional[str] = None,
    ) -> None:
        """Record the start of a workflow run (a queued run's record is updated).

        ``parent``: the run and node ID of the workflow node that runs it, kept as
        ``parent_run_id`` and ``parent_node_id``; the run also gets the parent
        run's starter and tags (how it was started, e.g. ``dry-run``). ``resumed_from``: the run it
        resumes, if :meth:`workflow_queued` didn't record it (a child run).
        """
        record = self._run_record(run_id, workflow_definition)
        if resumed_from is not None:
            record["resumed_from"] = resumed_from
        if parent is not None:
            record["parent_run_id"], record["parent_node_id"] = parent
            above = self._run(parent[0])
            inherited = above.get("tags") or []
            record["tags"] += [tag for tag in inherited if tag not in record["tags"]]
            record.update(
                {k: above[k] for k in (STARTER, "started_by", CLAIM, STARTED_WITH) if k in above}
            )
        record = _flagged(record)
        with self.store.transaction():
            if not self.store.update(self.runs_collection, {"run_id": run_id}, record):
                self.store.insert(self.runs_collection, record)
            record_event(self.store, "run", run_id, RUNNING)
        self._emit(logging.INFO, "Workflow %s run %s started", record)

    @staticmethod
    def _run_record(run_id: str, workflow_definition: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "run_id": run_id,
            "workflow_id": workflow_definition.get("workflow_id", "unknown"),
            "workflow_name": workflow_definition.get("workflow_name"),
            "version": workflow_definition.get("version"),
            "execution_strategy": workflow_definition.get("execution_strategy"),
            "tags": list(workflow_definition.get("tags", [])),
            "status": RUNNING,
            "started_at": _now(),
        }

    def assets_used(self, run_id: str, assets: Iterable["Asset"]) -> None:
        """Record the asset versions a run used and snapshot their content.

        The run document gets ``assets``: ``kind``, ``path``, ``hash``,
        ``revision`` and ``source`` of each. Content is stored once per hash
        in :attr:`snapshots_collection`, so a run can be traced back to exactly
        what it ran even after the files or store revisions change. Callers
        check :attr:`record_assets` first.
        """
        used = list(assets)
        with self.store.transaction():
            for asset in used:
                self._snapshot(asset.hash, asset.kind, asset.content)
            self.store.update(
                self.runs_collection,
                {"run_id": run_id},
                {
                    "assets": [
                        {
                            "kind": asset.kind,
                            "path": asset.path,
                            "hash": asset.hash,
                            "revision": asset.revision,
                            "source": asset.source,
                        }
                        for asset in used
                    ]
                },
            )

    def _snapshot(self, content_hash: str, kind: str, content: str) -> None:
        """Store content once per hash in :attr:`snapshots_collection`."""
        if self.store.find_one(self.snapshots_collection, {"hash": content_hash}) is None:
            self.store.insert(
                self.snapshots_collection,
                {"hash": content_hash, "kind": kind, "content": content, "recorded_at": _now()},
            )

    def snapshot(self, content_hash: str) -> Optional[str]:
        """The content recorded for ``content_hash`` (see assets_used), or None."""
        document = self.store.find_one(self.snapshots_collection, {"hash": content_hash})
        return document["content"] if document else None

    def workflow_finished(
        self,
        run_id: str,
        success: bool,
        error: Optional[str] = None,
        nodes_executed: int = 0,
        nodes_failed: int = 0,
        cancelled: bool = False,
    ) -> None:
        """Record the end of a workflow run (``cancelled``: it was cancelled)."""
        status = CANCELLED if cancelled else SUCCEEDED if success else FAILED
        with self.store.transaction():
            run = self.store.find_one(self.runs_collection, {"run_id": run_id}) or {}
            finished_at = _now()
            update: Dict[str, Any] = {
                "status": status,
                "finished_at": finished_at,
                "duration_ms": _duration_ms(run.get("started_at", finished_at), finished_at),
                "nodes_executed": nodes_executed,
                "nodes_failed": nodes_failed,
                "error": error,
            }
            if status == FAILED:
                update["rejected"] = run_id in self._rejected([run_id])
            self.store.update(self.runs_collection, {"run_id": run_id}, update)
            record_event(self.store, "run", run_id, status)
        record = {**run, **update}
        self._emit(
            logging.INFO if success else logging.ERROR,
            "Workflow %s run %s " + status,
            record,
        )

    def run_suspended(self, run_id: str) -> None:
        """Record that the run waits for a person (an escalation is open)."""
        update = {"status": SUSPENDED, "heartbeat_at": _now()}
        with self.store.transaction():
            self.store.update(self.runs_collection, {"run_id": run_id}, update)
            record_event(self.store, "run", run_id, SUSPENDED)
        self._emit(logging.INFO, "Workflow %s run %s suspended", self._run(run_id))

    def run_resumed(self, run_id: str) -> None:
        """Record that the run no longer waits for anyone."""
        with self.store.transaction():
            self.store.update(self.runs_collection, {"run_id": run_id}, {"status": RUNNING})
            record_event(self.store, "run", run_id, RUNNING)
        self._emit(logging.INFO, "Workflow %s run %s resumed", self._run(run_id))

    def has_suspended_child(self, run_id: str) -> bool:
        """Whether a run that a workflow node of ``run_id`` runs is suspended."""
        query = {"parent_run_id": run_id, "status": SUSPENDED}
        return self.store.find_one(self.runs_collection, query) is not None

    def child_runs(self, run_id: str) -> List[RunSummary]:
        """The runs that workflow nodes of ``run_id`` run, oldest first."""
        runs = [
            RunSummary.model_validate(_public(r))
            for r in self.store.find(self.runs_collection, {"parent_run_id": run_id})
        ]
        return sorted(runs, key=lambda r: r.started_at or "")

    def node_child_run(self, node_run_id: str, child_run_id: str) -> None:
        """Record the run a workflow node execution runs, as its ``child_run_id``."""
        self._node_status(node_run_id, {"status": RUNNING, "child_run_id": child_run_id})

    def node_waiting(self, node_run_id: str, escalation_id: str) -> None:
        """Record that a node execution waits for a person (until node_finished)."""
        self._node_status(node_run_id, {"status": WAITING, "escalation_id": escalation_id})

    def node_resumed(self, node_run_id: str) -> None:
        """Record that a waiting node execution runs on."""
        self._node_status(node_run_id, {"status": RUNNING})

    def _node_status(
        self, node_run_id: str, update: Dict[str, Any], only_if_open: bool = False
    ) -> Optional[Dict[str, Any]]:
        """Apply ``update`` (with a ``status``) to a node record and log the event; the
        node record before the update (None if ``only_if_open`` and it was closed)."""
        query = {"node_run_id": node_run_id}
        with self.store.transaction():
            node = self.store.find_one(self.nodes_collection, query) or {}
            if only_if_open and node.get("status") not in (RUNNING, WAITING):
                return None
            self.store.update(self.nodes_collection, query, update)
            record_event(
                self.store,
                "node",
                node.get("run_id"),
                update["status"],
                node_run_id=node_run_id,
                node_id=node.get("node_id"),
            )
        return node

    def _run(self, run_id: str) -> Dict[str, Any]:
        return self.store.find_one(self.runs_collection, {"run_id": run_id}) or {"run_id": run_id}

    def node_started(self, run_id: str, workflow_id: Optional[str], node: Dict[str, Any]) -> str:
        """Record the start of a node execution.

        Returns:
            The id of the node execution record, for :meth:`node_finished`
        """
        record = {
            "node_run_id": uuid.uuid4().hex,
            "run_id": run_id,
            "workflow_id": workflow_id,
            "node_id": node.get("node_id", "unknown"),
            "node_type": node.get("node_type", "task"),
            "parent_node_id": current_parent_node.get(),
            "loop_iteration": current_loop_iteration.get(),
            "status": RUNNING,
            "started_at": _now(),
        }
        with self.store.transaction():
            self.store.insert(self.nodes_collection, record)
            record_event(
                self.store,
                "node",
                run_id,
                RUNNING,
                node_run_id=record["node_run_id"],
                node_id=record["node_id"],
            )
        self._emit(logging.DEBUG, "Node %s (run %s) started", record, key="node_id")
        return str(record["node_run_id"])

    def node_finished(
        self,
        node_run_id: str,
        result: Optional["NodeExecutionResult"] = None,
        error: Optional[BaseException] = None,
        only_if_open: bool = False,
    ) -> None:
        """Record the end of a node execution, from its result or the error it raised
        (``only_if_open``: only if its record is still running or waiting)."""
        node = self.store.find_one(self.nodes_collection, {"node_run_id": node_run_id}) or {}
        finished_at = _now()
        update: Dict[str, Any] = {
            "finished_at": finished_at,
            "duration_ms": _duration_ms(node.get("started_at", finished_at), finished_at),
        }
        rejected = is_rejection(error)
        if result is None:
            update.update(
                {
                    "status": FAILED,
                    "error": str(error) if error is not None else None,
                    "error_type": type(error).__name__ if error is not None else None,
                    "error_cause": type(root_cause(error)).__name__ if error is not None else None,
                }
            )
        else:
            metadata = result.metadata or {}
            skipped = metadata.get("skipped_due_to_error")
            if skipped is not None:
                status = SKIPPED
            else:
                status = SUCCEEDED if result.success else FAILED
            update.update(
                {
                    "status": status,
                    "attempts": result.attempts,
                    "error": skipped if skipped is not None else result.error,
                    "error_type": metadata.get("error_type"),
                    "error_cause": metadata.get("error_cause"),
                    "model": metadata.get("model"),
                    "endpoint_host": metadata.get("endpoint_host"),
                    "total_tokens": metadata.get("total_tokens"),
                    "tool_calls": metadata.get("tool_calls"),
                    "confidence": metadata.get("confidence"),
                    "requires_human_review": metadata.get("requires_human_review"),
                }
            )
            rejected = bool(metadata.get("rejected"))
        if rejected and update["status"] == FAILED:
            update["rejected"] = True
        if self._node_status(node_run_id, update, only_if_open) is None:
            return
        level = {SUCCEEDED: logging.INFO, SKIPPED: logging.WARNING}.get(
            update["status"], logging.ERROR
        )
        self._emit(level, "Node %s (run %s) " + update["status"], {**node, **update}, key="node_id")

    def tool_called(self, run_id: str, call: Dict[str, Any]) -> None:
        """Record one MCP tool call of the running node.

        Args:
            run_id: The workflow run
            call: Metadata of the call (workflow_id, node_id, server, tool, status,
                error_type, duration_ms, argument_chars, result_chars)
        """
        record = {
            **call,
            "tool_call_id": uuid.uuid4().hex,
            "run_id": run_id,
            "node_run_id": current_node_run_id.get(),
            "called_at": _now(),
        }
        self.store.insert(self.tool_calls_collection, record)
        level = logging.DEBUG if record.get("status") == SUCCEEDED else logging.WARNING
        self._emit(level, "Tool %s (run %s) " + str(record.get("status")), record, key="tool")

    # ------------------------------------------------------------------ queries

    def record_payload(
        self,
        run_id: str,
        kind: str,
        data: Any,
        node_run_id: Optional[str] = None,
        node_id: Optional[str] = None,
    ) -> None:
        """Record a captured input or output (``kind``) of a run or a node execution.

        Redacts ``redact_keys`` and truncates past ``max_payload_bytes``. A node
        execution keeps one payload per kind: a retry's input replaces the
        earlier one. Callers check :attr:`capture_payloads` first.
        """
        redacted = _redact(data, self.redact_keys)
        text = json.dumps(redacted, ensure_ascii=False, default=str)
        encoded = text.encode()
        document: Dict[str, Any] = {
            "run_id": run_id,
            "node_run_id": node_run_id,
            "node_id": node_id,
            "kind": kind,
            "size_bytes": len(encoded),
            "truncated": len(encoded) > self.max_payload_bytes,
            "data": None,
            "preview": None,
            "recorded_at": _now(),
        }
        if document["truncated"]:
            document["preview"] = encoded[: self.max_payload_bytes].decode(errors="ignore")
        else:
            document["data"] = json.loads(text)
        key = {"run_id": run_id, "node_run_id": node_run_id, "kind": kind}
        if not self.store.update(self.payloads_collection, key, document):
            self.store.insert(self.payloads_collection, document)

    def node_request(
        self,
        node_run_id: str,
        request: Dict[str, Any],
        snapshots: Iterable[Tuple[str, str, str]] = (),
    ) -> None:
        """Record on a task node execution what its last LLM request was built from.

        ``request`` holds the fields for the node's record (see
        :meth:`NodeExecutor._log_request`); ``snapshots`` are ``(hash, kind,
        content)`` stored once per hash, like asset content. A retried node
        keeps the request of its last attempt.
        """
        with self.store.transaction():
            for content_hash, kind, content in snapshots:
                self._snapshot(content_hash, kind, content)
            self.store.update(self.nodes_collection, {"node_run_id": node_run_id}, request)

    def node_memory(
        self,
        run_id: str,
        node_run_id: str,
        node_id: str,
        used: Optional[List[Dict[str, Any]]] = None,
        learned: Optional[List[str]] = None,
        group: Optional[str] = None,
        share: Optional[float] = None,
        fingerprint: Optional[str] = None,
    ) -> None:
        """Record the agent memory of a node execution, attempt by attempt.

        ``used``: the lessons one attempt put in its prompt, as recalled
        (``lesson``, the ``node_id`` that learned it, ``count`` of runs that had
        seen it); ``learned``: the lessons an attempt recorded. Each attempt of
        the node (a retry builds its prompt anew) adds the lessons not recorded
        yet; a used lesson keeps the ``attempt`` that first got it and its
        ``count`` then. ``group``: whether the execution got its lessons
        (``lessons``) or was picked to run without (``control``); that of the first
        attempt counts, as a retry may get the lesson of its own failure. So do its
        ``share`` (how probable ``control`` was) and ``fingerprint`` (of the node's prompt
        and output schema). The node's record gets the counts and, with a group, these three
        (``memory``).
        """
        with self.store.transaction():  # once or not at all, as it counts the attempts
            key = {"run_id": run_id, "node_run_id": node_run_id}
            document = self.store.find_one(self.memory_collection, key)
            if document is None:
                document = {
                    **key,
                    "node_id": node_id,
                    "used": [],
                    "learned": [],
                    "attempts": 0,
                    "recorded_at": _now(),
                }
                self.store.insert(self.memory_collection, document)
            changes: Dict[str, Any] = {}
            if used is not None:
                attempt = document["attempts"] + 1
                seen = {(m["node_id"], m["lesson"]) for m in document["used"]}
                changes["attempts"] = attempt
                if attempt == 1:
                    first = {"group": group, "share": share, "fingerprint": fingerprint}
                    changes.update({k: v for k, v in first.items() if v is not None})
                changes["used"] = document["used"] + [
                    {
                        "lesson": lesson_text(m),
                        "node_id": m["node_id"],
                        "count": m.get("count"),
                        "attempt": attempt,
                    }
                    for m in used
                    if (m["node_id"], lesson_text(m)) not in seen
                ]
            if learned is not None:
                changes["learned"] = list(dict.fromkeys([*document["learned"], *learned]))
            document = {**document, **changes}
            self.store.update(self.memory_collection, key, changes)
            counts: Dict[str, Any] = {k: len(document[k]) for k in ("used", "learned")}
            if "group" in document:
                drawn = ("group", "share", "fingerprint")
                counts.update({k: document[k] for k in drawn if k in document})
            self.store.update(
                self.nodes_collection, {"node_run_id": node_run_id}, {"memory": counts}
            )

    def get_node_memory(self, run_id: str, node_run_id: str) -> Optional[NodeMemory]:
        """The agent memory of a node execution (``used``, ``learned``), or None."""
        document = self.store.find_one(
            self.memory_collection, {"run_id": run_id, "node_run_id": node_run_id}
        )
        return NodeMemory.model_validate(_public(document)) if document is not None else None

    def get_payloads(
        self, run_id: str, node_run_id: Optional[str] = None, own: bool = False
    ) -> List[Payload]:
        """Captured payloads of a run (of one node execution with ``node_run_id``, only
        the run's own input and output with ``own``): inputs before outputs."""
        filters: Dict[str, Any] = {"run_id": run_id}
        if own or node_run_id is not None:
            filters["node_run_id"] = node_run_id
        return self._payloads(self.store.find(self.payloads_collection, filters))

    def get_payload_sizes(self, run_id: str) -> List[Payload]:
        """:meth:`get_payloads` of a run without their content (``data``, ``preview``)."""
        return self._payloads(
            self.store.find_without(
                self.payloads_collection, {"run_id": run_id}, ("data", "preview")
            )
        )

    @staticmethod
    def _payloads(documents: List[Dict[str, Any]]) -> List[Payload]:
        payloads = [Payload.model_validate(_public(p)) for p in documents]
        return sorted(payloads, key=lambda p: (p.recorded_at or "", p.kind != "input"))

    def purge_payloads(
        self, before: Optional[Union[str, datetime]] = None, run_id: Optional[str] = None
    ) -> int:
        """Delete captured payloads recorded before a time and/or of one run.

        Run, node and tool call records stay. At least one filter is required.

        Returns:
            The number of payloads deleted
        """
        filters: Dict[str, Any] = {}
        if before is not None:
            filters["recorded_at"] = {"$lt": _iso(before)}
        if run_id is not None:
            filters["run_id"] = run_id
        if not filters:
            raise ValueError("purge_payloads needs before or run_id")
        return self.store.delete(self.payloads_collection, filters)

    def get_run(self, run_id: str, include_nodes: bool = True) -> Optional[RunRecord]:
        """A workflow run with (by default) its node executions in start order."""
        run = self.store.find_one(self.runs_collection, {"run_id": run_id})
        if run is None:
            return None
        [run] = self.with_rejections([_public(run)])
        if include_nodes:
            run["nodes"] = self.get_node_runs(run_id)
        return RunRecord.model_validate(run)

    def get_node_runs(self, run_id: str) -> List[RunNode]:
        """Node execution records of a run, in start order."""
        nodes = self.store.find(self.nodes_collection, {"run_id": run_id})
        found = [RunNode.model_validate(_public(n)) for n in nodes]
        return sorted(found, key=lambda n: n.started_at or "")

    def get_node_run(self, run_id: str, node_run_id: str) -> Optional[RunNode]:
        """One node execution record of a run, or None."""
        node = self.store.find_one(
            self.nodes_collection, {"run_id": run_id, "node_run_id": node_run_id}
        )
        return RunNode.model_validate(_public(node)) if node is not None else None

    def get_tool_calls(self, run_id: str, node_run_id: Optional[str] = None) -> List[ToolCall]:
        """Tool call records of a run (or of one node execution), in call order."""
        filters = {"run_id": run_id}
        if node_run_id is not None:
            filters["node_run_id"] = node_run_id
        calls = [
            ToolCall.model_validate(_public(c))
            for c in self.store.find(self.tool_calls_collection, filters)
        ]
        return sorted(calls, key=lambda c: c.called_at or "")

    def query(
        self,
        workflow_id: Optional[str] = None,
        status: Optional[str] = None,
        since: Optional[Union[str, datetime]] = None,
        until: Optional[Union[str, datetime]] = None,
        limit: Optional[int] = None,
        finished_after: Optional[Union[str, datetime]] = None,
    ) -> List[RunSummary]:
        """Workflow runs matching the filters, most recent first.

        Args:
            workflow_id: Only runs of this workflow
            status: Only runs with this status (running, succeeded, failed)
            since: Only runs started at or after this time (datetime or ISO string)
            until: Only runs started before this time (datetime or ISO string)
            limit: Maximum number of runs to return
            finished_after: Only runs that ended after this time (datetime or ISO string)
        """
        filters: Dict[str, Any] = {}
        if workflow_id is not None:
            filters["workflow_id"] = workflow_id
        if status is not None:
            filters["status"] = status
        started: Dict[str, str] = {}
        if since is not None:
            started["$gte"] = _iso(since)
        if until is not None:
            started["$lt"] = _iso(until)
        if started:
            filters["started_at"] = started
        if finished_after is not None:
            filters["finished_at"] = {"$gt": _iso(finished_after)}
        if limit is not None:
            found = self.store.find_latest(self.runs_collection, filters, "started_at", limit)
        else:
            found = self.store.find(self.runs_collection, filters)
            found = sorted(found, key=lambda r: r.get("started_at") or "", reverse=True)
        return [RunSummary.model_validate(_public(r)) for r in self.with_rejections(found)]

    def with_rejections(self, runs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Run documents, the failed ones with whether a person ``rejected`` them, also those
        recorded before that was."""
        unknown = [r["run_id"] for r in runs if r.get("status") == FAILED and "rejected" not in r]
        rejected = self._rejected(unknown)
        return [
            {**r, "rejected": True} if r["run_id"] in rejected and "rejected" not in r else r
            for r in runs
        ]

    def _rejected(self, run_ids: List[str]) -> Set[str]:
        """Those of the failed runs that a person's rejection ended: of the node that
        failed last."""
        if not run_ids:
            return set()
        last: Dict[str, Dict[str, Any]] = {}
        failed = {"run_id": {"$in": run_ids}, "status": FAILED}
        for node in self.store.find(self.nodes_collection, failed):
            known = last.get(node["run_id"])
            if known is None or (node.get("finished_at") or "") >= (known.get("finished_at") or ""):
                last[node["run_id"]] = node
        return {run_id for run_id, node in last.items() if was_rejected(node)}

    # ------------------------------------------------------------------ helpers

    def _emit(self, level: int, message: str, record: Dict[str, Any], key: str = "") -> None:
        if not self.logger.isEnabledFor(level):
            return
        name = record.get(key or "workflow_id", "unknown")
        self.logger.log(
            level,
            message,
            name,
            record.get("run_id"),
            extra={"status_event": _public(record)},
        )


def report_status(method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Call a status logger method; a failure is logged and never breaks the workflow. If only the
    connection to the store was lost, it is called once more: a run would never end otherwise."""
    try:
        try:
            return method(*args, **kwargs)
        except Exception as e:
            store = getattr(getattr(method, "__self__", None), "store", None)
            if not (isinstance(store, NoSQLEngine) and store.undone(e)):
                raise
        return method(*args, **kwargs)
    except Exception:
        _internal_log.warning("Workflow status logging failed", exc_info=True)
        return None


async def report_status_async(method: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """:func:`report_status` in a thread: async code never blocks its loop on the store."""
    return await asyncio.to_thread(report_status, method, *args, **kwargs)

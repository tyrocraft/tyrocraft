"""Agent memory: lessons from earlier node runs, injected into the next run.

After a task node runs, :func:`extract_lessons` turns its execution metadata
into short lessons about the execution process (outputs rejected by validation,
outputs flagged for human review). :class:`NodeMemory` stores them in a
:class:`~agent_framework.core.nosql_engine.NoSQLEngine` and, on the node's next
run, its most relevant lessons are appended to the system prompt.

- **Process only**: lessons come from execution metadata, never from workflow
  input, node inputs or node outputs.
- **Isolated**: lessons are keyed by ``(workflow_id, version, node_id)``. A node
  sees only its own lessons; with ``workflow_scope`` it also sees those of the
  other nodes of the same workflow version. Nothing is shared across workflows,
  and a new workflow ``version`` starts with no lessons.
- **Relevance**: a lesson counts once per workflow run (``run_id``), so a loop
  repeating an error does not inflate it. Lessons are ranked by that count, then
  by when they were last seen.

Example:
    >>> from agent_framework.core import NodeMemory, WorkflowEngine
    >>> from agent_framework.core.nosql_engine import TinyDBEngine
    >>> memory = NodeMemory(store=TinyDBEngine("./data/memory.json"))
    >>> engine = WorkflowEngine(llm_client=client, memory=memory)
"""

import threading
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional

from .nosql_engine import NoSQLEngine, open_store

DEFAULT_MAX_INJECTED = 5
MAX_LESSON_LENGTH = 300


def extract_lessons(metadata: Any) -> List[str]:
    """Lessons about the execution process from an AgentComponent's ExecutionMetadata.

    Errors of invalid input are not lessons for the node: its input comes from
    upstream. Repeated errors give one lesson each.
    """
    lessons: List[str] = []
    if metadata.input_valid:
        for error in metadata.validation_errors:
            lessons.append(f"Output was rejected by validation: {error}")
    if metadata.requires_human_review:
        lessons.append("Output was flagged for human review.")
    return list(dict.fromkeys(_truncate(lesson) for lesson in lessons))


def _truncate(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_LESSON_LENGTH else text[: MAX_LESSON_LENGTH - 1] + "…"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def format_prompt(lessons: List[Dict[str, Any]], node_id: str) -> str:
    """The "Lessons from previous runs" prompt section of recalled lessons ("" without any).

    Lessons of other nodes (``workflow_scope``) are marked ``[node_id]``.
    """
    if not lessons:
        return ""
    lines = [
        f"- {m['lesson']}" if m["node_id"] == node_id else f"- [{m['node_id']}] {m['lesson']}"
        for m in lessons
    ]
    return (
        "\n\n## Lessons from previous runs\n"
        "Avoid these problems seen in earlier runs:\n" + "\n".join(lines)
    )


class NodeMemory:
    """Stores lessons per workflow node and recalls the most relevant ones.

    Args:
        store: NoSQL engine for the lessons (default: in-memory TinyDB); any
            :class:`NoSQLEngine` works, e.g. a file-backed TinyDB or your own backend
        collection: Collection holding one document per distinct lesson of a node
    """

    def __init__(self, store: Optional[NoSQLEngine] = None, collection: str = "agent_memories"):
        self.store = store if store is not None else open_store()
        self.collection = collection
        # Reading and updating a lesson's count must not interleave between threads
        self._lock = threading.Lock()

    def record(
        self,
        workflow_id: str,
        version: Optional[str],
        node_id: str,
        lessons: List[str],
        run_id: str,
        node_run_id: Optional[str] = None,
    ) -> None:
        """Store lessons of a node run; a lesson already stored counts once more per run."""
        now = _now()
        with self._lock:
            for lesson in lessons:
                key = {
                    "workflow_id": workflow_id,
                    "version": version,
                    "node_id": node_id,
                    "lesson": lesson,
                }
                existing = self.store.find_one(self.collection, key)
                if existing is None:
                    document = {**key, "count": 1, "first_seen": now}
                    document.update(last_seen=now, last_run_id=run_id, node_run_id=node_run_id)
                    self.store.insert(self.collection, document)
                    continue
                update: Dict[str, Any] = {
                    "last_seen": now,
                    "last_run_id": run_id,
                    "node_run_id": node_run_id,
                }
                if existing.get("last_run_id") != run_id:
                    update["count"] = existing.get("count", 0) + 1
                self.store.update_one(self.collection, key, update)

    def recall(
        self,
        workflow_id: str,
        version: Optional[str],
        node_id: str,
        limit: int = DEFAULT_MAX_INJECTED,
        workflow_scope: bool = False,
    ) -> List[Dict[str, Any]]:
        """The node's top lessons, then (with workflow_scope) the top lessons of its
        workflow's other nodes; each list holds at most ``limit`` lessons."""
        scope = {"workflow_id": workflow_id, "version": version}
        recalled = self._top({**scope, "node_id": node_id}, limit)
        if workflow_scope:
            recalled += self._top({**scope, "node_id": {"$ne": node_id}}, limit)
        return recalled

    def prompt(
        self,
        workflow_id: str,
        version: Optional[str],
        node_id: str,
        limit: int = DEFAULT_MAX_INJECTED,
        workflow_scope: bool = False,
    ) -> str:
        """A "Lessons from previous runs" prompt section, or "" when there are none."""
        return format_prompt(
            self.recall(workflow_id, version, node_id, limit, workflow_scope), node_id
        )

    def clear(
        self, workflow_id: str, version: Optional[str] = None, node_id: Optional[str] = None
    ) -> int:
        """Delete the lessons of a workflow, optionally of one version and/or node.

        Returns:
            The number of lessons deleted
        """
        query: Dict[str, Any] = {"workflow_id": workflow_id}
        if version is not None:
            query["version"] = version
        if node_id is not None:
            query["node_id"] = node_id
        with self._lock:
            return self.store.delete(self.collection, query)

    def _top(self, query: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []
        found = self.store.find(self.collection, query)
        found.sort(key=lambda m: (m.get("count", 0), m.get("last_seen", "")), reverse=True)
        return [{k: v for k, v in m.items() if not k.startswith("_")} for m in found[:limit]]

"""Agent memory: lessons from earlier node runs, injected into the next run.

After a task node runs, :func:`extract_lessons` turns its execution metadata
into short lessons about the execution process (the rules of the output schema
that outputs broke). :class:`NodeMemory` stores them in a
:class:`~agent_framework.core.nosql_engine.NoSQLEngine` and, on the node's next
run, its most relevant lessons are appended to the system prompt.

- **Process only**: lessons come from execution metadata, never from workflow
  input, node inputs or node outputs: a lesson names the field and the rule of
  the output schema, not the value that was rejected.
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

import json
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Tuple

from .agent_component import CUT_OFF_ERROR, DERIVED_FIELD_ERROR
from .nosql_engine import NoSQLEngine, open_store

DEFAULT_MAX_INJECTED = 5
MAX_LESSON_LENGTH = 300
#: Lessons of another format are not used: the first ones quoted output values
LESSON_FORMAT = 2


def extract_lessons(metadata: Any, output_schema: Dict[str, Any]) -> List[str]:
    """Lessons about the execution process from an AgentComponent's ExecutionMetadata.

    One per mistake: which field of the output broke which rule of the schema
    (see :func:`lesson_from_error`). Errors of invalid input are not lessons for
    the node: its input comes from upstream.
    """
    if not metadata.input_valid:
        return []
    lessons = (lesson_from_error(error, output_schema) for error in metadata.validation_errors)
    return list(dict.fromkeys(_truncate(lesson) for lesson in lessons))


def lesson_from_error(error: str, schema: Dict[str, Any]) -> str:
    """What a validation error of an output teaches, in the words of the output schema.

    The error quotes the rejected output, which must not reach later prompts:
    only its schema path is used, and the field and the rule are read from the
    schema there (list indices and the keys of dynamic objects become ``*``).
    """
    if error.startswith(CUT_OFF_ERROR):
        return "The response was cut off by the token limit: keep it shorter."
    if error.startswith(DERIVED_FIELD_ERROR):
        return f"`{error[len(DERIVED_FIELD_ERROR) :].split(chr(39))[0]}` must not be empty."
    message, marker, path = error.rpartition(" (schema path: ")
    if not marker:
        return "The response must be one valid JSON object and nothing else."
    try:
        fields, rule, value = _locate(schema, path[:-1].split("."))
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return "The output must match the output schema."
    if rule == "required":
        missing = next(
            (n for n in value if message.endswith(f"{n!r} is a required property")), None
        )
        if missing is not None:
            return f"`{'.'.join([*fields, missing])}` is required but was missing."
    subject = f"`{'.'.join(fields)}`" if fields else "The output"
    return f"{subject} {_requirement(rule, value)}."


def _locate(schema: Dict[str, Any], path: List[str]) -> Tuple[List[str], str, Any]:
    """The field, the rule and the rule's value at a schema path (split at its dots)."""
    fields: List[str] = []
    node = _dereference(schema, schema)
    i = 0
    while i < len(path) - 1:
        keyword, i = path[i], i + 1
        child = node[keyword]
        if keyword in ("properties", "patternProperties", "dependencies"):
            # A name may contain dots itself
            end = next(j for j in range(i + 1, len(path)) if ".".join(path[i:j]) in child)
            name = ".".join(path[i:end])
            child, i = child[name], end
            if keyword != "dependencies":
                fields.append(name if keyword == "properties" else "*")
        elif keyword in ("items", "additionalItems", "contains", "additionalProperties"):
            fields.append("*")
        if isinstance(child, list):  # items per position, anyOf, oneOf, allOf
            child, i = child[int(path[i])], i + 1
        node = _dereference(child, schema)
    return fields, path[-1], node[path[-1]]


def _dereference(node: Any, schema: Dict[str, Any]) -> Any:
    """The schema a local ``$ref`` stands for (error paths leave ``$ref`` out)."""
    while "$ref" in node:
        target: Any = schema
        for part in node["$ref"].removeprefix("#/").split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        node = target
    return node


def _requirement(rule: str, value: Any) -> str:
    """What a rule of a JSON Schema asks for."""
    if rule == "enum":
        return "must be one of: " + ", ".join(json.dumps(v, ensure_ascii=False) for v in value)
    if rule == "type":
        return "must be of type " + (" or ".join(value) if isinstance(value, list) else value)
    if rule == "additionalProperties" and value is False:
        return "must only have the properties its schema lists"
    if isinstance(value, dict) or (isinstance(value, list) and rule != "required"):
        return f"must meet the rule {rule} of its schema"  # a schema in itself: too long
    return f"must meet the rule {rule}: {json.dumps(value, ensure_ascii=False)}"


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
        # No other thread or process may write between reading a count and updating it
        with self.store.transaction():
            for lesson in lessons:
                key = {
                    "workflow_id": workflow_id,
                    "version": version,
                    "node_id": node_id,
                    "lesson": lesson,
                    "format": LESSON_FORMAT,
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
        scope = {"workflow_id": workflow_id, "version": version, "format": LESSON_FORMAT}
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
        """Delete the lessons of a workflow, optionally of one version and/or node
        (those of an earlier format too, which are kept but never used).

        Returns:
            The number of lessons deleted
        """
        query: Dict[str, Any] = {"workflow_id": workflow_id}
        if version is not None:
            query["version"] = version
        if node_id is not None:
            query["node_id"] = node_id
        return self.store.delete(self.collection, query)

    def _top(self, query: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
        if limit <= 0:
            return []
        found = self.store.find(self.collection, query)
        found.sort(key=lambda m: (m.get("count", 0), m.get("last_seen", "")), reverse=True)
        return [{k: v for k, v in m.items() if not k.startswith("_")} for m in found[:limit]]

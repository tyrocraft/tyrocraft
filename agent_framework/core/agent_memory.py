"""Agent memory: lessons from earlier node runs, injected into the next run.

After a task node runs, :func:`extract_lessons` turns its execution metadata
into short lessons about the execution process (the rules of the output schema
that outputs broke, those of the input schema of a later node included: see
:func:`lesson_for_upstream`). :class:`NodeMemory` stores them in a
:class:`~agent_framework.core.nosql_engine.NoSQLEngine` and, on the node's next
run, its most relevant lessons are appended to the system prompt.

- **Process only**: lessons come from execution metadata, never from workflow
  input, node inputs or node outputs: a lesson names the field and the rule of
  the output schema, not the value that was rejected.
- **Isolated**: lessons are kept per ``(workflow_id, node_id)``. A node sees only
  its own lessons; with ``workflow_scope`` it also sees those of the other nodes
  of the workflow. Nothing is shared across workflows.
- **Current**: a lesson holds for the system prompt and output schema it was
  learned with (its ``fingerprint``), whatever the workflow's version, and
  retires after :data:`DEFAULT_RETIRE_AFTER` runs without the mistake, until the
  mistake is made again. Pinned lessons always stay.
- **Relevance**: a lesson counts once per workflow run (``run_id``), so a loop
  repeating an error does not inflate it. Lessons are ranked by that count, a run
  counting half as much :data:`SCORE_HALF_LIFE` runs later.
- **Effect**: a lesson knows how many executions had it in their prompt
  (``injected``) and how many of those made the mistake again (``recurred``).
  A random share of the executions runs without its lessons, so analytics can
  tell whether lessons help (:func:`in_control_group`).

Example:
    >>> from agent_framework.core import NodeMemory, WorkflowEngine
    >>> from agent_framework.core.nosql_engine import TinyDBEngine
    >>> memory = NodeMemory(store=TinyDBEngine("./data/memory.json"))
    >>> engine = WorkflowEngine(llm_client=client, memory=memory)
"""

import json
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .agent_component import CUT_OFF_ERROR, DERIVED_FIELD_ERROR
from .assets import content_hash
from .nosql_engine import NoSQLEngine, open_store

DEFAULT_MAX_INJECTED = 5
#: Share of the node executions with lessons that run without them, to compare
DEFAULT_CONTROL_SHARE = 0.1
#: The groups compared: executions that got their lessons, and those that did not
LESSONS_GROUP, CONTROL_GROUP = "lessons", "control"
#: Runs in a row without the mistake after which a lesson is no longer used
DEFAULT_RETIRE_AFTER = 30
#: Runs after which a mistake counts half as much for the ranking
SCORE_HALF_LIFE = 10
MAX_LESSON_LENGTH = 300
#: Lessons of another format are not used: the first ones quoted output values
LESSON_FORMAT = 2


def extract_lessons(metadata: Any, output_schema: Dict[str, Any]) -> List[str]:
    """Lessons about the execution process from an AgentComponent's ExecutionMetadata.

    One per mistake: which field of the output broke which rule of the schema
    (see :func:`lesson_from_error`). Errors of invalid input are lessons for the
    node it comes from (:func:`lesson_for_upstream`).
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
    if " (schema path: " not in error:
        return "The response must be one valid JSON object and nothing else."
    try:
        fields, requirement = _broken_rule(error, schema)
    except _UNKNOWN_PATH:
        return "The output must match the output schema."
    return f"{_quoted(fields)} {requirement}."


def lesson_for_upstream(
    error: str, input_schema: Dict[str, Any], input_mapping: Dict[str, Any], node_id: str
) -> Optional[Tuple[str, str]]:
    """What an error of a node's input teaches the node that made it: its ID and the lesson.

    None if the field does not come straight from another node's output (from the
    workflow input, through a ``transform``, or perhaps from a ``default``).
    """
    try:
        fields, requirement = _broken_rule(error, input_schema)
        mapping = input_mapping[fields[0]]
        source = mapping["from"].removeprefix("${").removesuffix("}").split(".")
    except _UNKNOWN_PATH:
        return None
    if source[0] in ("workflow_input", "available") or "transform" in mapping:
        return None
    if "default" in mapping:
        return None
    path = source[2:] if source[1:2] == ["output"] else source[1:]
    subject = _quoted([*path, *fields[1:]])
    return source[0], _truncate(f"{subject} {requirement} (node `{node_id}` takes it as input).")


#: Raised for an error whose schema path does not lead to a field of the schema
_UNKNOWN_PATH = (AttributeError, IndexError, KeyError, TypeError, ValueError)


def _broken_rule(error: str, schema: Dict[str, Any]) -> Tuple[List[str], str]:
    """The path of the field a schema validation error is about, and what the schema asks of it."""
    message, _, path = error.rpartition(" (schema path: ")
    fields, rule, value = _locate(schema, path[:-1].split("."))
    if rule == "required":
        for name in value:
            if message.endswith(f"{name!r} is a required property"):
                return [*fields, name], "is required but was missing"
    return fields, _requirement(rule, value)


def _quoted(fields: List[str]) -> str:
    return f"`{'.'.join(fields)}`" if fields else "The output"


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


def fingerprint(system_prompt: str, output_schema: Dict[str, Any]) -> str:
    """Identifies what a node asks its LLM for: lessons hold until this changes."""
    return content_hash(json.dumps([system_prompt, output_schema], sort_keys=True))


def in_control_group(node_run_id: str, share: float) -> bool:
    """Whether a node execution runs without its lessons: at random, with the given
    probability, but the same for every retry of the execution."""
    return int(content_hash(node_run_id)[:8], 16) < share * 16**8


def _score(lesson: Dict[str, Any], runs: int) -> float:
    """How often the mistake was made, earlier runs counting less, as of the node's
    ``runs``-th run."""
    age: int = runs - lesson["seen_at"]
    return float(lesson["score"] * 0.5 ** (age / SCORE_HALF_LIFE))


class NodeMemory:
    """Stores lessons per workflow node and recalls the most relevant ones.

    ``collection`` holds one document per distinct lesson of a node: ``lesson``,
    the ``fingerprint`` of the node it was learned with, ``count`` (runs with the
    mistake), ``injected`` (executions with the lesson in their first prompt or a
    retry's), ``recurred`` (those that made the mistake all the same) and
    ``pinned``. ``<collection>_nodes`` counts each node's ``runs``, by which
    lessons age.

    Args:
        store: NoSQL engine for the lessons (default: in-memory TinyDB); any
            :class:`NoSQLEngine` works, e.g. a file-backed TinyDB or your own backend
        collection: Collection of the lessons
    """

    def __init__(self, store: Optional[NoSQLEngine] = None, collection: str = "agent_memories"):
        self.store = store if store is not None else open_store()
        self.collection = collection
        self.nodes_collection = f"{collection}_nodes"

    def record(
        self,
        workflow_id: str,
        node_id: str,
        fingerprint: str,
        lessons: List[str],
        run_id: str,
        node_run_id: Optional[str] = None,
        used: Sequence[Dict[str, Any]] = (),
    ) -> None:
        """Store what a node execution taught; call it for clean ones too (no lessons).

        A lesson already stored counts once more per run. ``used``: the lessons
        the execution's prompt had, as recalled.
        """
        now = _now()
        node = {"workflow_id": workflow_id, "node_id": node_id, "fingerprint": fingerprint}
        # No other thread or process may write between reading a count and updating it
        with self.store.transaction():
            runs = self._count_run(node, run_id, now)
            for lesson in lessons:
                self._learn(node, lesson, runs, run_id, node_run_id, now)
            for lesson in (m["lesson"] for m in used if m["node_id"] == node_id):
                key, stored = self._stored(node, lesson)
                if stored is not None:
                    recurred = stored["recurred"] + (lesson in lessons)
                    effect = {"injected": stored["injected"] + 1, "recurred": recurred}
                    self.store.update_one(self.collection, key, effect)

    def teach(
        self,
        workflow_id: str,
        node_id: str,
        lesson: str,
        run_id: str,
        node_run_id: Optional[str] = None,
        fingerprint: Optional[str] = None,
        used: bool = False,
    ) -> bool:
        """Store a lesson for a node that ran before and was recorded then: its
        output turned out to be wrong later in the run.

        ``fingerprint``: the node's (default: that of its latest run); ``used``:
        whether the node had the lesson in its prompt. ``node_run_id``: the
        execution that found the mistake. Returns False, storing nothing, for a
        node that has not run with memory.
        """
        query = {"workflow_id": workflow_id, "node_id": node_id}
        if fingerprint is not None:
            query["fingerprint"] = fingerprint
        with self.store.transaction():
            states = self.store.find(self.nodes_collection, query)
            if not states:
                return False
            state = max(states, key=lambda s: str(s["last_run_at"]))
            node = {**query, "fingerprint": state["fingerprint"]}
            key, stored = self._stored(node, lesson)
            if used and stored is not None and stored["last_run_id"] != run_id:
                self.store.update_one(self.collection, key, {"recurred": stored["recurred"] + 1})
            self._learn(node, lesson, state["runs"], run_id, node_run_id, _now())
        return True

    def _learn(
        self,
        node: Dict[str, Any],
        lesson: str,
        runs: int,
        run_id: str,
        node_run_id: Optional[str],
        now: str,
    ) -> None:
        """Store a lesson of the node's ``runs``-th run, or count it once more per run."""
        key, existing = self._stored(node, lesson)
        update: Dict[str, Any] = {
            "fingerprint": node["fingerprint"],
            "last_seen": now,
            "last_run_id": run_id,
            "node_run_id": node_run_id,
            "seen_at": runs,
        }
        if existing is None:
            document = {**key, "count": 1, "score": 1.0, "injected": 0, "recurred": 0}
            document.update(pinned=False, first_seen=now, **update)
            self.store.insert(self.collection, document)
            return
        if existing["last_run_id"] != run_id:
            update["count"] = existing["count"] + 1
            update["score"] = _score(existing, runs) + 1
        self.store.update_one(self.collection, key, update)

    def _stored(
        self, node: Dict[str, Any], lesson: str
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """The key and document of a node's lesson; a pinned one holds for any fingerprint."""
        key = {**node, "lesson": lesson, "format": LESSON_FORMAT}
        anywhere = {k: v for k, v in key.items() if k != "fingerprint"}
        pinned = self.store.find_one(self.collection, {**anywhere, "pinned": True})
        if pinned is not None:
            return {**key, "fingerprint": pinned["fingerprint"]}, pinned
        return key, self.store.find_one(self.collection, key)

    def _count_run(self, node: Dict[str, Any], run_id: str, now: str) -> int:
        """Count the run for the node (once); how many it had with this fingerprint."""
        state = self.store.find_one(self.nodes_collection, node)
        if state is None:
            self.store.insert(
                self.nodes_collection,
                {**node, "runs": 1, "last_run_id": run_id, "last_run_at": now},
            )
            return 1
        runs: int = state["runs"] + (state["last_run_id"] != run_id)
        update = {"runs": runs, "last_run_id": run_id, "last_run_at": now}
        self.store.update_one(self.nodes_collection, node, update)
        return runs

    def recall(
        self,
        workflow_id: str,
        node_id: str,
        fingerprint: Optional[str] = None,
        limit: int = DEFAULT_MAX_INJECTED,
        workflow_scope: bool = False,
        retire_after: int = DEFAULT_RETIRE_AFTER,
    ) -> List[Dict[str, Any]]:
        """The node's top lessons, then (with workflow_scope) the top lessons of its
        workflow's other nodes; each list holds at most ``limit`` lessons.

        Pinned lessons come first. The others must have been learned with the
        node's ``fingerprint`` (default, and for other nodes: that of its latest
        run) and are left out once ``retire_after`` runs in a row did not make the
        mistake (0: never).
        """
        if limit <= 0:
            return []
        query: Dict[str, Any] = {"workflow_id": workflow_id}
        if not workflow_scope:
            query["node_id"] = node_id
        runs: Dict[Tuple[str, str], int] = {}
        current: Dict[str, str] = {}
        states = self.store.find(self.nodes_collection, query)
        for state in sorted(states, key=lambda s: str(s["last_run_at"])):
            runs[state["node_id"], state["fingerprint"]] = state["runs"]
            current[state["node_id"]] = state["fingerprint"]
        if fingerprint is not None:
            current[node_id] = fingerprint
        found = []
        for m in self.store.find(self.collection, {**query, "format": LESSON_FORMAT}):
            now = runs.get((m["node_id"], m["fingerprint"]), m["seen_at"])
            fresh = not retire_after or now - m["seen_at"] < retire_after
            if m["pinned"] or (fresh and m["fingerprint"] == current.get(m["node_id"])):
                found.append(((m["pinned"], _score(m, now), m["last_seen"]), m))
        found.sort(key=lambda item: item[0], reverse=True)
        own: Dict[str, Dict[str, Any]] = {}  # by lesson
        others: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for _, m in found:
            lesson = {k: v for k, v in m.items() if not k.startswith("_")}
            if m["node_id"] == node_id:
                own.setdefault(m["lesson"], lesson)
            else:
                others.setdefault((m["node_id"], m["lesson"]), lesson)
        return [*list(own.values())[:limit], *list(others.values())[:limit]]

    def clear(self, workflow_id: str, node_id: Optional[str] = None) -> int:
        """Delete the lessons of a workflow or of one of its nodes (those of an
        earlier format too, which are kept but never used).

        Returns:
            The number of lessons deleted
        """
        query: Dict[str, Any] = {"workflow_id": workflow_id}
        if node_id is not None:
            query["node_id"] = node_id
        with self.store.transaction():
            self.store.delete(self.nodes_collection, query)
            return self.store.delete(self.collection, query)

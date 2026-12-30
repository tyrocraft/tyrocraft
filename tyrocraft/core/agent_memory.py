"""Agent memory: lessons from earlier node runs, injected into the next run.

After a task node runs, :func:`extract_lessons` turns its execution metadata
into short lessons about the execution process (the rules of the output schema
that outputs broke, those of the input schema of a later node included: see
:func:`lesson_for_upstream`). :class:`NodeMemory` stores them in a
:class:`~tyrocraft.core.nosql_engine.NoSQLEngine` and, on the node's next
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
- **People**: with ``learn_from_people``, the note of a person that made a failed
  node succeed, and an output a person provided for it, are proposed as lessons. So are
  the reason a person gave at a human node (:func:`lesson_from_reason`), and which fields
  of a draft people edited there in :data:`EDITED_RUNS` runs (:func:`lessons_from_edits`).
  They may hold business data, so a person must approve them first. An ``approved``
  lesson names no mistake to count: it holds for any prompt and schema, stays until it
  is deleted, and is left out for the control group like learned ones, unlike pinned ones.
- **Effect**: a lesson knows how many executions had it in their prompt
  (``injected``) and how many of those made the mistake again (``recurred``).
  A random share of the executions runs without its lessons, so analytics can
  tell whether lessons help (:func:`in_control_group`): half of the first ones with a
  prompt and output schema, then fewer (:meth:`NodeMemory.control_share`).
- **Decisions**: what people decide on proposed lessons and lesson changes goes to
  the decision log (:mod:`.decisions`).

Example:
    >>> from tyrocraft.core import NodeMemory, WorkflowEngine
    >>> from tyrocraft.core.nosql_engine import open_store
    >>> memory = NodeMemory(store=open_store("./data/memory.sqlite"))
    >>> engine = WorkflowEngine(llm_client=client, memory=memory)
"""

import json
import uuid
from datetime import UTC, datetime
from typing import Any, Collection, Dict, List, Optional, Sequence, Set, Tuple, cast

from .agent_component import CUT_OFF_ERROR, DERIVED_FIELD_ERROR
from .assets import content_hash
from .decisions import record_decision, source_of
from .lessons_effect import TRIAL_EXECUTIONS, TRIAL_SHARE, repeated_z, z_score
from .mappings import copied_path, mapping_paths
from .nosql_engine import NoSQLEngine, open_store

DEFAULT_MAX_INJECTED = 5
#: Share of the node executions with lessons that run without them, to compare, once the
#: first ones have told whether lessons help (:meth:`NodeMemory.control_share`)
DEFAULT_CONTROL_SHARE = 0.1
#: The groups compared: executions that got their lessons, and those that did not
LESSONS_GROUP, CONTROL_GROUP = "lessons", "control"
#: What it takes to say before the end of the trial that lessons help: executions in each group,
#: and how sure it must be
_TRIAL_MIN_EXECUTIONS, _TRIAL_CERTAINTY = 10, 0.95
#: Runs in a row without the mistake after which a lesson is no longer used
DEFAULT_RETIRE_AFTER = 30
#: Runs after which a mistake counts half as much for the ranking
SCORE_HALF_LIFE = 10
MAX_LESSON_LENGTH = 300
#: Runs in which people edited the same field of a node's output before that is proposed as
#: a lesson: a single edit may just add what the model couldn't know
EDITED_RUNS = 3
#: The fields of a response at a human node that hold a person's reason
REASON_FIELDS = ("reason", "note")
#: The choice in a list of reasons that says nothing: the reason is what was typed with it
OTHER_REASON = "Other"
#: The same for what people write or provide
MAX_NOTE_LENGTH = 1000
#: A lesson in use; one from a person that waits for approval; one that did not get it
ACTIVE, PROPOSED, REJECTED = "active", "proposed", "rejected"
#: A lesson change that waits for a person
OPEN = "open"
#: Lessons of another format are not used: the first ones quoted output values
LESSON_FORMAT = 2
#: What :meth:`NodeMemory.propose_change` can do to a lesson, by the status it must have
CHANGES = {
    "reword": ACTIVE,
    "merge": ACTIVE,
    "delete": ACTIVE,
    "approve": PROPOSED,
    "reject": PROPOSED,
}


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
    workflow input, a fixed value or a text, through a ``transform``, or perhaps from a ``default``).
    """
    try:
        fields, requirement = _broken_rule(error, input_schema)
        mapping = input_mapping[fields[0]]
        source = _source(mapping)
    except _UNKNOWN_PATH:
        return None
    if source is None or "default" in mapping:
        return None
    subject = _quoted([*source[1], *fields[1:]])
    return source[0], _truncate(f"{subject} {requirement} (node `{node_id}` takes it as input).")


def given_reasons(response: Any, ignored: Collection[str] = ()) -> List[str]:
    """The texts of a response's :data:`REASON_FIELDS`, except the ``ignored`` ones: one chosen
    from a list, but not :data:`OTHER_REASON`, and what was typed."""
    if not isinstance(response, dict):
        return []
    given = [response.get(name) for name in REASON_FIELDS if name not in ignored]
    texts = [text.strip() for text in given if isinstance(text, str)]
    return [text for text in texts if text and text.casefold() != OTHER_REASON.casefold()]


def lesson_from_reason(input_mapping: Dict[str, Any], response: Any) -> Optional[Tuple[str, str]]:
    """The reason a person gave at a human node, for the node whose output they were shown:
    its ID and the lesson.

    None without a text in one of the :data:`REASON_FIELDS` (one that is part of what was
    shown is no reason), or if the data shown comes from several nodes or none.
    """
    reason = ": ".join(given_reasons(response, ignored=input_mapping))
    sources = source_nodes(input_mapping)
    return (sources.pop(), reason) if reason and len(sources) == 1 else None


def source_nodes(input_mapping: Dict[str, Any]) -> Set[str]:
    """The nodes whose output an ``input_mapping`` reads."""
    read = [path.split(".")[0] for m in input_mapping.values() for path in mapping_paths(m)]
    return set(read) - {"workflow_input", "available"}


def lessons_from_edits(
    input_mapping: Dict[str, Any], shown: Dict[str, Any], response: Any
) -> List[Tuple[str, str]]:
    """What a person's edits at a human node teach the nodes that wrote the fields: their IDs
    and the lessons, which name the field and not its values.

    An edited field has the name of one that was ``shown`` and another value. Filling an
    empty one is no edit, and one with a ``transform`` or ``default`` may not be the node's.
    """
    if not isinstance(response, dict):
        return []
    found = []
    for name, mapping in input_mapping.items():
        if name not in response or shown.get(name) in (None, "", [], {}, response[name]):
            continue
        source = _source(mapping)
        if source is None or "default" in mapping:
            continue
        subject = _quoted(source[1]) if source[1] else "your output"
        lesson = f"People often correct {subject} before it is used: check it with extra care."
        found.append((source[0], _truncate(lesson)))
    return found


def _source(mapping: Dict[str, Any]) -> Optional[Tuple[str, List[str]]]:
    """The node an ``input_mapping`` entry takes its value from and the path in its output;
    None for the workflow input, the available models and tools, and a value that isn't
    passed on as it is."""
    source = (copied_path(mapping) or "workflow_input").split(".")
    if source[0] in ("workflow_input", "available"):
        return None
    return source[0], source[2:] if source[1:2] == ["output"] else source[1:]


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


def _truncate(text: str, length: int = MAX_LESSON_LENGTH) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= length else text[: length - 1] + "…"


def lesson_from_output(output: Any) -> str:
    """The lesson proposed when a person provided the output of a failed node: an example."""
    example = json.dumps(output, ensure_ascii=False)
    return f"Example of a correct output, provided by a person: {example}"


def lesson_text(lesson: Dict[str, Any]) -> str:
    """A lesson's text in prompts: as edited by a person, or as learned."""
    return str(lesson.get("text") or lesson["lesson"])


def _now() -> str:
    return datetime.now(UTC).isoformat()


def format_prompt(lessons: List[Dict[str, Any]], node_id: str) -> str:
    """The "Lessons from previous runs" prompt section of recalled lessons ("" without any).

    Lessons of other nodes (``workflow_scope``) are marked ``[node_id]``.
    """
    if not lessons:
        return ""
    lines = [
        f"- {lesson_text(m)}" if m["node_id"] == node_id else f"- [{m['node_id']}] {lesson_text(m)}"
        for m in lessons
    ]
    return (
        "\n\n## Lessons from previous runs\n"
        "Take these lessons and problems of earlier runs into account:\n" + "\n".join(lines)
    )


def fingerprint(system_prompt: str, output_schema: Dict[str, Any]) -> str:
    """Identifies what a node asks its LLM for: lessons hold until this changes."""
    return content_hash(json.dumps([system_prompt, output_schema], sort_keys=True))


def checked_lesson(text: str, name: str = "lesson") -> str:
    """A lesson's text on one line.

    Raises:
        ValueError: It is empty or too long
    """
    text = " ".join(text.split())
    if not text or len(text) > MAX_NOTE_LENGTH:
        raise ValueError(f"A {name} has 1 to {MAX_NOTE_LENGTH} characters, not {len(text)}")
    return text


def in_control_group(node_run_id: str, share: float) -> bool:
    """Whether a node execution runs without its lessons: at random, with the given
    probability, but the same for every retry of the execution."""
    return int(content_hash(node_run_id)[:8], 16) < share * 16**8


def _trial_over(trial: Sequence[int]) -> bool:
    """Whether a node's first executions, as a stratum of :mod:`.lessons_effect`, are enough:
    all there should be, or lessons clearly help. If they do harm, it goes on: the control
    group is better off."""
    passed, taught, other, control = trial
    if taught + control >= TRIAL_EXECUTIONS:
        return True
    _, z = repeated_z([(passed, taught, other, control)])
    return min(taught, control) >= _TRIAL_MIN_EXECUTIONS and z > z_score(_TRIAL_CERTAINTY)


def _score(lesson: Dict[str, Any], runs: int) -> float:
    """How often the mistake was made, earlier runs counting less, as of the node's
    ``runs``-th run."""
    age: int = runs - lesson["seen_at"]
    return float(lesson["score"] * 0.5 ** (age / SCORE_HALF_LIFE))


def _new_lesson(status: str, now: str) -> Dict[str, Any]:
    return {
        "lesson_id": uuid.uuid4().hex,
        "status": status,
        "pinned": False,
        "count": 1,
        "score": 1.0,
        "injected": 0,
        "recurred": 0,
        "first_seen": now,
    }


class LessonConflict(ValueError):
    """The lesson's state doesn't allow this (already approved or rejected)."""


class NodeMemory:
    """Stores lessons per workflow node and recalls the most relevant ones.

    ``collection`` holds one document per distinct lesson of a node: ``lesson``,
    the ``fingerprint`` of the node it was learned with, ``count`` (runs with the
    mistake), ``injected`` (executions with the lesson in their first prompt or a
    retry's), ``recurred`` (those that made the mistake all the same) and
    ``pinned``. ``<collection>_nodes`` counts each node's ``runs``, by which
    lessons age, and what its first executions with and without lessons told (``trial``),
    ``<collection>_edits`` the runs in which people edited its output.

    Args:
        store: NoSQL engine for the lessons (default: in-memory TinyDB); any
            :class:`NoSQLEngine` works, e.g. a SQLite store or your own backend
        collection: Collection of the lessons
    """

    def __init__(self, store: Optional[NoSQLEngine] = None, collection: str = "agent_memories"):
        self.store = store if store is not None else open_store()
        self.collection = collection
        self.nodes_collection = f"{collection}_nodes"
        self.edits_collection = f"{collection}_edits"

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

    def propose(
        self,
        workflow_id: str,
        node_id: str,
        lesson: str,
        run_id: str,
        node_run_id: Optional[str] = None,
        proposed_by: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Store what a person told or gave a node as a lesson that waits for approval
        (:meth:`review`); the lesson. It may hold business data, so it is not used before.
        The same lesson is not proposed again once it was approved or rejected."""
        lesson = _truncate(lesson, MAX_NOTE_LENGTH)
        now = _now()
        key = {
            "workflow_id": workflow_id,
            "node_id": node_id,
            "fingerprint": "",  # holds for any prompt once approved
            "lesson": lesson,
            "format": LESSON_FORMAT,
        }
        seen = {"last_seen": now, "last_run_id": run_id, "node_run_id": node_run_id, "seen_at": 0}
        with self.store.transaction():
            existing = self.store.find_one(self.collection, key)
            if existing is None:
                document = {**key, **_new_lesson(PROPOSED, now), **seen, "proposed_by": proposed_by}
                self.store.insert(self.collection, document)
            elif existing["last_run_id"] != run_id:
                self.store.update_one(
                    self.collection, key, {**seen, "count": existing["count"] + 1}
                )
            return cast(Dict[str, Any], self.store.find_one(self.collection, key))

    def propose_from_human_node(
        self,
        workflow_id: str,
        node_id: str,
        lesson: str,
        run_id: str,
        node_run_id: Optional[str] = None,
        proposed_by: Optional[str] = None,
        after_runs: int = 1,
    ) -> bool:
        """:meth:`propose` what a person's answer at a human node teaches the node whose output
        they were shown, once ``after_runs`` runs with its latest prompt and schema did;
        whether it was proposed. Never for a node that has not run with memory."""
        node = {"workflow_id": workflow_id, "node_id": node_id}
        with self.store.transaction():
            states = self.store.find(self.nodes_collection, node)
            if not states:
                return False
            latest = max(states, key=lambda s: str(s["last_run_at"]))["fingerprint"]
            if after_runs > 1:
                key = {**node, "fingerprint": latest, "lesson": lesson}
                seen = self.store.find_one(self.edits_collection, key)
                runs = 1 if seen is None else seen["runs"] + (seen["last_run_id"] != run_id)
                if seen is None:
                    self.store.insert(
                        self.edits_collection, {**key, "runs": runs, "last_run_id": run_id}
                    )
                else:
                    self.store.update_one(
                        self.edits_collection, key, {"runs": runs, "last_run_id": run_id}
                    )
                if runs < after_runs:
                    return False
            self.propose(workflow_id, node_id, lesson, run_id, node_run_id, proposed_by)
        return True

    def lessons(
        self, workflow_id: Optional[str] = None, status: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """The stored lessons, newest first, of all workflows or one, with any status or one.

        Each has ``current`` (it holds for its node's latest prompt and schema) and
        ``clean_runs`` (runs in a row without the mistake) added.
        """
        query: Dict[str, Any] = {} if workflow_id is None else {"workflow_id": workflow_id}
        latest: Dict[Tuple[str, str], str] = {}
        runs: Dict[Tuple[str, str, str], int] = {}
        for state in sorted(
            self.store.find(self.nodes_collection, query), key=lambda s: str(s["last_run_at"])
        ):
            node = (state["workflow_id"], state["node_id"])
            latest[node] = state["fingerprint"]
            runs[(*node, state["fingerprint"])] = state["runs"]
        if status is not None:
            query["status"] = status
        found = []
        for m in self.store.find(self.collection, {**query, "format": LESSON_FORMAT}):
            node = (m["workflow_id"], m["node_id"])
            total = runs.get((*node, m["fingerprint"]), m["seen_at"])
            found.append(
                {
                    **{k: v for k, v in m.items() if not k.startswith("_")},
                    "current": m["pinned"]
                    or bool(m.get("approved"))
                    or m["fingerprint"] == latest.get(node),
                    "clean_runs": total - m["seen_at"],
                }
            )
        return sorted(found, key=lambda m: str(m["last_seen"]), reverse=True)

    def nodes(self) -> List[Dict[str, Any]]:
        """Each node that ran with memory: ``workflow_id``, ``node_id`` and, of its latest
        prompt and schema, the ``fingerprint``, ``runs``, ``last_run_id`` and ``last_run_at``."""
        latest = {
            (state["workflow_id"], state["node_id"]): state
            for state in sorted(
                self.store.find(self.nodes_collection, {}), key=lambda s: str(s["last_run_at"])
            )
        }
        return [
            {k: v for k, v in state.items() if not k.startswith("_")} for state in latest.values()
        ]

    def get(self, lesson_id: str) -> Dict[str, Any]:
        """The lesson with this ID.

        Raises:
            KeyError: There is none
        """
        lesson = self.store.find_one(self.collection, {"lesson_id": lesson_id})
        if lesson is None:
            raise KeyError(lesson_id)
        return {k: v for k, v in lesson.items() if not k.startswith("_")}

    def review(
        self,
        lesson_id: str,
        approve: bool,
        responder: Optional[str] = None,
        text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Approve a proposed lesson, so that it is used from now on, or reject it; the lesson.

        ``text``: what the prompt gets instead of the proposed lesson as it is.

        Raises:
            KeyError: No such lesson
            LessonConflict: It was approved or rejected before
            ValueError: The text is empty or too long
        """
        changes: Dict[str, Any] = {
            "status": ACTIVE if approve else REJECTED,
            "approved": approve,
            "reviewed_by": responder,
            "reviewed_at": _now(),
            "proposed_change": None,
        }
        if approve and text is not None:
            changes["text"] = checked_lesson(text)
        with self.store.transaction():
            lesson = self.get(lesson_id)
            if (status := lesson["status"]) != PROPOSED:
                raise LessonConflict(f"The lesson is {status}, it does not wait for approval")
            self._decided("lesson", "lesson", lesson, lesson, approve, responder)
            self.store.update_one(self.collection, {"lesson_id": lesson_id}, changes)
            return self.get(lesson_id)

    def change(
        self, lesson_id: str, text: Optional[str] = None, pinned: Optional[bool] = None
    ) -> Dict[str, Any]:
        """Change a lesson's text in prompts or (un)pin it; the lesson.

        Raises:
            KeyError: No such lesson
            LessonConflict: It is not in use (proposed or rejected)
            ValueError: The text is empty or too long
        """
        changes: Dict[str, Any] = (
            {} if text is None else {"text": checked_lesson(text), "proposed_change": None}
        )
        if pinned is not None:
            changes["pinned"] = pinned
        with self.store.transaction():
            lesson = self.get(lesson_id)
            if (status := lesson["status"]) != ACTIVE:
                raise LessonConflict(f"The lesson is {status}, not in use")
            if pinned is False and not lesson["fingerprint"]:
                changes["approved"] = True  # from a person: used on, but measured
            if changes:
                self.store.update_one(self.collection, {"lesson_id": lesson_id}, changes)
            return self.get(lesson_id)

    def propose_change(
        self,
        lesson_id: str,
        action: str,
        reason: str,
        proposed_by: Optional[str] = None,
        text: Optional[str] = None,
        duplicates: Sequence[str] = (),
    ) -> Dict[str, Any]:
        """Propose a change of a lesson, which nothing follows from before a person accepts
        it (:meth:`review_change`); the lesson, with its ``proposed_change``.

        ``action``: ``reword`` (to ``text``), ``merge`` (delete the ``duplicates``, other
        lessons of the node; ``text``: words for all), ``delete``, or for a proposed lesson
        ``approve`` (``text``: in other words) or ``reject``. One that was declined is not
        proposed again: the lesson is returned as it is.

        Raises:
            KeyError: No such lesson, or duplicate
            LessonConflict: Its status doesn't allow this, or another change waits
            ValueError: Another action, or a text, reason or duplicates that don't fit it
        """
        if action not in CHANGES:
            raise ValueError(f"action must be one of {', '.join(CHANGES)}")
        if text is not None and action in ("delete", "reject"):
            raise ValueError(f"To {action} a lesson takes no text")
        if text is None and action == "reword":
            raise ValueError("To reword a lesson takes a text")
        if bool(duplicates) != (action == "merge"):
            raise ValueError("duplicates are the lessons to merge into this one")
        content: Dict[str, Any] = {
            "action": action,
            "text": None if text is None else checked_lesson(text),
            "duplicates": [],
        }
        reason = checked_lesson(reason, "reason")
        with self.store.transaction():
            lesson = self.get(lesson_id)
            if lesson["status"] != CHANGES[action]:
                raise LessonConflict(f"To {action} a lesson, it must be {CHANGES[action]}")
            for duplicate_id in dict.fromkeys(duplicates):
                duplicate = self.get(duplicate_id)
                if duplicate_id == lesson_id or any(
                    duplicate[key] != lesson[key] for key in ("workflow_id", "node_id")
                ):
                    raise ValueError("duplicates are other lessons of the same node")
                if duplicate["status"] == REJECTED:
                    raise LessonConflict("A rejected lesson can't be merged")
                content["duplicates"].append(
                    {"lesson_id": duplicate_id, "text": lesson_text(duplicate)}
                )
            before = lesson.get("proposed_change") or {}
            if before and all(before[key] == value for key, value in content.items()):
                return lesson
            if before.get("status") == OPEN:
                raise LessonConflict("Another change of this lesson waits for a person")
            change = {
                "change_id": uuid.uuid4().hex,
                "status": OPEN,
                **content,
                "reason": reason,
                "proposed_by": proposed_by,
                "proposed_at": _now(),
            }
            self.store.update_one(
                self.collection, {"lesson_id": lesson_id}, {"proposed_change": change}
            )
            return self.get(lesson_id)

    def review_change(
        self,
        lesson_id: str,
        change_id: str,
        accept: bool,
        responder: Optional[str] = None,
        text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Make a proposed change of a lesson, or decline it; the lesson (as it was, if
        deleted). ``text``: other words than the proposed ones.

        Merging deletes the duplicates whose text hasn't changed since it was proposed; the
        lesson is pinned or approved if one of them was.

        Raises:
            KeyError: No such lesson
            LessonConflict: That change doesn't wait any more
            ValueError: The text is empty or too long
        """
        with self.store.transaction():
            lesson = self.get(lesson_id)
            change = lesson.get("proposed_change") or {}
            if (change.get("change_id"), change.get("status")) != (change_id, OPEN):
                raise LessonConflict("This change does not wait any more")
            reviewed: Dict[str, Any] = {
                "proposed_change": {
                    **change,
                    "status": "accepted" if accept else "declined",
                    "reviewed_by": responder,
                    "reviewed_at": _now(),
                }
            }
            action = change["action"]
            self._decided("lesson_change", action, lesson, change, accept, responder)
            text = change["text"] if text is None else text
            if accept and action == "delete":
                self.delete(lesson_id)
                return {**lesson, **reviewed}
            if accept and CHANGES[action] == PROPOSED:
                self.review(lesson_id, action == "approve", responder, text)
            elif accept:
                pinned = approved = False
                for merged in change["duplicates"]:
                    query = {"lesson_id": merged["lesson_id"]}
                    duplicate = self.store.find_one(self.collection, query)
                    if duplicate and lesson_text(duplicate) == merged["text"]:
                        pinned = pinned or duplicate["pinned"]
                        approved = approved or bool(duplicate.get("approved"))
                        self.delete(merged["lesson_id"])
                self.change(lesson_id, text, pinned or None)
                if approved:
                    reviewed["approved"] = True
            self.store.update_one(self.collection, {"lesson_id": lesson_id}, reviewed)
            return self.get(lesson_id)

    def _decided(
        self,
        about: str,
        kind: str,
        lesson: Dict[str, Any],
        suggestion: Dict[str, Any],
        accepted: bool,
        responder: Optional[str],
    ) -> None:
        """Log what a person decided on ``suggestion``: the proposed lesson, or its change."""
        record_decision(
            self.store,
            about,
            kind,
            source_of(suggestion.get("proposed_by")),
            accepted,
            responder,
            lesson["workflow_id"],
            lesson["node_id"],
            lesson["lesson_id"],
            lesson=lesson_text(lesson),
            text=suggestion.get("text"),
            reason=suggestion.get("reason"),
        )

    def delete(self, lesson_id: str) -> bool:
        """Delete a lesson; whether there was one."""
        return self.store.delete_one(self.collection, {"lesson_id": lesson_id})

    def count_old(self, workflow_id: Optional[str] = None) -> int:
        """How many lessons of the first format, which quoted output values and are
        never used, the store still holds."""
        return self.store.count(self.collection, self._old(workflow_id))

    def delete_old(self, workflow_id: Optional[str] = None) -> int:
        """Delete them (see :meth:`count_old`); how many there were."""
        return self.store.delete(self.collection, self._old(workflow_id))

    @staticmethod
    def _old(workflow_id: Optional[str]) -> Dict[str, Any]:
        query: Dict[str, Any] = {"format": {"$exists": False}}
        return query if workflow_id is None else {**query, "workflow_id": workflow_id}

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
            self.store.insert(self.collection, {**key, **_new_lesson(ACTIVE, now), **update})
            return
        if existing["last_run_id"] != run_id:
            update["count"] = existing["count"] + 1
            update["score"] = _score(existing, runs) + 1
        self.store.update_one(self.collection, key, update)

    def _stored(
        self, node: Dict[str, Any], lesson: str
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """The key and document of a node's lesson; a pinned or approved one holds for any
        fingerprint."""
        key = {**node, "lesson": lesson, "format": LESSON_FORMAT}
        anywhere = {k: v for k, v in key.items() if k != "fingerprint"}
        for always in ("pinned", "approved"):
            found = self.store.find_one(self.collection, {**anywhere, always: True})
            if found is not None:
                return {**key, "fingerprint": found["fingerprint"]}, found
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

    def control_share(self, workflow_id: str, node_id: str, fingerprint: str) -> float:
        """The share of the node's executions to run without lessons, where the workflow sets
        none: :data:`~.lessons_effect.TRIAL_SHARE` for its first
        :data:`~.lessons_effect.TRIAL_EXECUTIONS` with this prompt and output schema, or until
        lessons clearly help, then :data:`DEFAULT_CONTROL_SHARE`."""
        node = {"workflow_id": workflow_id, "node_id": node_id, "fingerprint": fingerprint}
        trial = (self.store.find_one(self.nodes_collection, node) or {}).get("trial")
        return DEFAULT_CONTROL_SHARE if trial and _trial_over(trial) else TRIAL_SHARE

    def count_trial(
        self, workflow_id: str, node_id: str, fingerprint: str, group: str, first_pass: bool
    ) -> None:
        """Count an execution that was drawn with :data:`~.lessons_effect.TRIAL_SHARE`, after
        :meth:`record`: its group, and whether its first answer was valid. Late ones, drawn
        before the trial was over, don't count."""
        node = {"workflow_id": workflow_id, "node_id": node_id, "fingerprint": fingerprint}
        with self.store.transaction():
            state = self.store.find_one(self.nodes_collection, node)
            trial = list((state or {}).get("trial") or (0, 0, 0, 0))
            if state is None or _trial_over(trial):
                return
            first = 0 if group == LESSONS_GROUP else 2
            trial[first] += first_pass
            trial[first + 1] += 1
            self.store.update_one(self.nodes_collection, node, {"trial": trial})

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

        Pinned lessons come first. Approved ones rank like a mistake just made once. The
        others must have been learned with the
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
        for m in self.store.find(
            self.collection, {**query, "format": LESSON_FORMAT, "status": ACTIVE}
        ):
            now = runs.get((m["node_id"], m["fingerprint"]), m["seen_at"])
            fresh = not retire_after or now - m["seen_at"] < retire_after
            always = m["pinned"] or m.get("approved")
            if always or (fresh and m["fingerprint"] == current.get(m["node_id"])):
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
            self.store.delete(self.edits_collection, query)
            return self.store.delete(self.collection, query)

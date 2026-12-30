"""Evaluation of the improvement workflow's suggestions (:mod:`.evaluation`): do they help?

After the training cases, the model step of the bundled ``improve_target.json`` reviews each
workflow by what the evaluation's store knows about it, as a scheduled improvement does. What
a person would accept in the Inbox is applied to a copy. Then the test cases run with the
original (the ``baseline``) and the copy (the ``variant``), each with its lessons. Both have the
same output schemas: the workflow describes changes of them only in words, so nobody can apply
them without a person, and a looser schema can't pass for an improvement.
"""

import json
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from ..core import NodeMemory
from ..core.agent_memory import checked_lesson
from ..core.prompt_loader import PromptLoader
from ..core.recommendations import MAX_PROMPT_LENGTH
from ..core.schema_loader import SchemaLoader
from ..core.subworkflows import PREBUILT_WORKFLOWS_DIR
from .errors import ApplicationError
from .evaluation import (
    BASELINE,
    IMPROVEMENTS,
    RESULTS,
    VARIANT,
    CaseSet,
    Evaluation,
    FrozenMemory,
    PartOfStore,
    Progress,
    Record,
    always_with_lessons,
    problems,
)
from .improvement_targets import WORKFLOW, Improvement
from .workflow_export import inline_references

SUGGEST = "suggest"
#: As the schedules of the improvement workflows ask for
MAX_SUGGESTIONS = 3
PROPOSED_BY = "improvement"
COPY = "improved/"


class _ForAPerson(ValueError):
    """In a project it would wait for a person, but it can't be applied here."""


@dataclass
class ImprovementEvaluation(Evaluation):
    """Do the improvement workflow's suggestions help? See the module."""

    kind: str = field(default=IMPROVEMENTS, init=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self.copy = PartOfStore(self.store, COPY)
        self.copied = NodeMemory(self.copy)

    def _prepare(self, case_set: CaseSet) -> Iterator[Progress]:
        """Let the improvement workflow review a workflow, once, and apply what it suggests."""
        key = [case_set.name, SUGGEST]
        if not self._missing(key):
            return
        evidence = self._evidence(case_set)
        if evidence is None:
            self._keep({"key": json.dumps(key), "suggestions": [], "definition": None})
            return
        definition = _analyst()
        given = {"evidence": evidence, "max_suggestions": MAX_SUGGESTIONS}
        ran = self._execute(key, given, definition, self.copied)
        if not ran.valid and not ran.answered:
            raise ApplicationError(f"The improvement step got no answer: {ran.error}")
        with self.store.transaction():
            self.store.refresh()
            if self._missing(key):
                self._apply(key, case_set, ran.run_id, ran.output, ran.models)
        yield self._progress(f"{case_set.name}: improving")

    def _evidence(self, case_set: CaseSet) -> Optional[Record]:
        """What the improvement workflow would get; None if it wouldn't review the workflow."""
        definition = case_set.definition
        workflow_id = definition["workflow_id"]
        target = f"{WORKFLOW}:{workflow_id}"
        found = Improvement(self.status, {workflow_id: definition})
        if target not in [t["target_id"] for t in found.targets()]:
            return None
        nodes = found.evidence(
            target, lambda d: inline_references(d, SchemaLoader(), PromptLoader())
        )
        # As the MCP server gives it: JSON
        whole: Record = json.loads(json.dumps({"target_id": target, "nodes": nodes}, default=str))
        return whole

    def _apply(
        self, key: List[str], case_set: CaseSet, run_id: str, output: Any, models: List[str]
    ) -> None:
        """Take the original's lessons over and apply the suggestions, in one transaction."""
        workflow_id = case_set.definition["workflow_id"]
        self.copied.clear(workflow_id)
        # With the state of the nodes: it decides which lessons are retired and how they rank
        for mine, copied in (
            (self.memory.collection, self.copied.collection),
            (self.memory.nodes_collection, self.copied.nodes_collection),
        ):
            self.copy.delete(copied, {"workflow_id": workflow_id})
            for found in self.store.find(mine, {"workflow_id": workflow_id}):
                self.copy.insert(copied, {k: v for k, v in found.items() if not k.startswith("_")})
        improved = deepcopy(case_set.definition)
        suggestions: List[Record] = []
        waiting: Set[Optional[Tuple[str, ...]]] = (
            set()
        )  # what a person would still have to decide on: one change of each
        for what, suggestion in _suggestions(output):
            why = None
            about = _about(what, suggestion)
            merged = [("lesson change", str(each)) for each in suggestion.get("duplicates") or ()]
            if waiting.intersection([about, *merged]):
                why = "Another suggestion about the same comes first"
            elif suggestion["priority"] > MAX_SUGGESTIONS:
                why = f"The improvement workflow only makes the first {MAX_SUGGESTIONS}"
            else:
                try:
                    changed = self._changed(what, suggestion, case_set, improved)
                except _ForAPerson as error:
                    why = str(error)
                    waiting.add(about)
                except (ApplicationError, KeyError, ValueError) as error:
                    why = str(error) or type(error).__name__
                else:
                    improved = changed
                    if about:
                        waiting.add(about)
            suggestions.append(
                {
                    "what": what,
                    "text": _one_line(_in_words(what, suggestion)),
                    "reason": suggestion["reason"] if "reason" in suggestion else None,
                    "applied": why is None,
                    "why_not": why and _one_line(why),
                }
            )
        self._keep(
            {
                "key": json.dumps(key),
                "run_id": run_id,
                "set": case_set.name,
                "variant": SUGGEST,
                "case": None,
                "models": models,
                "suggestions": suggestions,
                "definition": improved,
                "error": None if output else "The improvement step's answer wasn't valid",
            }
        )

    def _changed(self, what: str, suggestion: Record, case_set: CaseSet, now: Record) -> Record:
        """The definition with a suggestion applied; one about a lesson changes the copy's memory.

        Raises:
            ApplicationError, KeyError, ValueError: It can't be applied
        """
        if what == "lesson change":
            changed = self.copied.propose_change(
                suggestion["lesson_id"],
                suggestion["action"],
                suggestion["reason"],
                PROPOSED_BY,
                suggestion.get("text"),
                suggestion.get("duplicates") or (),
            )
            change_id = changed["proposed_change"]["change_id"]
            self.copied.review_change(suggestion["lesson_id"], change_id, True, PROPOSED_BY)
            return now
        workflow_id = case_set.definition["workflow_id"]
        node_id = suggestion["node_id"]
        nodes = {n["node_id"]: n for n in now["nodes"] if n.get("node_type") == "task"}
        if node_id not in nodes:
            raise ValueError(f"The workflow has no task node '{node_id}'")
        if what == "new lesson":
            run_id = suggestion["run_id"]
            ran = {"run_id": run_id, "node_id": node_id, "workflow_id": workflow_id}
            node = self.store.find_one(self.status.nodes_collection, ran)
            if node is None:
                raise ValueError(f"The node '{node_id}' didn't run in run '{run_id}'")
            lesson = self.copied.propose(
                workflow_id,
                node_id,
                checked_lesson(suggestion["lesson"]),
                run_id,
                node["node_run_id"],
                PROPOSED_BY,
            )
            self.copied.review(lesson["lesson_id"], True, PROPOSED_BY)
            return now
        if suggestion["workflow_id"] != workflow_id:
            raise ValueError(f"It is about another workflow: {suggestion['workflow_id']}")
        if suggestion["kind"] != "prompt":
            raise _ForAPerson("A change of an output schema is in words: a person has to make it")
        prompt = suggestion.get("system_prompt")
        if prompt is None:
            raise _ForAPerson("It has no new prompt")
        if not prompt.strip():
            raise ValueError("Its new prompt is empty")
        if len(prompt) > MAX_PROMPT_LENGTH:
            raise ValueError(f"A system_prompt has 1 to {MAX_PROMPT_LENGTH} characters")
        changed = deepcopy(now)
        for node in changed["nodes"]:
            if node["node_id"] == node_id:
                inline = {"source_type": "inline", "inline": prompt}
                node["agent_component"]["system_prompt"] = inline
        copy = CaseSet(case_set.name, changed, case_set.training, case_set.test)
        if found := problems(copy, self._engine(self.copied)):
            raise _ForAPerson("; ".join(found))
        return changed

    def _suggested(self, case_set: CaseSet) -> Record:
        """What the review of a workflow gave, or an empty record before it."""
        return self.store.find_one(RESULTS, {"key": json.dumps([case_set.name, SUGGEST])}) or {}

    def _variants(self, case_set: CaseSet) -> Optional[Dict[str, Tuple[Record, NodeMemory]]]:
        found = self._suggested(case_set)
        if not any(s["applied"] for s in found.get("suggestions") or []):
            return None
        return {
            BASELINE: (always_with_lessons(case_set.definition), FrozenMemory(self.store)),
            VARIANT: (always_with_lessons(found["definition"]), FrozenMemory(self.copy)),
        }

    def _nothing_to_compare(self, case_set: CaseSet) -> bool:
        return bool(self._suggested(case_set)) and self._variants(case_set) is None

    def _changes(self, case_set: CaseSet) -> List[str]:
        found = self._suggested(case_set)
        return [
            f"{s['what']}, "
            + ("applied" if s["applied"] else f"not applied ({s['why_not']})")
            + f": {s['text']}"
            for s in found.get("suggestions") or []
        ] + ([found["error"]] if found.get("error") else [])

    def _spared(self, case_set: CaseSet) -> int:
        """The review, where there was nothing to review."""
        found = self._suggested(case_set)
        return int(bool(found) and "run_id" not in found)


def _analyst() -> Record:
    """The improvement workflow's model step alone: its tools would act on a project."""
    path = PREBUILT_WORKFLOWS_DIR / "improve_target.json"
    whole = json.loads(path.read_text(encoding="utf-8"))
    [node] = [n for n in whole["nodes"] if n["node_type"] == "task"]
    given = {"source_type": "inline", "inline": {"type": "object"}}
    return {
        **{k: whole[k] for k in ("$schema", "version")},
        "workflow_id": "evaluation_improve_target",
        "workflow_name": whole["workflow_name"],
        "execution_strategy": "single_task",
        "workflow_input": {"schema": given},
        "workflow_output": {"schema": given},
        "nodes": [
            {
                **node,
                "dependencies": [],
                "input_mapping": {
                    name: {"from": f"workflow_input.{name}"}
                    for name in ("evidence", "max_suggestions")
                },
                "output_mapping": {"is_workflow_output": True},
            }
        ],
    }


def _suggestions(output: Any) -> Iterator[Tuple[str, Record]]:
    """The suggestions in the order in which the improvement workflow makes them."""
    kinds = {
        "lesson_changes": "lesson change",
        "new_lessons": "new lesson",
        "recommendations": "recommendation",
    }
    for name, what in kinds.items():
        for suggestion in (output or {}).get(name) or []:
            yield what, suggestion


def _about(what: str, suggestion: Record) -> Optional[Tuple[str, ...]]:
    """What only one suggestion at a time may be about in a project; None for a new lesson."""
    if what == "lesson change":
        return what, str(suggestion["lesson_id"])
    if what == "recommendation":
        return what, suggestion["kind"], suggestion["workflow_id"], suggestion["node_id"]
    return None


def _one_line(text: str) -> str:
    """A model's text without line breaks: it can't add headings or tables to the report."""
    return " ".join(text.split())


def _in_words(what: str, suggestion: Record) -> str:
    if what == "lesson change":
        text = f": {suggestion['text']}" if suggestion.get("text") else ""
        return f"{suggestion['action']} {suggestion['lesson_id']}{text}"
    if what == "new lesson":
        return str(suggestion["lesson"])
    return f"{suggestion['kind']}: {suggestion['change']}"

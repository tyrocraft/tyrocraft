"""Evaluations: do lessons help, on test cases and under equal conditions?

An :class:`Evaluation` lets a model learn from the training cases of some workflows, then runs
their test cases as the ``baseline`` (without lessons) and as the ``variant`` (with them),
judges each run with code and compares the two case by case. Its data is in a store of its own,
never the project's: with the same store and settings, an evaluation goes on where it stopped.

A set of cases is a folder with a ``workflow.json`` and a ``cases.json``
(:data:`CASES_SCHEMA`); :data:`BUNDLED_CASES` has some. The workflows are deterministic, apart
from the model: people, tools and random checks are refused (:func:`problems`).
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import (
    Any,
    Callable,
    ContextManager,
    Dict,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Tuple,
)

from jsonschema import Draft7Validator

from .. import __version__
from ..core import NodeMemory, WorkflowEngine, WorkflowStatusLogger
from ..core.agent_component import ChatCompletionsClient
from ..core.agent_memory import LESSONS_GROUP
from ..core.analytics import (
    DEFAULT_CERTAINTY,
    DEFAULT_DELTA,
    DEFAULT_MIN_EXECUTIONS,
    lessons_group,
    run_first_pass,
)
from ..core.assets import content_hash
from ..core.lessons_effect import (
    HARM,
    HELP,
    NOT_ENOUGH,
    TITLES,
    paired_interval,
    verdict,
)
from ..core.nosql_engine import NoSQLEngine
from .errors import ApplicationError, Conflict, Invalid, NotFound

Record = Dict[str, Any]

BUNDLED_CASES = Path(__file__).resolve().parent.parent / "evaluations"
DEFAULT_REPEAT = 3
#: Collections of an evaluation's store, besides those of its runs and lessons
STATE, RESULTS = "evaluation", "evaluation_results"
BASELINE, VARIANT, TRAINING = "baseline", "variant", "training"
#: Another answer than those of :mod:`~tyrocraft.core.lessons_effect`
MIXED = "mixed"
#: The kinds of evaluations: of lessons, and of what the improvement workflow suggests
LESSONS, IMPROVEMENTS = "lessons", "improvements"
#: What the report of a kind says
_WORDS: Dict[str, Dict[str, Any]] = {
    LESSONS: {
        "titles": {MIXED: "Valid more often, but correct less often"},
        "nothing": "Nothing was learned",
        "sides": "*Without* and *With*: without and with the lessons from the training cases.",
        "changes": "Lessons learned",
    },
    IMPROVEMENTS: {
        "titles": {
            HELP: "Suggestions help",
            HARM: "Suggestions do harm",
            MIXED: "Valid more often, but correct less often",
        },
        "nothing": "No suggestion was applied",
        "sides": "*Without* and *With*: without and with the applied suggestions. Both sides have "
        "the same output schemas, and the lessons that hold for their prompt: a new prompt starts "
        "without those learned from errors.",
        "changes": "Suggestions",
    },
}
#: The numbers of a run, those from 0 to 1 first
RATES = {"first_try": "Valid at first try", "valid": "Valid in the end", "correct": "Correct"}
AMOUNTS = {"attempts": "Answers", "tokens": "Tokens"}
#: Requests that fail in a row before an evaluation stops
MAX_UNANSWERED = 3
#: Failures that are the model's answer, not a lack of one
_ANSWERED = {"OutputValidationError", "InputValidationError"}
_NODE_TYPES = {"task", "group", "aggregator", "conditional", "loop", "switch"}

_CASES = {
    "type": "array",
    "minItems": 1,
    "items": {
        "type": "object",
        "required": ["name", "input"],
        "properties": {
            "name": {"type": "string", "minLength": 1},
            "input": {"type": "object"},
            "expected": {"type": "object", "minProperties": 1},
        },
        "additionalProperties": False,
    },
}
#: ``expected``: the fields of the workflow's output that have one right value
CASES_SCHEMA: Record = {
    "type": "object",
    "required": [TRAINING, "test"],
    "properties": {TRAINING: _CASES, "test": _CASES},
    "additionalProperties": False,
}


@dataclass(frozen=True)
class CaseSet:
    """A workflow with the cases to learn from and those to compare."""

    name: str
    definition: Record
    training: List[Record]
    test: List[Record]

    @property
    def fingerprint(self) -> str:
        parts = [self.definition, self.training, self.test]
        return content_hash(json.dumps(parts, sort_keys=True))


class Progress(NamedTuple):
    """How far an evaluation is, after each run."""

    done: int
    total: int
    doing: str


class FrozenMemory(NodeMemory):
    """The lessons as they are: nothing more is learned or counted."""

    def record(self, *args: Any, **kwargs: Any) -> None:
        pass

    def teach(self, *args: Any, **kwargs: Any) -> bool:
        return False

    def count_trial(self, *args: Any, **kwargs: Any) -> None:
        pass


class NoLessons(FrozenMemory):
    """None of the lessons is used either."""

    def recall(self, *args: Any, **kwargs: Any) -> List[Record]:
        return []


def load_case_sets(folder: Path, only: Sequence[str] = ()) -> List[CaseSet]:
    """The set in ``folder``, or those in the folders in it (``only`` some of them).

    Raises:
        NotFound: No set there, or none of a name in ``only``
        Invalid: A file isn't what it should be
    """
    single = (folder / "workflow.json").is_file()
    folders = [folder] if single else sorted(p.parent for p in folder.glob("*/workflow.json"))
    names = [found.name for found in folders]
    if not folders:
        raise NotFound(f"No folder with a workflow.json in {folder}")
    if unknown := [name for name in only if name not in names]:
        raise NotFound(f"No cases named {', '.join(unknown)}: there are {', '.join(names)}")
    return [_load(found) for found in folders if not only or found.name in only]


def _load(folder: Path) -> CaseSet:
    try:
        definition, cases = (
            json.loads((folder / name).read_text(encoding="utf-8"))
            for name in ("workflow.json", "cases.json")
        )
    except (OSError, ValueError) as error:
        raise Invalid(f"{folder.name}: {error}") from None
    if not isinstance(definition, dict):
        raise Invalid(f"{folder.name}: workflow.json must be an object")
    errors = [
        f"cases.json, {'.'.join(map(str, e.absolute_path)) or 'root'}: {e.message}"
        for e in Draft7Validator(CASES_SCHEMA).iter_errors(cases)
    ]
    if errors:
        raise Invalid(f"{folder.name}: cases.json is invalid", errors)
    return CaseSet(folder.name, definition, cases[TRAINING], cases["test"])


def most_runs(case_sets: Sequence[CaseSet], repeat: int, kind: str = LESSONS) -> int:
    """The most runs that an evaluation of these cases takes."""
    reviews = int(kind == IMPROVEMENTS)  # one of each workflow
    return sum(len(s.training) + reviews + 2 * repeat * len(s.test) for s in case_sets)


def problems(case_set: CaseSet, engine: WorkflowEngine) -> List[str]:
    """What speaks against evaluating these cases, found without asking a model."""
    found = []
    for node in case_set.definition.get("nodes") or []:
        if not isinstance(node, dict):
            continue  # preflight names it
        name, kind = node.get("node_id"), node.get("node_type")
        if kind not in _NODE_TYPES:
            found.append(f"Step '{name}': {kind} nodes can't be evaluated, only a model's steps")
        if (node.get("agent_component") or {}).get("tools"):
            found.append(f"Step '{name}': steps with tools can't be evaluated")
        for config in ("conditional_config", "switch_config"):
            if (node.get(config) or {}).get("control"):
                found.append(f"Step '{name}': its random checks (control) can't be evaluated")
    cases = [*case_set.training, *case_set.test]
    for key in ("name", "input"):
        seen = set()
        for case in cases:
            value = json.dumps(case[key], sort_keys=True)
            if value in seen:
                found.append(f"Case '{case['name']}': another case has the same {key}")
            seen.add(value)
    for case in cases if not found else ():
        errors = engine.preflight(case_set.definition, case["input"])
        found += [f"Case '{case['name']}': {error}" for error in errors]
    return [f"{case_set.name}: {problem}" for problem in found]


def matches(expected: Any, actual: Any) -> bool:
    """Whether ``actual`` has the expected values; other fields of objects don't matter."""
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and matches(value, actual[key]) for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(expected) == len(actual)
            and all(map(matches, expected, actual))
        )
    if isinstance(expected, bool) or isinstance(actual, bool):
        return expected is actual
    return bool(expected == actual)


class PartOfStore(NoSQLEngine):
    """Collections of a store that only this part of it sees: their names have a prefix.

    ``check`` is called in the transaction of every write; what it raises refuses the write.
    """

    def __init__(self, whole: NoSQLEngine, prefix: str, check: Callable[[], None] = lambda: None):
        self.whole, self.prefix, self.check = whole, prefix, check

    def _of(self, collection: str) -> str:
        return f"{self.prefix}{collection}"

    def insert(self, collection: str, document: Record) -> str:
        with self.whole.transaction():
            self.check()
            return self.whole.insert(self._of(collection), document)

    def insert_many(
        self, collection: str, documents: List[Record], keep_metadata: bool = False
    ) -> List[str]:
        with self.whole.transaction():
            self.check()
            return self.whole.insert_many(self._of(collection), documents, keep_metadata)

    def find(
        self,
        collection: str,
        query: Optional[Record] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None,
    ) -> List[Record]:
        return self.whole.find(self._of(collection), query, limit, skip)

    def find_one(self, collection: str, query: Record) -> Optional[Record]:
        return self.whole.find_one(self._of(collection), query)

    def update(self, collection: str, query: Record, update_data: Record) -> int:
        with self.whole.transaction():
            self.check()
            return self.whole.update(self._of(collection), query, update_data)

    def update_one(self, collection: str, query: Record, update_data: Record) -> bool:
        with self.whole.transaction():
            self.check()
            return self.whole.update_one(self._of(collection), query, update_data)

    def delete(self, collection: str, query: Record) -> int:
        with self.whole.transaction():
            self.check()
            return self.whole.delete(self._of(collection), query)

    def delete_one(self, collection: str, query: Record) -> bool:
        with self.whole.transaction():
            self.check()
            return self.whole.delete_one(self._of(collection), query)

    def count(self, collection: str, query: Optional[Record] = None) -> int:
        return self.whole.count(self._of(collection), query)

    def drop_collection(self, collection: str) -> bool:
        with self.whole.transaction():
            self.check()
            return self.whole.drop_collection(self._of(collection))

    def list_collections(self) -> List[str]:
        own = (c for c in self.whole.list_collections() if c.startswith(self.prefix))
        return [name[len(self.prefix) :] for name in own]

    def transaction(self) -> ContextManager[Any]:
        return self.whole.transaction()

    def snapshot(self) -> Optional[ContextManager[Any]]:
        return self.whole.snapshot()

    def undone(self, error: BaseException) -> bool:
        return self.whole.undone(error)

    def refresh(self) -> None:
        self.whole.refresh()

    def close(self) -> None:
        """The whole store stays open: others use it."""


class Ran(NamedTuple):
    """What came out of a run."""

    run_id: str
    valid: bool
    #: Whether the model answered, valid or not
    answered: bool
    output: Any
    error: str
    nodes: List[Record]

    @property
    def models(self) -> List[str]:
        return sorted({n["model"] for n in self.nodes if n.get("model")})


@dataclass
class Evaluation:
    """Do lessons help? See the module.

    Args:
        store: A store for this evaluation only
        case_sets: The workflows and their cases
        client: The client for the model
        model: The model of steps that name none
        repeat: How often each test case runs, with and without lessons
        base_url: The model's server: another one is another evaluation
    """

    store: NoSQLEngine
    case_sets: List[CaseSet]
    client: ChatCompletionsClient
    model: str
    repeat: int = DEFAULT_REPEAT
    base_url: Optional[str] = None
    kind: str = field(default=LESSONS, init=False)

    def __post_init__(self) -> None:
        """
        Raises:
            Invalid: The cases can't be evaluated
            Conflict: The store has an evaluation with other settings
        """
        if isinstance(self.repeat, bool) or not isinstance(self.repeat, int) or self.repeat < 1:
            raise Invalid("repeat must be a whole number from 1")
        self.status = WorkflowStatusLogger(store=self.store)
        self.memory = NodeMemory(self.store)
        engine = self._engine(self.memory)
        found = [problem for each in self.case_sets for problem in problems(each, engine)]
        ids = [each.definition.get("workflow_id") for each in self.case_sets]
        if len(set(map(str, ids))) < len(ids):
            found.append("Several workflows have the same workflow_id: they would share lessons")
        if found:
            raise Invalid("These cases can't be evaluated", found)
        self._claim()

    @property
    def settings(self) -> Record:
        """What has to be equal for two reports to be about the same."""
        return {
            "evaluation": self.kind,
            "model": self.model,
            "repeat": self.repeat,
            "version": __version__,
            "cases": {
                each.name: {
                    "fingerprint": each.fingerprint[:12],
                    TRAINING: len(each.training),
                    "test": len(each.test),
                }
                for each in self.case_sets
            },
        }

    def _claim(self) -> None:
        settings = {**self.settings, "base_url": self.base_url}
        with self.store.transaction():
            state = self.store.find_one(STATE, {})
            if state is None:
                empty = not self.store.count(self.status.runs_collection, {})
                if not empty:
                    raise Conflict("This store has runs of a project: take another one")
                now = datetime.now(UTC).isoformat()
                self.store.insert(STATE, {"settings": settings, "started_at": now})
                return
        old = state["settings"]
        other = [key for key in settings if old.get(key) != settings[key]]
        if other:
            raise Conflict(
                f"An evaluation with other settings ({', '.join(other)}) is there: "
                "go on with the same ones, or start one elsewhere"
            )

    @property
    def total(self) -> int:
        """The most runs that it takes; fewer if a workflow has nothing to learn."""
        return most_runs(self.case_sets, self.repeat, self.kind)

    def run(self) -> Iterator[Progress]:
        """Do the runs that are missing, one per step; to stop, take no more steps.

        Raises:
            ApplicationError: The model doesn't answer; what is done is kept
        """
        self._unanswered = 0
        for case_set in self.case_sets:
            yield from self._train(case_set)
        for case_set in self.case_sets:
            yield from self._prepare(case_set)
        for case_set in self.case_sets:
            yield from self._compare(case_set)

    def _train(self, case_set: CaseSet) -> Iterator[Progress]:
        if self._trained(case_set):
            return
        for case in case_set.training:
            key = [case_set.name, TRAINING, case["name"], 0]
            if self._missing(key):
                self._run(key, case, case_set.definition, self.memory)
                yield self._progress(f"{case_set.name}: learning")
        # From now on the lessons stay as they are, also if a case got no answer
        self._keep({"key": f"trained {case_set.name}"})

    def _trained(self, case_set: CaseSet) -> bool:
        return self.store.find_one(RESULTS, {"key": f"trained {case_set.name}"}) is not None

    def _prepare(self, case_set: CaseSet) -> Iterator[Progress]:
        """What another kind of evaluation does between learning and comparing."""
        yield from ()

    def _compare(self, case_set: CaseSet) -> Iterator[Progress]:
        variants = self._variants(case_set)
        if variants is None:
            return
        for repeat in range(self.repeat):
            for number, case in enumerate(case_set.test):
                # In turns, so that a server that changes changes both
                turns = list(variants.items())
                for variant, (definition, memory) in turns[:: -1 if (repeat + number) % 2 else 1]:
                    key = [case_set.name, variant, case["name"], repeat]
                    if self._missing(key):
                        self._run(key, case, definition, memory)
                        yield self._progress(f"{case_set.name}: comparing")

    def _nothing_to_compare(self, case_set: CaseSet) -> bool:
        """Whether a set gives no comparison, as far as is known."""
        return self._variants(case_set) is None

    def _variants(self, case_set: CaseSet) -> Optional[Dict[str, Tuple[Record, NodeMemory]]]:
        """The definition and memory of the baseline and the variant; None: nothing differs."""
        if not self._lessons(case_set):
            return None
        definition = always_with_lessons(case_set.definition)
        return {
            BASELINE: (definition, NoLessons(self.store)),
            VARIANT: (definition, FrozenMemory(self.store)),
        }

    def _lessons(self, case_set: CaseSet) -> List[str]:
        found = self.memory.lessons(case_set.definition["workflow_id"])
        return [f"{lesson['node_id']}: {lesson['lesson']}" for lesson in found]

    def _changes(self, case_set: CaseSet) -> List[str]:
        """What the variant has that the baseline hasn't, in words."""
        return self._lessons(case_set)

    def _spared(self, case_set: CaseSet) -> int:
        """How many runs before the comparison turned out not to be needed."""
        return 0

    def _engine(self, memory: NodeMemory) -> WorkflowEngine:
        return WorkflowEngine(
            self.client, default_model=self.model, status_logger=self.status, memory=memory
        )

    def _missing(self, key: List[Any]) -> bool:
        return self.store.find_one(RESULTS, {"key": json.dumps(key)}) is None

    def _progress(self, doing: str) -> Progress:
        return Progress(self.store.count(RESULTS, {"run_id": {"$exists": True}}), self.total, doing)

    def _run(self, key: List[Any], case: Record, definition: Record, memory: NodeMemory) -> None:
        """Run a case and keep what came out, unless the model gave no answer."""
        ran = self._execute(key, case["input"], definition, memory)
        valid, nodes = ran.valid, ran.nodes
        if not valid and not ran.answered:
            self._unanswered += 1
            if self._unanswered >= MAX_UNANSWERED:
                raise ApplicationError(f"{MAX_UNANSWERED} runs in a row got no answer: {ran.error}")
            return
        self._unanswered = 0
        tasks = [n for n in nodes if n.get("llm_attempts") is not None]
        name, variant, case_name, repeat = key
        self._keep(
            {
                "key": json.dumps(key),
                "run_id": ran.run_id,
                "set": name,
                "variant": variant,
                "case": case_name,
                "repeat": repeat,
                "valid": valid,
                "first_try": bool(valid and run_first_pass(nodes)),
                "correct": (
                    valid and matches(case["expected"], ran.output) if "expected" in case else None
                ),
                "attempts": sum(n["llm_attempts"] for n in tasks),
                "tokens": sum(n.get("total_tokens") or 0 for n in tasks),
                "with_lessons": any(lessons_group(n) == LESSONS_GROUP for n in tasks),
                "models": ran.models,
            },
        )

    def _execute(
        self, key: List[Any], given: Record, definition: Record, memory: NodeMemory
    ) -> Ran:
        # A run of its own for each try: an interrupted one leaves its records behind
        run_id = f"{content_hash(json.dumps(key))[:12]}-{datetime.now(UTC).timestamp()}"
        output = None
        try:
            result = self._engine(memory).execute(definition, given, run_id=run_id)
            valid, error = result.success, result.error or ""
            output = result.output if valid else None
        except Exception as e:  # one run that fails doesn't end the evaluation
            valid, error = False, f"{type(e).__name__}: {e}"
        nodes = self.store.find(self.status.nodes_collection, {"run_id": run_id})
        causes = {n.get("error_cause") or n.get("error_type") for n in nodes if n.get("error")}
        return Ran(run_id, valid, valid or bool(causes & _ANSWERED), output, error, nodes)

    def _keep(self, result: Record) -> None:
        """Store what came out of a case once, also if another worker did the same run."""
        with self.store.transaction():
            self.store.refresh()
            if self.store.find_one(RESULTS, {"key": result["key"]}) is None:
                self.store.insert(RESULTS, result)

    def report(self) -> Record:
        """What came out so far."""
        results = self.store.find(RESULTS, {"run_id": {"$exists": True}})
        cases = [row for each in self.case_sets for row in _cases(each, results)]
        sets = {}
        for each in self.case_sets:
            compared = self._judged([row for row in cases if row["set"] == each.name])
            sets[each.name] = {**compared, "changes": self._changes(each)}
        skipped = [each.name for each in self.case_sets if self._nothing_to_compare(each)]
        expected = self.total - sum(
            2 * self.repeat * len(s.test) * (s.name in skipped) + self._spared(s)
            for s in self.case_sets
        )
        # Not learned from: they got no answer before the comparison began
        left_out = [
            f"{each.name}: {case['name']}"
            for each in self.case_sets
            if self._trained(each)
            for case in each.training
            if self._missing([each.name, TRAINING, case["name"], 0])
        ]
        state = self.store.find_one(STATE, {}) or {}
        return {
            **self._judged(cases),
            "settings": self.settings,
            "started_at": state.get("started_at"),
            "reported_at": datetime.now(UTC).isoformat(),
            "models": sorted({model for r in results for model in r["models"]}),
            "runs": {"done": len(results), "expected": expected - len(left_out)},
            "margin": DEFAULT_DELTA,
            "certainty": DEFAULT_CERTAINTY,
            "nothing_to_compare": skipped,
            "left_out": left_out,
            "sets": sets,
            "cases": cases,
            "never_correct": [
                f"{row['set']}: {row['case']}"
                for row in cases
                if row[BASELINE]["correct"] == 0 and row[VARIANT]["correct"] == 0
            ],
        }

    def _judged(self, cases: List[Record]) -> Record:
        """The numbers of some cases, and the answer from them."""
        numbers = {name: _compared(cases, name) for name in (*RATES, *AMOUNTS)}
        first, correct = numbers["first_try"], numbers["correct"]
        answer = NOT_ENOUGH
        if first["cases"] >= DEFAULT_MIN_EXECUTIONS:
            answer = verdict(first["interval"][0], first["interval"][1], DEFAULT_DELTA)
        if correct["cases"] >= DEFAULT_MIN_EXECUTIONS and correct["interval"][1] < 0:
            answer = MIXED if answer == HELP else HARM
        return {"answer": answer, "title": self.titles[answer], "numbers": numbers}

    @property
    def titles(self) -> Dict[str, str]:
        """The answers in words."""
        return {**TITLES, NOT_ENOUGH: "Not enough cases to tell", **_WORDS[self.kind]["titles"]}


def always_with_lessons(definition: Record) -> Record:
    """The definition without a control group of its own: the baseline is one."""
    config = definition.get("global_config") or {}
    memory = {**(config.get("memory") or {}), "control_share": 0}
    return {**definition, "global_config": {**config, "memory": memory}}


def _cases(case_set: CaseSet, results: List[Record]) -> List[Record]:
    """The means of each test case that ran as both, without and with lessons."""
    rows = []
    for case in case_set.test:
        row: Record = {"set": case_set.name, "case": case["name"]}
        for variant in (BASELINE, VARIANT):
            runs = [
                r
                for r in results
                if (r["set"], r["variant"], r["case"]) == (case_set.name, variant, case["name"])
            ]
            means = {}
            for name in (*RATES, *AMOUNTS):
                values = [r[name] for r in runs if r[name] is not None]
                means[name] = sum(values) / len(values) if values else None
            row[variant] = {"runs": len(runs), **means}
        if row[BASELINE]["runs"] and row[VARIANT]["runs"]:
            rows.append(row)
    return rows


def _compared(cases: List[Record], name: str) -> Record:
    """One number of the baseline and the variant, each case counting the same."""
    pairs = [(c[BASELINE][name], c[VARIANT][name]) for c in cases if c[BASELINE][name] is not None]
    if not pairs:
        return {"cases": 0, BASELINE: None, VARIANT: None, "difference": None, "interval": None}
    before, after = (sum(values) / len(pairs) for values in zip(*pairs, strict=True))
    interval = None
    if name in RATES and len(pairs) > 1:
        differences = [b - a for a, b in pairs]
        interval = list(paired_interval(differences, DEFAULT_CERTAINTY))
    return {
        "cases": len(pairs),
        BASELINE: before,
        VARIANT: after,
        "difference": after - before,
        "interval": interval,
    }


def _number(name: str, value: Optional[float], signed: bool = False) -> str:
    if value is None:
        return "–"
    sign = "+" if signed else ""
    if name in RATES:
        return f"{value * 100:{sign}.1f}" + ("" if signed else "%")
    return f"{value:{sign},.1f}"


def _table(numbers: Record) -> List[str]:
    lines = [
        "| Measure | Cases | Without | With | Difference | 95% interval |",
        "|---|---|---|---|---|---|",
    ]
    for name, title in {**RATES, **AMOUNTS}.items():
        n = numbers[name]
        interval = " to ".join(_number(name, v, True) for v in n["interval"] or [])
        cells = [title, str(n["cases"]) if n["cases"] else "not checked"]
        cells += [_number(name, n[BASELINE]), _number(name, n[VARIANT])]
        cells += [_number(name, n["difference"], True), interval or "–"]
        lines.append(f"| {' | '.join(cells)} |")
    return lines


def as_markdown(report: Record, earlier: Optional[Record] = None) -> str:
    """The report for people; with an ``earlier`` one, how the two differ."""
    settings, runs = report["settings"], report["runs"]
    words = _WORDS[settings["evaluation"]]
    lines = [f"# {report['title']}", ""]
    if runs["done"] < runs["expected"]:
        lines += [f"**Incomplete:** {runs['done']} of {runs['expected']} runs are done.", ""]
    # Reports of before call it nothing_learned
    if nothing := report.get("nothing_to_compare") or report.get("nothing_learned"):
        names = ", ".join(nothing)
        lines += [f"**{words['nothing']}**, so there is nothing to compare: {names}.", ""]
    if report.get("left_out"):
        names = ", ".join(report["left_out"])
        lines += [f"**No answer** in these training cases, so they taught nothing: {names}.", ""]
    if report["cases"]:
        lines += [*_table(report["numbers"]), ""]
    lines += [
        words["sides"],
        "",
        "Differences are in percentage points for rates. The answer goes by *Valid at first try*; "
        "a clear drop of *Correct* rules out that the change helps. Each case counts once, however "
        "often it ran. *Correct* only covers cases with expected values.",
        "",
        f"This holds for the model {', '.join(report['models']) or settings['model']} and these "
        "cases. It doesn't say that answers get better in content.",
        "",
        "## Workflows",
        "",
        f"| Workflow | Answer | Valid at first try: without | With | {words['changes']} |",
        "|---|---|---|---|---|",
    ]
    for name, found in report["sets"].items():
        first = found["numbers"]["first_try"]
        rates = [_number("first_try", first[side]) for side in (BASELINE, VARIANT)]
        lines.append(
            f"| {name} | {found['title']} | {' | '.join(rates)} | {len(_changes_of(found))} |"
        )
    if report["never_correct"]:
        lines += ["", "## Check these cases", "", "Never correct, on both sides: too "]
        lines[-1] += "hard, or the expected values are wrong."
        lines += ["", *(f"- {case}" for case in report["never_correct"])]
    lines += ["", f"## {words['changes']}", ""]
    lines += [
        f"- {name}, {t}" for name, found in report["sets"].items() for t in _changes_of(found)
    ]
    lines += ["", "## Settings", "", *(f"- {line}" for line in _settings_lines(settings))]
    lines += [f"- started: {report['started_at']}", f"- reported: {report['reported_at']}"]
    if earlier is not None:
        lines += ["", *_differences(report, earlier)]
    return "\n".join(lines) + "\n"


def _changes_of(found: Record) -> List[str]:
    """What was learned or applied in a set; reports of before call it lessons."""
    changes: List[str] = found["changes"] if "changes" in found else found["lessons"]
    return changes


def _settings_lines(settings: Record) -> List[str]:
    lines = [f"{key}: {value}" for key, value in settings.items() if key != "cases"]
    return lines + [
        f"cases {name}: {c[TRAINING]} to learn, {c['test']} to compare ({c['fingerprint']})"
        for name, c in settings["cases"].items()
    ]


def _differences(report: Record, earlier: Record) -> List[str]:
    """This report next to an earlier one."""
    now, then = set(_settings_lines(report["settings"])), set(_settings_lines(earlier["settings"]))
    lines = ["## Compared with the earlier report", ""]
    if now != then:
        lines += ["The settings differ, so the results may for that reason:", ""]
        lines += [f"- earlier {line}" for line in sorted(then - now)]
        lines += [f"- now {line}" for line in sorted(now - then)]
    else:
        lines.append("Both have the same settings.")
    lines += ["", "| Measure | Earlier | Now |", "|---|---|---|"]
    lines.append(f"| Answer | {earlier['title']} | {report['title']} |")
    for name, title in {**RATES, **AMOUNTS}.items():
        cells = [_number(name, r["numbers"][name]["difference"], True) for r in (earlier, report)]
        lines.append(f"| {title}: difference | {' | '.join(cells)} |")
    return lines

"""Decision limits: when a condition asks a person who nearly always decides the same way.

A conditional such as ``reimbursement.output.results.0.value > 100`` whose branch is a human
node sends every case beyond its limit to a person. :func:`limit_findings` compares what
people decided there (their escalations) with the value the condition compared:

- **Raise** (or, for a condition such as ``score < 0.8``, lower) the limit, if from it to a
  new one people nearly always took the same action, one that lets the run go on. With
  the new limit goes a ``control`` of the conditional: the old condition, and the share of the
  cases between the two that still go to a person, at random.
- **Restore** it, if people decide too many of these random checks another way.

What counts as deciding another way: another action, or the same one with an answer
(an edit, a note), since the run would miss that. Decisions by timeout don't count at all,
nor do those where the person wasn't shown the value: the human node's ``input_mapping`` has
to pass on what the condition compares, or an object it is in.

Left out are human nodes with ``human_config.suggest_limits: false`` and, unless it is
``true``, those that approve tool calls (``approves``). A finding names the limits but
no other value: exceptions are listed by their run and escalation.
"""

import re
import sys
from collections import Counter
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Callable, Dict, List, NamedTuple, Optional, Tuple

from .escalations import RESOLVED, EscalationStore
from .mappings import copied_path
from .nosql_engine import NoSQLEngine
from .schema_utils import get_value_by_path

#: How many decisions a new limit needs, and the share of them that must be the same
DEFAULT_LIMIT_CASES, DEFAULT_LIMIT_SHARE = 10, 0.90
#: The share of the cases a new limit exempts that still goes to a person
DEFAULT_CHECK_SHARE = 0.20
#: The checks people must have decided another way to suggest the old limit again
MIN_WRONG_CHECKS = 2
_EPSILON = 1e-9
#: ``path operator number``, as the engine reads it
_LIMIT = re.compile(r"^\s*(\S+)\s*(>=|<=|>|<)\s*(-?\d+(?:\.\d+)?)\s*$")
_COMPARE: Dict[str, Callable[[Decimal, Decimal], bool]] = {
    ">": lambda value, limit: value > limit,
    ">=": lambda value, limit: value >= limit,
    "<": lambda value, limit: value < limit,
    "<=": lambda value, limit: value <= limit,
}

Record = Dict[str, Any]


class _Limit(NamedTuple):
    """A condition that compares a value with a number, and when it asks a person."""

    condition: str
    path: str
    operator: str
    limit: Decimal
    #: The condition's result with which the person is asked
    asks_if: bool

    @classmethod
    def of(cls, condition: Any, asks_if: bool) -> "Optional[_Limit]":
        match = _LIMIT.match(condition) if isinstance(condition, str) else None
        if match is None:
            return None
        return cls(condition, _plain_path(match[1]), match[2], Decimal(match[3]), asks_if)

    def asks(self, value: Decimal) -> bool:
        return _COMPARE[self.operator](value, self.limit) is self.asks_if

    @property
    def above(self) -> bool:
        """Whether it asks about the larger values."""
        return (self.operator[0] == ">") is self.asks_if

    def moved(self, limit: Decimal) -> "_Limit":
        match = _LIMIT.match(self.condition)
        assert match is not None
        start, end = match.span(3)
        condition = f"{self.condition[:start]}{_text(limit)}{self.condition[end:]}"
        return self._replace(condition=condition, limit=limit)


class _Case(NamedTuple):
    """A person's decision on a value."""

    value: Decimal
    #: The action, if it lets the run go on and the person added nothing to it
    action: Optional[str]
    record: Record


def limit_findings(
    store: NoSQLEngine,
    definition: Record,
    last: Optional[int],
    since: str = "",
    min_cases: int = DEFAULT_LIMIT_CASES,
    equal_share: float = DEFAULT_LIMIT_SHARE,
    check_share: float = DEFAULT_CHECK_SHARE,
) -> List[Record]:
    """What to change in the workflow's limits, from the last ``last`` decisions (None: all)
    at each human node that a limit asks, asked ``since`` a time: recommendations but for
    their ``id``, with its last part as ``key``.

    Args:
        min_cases: How many decisions a new limit needs
        equal_share: The share of them, and of any ``min_cases`` in a row, that must be equal
        check_share: The share of the cases a new limit exempts that still goes to a person
    """
    nodes = {node["node_id"]: node for node in definition.get("nodes", [])}
    found = []
    for node_id, node in nodes.items():
        asked = _asked(node, nodes)
        if asked is None:
            continue
        limit, person = asked
        control = node["conditional_config"].get("control") or {}
        earlier = _Limit.of(control.get("condition"), limit.asks_if)
        if earlier and (
            (earlier.path, earlier.above) != (limit.path, limit.above)
            or (earlier.limit > limit.limit) is limit.above
        ):
            earlier = None  # it asks nobody whom the present limit doesn't
        cases = _cases(store, definition.get("workflow_id"), person, limit.path, last, since)
        finding = earlier and _restore(node_id, person, limit, earlier, cases, equal_share)
        finding = finding or _move(
            node_id,
            person,
            limit,
            cases,
            max(1, min_cases),
            equal_share,
            {
                "condition": (earlier or limit).condition,
                "share": control.get("share", check_share),
            },
        )
        if finding:
            finding["evidence"]["needs"] = (
                f"{MIN_WRONG_CHECKS} checks and more than {_percent(1 - equal_share)} of them "
                "answered differently"
                if finding["key"] == "restore"
                else f"{min_cases} decisions, {_percent(equal_share)} of them the same"
            )
            found.append(finding)
    return found


def _asked(node: Record, nodes: Dict[str, Record]) -> Optional[Tuple[_Limit, Record]]:
    """The limit of a conditional and the human node it asks, if exactly one of its branches
    is one and that one takes part."""
    config = node.get("conditional_config")
    if node.get("node_type") != "conditional" or not config:
        return None
    people = {
        asks_if: nodes[config[branch]]
        for asks_if, branch in ((True, "if_true"), (False, "if_false"))
        if nodes.get(config.get(branch), {}).get("node_type") == "human"
    }
    if len(people) != 1:
        return None
    [(asks_if, person)] = people.items()
    settings = person.get("human_config") or {}
    approves = any(action.get("approves") for action in settings.get("actions", []))
    limit = _Limit.of(config.get("condition"), asks_if)
    if limit is None or not settings.get("suggest_limits", not approves):
        return None
    return limit, person


def _cases(
    store: NoSQLEngine,
    workflow_id: Optional[str],
    person: Record,
    path: str,
    last: Optional[int],
    since: str,
) -> List[_Case]:
    """What people decided at the node on the values at ``path``, of its last decisions."""
    query: Record = {
        "node_id": person["node_id"],
        "workflow_id": workflow_id,
        "kind": "human_task",
        "status": RESOLVED,  # by a person: a timeout makes it "expired"
    }
    if since:
        query["created_at"] = {"$gte": since}
    records = store.find_latest(
        EscalationStore(store).escalations_collection,
        query,
        "created_at",
        sys.maxsize if last is None else last,
    )
    shown = _shown_as(person, path)
    cases = []
    for record in records:
        value = _number(get_value_by_path(record.get("context"), shown)) if shown else None
        if value is not None:
            cases.append(_Case(value, _plain_action(record["resolution"]), record))
    return cases


def _shown_as(person: Record, path: str) -> Optional[str]:
    """Where the human node's input has the value at ``path``, None if it doesn't."""
    for name, entry in (person.get("input_mapping") or {}).items():
        source = copied_path(entry)
        if source is None:
            continue
        source = _plain_path(source)
        if path == source:
            return str(name)
        if path.startswith(f"{source}."):
            return f"{name}{path[len(source) :]}"
    return None


def _plain_path(path: str) -> str:
    """A simple JSONPath (``$.a.b[0]``) as the dot path that reads the same."""
    return re.sub(r"\[(\d+)\]", r".\1", path.removeprefix("$."))


def _number(value: Any) -> Optional[Decimal]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def _plain_action(resolution: Record) -> Optional[str]:
    """The action a person took, if the run goes on as if nobody had been asked."""
    plain = resolution.get("outcome") == "continue" and _empty(resolution.get("response"))
    return str(resolution["action"]) if plain else None


def _empty(response: Any) -> bool:
    if isinstance(response, dict):
        return all(_empty(value) for value in response.values())
    return response is None or response in ("", [])


def _move(
    node_id: str,
    person: Record,
    limit: _Limit,
    cases: List[_Case],
    min_cases: int,
    equal_share: float,
    control: Record,
) -> Optional[Record]:
    """Move the limit as far as people take the same action, if ``min_cases`` speak for it."""
    asked = sorted(
        (case for case in cases if limit.asks(case.value)),
        key=lambda case: abs(case.value - limit.limit),
    )

    def enough(some: List[_Case], action: str) -> bool:
        equal = sum(case.action == action for case in some)
        return len(some) >= min_cases and equal >= equal_share * len(some) - _EPSILON

    for action in sorted({case.action for case in asked if case.action}):
        furthest = None
        for count in range(min_cases, len(asked) + 1):
            if not enough(asked[count - min_cases : count], action):
                break  # a cluster of exceptions, which many equal decisions would hide
            if asked[count - 1].action == action:
                furthest = asked[count - 1].value
        if furthest is None:
            continue
        for new in map(limit.moved, _round_limits(limit.limit, furthest)):
            exempt = [case for case in asked if not new.asks(case.value)]
            if enough(exempt, action):
                return _moved(node_id, person, limit, new, exempt, action, control)
    return None


def _round_limits(old: Decimal, furthest: Decimal) -> List[Decimal]:
    """Limits no further from ``old`` than ``furthest``, the roundest first."""
    towards_old = ROUND_FLOOR if furthest > old else ROUND_CEILING
    steps = [Decimal(1).scaleb((furthest - old).adjusted() - digits) for digits in range(3)]
    rounded = [(furthest / step).to_integral_value(towards_old) * step for step in steps]
    return [*(limit for limit in rounded if abs(furthest - limit) < abs(furthest - old)), furthest]


def _moved(
    node_id: str,
    person: Record,
    old: _Limit,
    new: _Limit,
    cases: List[_Case],
    action: str,
    control: Record,
) -> Record:
    verb = "Raise" if old.above else "Lower"
    before, after = _text(old.limit), _text(new.limit)
    evidence = _evidence(cases, [case for case in cases if case.action != action])
    settings = person["human_config"]
    label = next((a["label"] for a in settings["actions"] if a["id"] == action), action)
    detail = (
        f"{evidence['equal']} of {_counted(evidence)} between {before} and {after} got "
        f"the answer “{label}” at {person['node_id']}. With the new limit nobody is asked about "
        f"such cases, but for {_percent(control['share'])} of them, picked at random, to "
        "check the limit."
    )
    names = re.compile(rf"(?<![\d.,]){re.escape(before)}(?![.,]?\d)")
    if any(names.search(str(settings.get(key, ""))) for key in ("title", "message")):
        detail += f" The question of {person['node_id']} names the limit {before}: change it too."
    return {
        "kind": "limit",
        "node_id": node_id,
        "key": "",
        "title": f"{verb} the limit of {node_id} from {before} to {after}",
        "detail": detail,
        "value": float(abs(new.limit - old.limit) / max(abs(new.limit), abs(old.limit))),
        "evidence": {
            "asked_node": person["node_id"],
            "limit": float(old.limit),
            "suggested": float(new.limit),
            "answer": action,
            **evidence,
        },
        "action": {
            "label": f"{verb} it to {after}",
            "changes": [
                {
                    "node_id": node_id,
                    "path": "conditional_config.condition",
                    "value": new.condition,
                },
                {"node_id": node_id, "path": "conditional_config.control", "value": control},
            ],
        },
    }


def _restore(
    node_id: str,
    person: Record,
    limit: _Limit,
    earlier: _Limit,
    cases: List[_Case],
    equal_share: float,
) -> Optional[Record]:
    """Go back to the earlier limit if people decide too many of the random checks another
    way than most of the time."""
    checks = [
        case
        for case in cases
        if case.record.get("control") and earlier.asks(case.value) and not limit.asks(case.value)
    ]
    usual = Counter(case.action for case in checks if case.action).most_common(1)
    wrong = [case for case in checks if not usual or case.action != usual[0][0]]
    if len(wrong) < MIN_WRONG_CHECKS or len(wrong) <= (1 - equal_share) * len(checks) + _EPSILON:
        return None
    before, after = _text(limit.limit), _text(earlier.limit)
    evidence = _evidence(checks, wrong)
    return {
        "kind": "limit",
        "node_id": node_id,
        "key": "restore",
        "title": f"Set the limit of {node_id} back from {before} to {after}",
        "detail": (
            f"In {len(wrong)} of {_counted(evidence)} between {after} and {before} that were "
            f"picked at random to check the limit, {person['node_id']} got another answer than "
            "usual, or one with an edit or a note. Without the check, nobody would have been asked."
        ),
        "value": len(wrong) / len(checks),
        "evidence": {
            "asked_node": person["node_id"],
            "limit": float(limit.limit),
            "suggested": float(earlier.limit),
            **evidence,
        },
        "action": {
            "label": f"Set it back to {after}",
            "changes": [
                {
                    "node_id": node_id,
                    "path": "conditional_config.condition",
                    "value": earlier.condition,
                }
            ],
        },
    }


def _evidence(cases: List[_Case], exceptions: List[_Case]) -> Record:
    times = sorted(case.record["resolution"]["resolved_at"] for case in cases)
    return {
        "cases": len(cases),
        "equal": len(cases) - len(exceptions),
        "people": len({case.record["resolution"]["responder"] for case in cases}),
        "from": times[0],
        "to": times[-1],
        "exceptions": [
            {key: case.record[key] for key in ("run_id", "escalation_id")} for case in exceptions
        ],
    }


def _counted(evidence: Record) -> str:
    people = "1 person" if evidence["people"] == 1 else f"{evidence['people']} people"
    first, latest = evidence["from"][:10], evidence["to"][:10]
    period = f"on {first}" if first == latest else f"from {first} to {latest}"
    return f"{evidence['cases']} cases (decided by {people} {period}, UTC)"


def _percent(share: float) -> str:
    return f"{share * 100:.3g}%"


def _text(number: Decimal) -> str:
    """The number without exponent or trailing zeros."""
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


__all__ = ["limit_findings"]

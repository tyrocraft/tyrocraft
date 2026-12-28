"""Decision limits: when a condition asks a person who nearly always decides the same way.

A conditional such as ``reimbursement.output.results.0.value > 100`` whose branch is a human
node sends every case beyond its limit to a person. :func:`limit_findings` compares what
people decided there (their escalations) with the value the condition compared:

- **Raise** (or, for a condition such as ``score < 0.8``, lower) the limit, if from it to a
  new one people nearly always approved: took the human node's first action (as a dry run
  does), if its outcome is ``continue``. With
  the new limit goes a ``control`` of the conditional: the old condition, and the share of the
  cases between the two that still go to a person, at random.
- **Restore** it, if people don't approve too many of these random checks.
- **Tighten** it, only with :class:`ExtraChecks`: the engine then also sends
  a few of the cases to a person that the limit asks nobody about, and if people stop approving
  from some value on, that is the new limit. After a raised limit it may lie between the two.

An approval with an answer (an edit, a note) counts as none, since the run would miss it. Decisions by timeout don't count at all,
nor do those where the person wasn't shown the value: the human node's ``input_mapping`` has
to pass on what the condition compares, or an object it is in.

A human node that rejects cases itself (``auto_reject``) gets no new limit: beyond it, these
cases would pass. Left out are human nodes with ``human_config.suggest_changes: false`` and, unless it is
``true``, those that approve tool calls (``approves``). A finding names the limits but
no other value: exceptions are listed by their run and escalation.
"""

import logging
import re
import sys
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from itertools import accumulate
from typing import Any, Callable, Collection, Dict, List, Mapping, NamedTuple, Optional, Tuple

from .dependency_graph import asks_person
from .escalations import PATH, RESOLVED, EscalationStore
from .mappings import copied_path
from .nosql_engine import NoSQLEngine
from .schema_utils import get_value_by_path

logger = logging.getLogger(__name__)

#: How many decisions a new limit needs, and the share of them that must be the same
DEFAULT_LIMIT_CASES, DEFAULT_LIMIT_SHARE = 10, 0.90
#: The share of the cases a new limit exempts that still goes to a person
DEFAULT_CHECK_SHARE = 0.20
#: The checks people must not have approved to recommend the old limit again, or a stricter one
MIN_WRONG_CHECKS = 2
#: Checks are rare: a stricter limit looks for them among this many times ``last`` decisions
CHECKS_AMONG = 10
#: How many extra checks a week there may be
DEFAULT_EXTRA_CHECKS = 10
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


@dataclass(frozen=True)
class ExtraChecks:
    """Random checks of the cases that a limit asks nobody about, to learn whether it should
    be stricter: a ``share`` of them (a fraction) goes to a person, in all workflows of the
    store together at most ``per_week`` in seven days."""

    share: float
    per_week: int = DEFAULT_EXTRA_CHECKS

    def __post_init__(self) -> None:
        share, per_week = self.share, self.per_week
        if type(share) not in (int, float) or not 0 < share <= 1:
            raise ValueError(f"extra_check_share must be a fraction (0 to 1), got {share!r}")
        if type(per_week) is not int or per_week < 1:
            raise ValueError(f"extra_checks_per_week must be a number from 1, got {per_week!r}")

    @classmethod
    def of(cls, options: Any) -> "Optional[ExtraChecks]":
        """Those of the engine's ``recommendations`` options, None if they are off."""
        share = options.get("extra_check_share") if isinstance(options, Mapping) else None
        if not share:
            return None
        return cls(share, options.get("extra_checks_per_week", DEFAULT_EXTRA_CHECKS))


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
        return cls(condition, plain_path(match[1]), match[2], Decimal(match[3]), asks_if)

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
    #: Whether the person approved it and added nothing
    approved: bool
    record: Record


def limit_findings(
    store: NoSQLEngine,
    definition: Record,
    last: Optional[int],
    since: str = "",
    min_cases: int = DEFAULT_LIMIT_CASES,
    equal_share: float = DEFAULT_LIMIT_SHARE,
    check_share: float = DEFAULT_CHECK_SHARE,
    stricter: bool = False,
    without: Collection[str] = (),
) -> List[Record]:
    """What to change in the workflow's limits, from the last ``last`` decisions (None: all)
    at each human node that a limit asks, asked ``since`` a time: recommendations but for
    their ``id``, with its last part as ``key``.

    Args:
        min_cases: How many decisions a new limit needs
        equal_share: The share of them, and of any ``min_cases`` in a row, that people approved
        check_share: The share of the cases a new limit exempts that still goes to a person
        stricter: Whether to recommend limits that ask people more often, too
        without: IDs of dismissed recommendations of stricter limits, for the next best one
    """
    nodes = {node["node_id"]: node for node in definition.get("nodes", [])}
    found = []
    for node_id, node in nodes.items():
        try:
            finding = _finding(
                store,
                definition.get("workflow_id"),
                node,
                nodes,
                last,
                since,
                max(1, min_cases),
                equal_share,
                check_share,
                stricter,
                without,
            )
        except Exception:  # an invalid node of a file nobody ran yet
            logger.warning(f"Node {node_id}: looking for a decision limit failed", exc_info=True)
            continue
        if finding:
            found.append(finding)
    return found


def _finding(
    store: NoSQLEngine,
    workflow_id: Optional[str],
    node: Record,
    nodes: Dict[str, Record],
    last: Optional[int],
    since: str,
    min_cases: int,
    equal_share: float,
    check_share: float,
    stricter: bool,
    without: Collection[str],
) -> Optional[Record]:
    """What to change in one conditional's limit."""
    asked = _asked(node, nodes)
    if asked is None:
        return None
    limit, person = asked
    control = node["conditional_config"].get("control") or {}
    earlier = _Limit.of(control.get("condition"), limit.asks_if)
    if earlier and (
        (earlier.path, earlier.above) != (limit.path, limit.above)
        or (earlier.limit > limit.limit) is limit.above
    ):
        earlier = None  # it asks nobody whom the present limit doesn't
    place = (store, workflow_id, node["node_id"], person, limit.path)
    if stricter:
        many = None if last is None else last * CHECKS_AMONG
        inside = [c for c in _cases(*place, many, since) if not limit.asks(c.value)]
        # Those between the two limits first: the many below don't outweigh them
        for some in ([c for c in inside if earlier and earlier.asks(c.value)], inside):
            tighter = _stricter_limit(limit, some, min_cases, equal_share)
            if tighter and f"limit:{node['node_id']}:{_tighter_key(limit)}" not in without:
                needs = (
                    f"{min_cases} random checks, {MIN_WRONG_CHECKS} of them and more than "
                    f"{percent(1 - equal_share)} not approved"
                )
                return _tightened(node["node_id"], person, limit, *tighter, needs)
    cases = _cases(*place, last, since)
    if earlier:
        checks = [c for c in cases if earlier.asks(c.value) and not limit.asks(c.value)]
        if wrong := _wrong_checks(checks, equal_share):
            return _restored(node["node_id"], person, limit, earlier, checks, wrong, equal_share)
    if person["human_config"].get("auto_reject"):
        return None  # beyond a new limit nobody, nor the node itself, would reject such cases
    config = node["conditional_config"]
    if asks_person(config.get("if_false" if limit.asks_if else "if_true"), nodes):
        return None  # another person would decide them, and no random check spares that one
    new = _new_limit(limit, cases, min_cases, equal_share)
    if new is None:
        return None
    control = {
        "condition": (earlier or limit).condition,
        "share": control.get("share", check_share),
    }
    exempt = [c for c in cases if limit.asks(c.value) and not new.asks(c.value)]
    needs = f"{min_cases} decisions, {percent(equal_share)} of them approvals"
    return _moved(node["node_id"], person, limit, new, exempt, control, needs)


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
    limit = _Limit.of(config.get("condition"), asks_if)
    if settings["actions"][0].get("outcome") != "continue":
        return None
    if limit is None or not takes_part(person):
        return None
    return limit, person


def extra_check_at(node: Record, nodes: Dict[str, Record]) -> Optional[str]:
    """The human node that can be asked about the cases for which a conditional's limit asks
    nobody (:class:`ExtraChecks`); None if there is none, or its answers would teach nothing."""
    asked = _asked(node, nodes)
    if asked is None:
        return None
    limit, person = asked
    other = node["conditional_config"].get("if_false" if limit.asks_if else "if_true")
    if shown_as(person, limit.path) is None or asks_person(other, nodes):
        return None
    return str(person["node_id"])


def takes_part(person: Record) -> bool:
    """Whether recommendations may learn from what people decide at a human node."""
    settings = person.get("human_config") or {}
    approves = any(action.get("approves") for action in settings.get("actions", []))
    return bool(settings.get("suggest_changes", not approves))


def decisions_at(
    store: NoSQLEngine,
    workflow_id: Optional[str],
    person: Record,
    last: Optional[int],
    since: str,
) -> List[Record]:
    """The escalations of the last decisions that people made at a human node, newest first."""
    query: Record = {
        "node_id": person["node_id"],
        "workflow_id": workflow_id,
        "kind": "human_task",
        "status": RESOLVED,  # by a person: a timeout makes it "expired"
    }
    if since:
        query["created_at"] = {"$gte": since}
    return store.find_latest(
        EscalationStore(store).escalations_collection,
        query,
        "created_at",
        sys.maxsize if last is None else last,
    )


def _cases(
    store: NoSQLEngine,
    workflow_id: Optional[str],
    node_id: str,
    person: Record,
    path: str,
    last: Optional[int],
    since: str,
) -> List[_Case]:
    """What people decided at the node on the values at ``path``, of its last decisions: those
    that this conditional asked for. A run (as in a loop) speaks for a value only once, but
    each decision against it counts (:func:`same_case`)."""
    shown = shown_as(person, path)
    asked = [node_id, person["node_id"]]
    cases: Dict[Tuple[Any, ...], _Case] = {}
    for record in decisions_at(store, workflow_id, person, last, since):
        if shown is None or str(record.get(PATH)).split("/")[-2:] != asked:
            continue
        value = _number(get_value_by_path(record.get("context"), shown))
        if value is not None:
            case = _Case(value, approved(record["resolution"], person), record)
            cases.setdefault((case.approved, value, *same_case(record, case.approved)), case)
    return list(cases.values())


def same_case(record: Record, is_approval: bool) -> Tuple[Any, ...]:
    """What decisions of the same case have in common: the run, and, for one against it, also
    the place in it. There a retry of the nodes around may ask again."""
    return (record.get("run_id"), None if is_approval else record.get(PATH))


def shown_as(person: Record, path: str) -> Optional[str]:
    """Where the human node's input has the value at ``path``, None if it doesn't."""
    for name, entry in (person.get("input_mapping") or {}).items():
        source = copied_path(entry)
        if source is None:
            continue
        source = plain_path(source)
        if path == source:
            return str(name)
        if path.startswith(f"{source}."):
            return f"{name}{path[len(source) :]}"
    return None


def plain_path(path: str) -> str:
    """A simple JSONPath (``$.a.b[0]``) as the dot path that reads the same."""
    return re.sub(r"\[(\d+)\]", r".\1", path.removeprefix("$."))


def _number(value: Any) -> Optional[Decimal]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None


def approved(resolution: Record, person: Record) -> bool:
    """Whether the run goes on as if nobody had been asked."""
    return (
        resolution["action"] == person["human_config"]["actions"][0]["id"]
        and resolution.get("outcome") == "continue"
        and _empty(resolution.get("response"))
    )


def _empty(response: Any) -> bool:
    if isinstance(response, dict):
        return all(_empty(value) for value in response.values())
    return response is None or response in ("", [])


def _new_limit(
    limit: _Limit, cases: List[_Case], min_cases: int, equal_share: float
) -> Optional[_Limit]:
    """The furthest limit that the cases speak for:

    - Of ``min_cases`` or more between the old and the new one, people approved ``equal_share``.
    - So they did in the last ``min_cases`` up to each value on the way: many approvals don't
      hide a cluster of rejections.
    - Half of ``min_cases`` are in the outer half of the range: a single approval far away
      doesn't stretch it.
    - The random checks of an earlier limit don't speak against it.
    """
    asked = sorted(
        (abs(case.value - limit.limit), case.approved) for case in cases if limit.asks(case.value)
    )
    distances = [distance for distance, _ in asked]
    approvals = [0, *accumulate(approved for _, approved in asked)]
    checks = [case for case in cases if limit.asks(case.value) and case.record.get("control")]

    def steady(end: int) -> bool:
        """Whether the last ``min_cases`` before ``end`` are equal enough. Of cases with the
        same value, those that belong to them count by the share of all that are approved."""
        cut = distances[end - min_cases]
        first, rest = bisect_left(distances, cut), bisect_right(distances, cut)
        share = (approvals[rest] - approvals[first]) / (rest - first)
        equal = approvals[end] - approvals[rest] + share * (min_cases - (end - rest))
        return equal >= equal_share * min_cases - _EPSILON

    ends = []  # the distances to go to, nearest first; cases with equal values stay together
    for distance in sorted(set(distances)):
        first, end = bisect_left(distances, distance), bisect_right(distances, distance)
        if end < min_cases:
            # More exceptions than a stretch may have: a usual value behind them doesn't hide them
            if end - approvals[end] > (1 - equal_share) * min_cases + _EPSILON:
                break
            continue
        if not steady(end):
            break
        if 2 * (approvals[end] - approvals[first]) > end - first:
            ends.append(distance)
    for distance in reversed(ends):
        furthest = limit.limit + (distance if limit.above else -distance)
        for new in map(limit.moved, _round_limits(limit.limit, furthest)):
            reach = abs(new.limit - limit.limit)
            # Whether a case with the value of the limit itself is asked depends on the operator
            end = (bisect_left if new.asks(new.limit) else bisect_right)(distances, reach)
            outer = end - bisect_right(distances, reach / 2)
            if (
                end >= min_cases
                and approvals[end] >= equal_share * end - _EPSILON
                and distances[end - 1] in ends  # rounded, it may end at another value
                and 2 * outer >= min_cases
                and not _wrong_checks([c for c in checks if not new.asks(c.value)], equal_share)
            ):
                return new
    return None


def _stricter_limit(
    limit: _Limit, cases: List[_Case], min_cases: int, equal_share: float
) -> Optional[Tuple[_Limit, List[_Case]]]:
    """The limit from which on people stop approving, by ``cases`` (newest first) that the
    present one asks nobody about, and the random checks it rests on; None without a clear one.

    All the checks together must show a place where people stop (:func:`_divided`): the newest
    alone would do so by chance too often. To find where it is now, it takes the newest ``min_cases`` checks and all that people decided since, then twice as
    many as long as they only narrow down the place found (:func:`_divided`). So old checks
    don't outweigh newer decisions, nor the approvals for which a limit was raised newer checks.
    """
    ends = [i for i, case in enumerate(cases, 1) if case.record.get("control")]
    checks = [case for case in cases if case.record.get("control")]
    if not _divided(limit, checks, min_cases, equal_share):
        return None
    found, seen, count = None, 0, min_cases
    while seen < len(ends) >= min_cases:
        seen = min(count, len(ends))
        newest = cases[: ends[seen - 1]]
        place = _divided(limit, newest, min_cases, equal_share)
        if found and not (place and min(found[0]) <= min(place) <= max(place) <= max(found[0])):
            break
        if place:
            found = (place, newest)
        count *= 2
    if found is None:
        return None
    (within, beyond), newest = found
    return _between(limit, within, beyond), [c for c in newest if c.record.get("control")]


def _divided(
    limit: _Limit, cases: List[_Case], min_cases: int, equal_share: float
) -> Optional[Tuple[Decimal, Decimal]]:
    """The last value that people approve and the first that they don't:

    - Too many of the random checks weren't approved (:func:`too_many_wrong`).
    - Of all places to divide the cases, it leaves the fewest approvals beyond it plus others
      within.
    - Beyond it, most aren't approved, also of the newest ``min_cases``, and at least
      :data:`MIN_WRONG_CHECKS` checks.
    - Within it are half of ``min_cases``, ``equal_share`` of them approved: so mixed decisions
      don't pass for a limit.
    """
    if not _wrong_checks(cases, equal_share):
        return None
    # From the cases furthest within the limit to those next to it
    ordered = sorted(cases, key=lambda case: case.value, reverse=not limit.above)
    approvals = [0, *accumulate(case.approved for case in ordered)]
    best: Optional[Tuple[int, int]] = None
    for end in range(1, len(ordered)):  # the first ``end`` cases stay within the new limit
        if ordered[end - 1].value == ordered[end].value:
            continue
        misplaced = (end - approvals[end]) + (approvals[-1] - approvals[end])
        if best is None or misplaced <= best[0]:  # of equal ones, that with fewer questions
            best = (misplaced, end)
    if best is None:
        return None
    end = best[1]
    within, first = ordered[end - 1].value, ordered[end].value
    beyond = [c for c in cases if (c.value >= first if limit.above else c.value <= first)]
    if (
        sum(not c.approved for c in beyond if c.record.get("control")) < MIN_WRONG_CHECKS
        or not _mostly_wrong(beyond)
        or not _mostly_wrong(beyond[:min_cases])
        or 2 * end < min_cases
        or approvals[end] < equal_share * end - _EPSILON
    ):
        return None
    return within, first


def _mostly_wrong(cases: List[_Case]) -> bool:
    return 2 * sum(not case.approved for case in cases) > len(cases)


def _between(limit: _Limit, within: Decimal, beyond: Decimal) -> _Limit:
    """A round limit that asks about ``beyond`` but not ``within``; of equally round ones, the
    nearest to ``within``. Without one, one of the two values."""
    digits = max(within.adjusted(), beyond.adjusted())
    finest = min(int(value.as_tuple().exponent) for value in (within, beyond))
    towards_beyond = ROUND_CEILING if beyond > within else ROUND_FLOOR
    for exponent in range(digits, finest, -1):
        step = Decimal(1).scaleb(exponent)
        new = limit.moved((within / step).to_integral_value(towards_beyond) * step)
        if new.asks(beyond) and not new.asks(within):
            return new
    return next(
        new for new in map(limit.moved, (within, beyond)) if new.asks(beyond) > new.asks(within)
    )


def _wrong_checks(cases: List[_Case], equal_share: float) -> List[_Case]:
    """The random checks among the cases that people didn't approve, if too many."""
    checks = [case for case in cases if case.record.get("control")]
    wrong = [case for case in checks if not case.approved]
    return wrong if too_many_wrong(len(wrong), len(checks), equal_share) else []


def too_many_wrong(wrong: int, checks: int, equal_share: float) -> bool:
    """Whether so many random checks speak against a change that it should be undone."""
    return wrong >= MIN_WRONG_CHECKS and wrong > (1 - equal_share) * checks + _EPSILON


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
    control: Record,
    needs: str,
) -> Record:
    verb = "Raise" if old.above else "Lower"
    before, after = _text(old.limit), _text(new.limit)
    evidence = _evidence(person, old, new, cases, needs)
    settings = person["human_config"]
    approve = settings["actions"][0]
    detail = (
        f"{evidence['approved']} of {counted(evidence)} between {before} and {after} got "
        f"the answer “{approve.get('label', approve['id'])}” at {person['node_id']}. With the new "
        f"limit nobody is asked about such cases, but for {percent(control['share'])} of them, "
        "picked at random, to check the limit."
    )
    detail += _names_it(person, before)
    return {
        "kind": "limit",
        "node_id": node_id,
        "key": before,  # dismissed, it stays so until this limit changes or much speaks for it
        "title": f"{verb} the limit of {node_id} from {before} to {after}",
        "detail": detail,
        "value": _shift(old, new),
        "evidence": evidence,
        "action": {
            "label": f"{verb} it to {after}",
            "changes": [
                _change(node_id, "condition", new.condition),
                _change(node_id, "control", control),
            ],
        },
    }


def _names_it(person: Record, limit: str) -> str:
    """What to say if the question a person gets has the old limit in it."""
    names = re.compile(rf"(?<![\d.,]){re.escape(limit)}(?![.,]?\d)")
    settings = person["human_config"]
    if any(names.search(str(settings.get(key, ""))) for key in ("title", "message")):
        return f" The question of {person['node_id']} names the limit {limit}: change it too."
    return ""


def _tightened(
    node_id: str, person: Record, old: _Limit, new: _Limit, checks: List[_Case], needs: str
) -> Record:
    verb = "Lower" if old.above else "Raise"
    before, after = _text(old.limit), _text(new.limit)
    evidence = _evidence(person, old, new, checks, needs)
    beyond = [case for case in checks if new.asks(case.value)]
    wrong = sum(not case.approved for case in beyond)
    return {
        "kind": "limit",
        "node_id": node_id,
        "key": _tighter_key(old),
        "title": f"{verb} the limit of {node_id} from {before} to {after}",
        "detail": (
            f"{counted(evidence)} that nobody would have been asked about were picked at random "
            f"to check the limit. At {person['node_id']}, people didn't simply approve {wrong} of "
            f"the {len(beyond)} beyond {after}, and "
            f"{len(checks) - evidence['approved'] - wrong} of the other "
            f"{len(checks) - len(beyond)}. With the new limit, a person decides about every "
            f"such case beyond {after}." + _names_it(person, before)
        ),
        "value": _shift(old, new),
        "evidence": evidence,
        "action": {
            "label": f"{verb} it to {after}",
            "changes": [_change(node_id, "condition", new.condition)],
        },
    }


def _tighter_key(limit: _Limit) -> str:
    return f"stricter:{_text(limit.limit)}"


def _shift(old: _Limit, new: _Limit) -> float:
    """How far the limit moves, as a share of it."""
    return float(abs(new.limit - old.limit) / max(abs(new.limit), abs(old.limit)))


def _restored(
    node_id: str,
    person: Record,
    limit: _Limit,
    earlier: _Limit,
    cases: List[_Case],
    wrong: List[_Case],
    equal_share: float,
) -> Record:
    before, after = _text(limit.limit), _text(earlier.limit)
    checks = [case for case in cases if case.record.get("control")]
    share = percent(1 - equal_share)
    needs = f"{MIN_WRONG_CHECKS} checks, and more than {share} of them, not approved"
    evidence = _evidence(person, limit, earlier, checks, needs)
    return {
        "kind": "limit",
        "node_id": node_id,
        "key": f"restore:{before}",
        "title": f"Set the limit of {node_id} back from {before} to {after}",
        "detail": (
            f"{len(wrong)} of {counted(evidence)} between {after} and {before} that were "
            f"picked at random to check the limit were not simply approved at "
            f"{person['node_id']}. Without the check, nobody would have been asked."
        ),
        "value": len(wrong) / len(checks),
        "evidence": evidence,
        "action": {
            "label": f"Set it back to {after}",
            "changes": [_change(node_id, "condition", earlier.condition)],
        },
    }


def _change(node_id: str, name: str, value: Any) -> Record:
    return {"node_id": node_id, "path": f"conditional_config.{name}", "value": value}


def _evidence(person: Record, old: _Limit, new: _Limit, cases: List[_Case], needs: str) -> Record:
    return {
        "asked_node": person["node_id"],
        "limit": float(old.limit),
        "suggested": float(new.limit),
        "cases": len(cases),
        "approved": sum(case.approved for case in cases),
        **decided_by([case.record for case in cases]),
        "exceptions": links([case.record for case in cases if not case.approved]),
        "needs": needs,
    }


def decided_by(records: List[Record]) -> Record:
    """How many people made the decisions, and when."""
    times = sorted(record["resolution"]["resolved_at"] for record in records)
    people = {record["resolution"]["responder"] for record in records}
    return {"people": len(people), "from": times[0], "to": times[-1]}


def links(records: List[Record]) -> List[Record]:
    """The decisions without what was shown or answered."""
    return [{key: record[key] for key in ("run_id", "escalation_id")} for record in records]


def counted(evidence: Record) -> str:
    return f"{evidence['cases']} cases (decided by {people_and_period(evidence)})"


def people_and_period(evidence: Record) -> str:
    people = "1 person" if evidence["people"] == 1 else f"{evidence['people']} people"
    first, latest = evidence["from"][:10], evidence["to"][:10]
    period = f"on {first}" if first == latest else f"from {first} to {latest}"
    return f"{people} {period}, UTC"


def percent(share: float) -> str:
    return f"{share * 100:.3g}%"


def _text(number: Decimal) -> str:
    """The number without exponent or trailing zeros."""
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


__all__ = [
    "ExtraChecks",
    "approved",
    "counted",
    "decided_by",
    "decisions_at",
    "extra_check_at",
    "limit_findings",
    "links",
    "people_and_period",
    "percent",
    "plain_path",
    "same_case",
    "shown_as",
    "takes_part",
    "too_many_wrong",
]

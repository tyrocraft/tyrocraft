"""Decisions on categories: when a switch asks a person who nearly always decides the same way.

A switch such as one on ``workflow_input.type`` sends the cases of a category to a human node.
:func:`category_findings` counts what people decided there, each category on its own, with the
thresholds and rules of :mod:`~tyrocraft.core.decision_limits`:

- **Stop asking** about a category that people nearly always approved: send it to another
  route of the switch that asks nobody. If there are several, a person chooses one. The
  switch's ``control`` still sends a share of these cases to the person, at random.
- **Ask again**, if people don't approve too many of these random checks.
- **Name it first**: a category that isn't written in the workflow may be a person's name.
  So a finding only says that there are such categories, and links to a case of each.
"""

import logging
from collections import defaultdict
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Set

from .decision_limits import (
    DEFAULT_CHECK_SHARE,
    DEFAULT_LIMIT_CASES,
    DEFAULT_LIMIT_SHARE,
    MIN_WRONG_CHECKS,
    approved,
    counted,
    decided_by,
    decisions_at,
    links,
    percent,
    plain_path,
    shown_as,
    takes_part,
    too_many_wrong,
)
from .dependency_graph import asks_person, get_child_node_ids
from .escalations import PATH
from .nosql_engine import NoSQLEngine
from .schema_utils import get_value_by_path
from .status_logger import REDACTED

logger = logging.getLogger(__name__)

Record = Dict[str, Any]
_EPSILON = 1e-9
#: How many categories that aren't in the workflow a finding links to
_MAX_EXAMPLES = 10


class _Decisions(NamedTuple):
    """What people decided on the cases of a category, newest first."""

    records: List[Record]
    #: Those that they didn't approve, or not without adding something
    exceptions: List[Record]

    @property
    def approvals(self) -> int:
        return len(self.records) - len(self.exceptions)

    def checks(self) -> "_Decisions":
        """Only the random checks."""
        return _Decisions(*([r for r in part if r.get("control")] for part in self))

    def are_wrong(self, equal_share: float) -> bool:
        """Whether too many of the random checks weren't approved."""
        checks = self.checks()
        return too_many_wrong(len(checks.exceptions), len(checks.records), equal_share)


class _Thresholds(NamedTuple):
    min_cases: int
    equal_share: float
    check_share: float


def category_findings(
    store: NoSQLEngine,
    definition: Record,
    last: Optional[int],
    since: str = "",
    min_cases: int = DEFAULT_LIMIT_CASES,
    equal_share: float = DEFAULT_LIMIT_SHARE,
    check_share: float = DEFAULT_CHECK_SHARE,
) -> List[Record]:
    """What to change in the workflow's switches, from the last ``last`` decisions (None: all)
    at each human node that a switch asks, asked ``since`` a time: the arguments of a
    recommendation each.

    Args:
        min_cases: How many decisions on a category a suggestion needs
        equal_share: The share of them that people approved
        check_share: The share of a category's cases that still goes to a person
    """
    nodes = {node["node_id"]: node for node in definition.get("nodes", [])}
    needed = _Thresholds(max(1, min_cases), equal_share, check_share)
    found: List[Record] = []
    for node_id, node in nodes.items():
        if node.get("node_type") != "switch":
            continue
        try:
            config = node["switch_config"]
            names = {*config["cases"], *_allowed_values(definition)}
            for person in _people(config, nodes):
                asked = decisions_at(store, definition.get("workflow_id"), person, last, since)
                decisions = _by_category(node, person, asked)
                found += _findings(node, person, decisions, names, nodes, needed)
        except Exception:  # an invalid node of a file nobody ran yet
            logger.warning(f"Node {node_id}: looking for categories failed", exc_info=True)
    return found


def _people(config: Record, nodes: Dict[str, Record]) -> List[Record]:
    """The human nodes that a switch asks, or did before, and that take part."""
    checked = (config.get("control") or {}).get("cases", {})
    targets: List[Any] = [*config["cases"].values(), config.get("default"), *checked.values()]
    return [
        nodes[target]
        for target in dict.fromkeys(targets)
        if nodes.get(target, {}).get("node_type") == "human"
        and takes_part(nodes[target])
        and nodes[target]["human_config"]["actions"][0].get("outcome") == "continue"
    ]


def _by_category(node: Record, person: Record, records: List[Record]) -> Dict[str, _Decisions]:
    """The decisions that this switch asked for, by the value that it compared. A run (as in a
    loop) approves a category only once, but each decision against it counts."""
    found: Dict[str, _Decisions] = defaultdict(lambda: _Decisions([], []))
    shown = shown_as(person, plain_path(node["switch_config"]["switch_field"]))
    name = str(shown).split(".")[0]
    entry = (person.get("input_mapping") or {}).get(name) or {}
    asked = [node["node_id"], person["node_id"]]
    seen = set()
    for record in records:
        if shown is None or str(record.get(PATH)).split("/")[-2:] != asked:
            continue
        context = record.get("context")
        value = get_value_by_path(context, shown)
        if not isinstance(value, (str, int, float)) or value == REDACTED:
            continue
        if (
            isinstance(entry, dict)
            and "default" in entry
            and get_value_by_path(context, name) == entry["default"]
        ):
            continue  # maybe the switch saw no value: it doesn't know this default
        category = str(value)  # as the engine compares it
        same = approved(record["resolution"], person)
        case = (category, record.get("run_id") if same else record["escalation_id"], same)
        if case in seen:
            continue
        seen.add(case)
        found[category].records.append(record)
        if not same:
            found[category].exceptions.append(record)
    return found


def _findings(
    node: Record,
    person: Record,
    decisions: Dict[str, _Decisions],
    names: Set[str],
    nodes: Dict[str, Record],
    needed: _Thresholds,
) -> Iterator[Record]:
    config = node["switch_config"]
    checked = (config.get("control") or {}).get("cases", {})
    unlisted = []
    for category, made in sorted(decisions.items()):
        route = config["cases"].get(category, config.get("default"))
        wrong = made.are_wrong(needed.equal_share)
        if route != person["node_id"]:
            if (
                wrong
                and checked.get(category) == person["node_id"]
                and nodes.get(route, {}).get("node_type") != "human"
            ):
                yield _ask_again(node, person, category, made.checks(), nodes, needed)
            continue
        if (
            wrong
            or len(made.records) < needed.min_cases
            or made.approvals < needed.equal_share * len(made.records) - _EPSILON
            or person["human_config"].get("auto_reject")  # elsewhere nobody would reject them
        ):
            continue
        if category in names:
            yield _stop_asking(node, person, category, made, nodes, needed)
        else:
            unlisted.append(made)
    if unlisted:
        yield _name_them(node, person, unlisted, needed)


def _allowed_values(value: Any) -> Iterator[str]:
    """The values that the workflow's own schemas allow (``enum``, ``const``), as text."""
    if isinstance(value, dict):
        if isinstance(value.get("enum"), list):
            yield from map(str, value["enum"])
        if isinstance(value.get("const"), (str, int, float)):
            yield str(value["const"])
        value = list(value.values())
    if isinstance(value, list):
        for inner in value:
            yield from _allowed_values(inner)


def _routes(config: Record, nodes: Dict[str, Record]) -> List[Optional[str]]:
    """The switch's routes without a human node. None: no step, as for a value without a case."""
    targets = dict.fromkeys([*config["cases"].values(), config.get("default") or None])
    return [t for t in targets if (t in nodes and not asks_person(t, nodes)) or t is None]


def _stop_asking(
    node: Record,
    person: Record,
    category: str,
    made: _Decisions,
    nodes: Dict[str, Record],
    needed: _Thresholds,
) -> Record:
    config = node["switch_config"]
    routes = _routes(config, nodes)
    share = (config.get("control") or {}).get("share", needed.check_share)
    evidence = _evidence(person, made, _needs(needed), category=category)
    detail = f"{_approvals(person, evidence)} with “{category}”"
    options = [
        {
            "label": route or "No step: the workflow goes on",
            "changes": [
                _change(node, "cases", merge={category: route}),
                _change(node, "control.cases", merge={category: person["node_id"]}),
                _change(node, "control.share", value=share),
            ],
        }
        for route in routes
    ]
    action: Optional[Record] = None
    if not options:
        detail += f". {node['node_id']} has no route without a person: add one to use this."
    else:
        where = " to one of its other routes, which you choose"
        action = {"label": f"Stop asking about “{category}”"}
        if len(options) == 1:
            where = f" to {routes[0]}" if routes[0] else " on without a step"
            action["changes"] = options[0]["changes"]
        else:
            action["options"] = options
        detail += f". {node['node_id']} can send such cases{where}. Then nobody at {person['node_id']} is asked"
        detail += (
            f", but for {percent(share)}, picked at random, to check that it is right."
            if share
            else "."
        )
    return {
        "kind": "category",
        "node_id": node["node_id"],
        "key": f"stop:{category}",
        "title": f"Stop asking about “{category}” at {person['node_id']}",
        "detail": detail,
        "value": made.approvals / len(made.records),
        "evidence": evidence,
        "action": action,
    }


def _ask_again(
    node: Record,
    person: Record,
    category: str,
    checks: _Decisions,
    nodes: Dict[str, Record],
    needed: _Thresholds,
) -> Record:
    config = node["switch_config"]
    route = config["cases"].get(category)
    cases = {**config["cases"], category: person["node_id"]}
    left = [*nodes.values(), {**node, "switch_config": {**config, "cases": cases}}]
    kept = {child for n in left if n is not node for child in get_child_node_ids(n)}
    needs = (
        f"{MIN_WRONG_CHECKS} checks, and more than {percent(1 - needed.equal_share)} of them, "
        "not approved"
    )
    evidence = _evidence(person, checks, needs, category=category)
    detail = (
        f"{len(checks.exceptions)} of {counted(evidence)} with “{category}” that were picked "
        f"at random to check the change were not simply approved at {person['node_id']}. "
        "Without the check, nobody would have been asked."
    )
    action: Optional[Record] = {
        "label": f"Ask about “{category}” again",
        "changes": [_change(node, "cases", merge={category: person["node_id"]})],
    }
    if route in nodes and route not in kept:
        action = None
        detail += (
            f" Change the case in {node['node_id']} yourself: nothing else leads to {route}, so "
            f"without this case it would run every time. Remove {route} too if you don't need it."
        )
    return {
        "kind": "category",
        "node_id": node["node_id"],
        "key": f"ask:{category}",
        "title": f"Ask about “{category}” at {person['node_id']} again",
        "detail": detail,
        "value": len(checks.exceptions) / len(checks.records),
        "evidence": evidence,
        "action": action,
    }


def _name_them(
    node: Record, person: Record, unlisted: List[_Decisions], needed: _Thresholds
) -> Record:
    """That people nearly always approve categories which only the data has."""
    count = len(unlisted)
    records = [record for made in unlisted for record in made.records]
    exceptions = [record for made in unlisted for record in made.exceptions]
    evidence = _evidence(person, _Decisions(records, exceptions), _needs(needed))
    unlisted = sorted(unlisted, key=lambda made: -len(made.records))
    evidence["categories"] = count
    evidence["examples"] = links([made.records[0] for made in unlisted[:_MAX_EXAMPLES]])
    if count == 1:
        which = "a category"
        why = (
            "Only the data has this category, so it may be a name: open its request to see it. To "
            "stop asking about it, add it to the cases of"
        )
    else:
        which = f"{count} categories"
        why = (
            "Only the data has these categories, so they may be names: open their requests to see "
            "them. To stop asking about one, add it to the cases of"
        )
    return {
        "kind": "category",
        "node_id": node["node_id"],
        "key": f"unlisted:{person['node_id']}",
        "title": f"People nearly always approve {which} that the workflow doesn't list",
        "detail": f"{_approvals(person, evidence)} with {which}. {why} {node['node_id']}.",
        "value": float(count),
        "evidence": evidence,
        "action": None,
    }


def _needs(needed: _Thresholds) -> str:
    return (
        f"{needed.min_cases} decisions on the category, {percent(needed.equal_share)} of them "
        "approvals"
    )


def _approvals(person: Record, evidence: Record) -> str:
    approve = person["human_config"]["actions"][0]
    return (
        f"The answer “{approve.get('label', approve['id'])}” was given at {person['node_id']} in "
        f"{evidence['approved']} of {counted(evidence)}"
    )


def _change(node: Record, name: str, **change: Any) -> Record:
    return {"node_id": node["node_id"], "path": f"switch_config.{name}", **change}


def _evidence(person: Record, made: _Decisions, needs: str, **more: Any) -> Record:
    return {
        "asked_node": person["node_id"],
        **more,
        "cases": len(made.records),
        "approved": made.approvals,
        **decided_by(made.records),
        "exceptions": links(made.exceptions),
        "needs": needs,
    }


__all__ = ["category_findings"]

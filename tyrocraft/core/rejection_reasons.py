"""Reasons for rejection: when people often reject at a human node for the same reason.

:func:`reason_findings` counts the last decisions at each human node of a workflow, without a
model, so only equal reasons are one:

- **The same reason** in many of them: suggest to check it before a person is asked. If a
  field that people were shown was empty in these cases and hardly ever in others, the finding
  names the field, if the workflow itself does: a key of the data may be a person's name.
  Then it also offers to let the node reject such cases itself
  (:mod:`~tyrocraft.core.auto_reject`), but for a share that still goes to a person, at random.
- **People often don't reject** these random checks: suggest to always ask again.
- **Many rejections at a node without a list of reasons**: suggest to add one, since people
  rarely type the same.

A rejection is an action with the outcome ``fail`` or the ID ``reject``. Its reason is the
``reason``, else the ``note`` of the response (:func:`~tyrocraft.core.agent_memory.given_reasons`),
and a typed one is the same whatever its case and spaces. Decisions by timeout don't count,
nor do the human nodes that :func:`~tyrocraft.core.decision_limits.takes_part` leaves out.
"""

import hashlib
import logging
from collections import Counter, defaultdict
from typing import Any, Collection, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from .agent_memory import OTHER_REASON, REASON_FIELDS, given_reasons
from .auto_reject import declared_names, entry_errors, is_empty, matching_entry, rejects
from .decision_limits import (
    DEFAULT_CHECK_SHARE,
    MIN_WRONG_CHECKS,
    decided_by,
    decisions_at,
    links,
    people_and_period,
    percent,
    takes_part,
    too_many_wrong,
)
from .nosql_engine import NoSQLEngine

logger = logging.getLogger(__name__)

#: How many rejections for the same reason a finding needs, and their share of all decisions
DEFAULT_REASON_CASES, DEFAULT_REASON_SHARE = 10, 0.20
#: The list of reasons for a node whose author named none
DEFAULT_REASONS = ("Information is missing", "Information is wrong", "Not allowed")
#: The keywords of a schema that offers choices
_CHOICES = {"enum", "const", "x-available"}
_MAX_REASON_LENGTH = 100
_EPSILON = 1e-9

Record = Dict[str, Any]


def reasons_schema(reasons: Iterable[str]) -> Record:
    """The response schema of a rejection: a reason from the list (:data:`DEFAULT_REASONS` if
    it is empty), or a typed one."""
    texts = {_same(reason): reason.strip() for reason in reasons if reason.strip()}
    texts.pop(_same(OTHER_REASON), None)
    listed = list(texts.values()) or DEFAULT_REASONS
    return {
        "type": "object",
        "required": ["reason"],
        "properties": {
            "reason": {"type": "string", "enum": [*listed, OTHER_REASON]},
            "note": {"type": "string", "description": "Details, or another reason (optional)"},
        },
        "additionalProperties": False,
    }


def reason_findings(
    store: NoSQLEngine,
    definition: Record,
    last: Optional[int],
    since: str = "",
    min_cases: int = DEFAULT_REASON_CASES,
    reason_share: float = DEFAULT_REASON_SHARE,
    equal_share: float = 0.90,
    check_share: float = DEFAULT_CHECK_SHARE,
) -> List[Record]:
    """What to suggest from the reasons for rejection at the workflow's human nodes: the
    arguments of a recommendation each.

    Args:
        min_cases: How many rejections for the same reason (or, for a list of reasons, in
            all) a finding needs
        reason_share: Their share of all decisions at the node
        equal_share: To name an empty field, the share of the cases with it that must have
            been rejected for the reason, and of the other cases that must have it filled in
        check_share: The share of the cases that a node is to reject itself which still goes
            to a person
    """
    found: List[Record] = []
    names = declared_names(definition)
    for node in definition.get("nodes", []):
        if node.get("node_type") != "human":
            continue
        try:
            if takes_part(node):
                records = decisions_at(store, definition.get("workflow_id"), node, last, since)
                found += _findings(
                    node, records, names, max(1, min_cases), reason_share, equal_share, check_share
                )
        except Exception:  # an invalid node of a file nobody ran yet
            logger.warning(
                f"Node {node.get('node_id')}: looking for reasons for rejection failed",
                exc_info=True,
            )
    return found


def _findings(
    node: Record,
    records: List[Record],
    names: Set[str],
    min_cases: int,
    reason_share: float,
    equal_share: float,
    check_share: float,
) -> List[Record]:
    checks: Dict[str, List[Record]] = defaultdict(list)
    for record in records:
        if record.get("checked_field"):
            checks[record["checked_field"]].append(record)
    wrong = {
        field: exceptions
        for field, checked in checks.items()
        if (exceptions := [r for r in checked if not rejects(r["resolution"])])
        and too_many_wrong(len(exceptions), len(checked), equal_share)
    }
    config = node["human_config"]
    found = [
        _ask_again(node, field, exceptions, checks[field], equal_share)
        for field, exceptions in wrong.items()
        if any(entry["if_empty"] == field for entry in config.get("auto_reject") or [])
    ]
    # What the node rejects itself needs no other check
    records = [r for r in records if not matching_entry(config, r.get("context"))]

    def enough(cases: Sequence[Record]) -> bool:
        return len(cases) >= min_cases and len(cases) >= reason_share * len(records) - _EPSILON

    rejected = [record for record in records if rejects(record["resolution"])]
    by_reason: Dict[str, List[Tuple[str, Record]]] = defaultdict(list)
    for record in rejected:
        response, shown = record["resolution"].get("response"), record.get("context")
        prefilled = [  # a form starts with the values shown under the same names
            name
            for name, value in (response.items() if isinstance(response, dict) else ())
            if isinstance(shown, dict) and shown.get(name) == value
        ]
        if reasons := given_reasons(response, ignored=prefilled):
            by_reason[_same(reasons[0])].append((reasons[0], record))
    reasons_found = []
    named = []
    for key, cases in sorted(by_reason.items(), key=lambda item: -len(item[1])):
        same = [record for _, record in cases]
        if enough(same):
            named.append(_short(cases[0][0]))  # as it was written last
            finding = _reason(node, key, named[-1], same, records)
            entry = None
            if empty := _empty_field(same, records, names, wrong.keys(), min_cases, equal_share):
                _name_field(finding, *empty)
                field, among, others = empty
                needed = equal_share * (among + others)
                entry = _entry(node, key, field, same, needed, names, check_share)
            if entry:
                _offer_entry(finding, node, entry)
            else:
                finding["detail"] += " Check this in a step before it, so that people needn't."
            reasons_found.append(finding)
    needs = f"{min_cases} rejections for the same reason, and {percent(reason_share)} of"
    for finding in reasons_found:
        finding["evidence"]["needs"] = f"{needs} all decisions at the step"
    found += reasons_found
    if enough(rejected) and (offer := _offer_list(node, rejected, records, named)):
        offer["evidence"]["needs"] = (
            f"{min_cases} rejections, and {percent(reason_share)} of all decisions at the step"
        )
        found.append(offer)
    return found


def _same(reason: str) -> str:
    """The same for all spellings of a reason that count as one."""
    return " ".join(reason.casefold().split())


def _reason(
    node: Record, key: str, reason: str, cases: List[Record], records: List[Record]
) -> Record:
    node_id = node["node_id"]
    evidence = {**_evidence(node, cases, records), "reason": reason}
    return {
        "kind": "reason",
        "node_id": node_id,
        "key": hashlib.sha256(key.encode()).hexdigest()[:12],
        "title": f"Check for “{reason}” before asking at {node_id}",
        "detail": (
            f"{len(cases)} of {len(records)} decisions at {node_id} "
            f"({percent(len(cases) / len(records))}) were rejections for “{reason}” "
            f"(by {people_and_period(evidence)})."
        ),
        "value": len(cases) / len(records),
        "evidence": evidence,
    }


def _name_field(finding: Record, field: str, among: int, others: int) -> None:
    """Add the empty field to a reason: ``among`` its cases, and the ``others``."""
    evidence = finding["evidence"]
    cases, rest = evidence["cases"], evidence["decisions"] - evidence["cases"]
    evidence["empty_field"] = field
    finding["detail"] += (
        f" In {'all' if among == cases else among} of them the field {field} was empty, "
        f"and in {others or 'none'} of the other {rest}."
    )


def _entry(
    node: Record,
    key: str,
    field: str,
    cases: List[Record],
    needed: float,
    names: Set[str],
    check_share: float,
) -> Optional[Record]:
    """The ``auto_reject`` entry that answers as people did in the cases with the empty field:
    if ``needed`` of them have the same action, and it can be taken without asking."""
    cases = [record for record in cases if is_empty(record["context"], field)]
    counted = Counter(record["resolution"]["action"] for record in cases)
    action, count = counted.most_common(1)[0]
    if count < needed - _EPSILON:
        return None
    given = next(r["resolution"] for r in cases if r["resolution"]["action"] == action)["response"]
    response = {}  # only the reason: a note typed with it is about that case
    for name in REASON_FIELDS:
        text = given.get(name)
        if isinstance(text, str) and _same(text) in (key, _same(OTHER_REASON)):
            response[name] = text.strip()
            if _same(text) == key:
                break
    entry = {
        "if_empty": field,
        "action": action,
        "response": response,
        "check_share": check_share,
    }
    actions, inputs = node["human_config"]["actions"], set(node.get("input_mapping") or {})
    if len(key) > _MAX_REASON_LENGTH or entry_errors(entry, actions, inputs, names):
        return None
    return entry


def _offer_entry(finding: Record, node: Record, entry: Record) -> None:
    """Offer to let the node reject the cases of a reason itself."""
    node_id, share = node["node_id"], entry["check_share"]
    finding["detail"] += (
        f" The step can reject such cases itself, with this reason. Then nobody is asked about "
        f"them, but for {percent(share)} of them, picked at random, to check that it is right."
    )
    finding["action"] = {
        "label": "Reject them without asking",
        "changes": [{"node_id": node_id, "path": "human_config.auto_reject", "add": entry}],
    }


def _ask_again(
    node: Record, field: str, wrong: List[Record], checks: List[Record], equal_share: float
) -> Record:
    """Suggest to remove an ``auto_reject`` entry that people often don't confirm."""
    node_id = node["node_id"]
    evidence = {**_evidence(node, checks, checks), "empty_field": field}
    evidence["exceptions"] = links(wrong)
    evidence["needs"] = (
        f"{MIN_WRONG_CHECKS} checks, and more than {percent(1 - equal_share)} of them, not rejected"
    )
    return {
        "kind": "reason",
        "node_id": node_id,
        "key": f"ask:{field}",
        "title": f"Always ask at {node_id} if {field} is empty",
        "detail": (
            f"{node_id} rejects cases with an empty {field} without asking. {len(wrong)} of "
            f"{len(checks)} of them that were picked at random to check this were not rejected "
            f"(decided by {people_and_period(evidence)})."
        ),
        "value": len(wrong) / len(checks),
        "evidence": evidence,
        "action": {
            "label": "Always ask again",
            "changes": [
                {
                    "node_id": node_id,
                    "path": "human_config.auto_reject",
                    "remove": {"if_empty": field},
                }
            ],
        },
    }


def _offer_list(
    node: Record, rejected: List[Record], records: List[Record], named: List[str]
) -> Optional[Record]:
    """Suggest a list of reasons, if an action that rejects has none."""
    node_id = node["node_id"]
    actions = node["human_config"]["actions"]
    forms = {action["id"]: _with_list(action, named) for action in actions if rejects(action)}
    changes = [
        # Only the form: a newer version of the workflow may have other actions
        {"node_id": node_id, "path": f"human_config.actions.{name}.response_schema", "value": form}
        for name, form in forms.items()
        if form is not None
    ]
    if not changes:
        return None
    return {
        "kind": "reason",
        "node_id": node_id,
        "key": "list",
        "title": f"Offer a list of reasons for a rejection at {node_id}",
        "detail": (
            f"{len(rejected)} of {len(records)} decisions at {node_id} "
            f"({percent(len(rejected) / len(records))}) were rejections. If people choose the "
            "reason from a list, frequent ones are found and can be checked before a person is "
            "asked. The suggested list is only a start: change it to the reasons of this step."
        ),
        "value": len(rejected) / len(records),
        "evidence": _evidence(node, rejected, records),
        "action": {"label": "Add a list of reasons", "changes": changes},
    }


def _with_list(action: Record, named: List[str]) -> Optional[Record]:
    """The response schema of an action with a list of reasons. None if it already lets people
    choose something, or can't be extended here (in a file, or without fields)."""
    source = action.get("response_schema")
    offered = reasons_schema([*named, *DEFAULT_REASONS])
    if source is None:
        return {"source_type": "inline", "inline": offered}
    form = source.get("inline")
    if not isinstance(form, dict) or not isinstance(form.get("properties"), dict):
        return None
    fields = form["properties"]
    if _has_choices(list(fields.values())):
        return None
    extended = {
        **form,
        "type": "object",
        "required": [*dict.fromkeys([*form.get("required", []), "reason"])],
        "properties": {
            **offered["properties"],
            **fields,
            "reason": offered["properties"]["reason"],
        },
    }
    return {**source, "inline": extended}


def _has_choices(schema: Any) -> bool:
    if isinstance(schema, dict):
        return bool(_CHOICES & schema.keys()) or _has_choices(list(schema.values()))
    return isinstance(schema, list) and any(_has_choices(part) for part in schema)


def _evidence(node: Record, cases: List[Record], records: List[Record]) -> Record:
    return {
        "asked_node": node["node_id"],
        "cases": len(cases),
        "decisions": len(records),
        **decided_by(cases),
        "exceptions": links(cases),
    }


def _empty_field(
    cases: List[Record],
    records: List[Record],
    names: Set[str],
    refuted: Collection[str],
    min_cases: int,
    equal_share: float,
) -> Optional[Tuple[str, int, int]]:
    """The field whose emptiness says best that people reject for the reason: how many of the
    cases, and how many other decisions, had it empty. None if none says so clearly: it must
    be empty in ``min_cases`` of them, and filled in in as many others. Not one that random
    checks ``refuted``."""
    records = [record for record in records if isinstance(record.get("context"), dict)]
    chosen = {record["escalation_id"] for record in cases}
    rest = sum(record["escalation_id"] not in chosen for record in records)
    fields = {field for record in records for field in _fields(record["context"], names)}
    best = None
    for field in sorted(fields.difference(refuted)):
        empty = [r["escalation_id"] in chosen for r in records if is_empty(r["context"], field)]
        among = sum(empty)
        others = len(empty) - among
        if (
            among >= min_cases
            and among >= equal_share * len(empty) - _EPSILON
            and rest - others >= max(min_cases, equal_share * rest - _EPSILON)
            and (best is None or among > best[1])
        ):
            best = (field, among, others)
    return best


def _fields(value: Any, names: Set[str], path: str = "") -> Iterator[str]:
    """The fields of an object with these names, also inside others (``request.receipt``)."""
    if not isinstance(value, dict):
        return
    for name in names & value.keys():
        yield f"{path}{name}"
        yield from _fields(value[name], names, f"{path}{name}.")


def _short(reason: str) -> str:
    reason = " ".join(reason.split())
    if len(reason) <= _MAX_REASON_LENGTH:
        return reason
    return reason[: _MAX_REASON_LENGTH - 1].rstrip() + "…"


__all__ = ["reason_findings", "reasons_schema"]

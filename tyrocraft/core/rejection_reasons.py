"""Reasons for rejection: when people often reject at a human node for the same reason.

:func:`reason_findings` counts the last decisions at each human node of a workflow, without a
model, so only equal reasons are one:

- **The same reason** in many of them: suggest to check it before a person is asked. If a
  field that people were shown was empty in these cases and hardly ever in others, the finding
  names the field, if the workflow itself does: a key of the data may be a person's name.
- **Many rejections at a node without a list of reasons**: suggest to add one, since people
  rarely type the same.

A rejection is an action with the outcome ``fail`` or the ID ``reject``. Its reason is the
``reason``, else the ``note`` of the response (:func:`~tyrocraft.core.agent_memory.given_reasons`),
and a typed one is the same whatever its case and spaces. Decisions by timeout don't count,
nor do the human nodes that :func:`~tyrocraft.core.decision_limits.takes_part` leaves out.
"""

import hashlib
import logging
from collections import defaultdict
from typing import Any, Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from .agent_memory import OTHER_REASON, given_reasons
from .decision_limits import (
    decided_by,
    decisions_at,
    links,
    people_and_period,
    percent,
    takes_part,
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
) -> List[Record]:
    """What to suggest from the reasons for rejection at the workflow's human nodes: the
    arguments of a recommendation each.

    Args:
        min_cases: How many rejections for the same reason (or, for a list of reasons, in
            all) a finding needs
        reason_share: Their share of all decisions at the node
        equal_share: To name an empty field, the share of the cases with it that must have
            been rejected for the reason, and of the other cases that must have it filled in
    """
    found: List[Record] = []
    names = _declared(definition)
    for node in definition.get("nodes", []):
        if node.get("node_type") != "human":
            continue
        try:
            if takes_part(node):
                records = decisions_at(store, definition.get("workflow_id"), node, last, since)
                found += _findings(
                    node, records, names, max(1, min_cases), reason_share, equal_share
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
) -> List[Record]:
    def enough(cases: Sequence[Record]) -> bool:
        return len(cases) >= min_cases and len(cases) >= reason_share * len(records) - _EPSILON

    rejected = [record for record in records if _rejects(record["resolution"])]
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
    found = []
    named = []
    for key, cases in sorted(by_reason.items(), key=lambda item: -len(item[1])):
        same = [record for _, record in cases]
        if enough(same):
            named.append(_short(cases[0][0]))  # as it was written last
            empty = _empty_field(same, records, names, min_cases, equal_share)
            found.append(_reason(node, key, named[-1], same, records, empty))
    needs = f"{min_cases} rejections for the same reason, and {percent(reason_share)} of"
    for finding in found:
        finding["evidence"]["needs"] = f"{needs} all decisions at the step"
    if enough(rejected) and (offer := _offer_list(node, rejected, records, named)):
        offer["evidence"]["needs"] = (
            f"{min_cases} rejections, and {percent(reason_share)} of all decisions at the step"
        )
        found.append(offer)
    return found


def _same(reason: str) -> str:
    """The same for all spellings of a reason that count as one."""
    return " ".join(reason.casefold().split())


def _rejects(choice: Record) -> bool:
    """Whether a resolution, or an action of a human node, is a rejection."""
    return choice.get("outcome") == "fail" or choice.get("action", choice.get("id")) == "reject"


def _reason(
    node: Record,
    key: str,
    reason: str,
    cases: List[Record],
    records: List[Record],
    empty: Optional[Tuple[str, int, int]],
) -> Record:
    node_id = node["node_id"]
    evidence = {**_evidence(node, cases, records), "reason": reason}
    detail = (
        f"{len(cases)} of {len(records)} decisions at {node_id} "
        f"({percent(len(cases) / len(records))}) were rejections for “{reason}” "
        f"(by {people_and_period(evidence)})."
    )
    if empty:
        field, among, others = empty
        evidence["empty_field"] = field
        detail += (
            f" In {'all' if among == len(cases) else among} of them the field {field} was empty, "
            f"and in {others or 'none'} of the other {len(records) - len(cases)}."
        )
    return {
        "kind": "reason",
        "node_id": node_id,
        "key": hashlib.sha256(key.encode()).hexdigest()[:12],
        "title": f"Check for “{reason}” before asking at {node_id}",
        "detail": f"{detail} Check this in a step before it, so that people needn't.",
        "value": len(cases) / len(records),
        "evidence": evidence,
    }


def _offer_list(
    node: Record, rejected: List[Record], records: List[Record], named: List[str]
) -> Optional[Record]:
    """Suggest a list of reasons, if an action that rejects has none."""
    node_id = node["node_id"]
    actions = node["human_config"]["actions"]
    forms = {action["id"]: _with_list(action, named) for action in actions if _rejects(action)}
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
    min_cases: int,
    equal_share: float,
) -> Optional[Tuple[str, int, int]]:
    """The field whose emptiness says best that people reject for the reason: how many of the
    cases, and how many other decisions, had it empty. None if none says so clearly: it must
    be empty in ``min_cases`` of them, and filled in in as many others."""
    records = [record for record in records if isinstance(record.get("context"), dict)]
    shown = [dict(_fields(record["context"], names)) for record in records]
    chosen = {record["escalation_id"] for record in cases}
    is_case = [record["escalation_id"] in chosen for record in records]
    best = None
    for name in sorted({name for fields in shown for name in fields}):
        empty = [
            case for case, fields in zip(is_case, shown, strict=True) if fields.get(name, True)
        ]
        among, rest = sum(empty), len(records) - sum(is_case)
        others = len(empty) - among
        if (
            among >= min_cases
            and among >= equal_share * len(empty) - _EPSILON
            and rest - others >= max(min_cases, equal_share * rest - _EPSILON)
            and (best is None or among > best[1])
        ):
            best = (name, among, others)
    return best


def _declared(value: Any) -> Set[str]:
    """The names of fields that the workflow itself has: inputs of nodes and properties of
    inline schemas."""
    names: Set[str] = set()
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in ("properties", "input_mapping") and isinstance(inner, dict):
                names |= set(inner)
            names |= _declared(inner)
    elif isinstance(value, list):
        for inner in value:
            names |= _declared(inner)
    return names


def _fields(value: Any, names: Set[str], path: str = "") -> Iterator[Tuple[str, bool]]:
    """The fields of an object with these names, also inside others (``request.receipt``), and
    whether each is empty."""
    if not isinstance(value, dict):
        return
    for name in names & value.keys():
        field = value[name]
        yield f"{path}{name}", field is None or field in ("", [], {}) or _blank(field)
        yield from _fields(field, names, f"{path}{name}.")


def _blank(value: Any) -> bool:
    return isinstance(value, str) and not value.strip()


def _short(reason: str) -> str:
    reason = " ".join(reason.split())
    if len(reason) <= _MAX_REASON_LENGTH:
        return reason
    return reason[: _MAX_REASON_LENGTH - 1].rstrip() + "…"


__all__ = ["reason_findings", "reasons_schema"]

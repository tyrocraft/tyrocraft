"""Reasons for rejection: when people often reject at a human node for the same reason.

:func:`reason_findings` counts the last decisions at each human node of a workflow, without a
model, so only equal reasons are one:

- **The same reason** in many of them: recommend to check it before a person is asked. If a
  field that people were shown was empty in these cases and hardly ever in others, the finding
  names the field, if the workflow itself does: a key of the data may be a person's name.
  Then it also offers to let the node reject such cases itself
  (:mod:`~tyrocraft.core.auto_reject`), but for a share that still goes to a person, at random.
- **People often don't reject** these random checks: recommend to always ask again.
- **Many rejections at a node without a list of reasons**: recommend to add one, since people
  rarely type the same.

A rejection is an action with the outcome ``fail`` or the ID ``reject``. Its reason is the
``reason``, else the ``note`` of the response (:func:`~tyrocraft.core.agent_memory.given_reasons`),
and a typed one is the same whatever its case and spaces. Decisions by timeout don't count,
nor do the human nodes that :func:`~tyrocraft.core.decision_limits.takes_part` leaves out.
"""

import hashlib
import logging
from collections import Counter, defaultdict
from typing import (
    Any,
    Collection,
    Dict,
    Iterable,
    Iterator,
    List,
    NamedTuple,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from .agent_memory import OTHER_REASON, REASON_FIELDS, given_reasons
from .auto_reject import entry_errors, is_empty, matching_entry, rejects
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
from .mapping_fields import source_schemas
from .nosql_engine import NoSQLEngine

logger = logging.getLogger(__name__)

#: How many rejections for the same reason a finding needs, and their share of all decisions
DEFAULT_REASON_CASES, DEFAULT_REASON_SHARE = 10, 0.20
#: The list of reasons for a node whose author named none
DEFAULT_REASONS = ("Information is missing", "Information is wrong", "Not allowed")
#: The keywords of a schema that offers choices
_CHOICES = {"enum", "const", "x-available"}
_MAX_REASON_LENGTH = 100
#: How many fields that explain a reason as well are named
_MAX_FIELDS = 3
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
    """What to recommend from the reasons for rejection at the workflow's human nodes: the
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
    names = _declared(definition)
    schemas, _ = source_schemas(definition, _InlineSchemas)
    for node in definition.get("nodes", []):
        if node.get("node_type") != "human":
            continue
        try:
            config = node["human_config"]
            entries = config.get("auto_reject") if config.get("suggest_changes", True) else None
            if not entries and not takes_part(node):
                continue
            records = decisions_at(store, definition.get("workflow_id"), node, last, since)
            wrong = _wrong_checks(records, equal_share)
            found += [
                _ask_again(node, entry["if_empty"], *wrong[entry["if_empty"]], equal_share)
                for entry in entries or []
                if entry["if_empty"] in wrong
            ]
            if takes_part(node):
                # What the node rejects itself needs no other check
                own = {entry["if_empty"] for entry in config.get("auto_reject") or []}
                asked = [
                    r
                    for r in records
                    if r.get("checked_field") not in own
                    and not matching_entry(node, r.get("context"), schemas)
                ]
                found += _findings(
                    node,
                    asked,
                    _Fields(node, names, schemas, wrong.keys()),
                    max(1, min_cases),
                    reason_share,
                    equal_share,
                    check_share,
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
    fields: "_Fields",
    min_cases: int,
    reason_share: float,
    equal_share: float,
    check_share: float,
) -> List[Record]:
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
    found = []
    named = []
    for key, cases in sorted(by_reason.items(), key=lambda item: -len(item[1])):
        same = [record for _, record in cases]
        if enough(same):
            named.append(_short(cases[0][0]))  # as it was written last
            finding = _reason(node, key, named[-1], same, records)
            entry = None
            if empty := fields.empty(same, records, min_cases, equal_share):
                _name_field(finding, empty)
                if not empty.others:
                    entry = _entry(node, key, empty, equal_share, check_share)
            if entry:
                _offer_entry(finding, node, entry)
            else:
                finding["detail"] += " Check this in a step before it, so that people needn't."
            found.append(finding)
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


def _name_field(finding: Record, empty: "_Empty") -> None:
    """Add the empty field to a reason."""
    evidence = finding["evidence"]
    cases, rest = evidence["cases"], evidence["decisions"] - evidence["cases"]
    among = len(empty.cases)
    evidence["empty_field"] = empty.field
    finding["detail"] += (
        f" In {'all' if among == cases else among} of them the field {empty.field} was empty, "
        f"and in {empty.exceptions or 'none'} of the other {rest}."
    )
    if empty.others:
        more = len(empty.others) - _MAX_FIELDS
        others = ", ".join(empty.others[:_MAX_FIELDS]) + (f" and {more} more" if more > 0 else "")
        finding["detail"] += (
            f" The same goes for {others}: only a person can tell which one the reason is about."
        )


def _entry(
    node: Record, key: str, empty: "_Empty", equal_share: float, check_share: float
) -> Optional[Record]:
    """The ``auto_reject`` entry that answers as people did in the cases with the empty field:
    if enough of them have the same action, and it can be taken without asking."""
    cases = empty.cases
    needed = equal_share * (len(cases) + empty.exceptions)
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
        "if_empty": empty.field,
        "action": action,
        "response": response,
        "check_share": check_share,
    }
    if len(key) > _MAX_REASON_LENGTH or entry_errors(node, entry):
        return None
    return entry


def _offer_entry(finding: Record, node: Record, entry: Record) -> None:
    """Offer to let the node reject the cases of a reason itself."""
    node_id, share = node["node_id"], entry["check_share"]
    finding["detail"] += (
        " The step can reject such cases itself, with this reason. Then nobody is asked about them"
    ) + (
        f", but for {percent(share)}, picked at random, to check that it is right."
        if share
        else "."
    )
    finding["action"] = {
        "label": "Reject them without asking",
        "changes": [{"node_id": node_id, "path": "human_config.auto_reject", "add": entry}],
    }


def _wrong_checks(
    records: List[Record], equal_share: float
) -> Dict[str, Tuple[List[Record], List[Record]]]:
    """The random checks of rejections without asking that people often didn't reject, by the
    empty field: those, and all."""
    checks: Dict[str, List[Record]] = defaultdict(list)
    for record in records:
        if record.get("checked_field"):
            checks[record["checked_field"]].append(record)
    wrong = {f: [r for r in done if not rejects(r["resolution"])] for f, done in checks.items()}
    return {
        field: (exceptions, checks[field])
        for field, exceptions in wrong.items()
        if too_many_wrong(len(exceptions), len(checks[field]), equal_share)
    }


def _ask_again(
    node: Record, field: str, wrong: List[Record], checks: List[Record], equal_share: float
) -> Record:
    """Recommend to remove an ``auto_reject`` entry that people often don't confirm."""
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
    """Recommend a list of reasons, if an action that rejects has none."""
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
            "asked. The recommended list is only a start: change it to the reasons of this step."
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


class _InlineSchemas:
    """Resolves the schemas that a definition has itself."""

    @staticmethod
    def resolve_schema(source: Any, node_id: str) -> Any:
        if source.get("source_type") != "inline":
            raise ValueError(f"The schema of {node_id} is in a file")
        return source["inline"]


class _Empty(NamedTuple):
    """A field whose emptiness goes with a reason."""

    field: str
    #: The rejections for the reason in which it was empty
    cases: List[Record]
    #: How many other decisions had it empty
    exceptions: int
    #: Other fields that explain the reason too, not inside this one or around it
    others: List[str]


class _Fields(NamedTuple):
    """The fields that people were shown at a node."""

    node: Record
    #: The names that may be shown: a key of the data may be a person's name
    names: Set[str]
    schemas: Dict[str, Any]
    #: The fields whose emptiness is known not to mean a rejection, by random checks
    refuted: Collection[str]

    def empty(
        self, cases: List[Record], records: List[Record], min_cases: int, equal_share: float
    ) -> Optional[_Empty]:
        """The field whose emptiness says best that people reject for the reason. None if none
        says so clearly: it must be empty in ``min_cases`` of the ``cases``, and filled in in as
        many other ``records``."""
        chosen = {record["escalation_id"] for record in cases}
        versions: Dict[str, Set[Any]] = defaultdict(set)  # those that have the field
        for record in records:
            for field in _paths(record.get("context"), self.names):
                versions[field].add(record.get("version"))
        found = []
        for field in sorted(versions):
            if any(_related(field, refuted) for refuted in self.refuted):
                continue
            # An earlier version without the field says nothing about it
            comparable = [r for r in records if r.get("version") in versions[field]]
            blank = [
                r for r in comparable if is_empty(r.get("context"), field, self.node, self.schemas)
            ]
            among = [r for r in blank if r["escalation_id"] in chosen]
            rest = sum(r["escalation_id"] not in chosen for r in comparable)
            others = len(blank) - len(among)
            if (
                len(among) >= min_cases
                and len(among) >= equal_share * len(blank) - _EPSILON
                and rest - others >= max(min_cases, equal_share * rest - _EPSILON)
            ):
                found.append(_Empty(field, among, others, []))
        if not found:
            return None
        best = max(found, key=lambda empty: (len(empty.cases), -empty.field.count(".")))
        return best._replace(others=[e.field for e in found if not _related(e.field, best.field)])


def _related(field: str, other: str) -> bool:
    """Whether one of the fields is the other, or inside it."""
    return f"{field}.".startswith(f"{other}.") or f"{other}.".startswith(f"{field}.")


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


def _paths(value: Any, names: Set[str], path: str = "") -> Iterator[str]:
    """The fields of an object with these names, also inside others (``request.receipt``)."""
    if not isinstance(value, dict):
        return
    for name in names & value.keys():
        yield f"{path}{name}"
        yield from _paths(value[name], names, f"{path}{name}.")


def _short(reason: str) -> str:
    reason = " ".join(reason.split())
    if len(reason) <= _MAX_REASON_LENGTH:
        return reason
    return reason[: _MAX_REASON_LENGTH - 1].rstrip() + "…"


__all__ = ["reason_findings", "reasons_schema"]

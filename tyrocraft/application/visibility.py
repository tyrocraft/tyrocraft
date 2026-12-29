"""Which runs of others somebody sees and may act on: the group's setting ``runs_of_others``.

One filter for all of it: who may not see others' runs, reads the store through
:class:`OwnRuns`, in which they don't exist. So what counts, lists or looks up runs, needn't know
of it, and a collection that nobody thought of here shows nothing.
"""

from typing import TYPE_CHECKING, Any, Dict, Iterable, List, NoReturn, Optional, Sequence

from ..core.events import SCHEDULE, STARTER, forget_starters, starter_of
from ..core.nosql_engine import NoSQLEngine
from .errors import Forbidden
from .roles import CREATOR, at_least, caller

if TYPE_CHECKING:
    from .context import AppContext

#: The values of ``runs_of_others``: act on them as the role allows (default), only see them, or
#: neither. Creators and admins are exempt
ACT, VIEW, HIDDEN = RULES = ("act", "view", "hidden")

#: Collections with the ID of the user who started the run
_BY_STARTER = frozenset({"workflow_runs", "workflow_escalations", "events"})
#: Collections whose documents belong to the run with their ``run_id``
_BY_RUN = frozenset(
    {
        *("workflow_node_runs", "workflow_tool_calls", "workflow_payloads"),
        *("workflow_node_memory", "run_checkpoints", "jobs", "log_records"),
    }
)
#: Collections that say nothing about runs
_FOR_ALL = frozenset(
    {
        *("assets", "asset_snapshots", "schedules", "bundled_schedules"),
        *("project_settings", "store_format", "events_seq"),
    }
)


def rule(ctx: "AppContext") -> str:
    """What the caller may do with runs that others started: ``act``, ``view`` or ``hidden``."""
    person = caller()
    if at_least(person.role_in(ctx.group), CREATOR):
        return ACT
    value = ctx.settings.runs_of_others or ACT
    return value if value in RULES else HIDDEN  # e.g. of a newer version


def _own() -> List[Optional[str]]:
    """Whose runs aren't those of others: one's own, and scheduled ones, which are nobody's."""
    user_id = caller().user_id
    return [SCHEDULE] if user_id is None else [user_id, SCHEDULE]


def for_caller(ctx: "AppContext", store: NoSQLEngine) -> NoSQLEngine:
    """``store`` as the caller may read it."""
    return OwnRuns(store, _own()) if rule(ctx) == HIDDEN else store


def may_act(ctx: "AppContext", document: Dict[str, Any]) -> bool:
    """Whether the caller may act on the run of a stored run or escalation, if their role allows."""
    return rule(ctx) == ACT or document.get(STARTER) in _own()


def check_may_act(ctx: "AppContext", document: Dict[str, Any]) -> None:
    """Raise ``Forbidden`` unless :func:`may_act`. Look the document up in a store
    :func:`for_caller` first: one that is hidden doesn't exist."""
    if not may_act(ctx, document):
        raise Forbidden(
            "Somebody else started this run, and in this group only creators and admins act on "
            "runs of others"
        )


def mark_scheduled(store: NoSQLEngine, tag: str) -> None:
    """Mark scheduled runs of earlier versions as such, before the setting is used."""
    unmarked = {STARTER: {"$exists": False}, "tags": {"$contains": tag}}
    with store.transaction():
        for run in store.find("workflow_runs", unmarked):
            for collection in _BY_STARTER:
                store.update(collection, {"run_id": run["run_id"]}, {STARTER: SCHEDULE})
    forget_starters()


class OwnRuns(NoSQLEngine):
    """``store`` without the runs of others, to read only: those that ``starters`` started, what
    belongs to them, and what says nothing about runs."""

    def __init__(self, store: NoSQLEngine, starters: Sequence[Optional[str]]) -> None:
        self._store, self._starters = store, list(starters)

    def _query(self, collection: str, query: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return {**(query or {}), STARTER: {"$in": self._starters}}

    def _shown(self, collection: str, documents: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The documents whose run is shown; for collections without its starter."""
        if collection == "workflow_escalation_events":
            return [
                d
                for d in documents
                if self.find_one("workflow_escalations", {"escalation_id": d["escalation_id"]})
            ]
        if collection not in _BY_RUN:
            return []
        return [
            d
            for d in documents
            if d.get("run_id") and starter_of(self._store, d["run_id"]) in self._starters
        ]

    def find(
        self,
        collection: str,
        query: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        if collection in _FOR_ALL:
            return self._store.find(collection, query, limit, skip)
        if collection in _BY_STARTER:
            return self._store.find(collection, self._query(collection, query), limit, skip)
        found = self._shown(collection, self._store.find(collection, query))[skip or 0 :]
        return found if limit is None else found[:limit]

    def find_one(self, collection: str, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return next(iter(self.find(collection, query, limit=1)), None)

    def find_latest(
        self,
        collection: str,
        query: Optional[Dict[str, Any]],
        field: str,
        limit: int,
        skip: int = 0,
    ) -> List[Dict[str, Any]]:
        if collection in _FOR_ALL:
            return self._store.find_latest(collection, query, field, limit, skip)
        if collection in _BY_STARTER:
            only = self._query(collection, query)
            return self._store.find_latest(collection, only, field, limit, skip)
        return super().find_latest(collection, query, field, limit, skip)

    def find_without(
        self, collection: str, query: Optional[Dict[str, Any]], fields: Sequence[str]
    ) -> List[Dict[str, Any]]:
        if collection in _FOR_ALL:
            return self._store.find_without(collection, query, fields)
        if collection in _BY_STARTER:
            return self._store.find_without(collection, self._query(collection, query), fields)
        return self._shown(collection, self._store.find_without(collection, query, fields))

    def count(self, collection: str, query: Optional[Dict[str, Any]] = None) -> int:
        if collection in _FOR_ALL:
            return self._store.count(collection, query)
        if collection in _BY_STARTER:
            return self._store.count(collection, self._query(collection, query))
        return len(self.find(collection, query))

    def list_collections(self) -> List[str]:
        return self._store.list_collections()

    def refresh(self) -> None:
        self._store.refresh()

    def close(self) -> None:
        """The store stays open: it is another one's."""

    def _read_only(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise RuntimeError("What somebody may read is not for writing")

    insert = insert_many = update = update_one = delete = delete_one = _read_only
    drop_collection = _read_only

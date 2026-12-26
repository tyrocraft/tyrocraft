"""Per-node checkpoints: a re-claimed run, or a new run that resumes a failed one,
continues instead of starting over.

After each top-level node finishes, and after each finished child of a group or
loop body (#294), the engine saves a checkpoint in the run's records (collection
``run_checkpoints``): the node's result and the data router outputs it produced
(its own and those of the child nodes it ran). When the run executes again under
the same run ID (a worker re-claimed its job), the engine restores those outputs
into the data router and skips the checkpointed nodes; nodes that were running
restart. Checkpoints are deleted once the run succeeded; those of a run that
ended otherwise are kept (until :meth:`CheckpointStore.prune`), so that a new run
can resume it (#355): :meth:`CheckpointStore.resume` copies what it restores.

A checkpoint is keyed by its node's *path* (:func:`path_key`): the top-level
node, then each enclosing container and loop iteration down to the node, e.g.
``"review"`` (top level), ``"review/2/draft"`` (``draft`` in iteration 2 of loop
``review``) or ``"review/2/checks/lint"`` (``lint`` in group ``checks`` there).

A checkpoint: ``{"run_id", "node_id", "path", "result" (``NodeExecutionResult``
fields), "outputs" ({node_id: output}), "tokens_used", "saved_at"}``;
``tokens_used`` is the run's token count when it was saved (a resumed run
counts on from the highest, so its token budget includes the restored nodes and
the tokens its lost attempt spent before them). One more document per run,
``{"run_id", "started": true, "definition", "workflow_input"}``, records that the
run's ``on_start`` hooks ran (executed again, it doesn't run them again) and what
it ran; it gets ``"finished": true`` when the run ended without success. A run that uses the available models or
tools (see :mod:`~agent_framework.core.availability`) keeps them in one more,
``{"run_id", "available": {"models": [...], "tools": [...]}}``: a resumed run
chooses from the same.

The branch a conditional or switch chose is kept too (#306), before the branch
runs: ``{"run_id", "choice_path" (the container's path), "choice" (the decision,
``{"branch", ...}``), "saved_at"}``. A resumed container takes that decision
instead of evaluating its condition again; the branch itself is checkpointed
under the container's path plus its node ID (e.g. ``"route/escalate"``).

A container that failed and is retried runs its children again under the same
paths. What its failed attempt had saved is set aside first, in one document per
container, ``{"run_id", "attempt_of" (its path), "documents", "tokens_used"}``: the
attempt that got furthest. A parallel group runs only its unfinished members again: the
others' checkpoints stay, and each unfinished one's are set aside under its own path. A run executed again goes on with the current attempt;
a run that resumes it takes whichever got further.

A run that resumes another one has ``{"run_id", "resumed_from", "fresh",
"repeated"}`` (see :meth:`CheckpointStore.resume`); :mod:`~agent_framework.core.resume` decides what a
run of a changed workflow restores.
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .node_executor import NodeExecutionResult
from .nosql_engine import NoSQLEngine
from .status_logger import current_path

__all__ = ["CHECKPOINTS_COLLECTION", "CheckpointStore", "Restored", "current_path", "path_key"]

CHECKPOINTS_COLLECTION = "run_checkpoints"

#: A restored checkpoint: the node's result and the data router outputs it produced
Restored = Tuple[NodeExecutionResult, Dict[str, Any]]


def path_key(path: Tuple[str, ...]) -> str:
    """A checkpoint's key: the path's segments joined with ``/``."""
    return "/".join(path)


def belongs_to(doc: Dict[str, Any], path: str) -> bool:
    """Whether a document belongs to an attempt of the container at ``path``: a
    checkpoint, decision or set-aside attempt below it, or its own decision."""
    key = doc.get("path") or doc.get("choice_path") or doc.get("attempt_of") or ""
    return key.startswith(f"{path}/") or doc.get("choice_path") == path


def is_restorable(doc: Dict[str, Any]) -> bool:
    """Whether a run that resumes the checkpoint's run restores it: the node succeeded,
    or the run went on without it (it may fail gracefully)."""
    if "node_id" not in doc:
        return False
    metadata = doc["result"].get("metadata") or {}
    return bool(
        doc["result"]["success"]
        or (metadata.get("can_fail_gracefully") and not metadata.get("token_budget_exhausted"))
    )


def furthest(docs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The documents with each retried container's attempt that got furthest (most
    nodes to restore; the current one if equal), without the set-aside ones."""
    aside = [doc for doc in docs if "attempt_of" in doc]
    if not aside:
        return docs
    outer = min(aside, key=lambda doc: str(doc["attempt_of"]).count("/"))
    current = [doc for doc in docs if belongs_to(doc, outer["attempt_of"])]
    docs = [doc for doc in docs if doc is not outer]
    if sum(map(is_restorable, outer["documents"])) > sum(map(is_restorable, current)):
        docs = [doc for doc in docs if doc not in current] + outer["documents"]
    return furthest(docs)


class CheckpointStore:
    """Saves, loads and deletes the checkpoints of runs in a store."""

    def __init__(self, store: NoSQLEngine, collection: str = CHECKPOINTS_COLLECTION):
        self.store = store
        self.collection = collection

    def save(
        self,
        run_id: str,
        result: NodeExecutionResult,
        outputs: Dict[str, Any],
        tokens_used: int = 0,
        path: Optional[str] = None,
    ) -> None:
        """Save (or replace) the checkpoint of a finished node; ``path`` is its key
        (:func:`path_key`, default: the node ID, a top-level node)."""
        path = path or result.node_id
        document = {
            "run_id": run_id,
            "node_id": result.node_id,
            "path": path,
            # JSON round trip: what the store keeps is what a resumed run gets
            "result": json.loads(json.dumps(asdict(result), default=str)),
            "outputs": json.loads(json.dumps(outputs, default=str)),
            "tokens_used": tokens_used,
            "saved_at": datetime.now(UTC).isoformat(),
        }
        key = {"run_id": run_id, "path": path}
        with self.store.transaction():
            if not self.store.update(self.collection, key, document):
                self.store.insert(self.collection, document)

    def load(self, run_id: str) -> Dict[str, Restored]:
        """The run's checkpoints by path (empty for a run never re-claimed)."""
        return {
            doc.get("path") or doc["node_id"]: (
                NodeExecutionResult(**doc["result"]),
                doc["outputs"],
            )
            for doc in self._checkpoints(run_id)
        }

    def tokens_used(self, run_id: str) -> int:
        """The run's token count at its latest checkpoint (0 without one)."""
        docs = self.store.find(self.collection, {"run_id": run_id})
        return max((doc.get("tokens_used") or 0 for doc in docs), default=0)

    def started(self, run_id: str) -> bool:
        """Whether the run's ``on_start`` hooks ran (:meth:`mark_started`)."""
        return self.start(run_id) is not None

    def start(self, run_id: str) -> Optional[Dict[str, Any]]:
        """What :meth:`mark_started` recorded, None if the run didn't start or its
        checkpoints are gone."""
        return self.store.find_one(self.collection, {"run_id": run_id, "started": True})

    def mark_started(
        self,
        run_id: str,
        definition: Optional[Dict[str, Any]] = None,
        workflow_input: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Record that the run's ``on_start`` hooks ran, and what it runs."""
        document = {
            "run_id": run_id,
            "started": True,
            "definition": json.loads(json.dumps(definition, default=str)),
            "workflow_input": json.loads(json.dumps(workflow_input, default=str)),
            "saved_at": datetime.now(UTC).isoformat(),
        }
        self.store.insert(self.collection, document)

    def finish(self, run_id: str) -> None:
        """Keep the checkpoints of a run that ended without success for a run that
        resumes it (executed again under its own ID, it starts over)."""
        update = {"finished": True, "saved_at": datetime.now(UTC).isoformat()}
        with self.store.transaction():
            if not self.store.update(self.collection, {"run_id": run_id, "started": True}, update):
                self.clear(run_id)  # it never started: nothing to resume

    def new_attempt(self, run_id: str, path: str) -> None:
        """Before the failed container at ``path`` is retried: set aside what its
        attempt saved, unless an earlier attempt got further."""
        with self.store.transaction():
            docs = [
                doc
                for doc in self.store.find(self.collection, {"run_id": run_id})
                if belongs_to(doc, path)
            ]
            if not docs:
                return
            key = {"run_id": run_id, "attempt_of": path}
            kept = self.store.find_one(self.collection, key)
            tokens = [doc.get("tokens_used") or 0 for doc in [*docs, *([kept] if kept else [])]]
            for doc in docs:
                name = next(k for k in ("path", "choice_path", "attempt_of") if k in doc)
                self.store.delete(self.collection, {"run_id": run_id, name: doc[name]})
            best = furthest(docs)
            if kept and sum(map(is_restorable, kept["documents"])) >= sum(map(is_restorable, best)):
                best = kept["documents"]
            self.store.delete(self.collection, key)
            self.store.insert(
                self.collection,
                {
                    **key,
                    "documents": best,
                    "tokens_used": max(tokens),
                    "saved_at": datetime.now(UTC).isoformat(),
                },
            )

    def restorable(self, run_id: str) -> int:
        """How many nodes a run that resumes this one restores."""
        docs = self.store.find(self.collection, {"run_id": run_id})
        return sum(map(is_restorable, furthest(docs)))

    def documents(self, run_id: str) -> List[Dict[str, Any]]:
        """The run's checkpoint documents."""
        return self.store.find(self.collection, {"run_id": run_id})

    def resume(
        self,
        run_id: str,
        new_run_id: str,
        docs: Optional[List[Dict[str, Any]]] = None,
        fresh: Sequence[str] = (),
        repeated: Iterable[str] = (),
    ) -> None:
        """Copy the checkpoints of a run that ended to ``new_run_id``, which resumes it
        when executed: without the failed nodes (they run again), and with a token
        count of 0 (the new run has its own budget).

        ``docs``: copy only these, and ``fresh``: the paths where workflow nodes start
        their child run over, ``repeated``: the nodes that run again although they may
        have finished (a plan of :mod:`~agent_framework.core.resume`)."""
        saved_at = datetime.now(UTC).isoformat()
        with self.store.transaction():
            for doc in furthest(self.documents(run_id)) if docs is None else docs:
                if is_restorable(doc) or "choice_path" in doc or "available" in doc:
                    copy = {k: v for k, v in doc.items() if not k.startswith("_")}
                    copy.update(run_id=new_run_id, saved_at=saved_at)
                    if "node_id" in doc:
                        copy["tokens_used"] = 0
                    self.store.insert(self.collection, copy)
            self.store.insert(
                self.collection,
                {
                    "run_id": new_run_id,
                    "resumed_from": run_id,
                    "fresh": list(fresh),
                    "repeated": sorted(repeated),
                    "saved_at": saved_at,
                },
            )

    def resumes(self, run_id: str) -> Optional[Dict[str, Any]]:
        """What :meth:`resume` recorded for a run that resumes another one:
        ``resumed_from``, ``fresh`` and ``repeated``; None for other runs."""
        return self.store.find_one(
            self.collection, {"run_id": run_id, "resumed_from": {"$exists": True}}
        )

    def prune(self, before: str, keep: Callable[[str], bool] = lambda run_id: False) -> int:
        """Delete the checkpoints of every run that saved none since ``before`` (ISO
        time) and for which ``keep`` is false; returns how many runs."""
        old = self.store.find(self.collection, {"saved_at": {"$lt": before}})
        recent = self.store.find(self.collection, {"saved_at": {"$gte": before}})
        run_ids = {doc["run_id"] for doc in old} - {doc["run_id"] for doc in recent}
        return sum(1 for run_id in run_ids if not keep(run_id) and self.clear(run_id))

    def save_available(self, run_id: str, available: Dict[str, Any]) -> None:
        """Keep the models and tools the run chooses from."""
        document = {
            "run_id": run_id,
            "available": json.loads(json.dumps(available, default=str)),
            "saved_at": datetime.now(UTC).isoformat(),
        }
        with self.store.transaction():
            self.store.delete(self.collection, {"run_id": run_id, "available": {"$exists": True}})
            self.store.insert(self.collection, document)

    def available(self, run_id: str) -> Optional[Dict[str, Any]]:
        """The models and tools the run chose from, if it kept them."""
        doc = self.store.find_one(
            self.collection, {"run_id": run_id, "available": {"$exists": True}}
        )
        return doc["available"] if doc else None

    def save_choice(self, run_id: str, path: str, choice: Dict[str, Any]) -> None:
        """Keep the decision of the conditional or switch at ``path``."""
        document = {
            "run_id": run_id,
            "choice_path": path,
            "choice": json.loads(json.dumps(choice, default=str)),
            "saved_at": datetime.now(UTC).isoformat(),
        }
        key = {"run_id": run_id, "choice_path": path}
        with self.store.transaction():
            if not self.store.update(self.collection, key, document):
                self.store.insert(self.collection, document)

    def choices(self, run_id: str) -> Dict[str, Dict[str, Any]]:
        """The run's kept branch decisions by their container's path."""
        return {
            doc["choice_path"]: doc["choice"]
            for doc in self.store.find(self.collection, {"run_id": run_id})
            if "choice_path" in doc
        }

    def _checkpoints(self, run_id: str) -> List[Dict[str, Any]]:
        return [d for d in self.store.find(self.collection, {"run_id": run_id}) if "node_id" in d]

    def clear(self, run_id: str) -> int:
        """Delete the run's checkpoints; returns how many there were."""
        return self.store.delete(self.collection, {"run_id": run_id})

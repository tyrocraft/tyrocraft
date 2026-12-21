"""Per-node checkpoints: a re-claimed run resumes instead of starting over.

After each top-level node finishes, and after each finished child of a group or
loop body (#294), the engine saves a checkpoint in the run's records (collection
``run_checkpoints``): the node's result and the data router outputs it produced
(its own and those of the child nodes it ran). When the run executes again under
the same run ID (a worker re-claimed its job), the engine restores those outputs
into the data router and skips the checkpointed nodes; nodes that were running
restart. Checkpoints are deleted once the run finishes.

A checkpoint is keyed by its node's *path* (:func:`path_key`): the top-level
node, then each enclosing container and loop iteration down to the node, e.g.
``"review"`` (top level), ``"review/2/draft"`` (``draft`` in iteration 2 of loop
``review``) or ``"review/2/checks/lint"`` (``lint`` in group ``checks`` there).

A checkpoint: ``{"run_id", "node_id", "path", "result" (``NodeExecutionResult``
fields), "outputs" ({node_id: output}), "tokens_used", "saved_at"}``;
``tokens_used`` is the run's token count when it was saved (a resumed run
counts on from the highest, so its token budget includes the restored nodes and
the tokens its lost attempt spent before them). One more document per run,
``{"run_id", "started": true}``, records that the run's ``on_start`` hooks ran:
a resumed run doesn't run them again. A run that uses the available models or
tools (see :mod:`~agent_framework.core.availability`) keeps them in one more,
``{"run_id", "available": {"models": [...], "tools": [...]}}``: a resumed run
chooses from the same.

The branch a conditional or switch chose is kept too (#306), before the branch
runs: ``{"run_id", "choice_path" (the container's path), "choice" (the decision,
``{"branch", ...}``), "saved_at"}``. A resumed container takes that decision
instead of evaluating its condition again; the branch itself is checkpointed
under the container's path plus its node ID (e.g. ``"route/escalate"``).
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Dict, List, Optional, Tuple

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
        return max((doc.get("tokens_used") or 0 for doc in self._checkpoints(run_id)), default=0)

    def started(self, run_id: str) -> bool:
        """Whether the run's ``on_start`` hooks ran (:meth:`mark_started`)."""
        return self.store.find_one(self.collection, {"run_id": run_id, "started": True}) is not None

    def mark_started(self, run_id: str) -> None:
        """Record that the run's ``on_start`` hooks ran."""
        document = {"run_id": run_id, "started": True, "saved_at": datetime.now(UTC).isoformat()}
        self.store.insert(self.collection, document)

    def save_available(self, run_id: str, available: Dict[str, Any]) -> None:
        """Keep the models and tools the run chooses from."""
        document = {
            "run_id": run_id,
            "available": json.loads(json.dumps(available, default=str)),
            "saved_at": datetime.now(UTC).isoformat(),
        }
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

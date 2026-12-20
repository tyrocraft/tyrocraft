"""Per-node checkpoints: a re-claimed run resumes instead of starting over.

After each top-level node finishes, the engine saves a checkpoint in the run's
records (collection ``run_checkpoints``): the node's result and the data
router outputs it produced (its own and those of the child nodes it ran). When
the run executes again under the same run ID (a worker re-claimed its job),
the engine restores those outputs into the data router and skips the
checkpointed nodes; nodes that were running restart. Checkpoints are deleted
once the run finishes.

A checkpoint: ``{"run_id", "node_id", "result" (``NodeExecutionResult``
fields), "outputs" ({node_id: output}), "saved_at"}``.
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Dict, Tuple

from .node_executor import NodeExecutionResult
from .nosql_engine import NoSQLEngine

CHECKPOINTS_COLLECTION = "run_checkpoints"

#: A restored checkpoint: the node's result and the data router outputs it produced
Restored = Tuple[NodeExecutionResult, Dict[str, Any]]


class CheckpointStore:
    """Saves, loads and deletes the checkpoints of runs in a store."""

    def __init__(self, store: NoSQLEngine, collection: str = CHECKPOINTS_COLLECTION):
        self.store = store
        self.collection = collection

    def save(self, run_id: str, result: NodeExecutionResult, outputs: Dict[str, Any]) -> None:
        """Save (or replace) the checkpoint of a finished top-level node."""
        document = {
            "run_id": run_id,
            "node_id": result.node_id,
            # JSON round trip: what the store keeps is what a resumed run gets
            "result": json.loads(json.dumps(asdict(result), default=str)),
            "outputs": json.loads(json.dumps(outputs, default=str)),
            "saved_at": datetime.now(UTC).isoformat(),
        }
        key = {"run_id": run_id, "node_id": result.node_id}
        with self.store.transaction():
            if not self.store.update(self.collection, key, document):
                self.store.insert(self.collection, document)

    def load(self, run_id: str) -> Dict[str, Restored]:
        """The run's checkpoints by node ID (empty for a run never re-claimed)."""
        return {
            doc["node_id"]: (NodeExecutionResult(**doc["result"]), doc["outputs"])
            for doc in self.store.find(self.collection, {"run_id": run_id})
        }

    def clear(self, run_id: str) -> int:
        """Delete the run's checkpoints; returns how many there were."""
        return self.store.delete(self.collection, {"run_id": run_id})

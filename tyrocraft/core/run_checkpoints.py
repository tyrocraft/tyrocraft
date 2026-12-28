"""RunCheckpoints: what one run restores from its checkpoints and saves to them."""

import logging
from typing import Any, Callable, Dict, List, Optional

from .checkpoints import CheckpointStore, Restored, current_path, path_key
from .data_router import DataRouter
from .dependency_graph import DependencyGraph, get_child_node_ids
from .escalations import EscalationStore
from .node_executor import NodeExecutionResult, NodeExecutor
from .nodes.base import Decide, _awaited, _finished_members
from .resume import Resumption
from .status_logger import report_status_async

# Logs as the engine: "tyrocraft.core.workflow_engine"
logger = logging.getLogger("tyrocraft.core.workflow_engine")


class RunCheckpoints:
    """The checkpoints of the run ``run_id`` (see :mod:`~tyrocraft.core.checkpoints`).

    Without a ``store``, nothing is restored or saved.
    """

    def __init__(
        self,
        store: Optional[CheckpointStore],
        run_id: str,
        escalations: Optional[EscalationStore] = None,
    ):
        self._store = store
        self._run_id = run_id
        self._escalations = escalations
        self._restored: Dict[str, Restored] = {}
        # Kept branch decisions of conditionals/switches by path (#306)
        self._choices: Dict[str, Dict[str, Any]] = {}

    async def start_over(self) -> None:
        """Delete the checkpoints of a run that is executed again after it ended."""
        if self._store is not None:
            start = await report_status_async(self._store.start, self._run_id)
            if start and start.get("finished"):
                await report_status_async(self._store.clear, self._run_id)

    async def restore(self, executor: NodeExecutor) -> bool:
        """Load the run's checkpoints (none unless it is executing again) and count
        on from their token count; whether the run resumes (it had started)."""
        store = self._store
        if store is None:
            return False
        self._restored = await report_status_async(store.load, self._run_id) or {}
        self._choices = await report_status_async(store.choices, self._run_id) or {}
        tokens = await report_status_async(store.tokens_used, self._run_id)
        executor.count_tokens(tokens or 0)
        resumes = bool(await report_status_async(store.started, self._run_id))
        if resumes:
            logger.info(
                "Run %s resumes: %d finished node(s) restored from checkpoints",
                self._run_id,
                len(self._restored),
            )
        return resumes

    async def mark_started(
        self, workflow_definition: Dict[str, Any], workflow_input: Dict[str, Any]
    ) -> None:
        """Checkpoint that the run started (its on_start hooks ran) and what it runs."""
        if self._store is not None:
            await report_status_async(
                self._store.mark_started, self._run_id, workflow_definition, workflow_input
            )

    async def available(self) -> Optional[Dict[str, Any]]:
        """The models, tools and workflows the run chose from, if it kept them."""
        if self._store is None:
            return None
        kept: Optional[Dict[str, Any]] = await report_status_async(
            self._store.available, self._run_id
        )
        return kept

    async def save_available(self, available: Dict[str, Any]) -> None:
        """Keep the models, tools and workflows the run chooses from."""
        if self._store is not None:
            await report_status_async(self._store.save_available, self._run_id, available)

    def take(self, path: str) -> Optional[Restored]:
        """The restored result and outputs of the node at ``path``, once."""
        return self._restored.pop(path, None)

    async def choose(self, path: str, decide: Decide) -> Dict[str, Any]:
        """The decision of the conditional or switch at ``path``: the kept one, once, else
        that of ``decide``, which is kept (#306)."""
        decision = self._choices.pop(path, None)
        if decision is None:
            decision = await _awaited(decide())
            if decision["branch"] and self._store is not None:
                await report_status_async(self._store.save_choice, self._run_id, path, decision)
        return decision

    async def save(
        self,
        result: NodeExecutionResult,
        path: str,
        graph: DependencyGraph,
        router: DataRouter,
        tokens_used: int,
    ) -> None:
        """Checkpoint a finished node under its path: its result and the outputs it
        stored in the data router (its own and its child nodes')."""
        if self._store is None:
            return
        node_ids = {result.node_id} | graph.get_contained_node_ids(result.node_id)
        outputs = {
            node_id: output
            for node_id, output in router.node_outputs.items()
            if node_id in node_ids
        }
        if result.success:
            outputs[result.node_id] = result.output
        await report_status_async(
            self._store.save, self._run_id, result, outputs, tokens_used, path
        )

    async def set_attempt_aside(self, node: Dict[str, Any]) -> None:
        """Before a container is retried: it runs its children again, so what its failed
        attempt checkpointed is no longer the run's state (a parallel group keeps the
        members that finished, see ``Run._run_parallel_group``)."""
        children = get_child_node_ids(node)
        if self._store is None or not children:
            return
        path = path_key(current_path.get())
        paths = [path]
        if node.get("node_type") == "group" and node.get("group_execution") == "parallel":
            finished = _finished_members.get() or {}
            paths = [f"{path}/{child}" for child in children if child not in finished]
        for path in paths:
            for restored in (self._restored, self._choices):
                for key in [k for k in restored if k == path or k.startswith(f"{path}/")]:
                    del restored[key]
            await report_status_async(self._store.new_attempt, self._run_id, path)

    async def finish(self, success: bool) -> None:
        """Delete the checkpoints of the finished run (kept for a run that resumes it
        unless it succeeded), and cancel the escalations kept for its resumed nodes
        that they didn't ask again."""
        if self._store is not None:
            finish = self._store.clear if success else self._store.finish
            await report_status_async(finish, self._run_id)
            if self._escalations is not None:
                await report_status_async(self._escalations.drop_resumable, self._run_id)

    def resumed_runs(self) -> List[str]:
        """The runs this one resumes, the latest first."""
        found: List[str] = []
        store, run_id = self._store, self._run_id
        while store and (resumes := store.resumes(run_id)):
            run_id = resumes["resumed_from"]
            found.append(run_id)
        return found

    def resume_child(
        self,
        resumption: Callable[[CheckpointStore], Resumption],
        run_id: str,
        path: str,
        definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
    ) -> None:
        """If this run resumes another one, let the child run ``run_id`` of the workflow
        node at ``path`` resume the one that got furthest there with the same input, as
        ``resumption`` (:mod:`~tyrocraft.core.resume`) plans it."""
        store = self._store
        if store is None or store.started(run_id) or store.resumes(run_id):
            return
        planner = resumption(store)
        child = planner.child_to_resume(self._run_id, path, definition, workflow_input)
        if child is not None:
            plan = planner.plan(child, definition)
            store.resume(child, run_id, plan.docs, plan.fresh, plan.repeated[child])

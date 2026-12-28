"""RunCheckpoints: what finished in one run, for a retry in it, and its checkpoints."""

import logging
from typing import Any, Callable, Dict, List, Optional

from .checkpoints import CheckpointStore, Restored, current_path, goes_on, path_key
from .data_router import DataRouter
from .dependency_graph import DependencyGraph
from .escalations import EscalationStore
from .node_executor import NodeExecutionResult, NodeExecutor
from .nodes.base import Decide, _awaited
from .nosql_engine import SQLiteEngine
from .resume import Resumption
from .status_logger import report_status_async

# Logs as the engine: "tyrocraft.core.workflow_engine"
logger = logging.getLogger("tyrocraft.core.workflow_engine")


class RunCheckpoints:
    """What finished in the run ``run_id``, by path: a node that runs again because one
    around it is retried keeps its result.

    With a ``store``, it is also saved there and restored if the run is executed again (see
    :mod:`~tyrocraft.core.checkpoints`).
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
        self._finished: Dict[str, Restored] = {}
        # Kept branch decisions of conditionals/switches by path (#306)
        self._choices: Dict[str, Dict[str, Any]] = {}
        # The child runs of each workflow node by path
        self._children: Dict[str, List[str]] = {}
        self._memory: Optional[CheckpointStore] = None  # see for_children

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
        self._finished = await report_status_async(store.load, self._run_id) or {}
        self._choices = await report_status_async(store.choices, self._run_id) or {}
        self._children = await report_status_async(store.children, self._run_id) or {}
        tokens = await report_status_async(store.tokens_used, self._run_id)
        executor.count_tokens(tokens or 0)
        resumes = bool(await report_status_async(store.started, self._run_id))
        if resumes:
            logger.info(
                "Run %s resumes: %d finished node(s) restored from checkpoints",
                self._run_id,
                len(self._finished),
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
        """The result and outputs of the node at ``path`` if it finished."""
        return self._finished.get(path)

    async def choose(self, path: str, decide: Decide) -> Dict[str, Any]:
        """The decision of the conditional or switch at ``path``: the kept one, else that
        of ``decide``, which is kept (#306)."""
        decision = self._choices.get(path)
        if decision is None:
            decision = await _awaited(decide())
            if decision["branch"]:
                self._choices[path] = decision
                if self._store is not None:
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
        """Keep a finished node under its path: its result and the outputs it stored in
        the data router (its own and its child nodes')."""
        node_ids = {result.node_id} | graph.get_contained_node_ids(result.node_id)
        outputs = {
            node_id: output
            for node_id, output in router.node_outputs.items()
            if node_id in node_ids
        }
        if result.success:
            outputs[result.node_id] = result.output
        if goes_on(result.success, result.metadata):
            self._finished[path] = (result, outputs)
        if self._store is not None:
            await report_status_async(
                self._store.save, self._run_id, result, outputs, tokens_used, path
            )

    async def forget(self) -> None:
        """Forget what finished below the running node, an ``until_success`` loop that starts
        over: all its nodes run again, and its child runs start over."""
        path = path_key(current_path.get())
        kept: Dict[str, Any]
        for kept in (self._finished, self._choices):
            for key in [key for key in kept if key.startswith(f"{path}/")]:
                del kept[key]
        for key in [key for key in self._children if key.startswith(f"{path}/")]:
            for child in self._children.pop(key):
                await report_status_async(self.for_children().clear, child)
        if self._store is not None:
            await report_status_async(self._store.forget, self._run_id, path)

    async def finish(self, success: bool) -> None:
        """Delete the checkpoints of the finished run (kept for a run that resumes it
        unless it succeeded), and cancel the escalations kept for its resumed nodes
        that they didn't ask again."""
        if self._store is not None:
            finish = self._store.clear if success else self._store.finish
            await report_status_async(finish, self._run_id)
            if self._escalations is not None:
                await report_status_async(self._escalations.drop_resumable, self._run_id)
        if self._memory is not None:
            await report_status_async(self._memory.store.close)

    def for_children(self) -> CheckpointStore:
        """Where the child runs save their checkpoints, so that a retried workflow node
        resumes its failed one: without a ``store``, in memory while this run goes on."""
        if self._store is not None:
            return self._store
        if self._memory is None:
            self._memory = CheckpointStore(SQLiteEngine(":memory:"))
        return self._memory

    def resumed_runs(self) -> List[str]:
        """The runs this one resumes, the latest first."""
        found: List[str] = []
        store, run_id = self._store, self._run_id
        while store and (resumes := store.resumes(run_id)):
            run_id = resumes["resumed_from"]
            found.append(run_id)
        return found

    async def resume_child(
        self,
        resumption: Callable[[CheckpointStore], Resumption],
        run_id: str,
        path: str,
        definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
    ) -> None:
        """Let the child run ``run_id`` of the workflow node at ``path`` resume a failed one
        with the same input, as ``resumption`` (:mod:`~tyrocraft.core.resume`) plans it: the
        node's last such one if it is retried, else that which got furthest in the run that
        this one resumes."""
        children = self._children.setdefault(path, [])
        earlier = [child for child in reversed(children) if child != run_id]
        if run_id not in children:
            children.append(run_id)
            if self._store is not None:
                await report_status_async(self._store.save_child, self._run_id, path, run_id)
        await report_status_async(
            self._resume_child, resumption, run_id, path, definition, workflow_input, earlier
        )

    def _resume_child(
        self,
        resumption: Callable[[CheckpointStore], Resumption],
        run_id: str,
        path: str,
        definition: Dict[str, Any],
        workflow_input: Dict[str, Any],
        earlier: List[str],
    ) -> None:
        store = self.for_children()
        if store.started(run_id) or store.resumes(run_id):
            return
        planner = resumption(store)
        # One that failed before it started has nothing to go on from
        same = (c for c in earlier if planner.ran_same(c, definition, workflow_input))
        child = next(same, None) or planner.child_to_resume(
            self._run_id, path, definition, workflow_input
        )
        if child is not None:
            plan = planner.plan(child, definition)
            store.resume(child, run_id, plan.docs, plan.fresh, plan.repeated[child])

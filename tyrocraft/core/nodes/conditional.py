"""Conditional nodes: one of two branches."""

import asyncio
import uuid
from typing import Any, Awaitable, Dict, Optional, Set, Union

from ...dry_run import DryRunClient
from ..agent_memory import in_control_group
from ..decision_limits import extra_check_at
from ..status_logger import current_node_run_id, current_path
from .base import NodeExecutionResult, logger
from .conditions import ConditionBase


class ConditionalNodes(ConditionBase):
    """Runs conditional nodes."""

    async def _execute_conditional_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Execute a conditional node.
        Evaluates the condition and executes the appropriate branch. With a ``control``, a
        random share of the cases that only its condition sends to a person go there too, and
        with the engine's ``extra_checks`` a few of the others (:meth:`_is_extra_check`);
        then ``condition_result`` is that of the branch taken, and the output has
        ``control: true``.

        Args:
            node: Conditional node definition
        Returns:
            NodeExecutionResult from the selected branch
        """
        node_id = node.get("node_id", "unknown")
        conditional_config = node.get("conditional_config", {})
        condition = conditional_config.get("condition", "")

        branches = (conditional_config.get("if_true"), conditional_config.get("if_false"))
        control = conditional_config.get("control")
        asked = await self._asked_before(filter(None, branches)) if control else set()

        def decided(condition_result: bool, checked: bool) -> Dict[str, Any]:
            if checked:
                condition_result = not condition_result
            branch = conditional_config.get("if_true" if condition_result else "if_false")
            decision = {"branch": branch, "condition_result": condition_result}
            return {**decision, "control": True} if checked else decision

        async def with_extra_check(condition_result: bool) -> Dict[str, Any]:
            return decided(condition_result, await self._is_extra_check(node))

        def decide() -> Union[Dict[str, Any], Awaitable[Dict[str, Any]]]:
            result = self._evaluate_condition(condition, node_id)
            checked = self._is_checked(conditional_config, result, node_id, asked)
            if checked or self._extra_checks is None:
                return decided(result, checked)
            return with_extra_check(result)

        decision, branch_result = await self._choose_branch(node_id, "conditional", decide)
        condition_result, branch_id = decision["condition_result"], decision["branch"]
        if branch_result is None:
            # No branch to execute
            return NodeExecutionResult(
                node_id=node_id,
                node_type="conditional",
                output={"condition_result": condition_result, "branch_executed": None},
                success=True,
            )
        return NodeExecutionResult(
            node_id=node_id,
            node_type="conditional",
            output={
                "condition_result": condition_result,
                "branch_executed": branch_id,
                "branch_output": branch_result.output,
                **({"control": True} if decision.get("control") else {}),
            },
            success=branch_result.success,
            error=branch_result.error,
            metadata={"evaluated_condition": condition},
        )

    def _is_checked(
        self, config: Dict[str, Any], result: bool, node_id: str, asked: Set[str]
    ) -> bool:
        """Whether a person is asked although the condition's ``result`` asks nobody (see
        :meth:`_is_check`). The control's condition is always evaluated: a mistake in it fails
        every such run, not a random share."""
        control = config.get("control")
        if not control or isinstance(self._llm_client, DryRunClient):
            return False
        taken, other = ("if_true", "if_false") if result else ("if_false", "if_true")
        if self._is_human(config.get(taken)):
            return False
        if self._evaluate_condition(control["condition"], node_id) is result:
            return False
        return self._is_check(config.get(other), config.get(taken), control["share"], asked)

    async def _is_extra_check(self, node: Dict[str, Any]) -> bool:
        """Whether the engine's ``extra_checks`` send this case to a person: one that neither
        the condition nor the ``control`` does. Beyond the share, their number a week is limited,
        except for a case about which the person was asked before. If anything about it fails,
        such as the store, that costs the check, not the run."""
        extra, store = self._extra_checks, self._escalations
        if extra is None or store is None or isinstance(self._llm_client, DryRunClient):
            return False
        nodes = {n["node_id"]: n for n in self._definition.get("nodes", [])}
        node_id, config = node["node_id"], node["conditional_config"]
        try:
            person = extra_check_at(node, nodes)
            if person is None:
                return False
            for by in (config, config.get("control")):
                result = by and self._evaluate_condition(by["condition"], node_id)
                if by and config.get("if_true" if result else "if_false") == person:
                    return False
            case = "/".join((self._run_id, *current_path.get()))
            if case in self._extra_asked or person in await self._asked_before([person]):
                return True
            if not in_control_group(current_node_run_id.get() or uuid.uuid4().hex, extra.share):
                return False
            # A field that only the usual cases have would fail the person's node
            self._data_router.route_input(nodes[person].get("input_mapping", {}), person)
            if await asyncio.to_thread(store.reserve_check, extra.per_week, case):
                self._extra_asked.add(case)
                return True
            return False
        except Exception:
            logger.warning("Node %s: an extra check failed", node_id, exc_info=True)
            return False

    def _is_human(self, node_id: Optional[str]) -> bool:
        nodes = self._definition.get("nodes", [])
        return any(n["node_id"] == node_id and n.get("node_type") == "human" for n in nodes)

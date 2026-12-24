"""Human nodes: a question to a person."""

import asyncio
from typing import Any, Dict

from ...dry_run import DryRunClient, full_instance
from ..records import Resolution
from .base import NodeBase, NodeExecutionResult


class HumanNodes(NodeBase):
    """Runs human nodes."""

    async def _execute_human_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Ask a person (an escalation) and wait for the answer.

        The node's mapped input is the escalation's context. The chosen action's
        outcome decides: ``continue`` outputs ``{action, response, responder}``,
        ``skip`` skips the node, ``fail`` fails it (then its error handling
        applies; it is not retried). In a dry run (``DryRunClient``) the first
        action is taken with a placeholder response, and nobody is asked.
        """
        node_id = node.get("node_id", "unknown")
        config = node.get("human_config") or {}
        context = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, context)
        actions = [
            {
                **action,
                "response_schema": (
                    self._schema_resolver.resolve_schema(action["response_schema"], node_id)
                    if action.get("response_schema")
                    else None
                ),
            }
            for action in config.get("actions", [])
        ]
        escalation_id = None
        if isinstance(self._llm_client, DryRunClient):
            first = actions[0]
            schema = first["response_schema"]
            resolution = Resolution(
                action=first["id"],
                outcome=first.get("outcome"),
                response=full_instance(schema) if schema else None,
                responder="dry-run",
            )
        elif self._escalations is None:
            raise ValueError(
                f"Human node '{node_id}' needs an escalation store "
                "(WorkflowEngine(..., escalations=EscalationStore(store)))"
            )
        else:
            resolution, escalation_id = await self._ask_person(
                "human_task",
                config.get("title") or node.get("name") or node_id,
                actions,
                node_id=node_id,
                message=config.get("message", ""),
                severity=config.get("severity", "medium"),
                context=context,
                timeout_seconds=config.get("timeout_seconds"),
                on_timeout=config.get("on_timeout"),
            )
        action, outcome, responder = resolution.action, resolution.outcome, resolution.responder
        metadata = {"escalation_id": escalation_id, "action": action, "responder": responder}
        if outcome == "fail":
            raise ValueError(f"{responder} chose '{action}', which fails the node")
        if outcome == "skip":
            return NodeExecutionResult(
                node_id=node_id,
                node_type="human",
                success=True,
                output={},
                metadata={**metadata, "skipped_due_to_error": f"{responder} chose '{action}'"},
            )
        return NodeExecutionResult(
            node_id=node_id,
            node_type="human",
            success=True,
            output={
                "action": action,
                "response": resolution.response,
                "responder": responder,
            },
            metadata=metadata,
        )

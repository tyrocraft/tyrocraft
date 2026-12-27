"""Human nodes: a question to a person."""

import asyncio
import contextlib
import uuid
from typing import Any, Dict, List, Optional, cast

from ...dry_run import DryRunClient, full_instance
from ..agent_memory import (
    EDITED_RUNS,
    in_control_group,
    lesson_from_reason,
    lessons_from_edits,
)
from ..auto_reject import AUTO_REJECT, answer_errors, matching_entry
from ..dependency_graph import finished_before
from ..escalations import EscalationStore
from ..mappings import mapping_paths
from ..mcp_tools import tool_arguments
from ..records import Resolution
from ..status_logger import current_node_run_id
from ..workflow_exceptions import DataRoutingError, RejectedError
from .base import NodeBase, NodeExecutionResult, checkpoint_path, is_limit_check, logger


class HumanNodes(NodeBase):
    """Runs human nodes."""

    async def _execute_human_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Ask a person (an escalation) and wait for the answer.

        The node's mapped input is the escalation's context. The chosen action's
        outcome decides: ``continue`` outputs ``{action, response, responder}``,
        ``skip`` skips the node, ``fail`` fails it (then its error handling
        applies; neither it nor a node around it is retried). An ``auto_reject`` entry whose
        field is empty takes its action without asking, but for a random share. In a dry run (``DryRunClient``) the first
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
        entry = matching_entry(config, context)
        rejected = None  # the empty field for which nobody was asked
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
        elif entry and await self._answers_itself(entry, actions, node_id):
            rejected = entry["if_empty"]
            resolution = next(
                Resolution(
                    action=a["id"],
                    outcome=a.get("outcome"),
                    response=entry.get("response") if a["response_schema"] is not None else None,
                    responder=AUTO_REJECT,
                )
                for a in actions
                if a["id"] == entry["action"]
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
                calls=self._approved_calls(node_id, actions),
                checked_field=entry["if_empty"] if entry else None,
            )
            await asyncio.to_thread(
                self._learn_from_answer,
                node_id,
                node.get("input_mapping", {}),
                context,
                resolution.response,
                resolution.responder,
            )
        action, outcome, responder = resolution.action, resolution.outcome, resolution.responder
        metadata = {"escalation_id": escalation_id, "action": action, "responder": responder}
        if rejected:
            metadata["auto_rejected"] = rejected
        if outcome == "fail" and rejected:
            raise RejectedError(
                f"'{action}' was taken without asking a person, which fails the node: "
                f"{rejected} is empty"
            )
        if outcome == "fail":
            raise RejectedError(f"{responder} chose '{action}', which fails the node")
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

    async def _answers_itself(
        self, entry: Dict[str, Any], actions: List[Dict[str, Any]], node_id: str
    ) -> bool:
        """Whether an ``auto_reject`` entry answers instead of a person. Not in the random
        check of a condition's limit, nor for its own checks: at random, but the same for the
        node's own retries. And not if a person was already asked, before the run was resumed."""
        schema = next(a["response_schema"] for a in actions if a["id"] == entry["action"])
        if errors := answer_errors(entry, schema):
            logger.warning(f"Node {node_id}: auto_reject asks a person, its {'; '.join(errors)}")
            return False
        if is_limit_check():
            return False
        if in_control_group(current_node_run_id.get() or uuid.uuid4().hex, entry["check_share"]):
            return False
        store = cast(EscalationStore, self._escalations)
        path = checkpoint_path(node_id)
        return not await asyncio.to_thread(store.is_kept, self._run_id, path, "human_task")

    def _approved_calls(self, node_id: str, actions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The calls of the tool nodes that the actions approve, as those nodes will make
        them; ``arguments`` None if they read something that isn't there yet."""
        approved = dict.fromkeys(name for a in actions for name in a.get("approves") or [])
        if not approved:
            return []
        nodes = {node["node_id"]: node for node in self._definition["nodes"]}
        there = finished_before(self._definition, node_id) | {"workflow_input", "available"}
        calls = []
        for name in approved:
            node = nodes[name]
            mapping, config = node.get("input_mapping") or {}, node.get("tool_config") or {}
            sources = {path.split(".", 1)[0] for m in mapping.values() for path in mapping_paths(m)}
            arguments = None
            # Anything else that has an output is the item of a loop around this node
            if all(s in there or (s not in nodes and self._has_output(s)) for s in sources):
                with contextlib.suppress(DataRoutingError):  # the node will fail with it
                    arguments = tool_arguments(self._data_router.route_input(mapping, name))
            calls.append(
                {
                    "node_id": name,
                    "server": config.get("server"),
                    "tool": config.get("tool"),
                    "arguments": arguments,
                }
            )
        return calls

    def _has_output(self, node_id: str) -> bool:
        return self._data_router.get_output(node_id) is not None

    def _learn_from_answer(
        self,
        node_id: str,
        input_mapping: Dict[str, Any],
        shown: Dict[str, Any],
        response: Any,
        responder: Optional[str],
    ) -> None:
        """Propose what a person's answer teaches the nodes whose output they were shown, if
        the workflow learns from people; a memory failure never fails the node."""
        settings = self._global_config.get("memory") or {}
        if self._memory is None or not settings.get("enabled", True):
            return
        if not settings.get("learn_from_people"):
            return
        try:
            reason = lesson_from_reason(input_mapping, response)
            found = [(*reason, 1)] if reason else []
            edits = lessons_from_edits(input_mapping, shown, response)
            for source, lesson, after_runs in [*found, *((*edit, EDITED_RUNS) for edit in edits)]:
                self._memory.propose_from_human_node(
                    self._workflow_id or "unknown",
                    source,
                    lesson,
                    run_id=self._run_id,
                    node_run_id=current_node_run_id.get(),
                    proposed_by=responder,
                    after_runs=after_runs,
                )
        except Exception:
            logger.warning(f"Node {node_id}: recording agent memory failed", exc_info=True)

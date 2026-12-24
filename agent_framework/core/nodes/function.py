"""Function nodes: a call of a Python function."""

import asyncio
from typing import Any, Dict

from ..effects import call as call_maybe_async
from ..functions import BUILTIN_FUNCTIONS, FunctionContext
from ..schema_validator import SchemaValidator
from .base import NodeBase, NodeExecutionResult


class FunctionNodes(NodeBase):
    """Runs function nodes."""

    async def _execute_function_node(self, node: Dict[str, Any]) -> NodeExecutionResult:
        """Call the node's function on its mapped input (see
        :mod:`~agent_framework.core.functions`); its result, checked against
        ``function_config.output_schema`` if given, is the node's output."""
        node_id = node.get("node_id", "unknown")
        config = node.get("function_config") or {}
        name = str(config.get("function") or "")
        function = self._functions.get(name) or BUILTIN_FUNCTIONS.get(name)
        if function is None:
            raise ValueError(
                f"Unknown function '{name}': not built in, nor registered with register_function"
            )
        input_data = self._data_router.route_input(node.get("input_mapping", {}), node_id)
        await asyncio.to_thread(self._record_input, node_id, input_data)
        context = FunctionContext(
            node_id=node_id,
            workflow_id=self._workflow_id,
            run_id=self._run_id or None,
            available=self._data_router.available,
            schema_loader=self._schema_resolver.schema_loader,
            tool_approval=self._tool_approval_handler is not None or self._escalations is not None,
        )
        output = await call_maybe_async(function, input_data, context)
        if not isinstance(output, dict):
            raise TypeError(f"Function '{name}' returned {type(output).__name__}, not a dict")
        if config.get("output_schema"):
            schema = self._schema_resolver.resolve_schema(config["output_schema"], node_id)
            valid, errors = SchemaValidator.validate(output, schema)
            if not valid:
                raise ValueError(f"Function '{name}' output is invalid: " + "; ".join(errors))
        return NodeExecutionResult(
            node_id=node_id,
            node_type="function",
            output=output,
            success=True,
            metadata={"function": name},
        )

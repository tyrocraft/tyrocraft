"""DataRouter: node outputs, input mappings, ``${...}`` templates and model recommender injection.

This module provides data routing functionality for workflow node inputs and outputs.
"""

import copy
import logging
from collections import ChainMap
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import lru_cache
from typing import (
    Any,
    Dict,
    FrozenSet,
    Iterator,
    List,
    MutableMapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from .mappings import MissingValueError, mapping_paths, replace_templates
from .schema_resolver import SchemaResolver
from .workflow_exceptions import DataRoutingError

logger = logging.getLogger(__name__)


class _NoFieldError(ValueError):
    """A transform names a field or list item that isn't there."""


@lru_cache(maxsize=1)
def _execution_config_keys() -> FrozenSet[str]:
    """Parameters a node's execution_config accepts, per the workflow schema."""
    schema = SchemaResolver().get_workflow_node_property_schema(
        "agent_component", "execution_config"
    )
    return frozenset(schema["properties"])


@dataclass
class DataLayer:
    """What a run keeps by node ID. The run has one; an iteration of a loop that runs
    them side by side has its own on top: it reads through to the ones below and
    writes only to its own (see :meth:`DataRouter.own_layer`)."""

    outputs: MutableMapping[str, Dict[str, Any]] = field(default_factory=dict)
    #: Each task node's fingerprint and the lessons its prompt got
    recalled: MutableMapping[str, Tuple[str, List[Dict[str, Any]]]] = field(default_factory=dict)
    #: Nodes whose output was cleared in an iteration's own layer
    cleared: Set[str] = field(default_factory=set)


# The router and layer of the loop iteration this task belongs to. With the router,
# because a function node may run another workflow in the same context
_iteration_layer: ContextVar[Optional[Tuple["DataRouter", DataLayer]]] = ContextVar(
    "iteration_layer", default=None
)


class DataRouter:
    """Routes data between workflow nodes according to input/output mappings.

    This class is responsible for:
    - Resolving data from workflow input or previous node outputs
    - Applying field transformations
    - Handling default values for optional fields
    - Mapping outputs to workflow output
    - Managing the workflow execution context (node outputs)

    The DataRouter maintains a context of all node outputs during workflow
    execution, allowing nodes to access outputs from their dependencies.

    Attributes:
        workflow_input: The workflow input data
        node_outputs: Dictionary mapping node_id to output data
        workflow_id: Optional workflow ID for error messages

    Example:
        >>> router = DataRouter(workflow_input={"data": [1, 2, 3]})
        >>> node_input = router.route_input(input_mapping, node_id)
        >>> router.store_output("node_1", result)
        >>> workflow_output = router.build_workflow_output(output_mapping)
    """

    def __init__(
        self,
        workflow_input: Dict[str, Any],
        workflow_id: Optional[str] = None,
        available: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    ):
        """Initialize the DataRouter.

        Args:
            workflow_input: The workflow input data
            workflow_id: Optional workflow ID for error messages
            available: The run's available models and tools, the source
                ``available.models`` / ``available.tools`` (see
                :mod:`~agent_framework.core.availability`)
        """
        self._workflow_input = workflow_input
        self._workflow_id = workflow_id
        self._run_layer = DataLayer()
        self.available: Dict[str, List[Dict[str, Any]]] = available or {}

    @property
    def workflow_input(self) -> Dict[str, Any]:
        """Get the workflow input data."""
        return self._workflow_input

    @property
    def _layer(self) -> DataLayer:
        """The current iteration's layer, else the run's."""
        current = _iteration_layer.get()
        return current[1] if current is not None and current[0] is self else self._run_layer

    @contextmanager
    def own_layer(self) -> Iterator[DataLayer]:
        """Give the tasks created in this block a layer of their own on top of the
        current one. :meth:`merge_layer` makes what they stored visible to others."""
        below = self._layer
        layer = DataLayer(
            outputs=ChainMap({}, below.outputs), recalled=ChainMap({}, below.recalled)
        )
        token = _iteration_layer.set((self, layer))
        try:
            yield layer
        finally:
            _iteration_layer.reset(token)

    def merge_layer(self, layer: DataLayer) -> None:
        """Store in the current layer what was stored in ``layer`` (of :meth:`own_layer`)."""
        assert isinstance(layer.outputs, ChainMap) and isinstance(layer.recalled, ChainMap)
        for node_id in layer.cleared - layer.outputs.maps[0].keys():
            self.clear_node_output(node_id)
        self._layer.outputs.update(layer.outputs.maps[0])
        self._layer.recalled.update(layer.recalled.maps[0])

    @property
    def node_outputs(self) -> MutableMapping[str, Dict[str, Any]]:
        """Get all node outputs."""
        return self._layer.outputs

    @property
    def recalled(self) -> MutableMapping[str, Tuple[str, List[Dict[str, Any]]]]:
        """Each task node's fingerprint and the lessons its prompt got, in this run."""
        return self._layer.recalled

    def store_output(self, node_id: str, output: Dict[str, Any]) -> None:
        """Store the output of a node.

        Args:
            node_id: The node ID
            output: The node's output data
        """
        self.node_outputs[node_id] = output

    def get_output(self, node_id: str) -> Optional[Dict[str, Any]]:
        """Get the output of a specific node.

        Args:
            node_id: The node ID
        Returns:
            The node's output data, or None if not available
        """
        return self.node_outputs.get(node_id)

    def route_input(self, input_mapping: Dict[str, Any], node_id: str) -> Dict[str, Any]:
        """Route input data to a node based on its input mapping.
        Resolves each field in the input mapping from workflow_input, previous node
        outputs or a fixed ``value`` (which may contain ``${...}`` paths), applying
        transforms and defaults as needed.

        Args:
            input_mapping: The input_mapping from node definition
            node_id: The node ID (for error messages)
        Returns:
            Dictionary with resolved input data
        Raises:
            DataRoutingError: If required data cannot be resolved

        Example:
            >>> input_mapping = {
            ...     "data": {
            ...         "from": "workflow_input.raw_data",
            ...         "optional": False
            ...     },
            ...     "config": {
            ...         "from": "step_1.output.config",
            ...         "default": {}
            ...     },
            ...     "title": {"value": "Report for ${workflow_input.name}"}
            ... }
            >>> resolved = router.route_input(input_mapping, "step_2")
        """
        result: Dict[str, Any] = {}

        for field_name, mapping in input_mapping.items():
            try:
                value = self._resolve_mapping(mapping, node_id, field_name)
                # A missing optional value is left out; {"value": null} is null
                if value is not None or mapping.get("value", ...) is None:
                    result[field_name] = value
            except DataRoutingError:
                raise

            except Exception as e:
                raise DataRoutingError(
                    field_name=field_name,
                    source_path=", ".join(mapping_paths(mapping)) or "<fixed value>",
                    node_id=node_id,
                    reason=str(e),
                    workflow_id=self._workflow_id,
                ) from e

        return result

    def _resolve_mapping(self, mapping: Dict[str, Any], node_id: str, field_name: str) -> Any:
        """Resolve a single input mapping.

        Args:
            mapping: The mapping specification
            node_id: The node ID
            field_name: The field name
        Returns:
            Resolved value
        Raises:
            DataRoutingError: If required value cannot be resolved
        """
        if mapping.get("value", ...) is None:
            return None
        source = mapping.get("from", "")
        is_optional = mapping.get("optional", False)
        default = mapping.get("default")
        transform = mapping.get("transform")

        if "value" in mapping:
            try:
                value = replace_templates(mapping["value"], self._template_value)
            except MissingValueError as e:
                value, source = None, e.path
        # Check if source is a template string
        elif isinstance(source, str) and source.startswith("${") and source.endswith("}"):
            value = self._resolve_template_string(source)
        else:
            # Resolve the value from source
            value = self._get_value_from_source(source)

        # Handle missing value
        if value is None:
            if default is not None:
                return copy.deepcopy(default)
            if is_optional:
                return None
            raise DataRoutingError(
                field_name=field_name,
                source_path=source,
                node_id=node_id,
                reason="Source not found and no default provided",
                workflow_id=self._workflow_id,
            )

        # Apply transform if specified
        if transform:
            value = self._apply_transform(value, transform)

        return value

    def _template_value(self, path: str) -> Any:
        """What a template in a ``value`` reads.

        Raises:
            MissingValueError: There is nothing, or null
        """
        value = self._get_value_from_source(path)
        if value is None:
            raise MissingValueError(path)
        return value

    @staticmethod
    def is_template_string(value: Any) -> bool:
        """Whether a value is a template string like ``${node_id.output.field}``."""
        return isinstance(value, str) and value.startswith("${") and value.endswith("}")

    def resolve_template_string(self, template: str) -> Any:
        """Resolve a template string like ``${node_id.output.field}``.

        Args:
            template: Template string in the format ${path}

        Returns:
            The resolved value, or None if the path does not exist
        """
        return self._resolve_template_string(template)

    def _resolve_template_string(self, template: str) -> Any:
        """Resolve a template string like ${node_id.output.field}.

        Args:
            template: Template string in the format ${path}

        Returns:
            The resolved value from the template path

        Example:
            >>> # Resolves ${recommend_model.output.recommendation.selected_model.model_id}
            >>> value = self._resolve_template_string("${recommend_model.output.recommendation.selected_model.model_id}")
        """
        # Extract path from ${...}
        if not (template.startswith("${") and template.endswith("}")):
            return None

        path = template[2:-1]  # Remove ${ and }
        return self._get_value_from_source(path)

    def _get_value_from_source(self, source: str) -> Any:
        """Get a value from the specified source path.

        Args:
            source: Source path (e.g., "workflow_input.data" or "node_1.output.result")
        Returns:
            The resolved value, or None if not found
        """
        if not source:
            return None
        parts = source.split(".")
        if parts[0] == "workflow_input":
            # Source is from workflow input
            return self._navigate_path(self._workflow_input, parts[1:])
        if parts[0] == "available" and len(parts) > 1 and parts[1] in ("models", "tools"):
            # The run's available models or tools
            return self._navigate_path(self.available.get(parts[1], []), parts[2:])
        else:
            # Source is from a node output
            node_id = parts[0]
            output = self.node_outputs.get(node_id)
            if output is None:
                return None
            # Skip "output" prefix if present
            remaining_parts = parts[1:]
            if remaining_parts and remaining_parts[0] == "output":
                remaining_parts = remaining_parts[1:]

            return self._navigate_path(output, remaining_parts)

    def _navigate_path(self, data: Any, path: List[str]) -> Any:
        """Navigate a path through nested data structures.

        Args:
            data: The data to navigate
            path: List of path segments
        Returns:
            The value at the path, or None if not found
        """
        current = data

        for segment in path:
            if isinstance(current, dict):
                if segment in current:
                    current = current[segment]
                else:
                    return None
            elif isinstance(current, list):
                try:
                    index = int(segment)
                    if 0 <= index < len(current):
                        current = current[index]
                    else:
                        return None
                except ValueError:
                    return None
            else:
                return None

        return current

    def _apply_transform(self, value: Any, transform: str) -> Any:
        """Apply a simple transform expression to a value.

        Supported transforms:
        - Field access: "field_name" or "nested.field"
        - Array index: "0", "1", etc.
        - Length: "length" (for arrays and strings)
        - Keys: "keys" (for dictionaries)
        - Values: "values" (for dictionaries)
        - Every item: "*" (for arrays) applies the rest to each item and collects the
          results, without the items that don't have the field (or have null there)

        Args:
            value: The value to transform
            transform: Transform expression

        Returns:
            Transformed value
        """
        if not transform:
            return value
        parts = transform.split(".")
        current = value
        for number, part in enumerate(parts):
            if part == "*":
                if not isinstance(current, list):
                    raise ValueError(f"'*' takes the items of a list, not of {type(current)}")
                return self._collect(current, ".".join(parts[number + 1 :]))
            if current is None:
                raise _NoFieldError(f"Cannot navigate to '{part}' of null")
            if part == "length":
                if isinstance(current, (list, str)):
                    current = len(current)
                else:
                    raise ValueError(f"Cannot get length of {type(current)}")
            elif part == "keys":
                if isinstance(current, dict):
                    current = list(current.keys())
                else:
                    raise ValueError(f"Cannot get keys of {type(current)}")
            elif part == "values":
                if isinstance(current, dict):
                    current = list(current.values())
                else:
                    raise ValueError(f"Cannot get values of {type(current)}")
            elif part.isdigit():
                index = int(part)
                if isinstance(current, list) and 0 <= index < len(current):
                    current = current[index]
                else:
                    raise _NoFieldError(f"Invalid index {index} for list")
            elif isinstance(current, dict) and part in current:
                current = current[part]
            else:
                raise _NoFieldError(f"Cannot navigate to '{part}'")

        return current

    def _collect(self, items: List[Any], transform: str) -> List[Any]:
        """The transform of each item that has what it reads."""
        found = []
        for item in items:
            try:
                value = self._apply_transform(item, transform)
            except _NoFieldError:
                continue
            if value is not None:
                found.append(value)
        return found

    def build_workflow_output(self, output_nodes: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Build the workflow output from node outputs.
        Collects the outputs of the given nodes: under their
        ``output_mapping.workflow_output_field`` if set, else merged into the result.
        Choosing the output nodes is the caller's job
        (``DependencyGraph.get_workflow_output_nodes``).

        Args:
            output_nodes: List of node definitions that contribute to output
        Returns:
            The combined workflow output

        Example:
            >>> output_nodes = [
            ...     {
            ...         "node_id": "final_step",
            ...         "output_mapping": {
            ...             "is_workflow_output": True,
            ...             "workflow_output_field": "result"
            ...         }
            ...     }
            ... ]
            >>> output = router.build_workflow_output(output_nodes)
        """
        result: Dict[str, Any] = {}
        for node in output_nodes:
            node_id = node.get("node_id", "")
            output_mapping = node.get("output_mapping", {})
            node_output = self.node_outputs.get(node_id)
            if node_output is None:
                continue
            output_field = output_mapping.get("workflow_output_field")
            if output_field:
                result[output_field] = node_output
            else:
                # Merge entire output into result
                result.update(node_output)

        return result

    def clear_node_output(self, node_id: str) -> None:
        """Clear the output of a specific node.
        Useful for re-executing nodes or cleaning up.

        Args:
            node_id: The node ID
        """
        layer = self._layer
        layer.outputs.pop(node_id, None)
        if isinstance(layer.outputs, ChainMap):
            layer.cleared.add(node_id)
            if node_id in layer.outputs:  # of a layer below, which keeps it until the merge
                own, below = layer.outputs.maps[0], layer.outputs.parents
                layer.outputs = ChainMap(own, {k: v for k, v in below.items() if k != node_id})

    def _is_model_recommender_output(self, output: Any) -> bool:
        """Check if output matches model recommender schema.

        Args:
            output: Node output to check

        Returns:
            True if output appears to be from a model recommender node

        Example:
            Model recommender output has this structure:
            {
                "subtask_id": "...",
                "recommendation": {
                    "selected_model": {"model_id": "...", ...},
                    "execution_parameters": {"temperature": ..., ...},
                    "selection_reasoning": {...}
                },
                "metadata": {...}
            }
        """
        if not isinstance(output, dict):
            return False

        # Check for required top-level keys
        if "recommendation" not in output:
            return False

        recommendation = output.get("recommendation", {})
        if not isinstance(recommendation, dict):
            return False

        # Check for required recommendation keys
        has_selected_model = "selected_model" in recommendation
        has_execution_params = "execution_parameters" in recommendation

        return has_selected_model and has_execution_params

    def inject_execution_parameters(
        self, node_id: str, agent_config: Dict[str, Any], upstream: Sequence[str]
    ) -> None:
        """Auto-inject execution parameters from an upstream model recommender.

        Looks at the outputs of the ``upstream`` nodes, in the given order, and
        injects the first model recommendation found into the agent_config.
        Outputs of other nodes (parallel branches, later nodes, earlier loop
        iterations of unrelated nodes) are never used.

        Args:
            node_id: The node ID (for logging/debugging)
            agent_config: Agent component configuration to inject parameters into
            upstream: The node's upstream node IDs, nearest first (see
                ``WorkflowEngine._upstream_nodes``)

        Note:
            - Only injects if no explicit configuration exists (explicit config takes precedence)
            - Only injects parameters a node's execution_config supports; others
              (e.g. ``additional_params``) are skipped and logged at DEBUG
            - Uses the nearest upstream model recommender

        Example:
            >>> router.store_output("recommend_model", {
            ...     "recommendation": {
            ...         "selected_model": {"model_id": "gpt-4-turbo", ...},
            ...         "execution_parameters": {"temperature": 0.7, "max_tokens": 2000}
            ...     }
            ... })
            >>> agent_config = {}
            >>> router.inject_execution_parameters(
            ...     "execute_task", agent_config, upstream=["recommend_model"]
            ... )
            >>> # agent_config now has model_requirements and execution_config populated
        """
        # Find the nearest upstream recommender node
        for upstream_id in upstream:
            output = self.node_outputs.get(upstream_id)
            if output is not None and self._is_model_recommender_output(output):
                recommendation = output.get("recommendation", {})

                # Inject selected_model (only if not already set)
                if "selected_model" in recommendation:
                    model_reqs = agent_config.setdefault("model_requirements", {})
                    # Only inject if no explicit selected_model exists
                    if "selected_model" not in model_reqs:
                        selected_model = recommendation["selected_model"]
                        if isinstance(selected_model, dict):
                            # Extract model_id from the model object
                            model_reqs["selected_model"] = selected_model.get("model_id")
                        else:
                            # If it's already a string, use it directly
                            model_reqs["selected_model"] = selected_model

                # Inject execution_parameters (per supported key; explicit keys win)
                exec_params = recommendation.get("execution_parameters")
                if isinstance(exec_params, dict):
                    supported = _execution_config_keys()
                    dropped = sorted(set(exec_params) - supported)
                    if dropped:
                        logger.debug(
                            "Node '%s': not injecting execution parameters unsupported by "
                            "execution_config: %s",
                            node_id,
                            dropped,
                        )
                    exec_config = agent_config.setdefault("execution_config", {})
                    for key, value in exec_params.items():
                        if key in supported and key not in exec_config:
                            exec_config[key] = copy.deepcopy(value)

                # Stop after finding the first model recommender
                # (in the future, we could support multiple recommenders with priority rules)
                break

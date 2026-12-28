"""WorkflowValidator: every check of a workflow definition before it runs.

This module provides validation functionality for workflow definitions.
"""

import logging
import re
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, cast

from jsonschema.exceptions import SchemaError

from .auto_reject import entry_errors
from .availability import AVAILABLE_KINDS
from .data_router import DataRouter
from .dependency_graph import (
    collect_child_node_ids,
    finished_before,
    get_child_node_ids,
    upstream_node_ids,
)
from .mappings import mapping_paths
from .schema_loader import SchemaLoader
from .schema_validator import SchemaValidator, check_schema
from .workflow_exceptions import (
    WorkflowValidationError,
)

# Where a node of each type keeps what it runs (see validate_node_configs)
_NODE_CONFIG_KEYS = {
    "task": "agent_component",
    "group": "group_nodes",
    "conditional": "conditional_config",
    "aggregator": "aggregation_config",
    "loop": "loop_config",
}

# A path that an input mapping may read, as in common/workflow.json
_SOURCE_PATH = re.compile(
    r"workflow_input(\.\w+)*|available\.(models|tools|workflows)(\.\w+)*|[a-z0-9_]+\.output(\.\w+)*"
)

# Settings that older versions accepted but ignored: (their parent's path, name)
_REMOVED_SETTINGS = (
    (("workflow_input", "validation"), "strict"),
    (("global_config",), "retry_failed_workflow"),
)


logger = logging.getLogger(__name__)


class WorkflowValidator:
    """Validates workflow definitions against schema and structural rules.

    This class is responsible for:
    - Validating workflow definitions against the workflow schema
    - Checking node dependencies for consistency
    - Detecting circular dependencies
    - Validating data flow connections
    - Ensuring all referenced nodes exist

    The WorkflowValidator can be used standalone or as part of WorkflowEngine.

    Attributes:
        schema_loader: SchemaLoader instance for loading workflow schema
        _workflow_schema: Cached resolved workflow definition schema

    Example:
        >>> validator = WorkflowValidator(schema_loader)
        >>> is_valid, errors = validator.validate(workflow_definition)
        >>> if not is_valid:
        ...     for error in errors:
        ...         print(f"  - {error}")
    """

    def __init__(
        self,
        schema_loader: Optional[SchemaLoader] = None,
        schema_directory: Optional[str] = None,
    ):
        """Initialize the WorkflowValidator.

        Args:
            schema_loader: Optional SchemaLoader instance. If not provided,
                a new instance will be created.
            schema_directory: Path to schema directory (used if schema_loader
                is not provided; defaults to the bundled schemas).
        """
        self._schema_loader = schema_loader or SchemaLoader(schema_directory)
        self._workflow_schema: Optional[Dict[str, Any]] = None

    def _get_workflow_schema(self) -> Dict[str, Any]:
        """Get the cached workflow definition schema.

        Returns:
            Resolved workflow definition schema
        """
        if self._workflow_schema is None:
            self._workflow_schema = self._schema_loader.get_resolved_schema(
                "workflow_definition_schema"
            )
        return self._workflow_schema

    def validate(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate a workflow definition comprehensively.

        Performs the following validations:
        1. Schema validation against workflow_definition_schema (always)
        2. Node existence validation (all referenced nodes exist), circular
           dependency detection and run cycles (nodes running each other
           through containers or fallbacks) (always: the engine can't execute
           them; with ``validation.validate_dependencies`` false the messages
           say they were checked anyway)
        3. Data flow validation: input sources and ``${...}`` config templates
           reference existing upstream nodes (``validation.validate_data_flow``)
        4. Component schema validation: agent_component input/output schema
           sources are complete and inline schemas are valid JSON Schemas
           (``validation.validate_schemas``)
        5. Every node has the config its node_type runs from (always)
        6. Aggregation source validation (always)
        7. Switch, loop and human node validation (always)
        8. A single_task workflow has exactly one top-level node (always)
        9. No node sets both orchestration_hints can_fail_gracefully and
           critical_for_success to true (always)

        A ``validation`` flag that is missing counts as ``true``.

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages):
                - is_valid: True if workflow is valid, False otherwise
                - error_messages: List of validation errors (empty if valid)

        Example:
            >>> is_valid, errors = validator.validate(workflow_def)
        """
        schema_valid, schema_errors = self.validate_schema(workflow_definition)
        if not schema_valid:
            return False, [*schema_errors, *self._errors_beside_the_schema(workflow_definition)]
        checks: List[Callable[[Dict[str, Any]], Tuple[bool, List[str]]]] = [
            self.validate_node_references,
            self.validate_no_cycles,
            self.validate_run_cycles,
        ]
        if self.is_enabled(workflow_definition, "validate_data_flow"):
            checks += [self.validate_data_flow, self.validate_config_templates]
        if self.is_enabled(workflow_definition, "validate_schemas"):
            checks.append(self.validate_component_schemas)
        checks += [
            self.validate_node_configs,
            self.validate_aggregation_sources,
            self.validate_switch_nodes,
            self.validate_loop_nodes,
            self.validate_human_nodes,
            self.validate_function_nodes,
            self.validate_tool_nodes,
            self.validate_workflow_nodes,
            self.validate_wait_for_human,
            self.validate_single_task,
            self.validate_orchestration_hints,
        ]
        all_errors = [error for check in checks for error in check(workflow_definition)[1]]
        if not self.is_enabled(workflow_definition, "validate_dependencies"):
            # The engine can't run a node before or without what it depends on
            dependency_errors = set(
                self.validate_node_references(workflow_definition)[1]
                + self.validate_no_cycles(workflow_definition)[1]
            )
            all_errors = [
                f"{error} (cannot execute; checked even with "
                "validation.validate_dependencies false)"
                if error in dependency_errors
                else error
                for error in all_errors
            ]
        return len(all_errors) == 0, all_errors

    def _errors_beside_the_schema(self, workflow_definition: Any) -> List[str]:
        """Wrong references of a definition that doesn't fit the schema, so that both can be
        corrected at once: of the checks that only need node IDs, dependencies and mappings,
        as far as those are well-formed. The other checks have to wait
        (:meth:`skipped_checks`)."""
        nodes = workflow_definition.get("nodes") if isinstance(workflow_definition, dict) else None
        if not isinstance(nodes, list) or not all(
            isinstance(node, dict) and isinstance(node.get("node_id"), str) for node in nodes
        ):
            return []
        readable = []
        for node in nodes:
            mapping = node.get("input_mapping")
            depends = node.get("dependencies")
            readable.append(
                {
                    **node,
                    "dependencies": [
                        d
                        for d in (depends if isinstance(depends, list) else [])
                        if isinstance(d, str)
                    ],
                    "input_mapping": {
                        name: entry
                        for name, entry in (mapping if isinstance(mapping, dict) else {}).items()
                        if isinstance(entry, dict)
                    },
                }
            )
        errors: List[str] = []
        for check in (
            self.validate_node_references,
            self.validate_no_cycles,
            self.validate_data_flow,
        ):
            try:
                errors += check({**workflow_definition, "nodes": readable})[1]
            except Exception as e:  # what it needs is malformed too: the schema's errors say so
                logger.debug("Check %s skipped: %s", check.__name__, e)
        return list(dict.fromkeys(errors))

    def skipped_checks(self, workflow_definition: Any) -> List[str]:
        """The checks that :meth:`validate` left out because the definition doesn't fit the
        schema: more errors may follow once it does."""
        if self.validate_schema(workflow_definition)[0]:
            return []
        return ["component schemas", "node configurations", "templates", "control flow"]

    @staticmethod
    def is_enabled(workflow_definition: Dict[str, Any], flag: str) -> bool:
        """Whether a ``validation`` flag of the definition is on (missing means true)."""
        return bool((workflow_definition.get("validation") or {}).get(flag, True))

    def validate_component_schemas(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Validate the input and output schema sources of agent components.

        Each ``input_schema``/``output_schema`` must carry the field its
        ``source_type`` needs (``inline``, ``file_path`` or ``reference``), and
        an inline schema must be a valid draft-07 JSON Schema (files and
        references are resolved when the node runs).

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        required = {"inline": "inline", "file": "file_path", "reference": "reference"}
        errors: List[str] = []
        for node in workflow_definition.get("nodes", []):
            agent_config = node.get("agent_component")
            if not isinstance(agent_config, dict):
                continue
            for name in ("input_schema", "output_schema"):
                source = agent_config.get(name)
                if not isinstance(source, dict):
                    continue
                prefix = f"Node '{node.get('node_id', 'unknown')}' agent_component {name}"
                field = required.get(source.get("source_type", "inline"), "inline")
                if field not in source:
                    errors.append(
                        f"{prefix} has source_type '{source.get('source_type')}' but no '{field}'"
                    )
                elif field == "inline":
                    try:
                        check_schema(source["inline"])
                    except SchemaError as e:
                        errors.append(f"{prefix} is not a valid JSON Schema: {e.message}")
        return len(errors) == 0, errors

    def validate_schema(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate workflow definition against the JSON schema.

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        schema = self._get_workflow_schema()
        valid, errors = SchemaValidator.validate(workflow_definition, schema)
        if not valid and isinstance(workflow_definition, dict):
            errors += self._removed_settings(workflow_definition)
            errors += self._mappings_without_one_source(workflow_definition)
        return valid, errors

    @staticmethod
    def _mappings_without_one_source(workflow_definition: Dict[str, Any]) -> List[str]:
        """The input mappings that have both or none of ``from`` and ``value``."""
        nodes = workflow_definition.get("nodes")
        return [
            f"Node '{node.get('node_id', 'unknown')}' input mapping '{field_name}' must have "
            f"exactly one of 'from' and 'value', not {'both' if 'from' in mapping else 'neither'}"
            for node in (nodes if isinstance(nodes, list) else [])
            if isinstance(node, dict) and isinstance(node.get("input_mapping"), dict)
            for field_name, mapping in node["input_mapping"].items()
            if isinstance(mapping, dict) and ("from" in mapping) == ("value" in mapping)
        ]

    @staticmethod
    def _removed_settings(workflow_definition: Dict[str, Any]) -> List[str]:
        """What to do about settings in the definition that no longer exist."""
        hints = []
        for path, name in _REMOVED_SETTINGS:
            parent: Any = workflow_definition
            for key in path:
                parent = parent.get(key) if isinstance(parent, dict) else None
            if isinstance(parent, dict) and name in parent:
                hints.append(
                    f"'{'.'.join((*path, name))}' no longer exists. It never had an effect: "
                    "delete it from the workflow, which then runs as before"
                )
        return hints

    @staticmethod
    def _fallback_node(error_handling: Any) -> Optional[str]:
        if isinstance(error_handling, dict) and isinstance(
            error_handling.get("fallback_node"), str
        ):
            return cast(str, error_handling["fallback_node"])
        return None

    @staticmethod
    def _control_errors(
        node_id: str, switch_config: Dict[str, Any], nodes: List[Dict[str, Any]]
    ) -> List[str]:
        """The cases that a switch's control doesn't send to a human node."""
        people = {n.get("node_id") for n in nodes if n.get("node_type") == "human"}
        checked = (switch_config.get("control") or {}).get("cases", {})
        return [
            f"Switch node '{node_id}' has a control for case '{case}', so '{target}' must be a "
            "human node"
            for case, target in checked.items()
            if target not in people
        ]

    def validate_node_references(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Validate that all node references exist.

        Checks:
        - All dependency references point to existing nodes
        - All consumed_by references point to existing nodes
        - All group_nodes references point to existing nodes
        - All conditional branch references point to existing nodes
        - Every error_handling.fallback_node points to another existing node

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        nodes = workflow_definition.get("nodes", [])
        node_ids = self._get_all_node_ids(nodes)
        for node in nodes:
            node_id = node.get("node_id", "unknown")
            # Check dependencies
            dependencies = node.get("dependencies", [])
            for dep_id in dependencies:
                if dep_id not in node_ids:
                    errors.append(
                        f"Node '{node_id}' has dependency on non-existent node '{dep_id}'"
                    )
            # Check consumed_by in output_mapping
            output_mapping = node.get("output_mapping", {})
            consumed_by = output_mapping.get("consumed_by", [])
            for consumer_id in consumed_by:
                if consumer_id not in node_ids:
                    errors.append(
                        f"Node '{node_id}' output consumed by non-existent node '{consumer_id}'"
                    )
            # Check group_nodes for group type
            if node.get("node_type") == "group":
                group_nodes = node.get("group_nodes", [])
                for group_node_id in group_nodes:
                    if group_node_id not in node_ids:
                        errors.append(
                            f"Group node '{node_id}' references non-existent node '{group_node_id}'"
                        )
            # Check conditional branches
            if node.get("node_type") == "conditional":
                conditional_config = node.get("conditional_config", {})
                if_true = conditional_config.get("if_true")
                if_false = conditional_config.get("if_false")
                if if_true and if_true not in node_ids:
                    errors.append(
                        f"Conditional node '{node_id}' if_true references non-existent node '{if_true}'"
                    )
                if if_false and if_false not in node_ids:
                    errors.append(
                        f"Conditional node '{node_id}' if_false references non-existent node '{if_false}'"
                    )
                people = [
                    branch
                    for branch in (if_true, if_false)
                    if any(
                        n.get("node_id") == branch and n.get("node_type") == "human" for n in nodes
                    )
                ]
                if conditional_config.get("control") and len(people) != 1:
                    errors.append(
                        f"Conditional node '{node_id}' has a control, so exactly one of if_true "
                        "and if_false must be a human node"
                    )
            # Check switch case branches
            if node.get("node_type") == "switch":
                switch_config = node.get("switch_config", {})
                cases = switch_config.get("cases", {})
                default_case = switch_config.get("default")
                for case_value, case_node_id in cases.items():
                    if case_node_id not in node_ids:
                        errors.append(
                            f"Switch node '{node_id}' case '{case_value}' references "
                            f"non-existent node '{case_node_id}'"
                        )
                if default_case and default_case not in node_ids:
                    errors.append(
                        f"Switch node '{node_id}' default references non-existent node '{default_case}'"
                    )
                errors += self._control_errors(node_id, switch_config, nodes)
            # Check the fallback node of the node's error handling
            fallback = self._fallback_node(node.get("error_handling"))
            if fallback == node_id:
                errors.append(f"Node '{node_id}' uses itself as fallback_node")
            elif fallback and fallback not in node_ids:
                errors.append(
                    f"Node '{node_id}' fallback_node references non-existent node '{fallback}'"
                )
        default_fallback = self._fallback_node(
            workflow_definition.get("global_config", {}).get("default_error_handling")
        )
        if default_fallback and default_fallback not in node_ids:
            errors.append(
                f"default_error_handling fallback_node references non-existent node "
                f"'{default_fallback}'"
            )
        is_valid = len(errors) == 0
        return is_valid, errors

    def validate_no_cycles(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Detect circular dependencies in the workflow graph.
        Uses depth-first search to detect cycles in the dependency graph.

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        nodes = workflow_definition.get("nodes", [])
        # Build adjacency list
        graph: Dict[str, List[str]] = {}
        for node in nodes:
            node_id = node.get("node_id", "")
            dependencies = node.get("dependencies", [])
            graph[node_id] = dependencies
        # Detect cycles using DFS
        cycle = self._find_cycle(graph)
        if cycle:
            cycle_path = " -> ".join(cycle)
            errors.append(f"Circular dependency detected: {cycle_path}")
        is_valid = len(errors) == 0
        return is_valid, errors

    def validate_run_cycles(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Detect nodes that run each other in a cycle.

        A node runs the children of a group (``group_nodes``), loop
        (``loop_config.loop_body``), conditional or switch node, and its
        effective fallback node: its ``error_handling`` merged over
        ``global_config.default_error_handling``, as the executor does, when
        the strategy is ``fallback``. A cycle there either never runs (every
        node in it counts as contained) or recurses until the recursion limit,
        calling the model each time. A node whose own ``fallback_node`` is
        itself is reported by :meth:`validate_node_references` instead.

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        global_config = workflow_definition.get("global_config")
        default_handling = (
            global_config.get("default_error_handling") if isinstance(global_config, dict) else None
        )
        default_handling = default_handling if isinstance(default_handling, dict) else {}
        graph: Dict[str, List[str]] = {}
        for node in workflow_definition.get("nodes", []):
            node_id = node.get("node_id", "")
            own_handling = node.get("error_handling")
            own_handling = own_handling if isinstance(own_handling, dict) else {}
            runs = [
                child
                for child in get_child_node_ids({**node, "error_handling": {}})
                if isinstance(child, str)
            ]
            handling = {**default_handling, **own_handling}
            fallback = self._fallback_node(handling)
            # An explicit fallback to itself has its own message
            if (
                handling.get("strategy") == "fallback"
                and fallback
                and not (fallback == node_id and own_handling.get("fallback_node") == node_id)
            ):
                runs.append(fallback)
            graph[node_id] = runs
        cycle = self._find_cycle(graph)
        if cycle is None:
            return True, []
        return False, [
            f"Nodes run each other in a cycle: {' -> '.join(cycle)} (through group_nodes, "
            "loop_body, conditional/switch branches or fallback_node); it cannot execute"
        ]

    def _find_cycle(self, graph: Dict[str, List[str]]) -> Optional[List[str]]:
        """Find a cycle in the dependency graph using DFS.

        Args:
            graph: Adjacency list representing dependencies
        Returns:
            List of node IDs forming a cycle, or None if no cycle exists
        """
        visited: Set[str] = set()
        rec_stack: Set[str] = set()
        path: List[str] = []

        def dfs(node: str) -> Optional[List[str]]:
            visited.add(node)
            rec_stack.add(node)
            path.append(node)
            for neighbor in graph.get(node, []):
                if neighbor not in visited:
                    result = dfs(neighbor)
                    if result:
                        return result
                elif neighbor in rec_stack:
                    # Found cycle
                    cycle_start = path.index(neighbor)
                    return path[cycle_start:] + [neighbor]
            path.pop()
            rec_stack.remove(node)
            return None

        for node in graph:
            if node not in visited:
                cycle = dfs(node)
                if cycle:
                    return cycle
        return None

    def validate_data_flow(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate that all input sources are valid.

        Checks:
        - Input mapping sources (``from``, and ``${...}`` in ``value``) reference valid paths
        - The fields themselves are compared with their schemas in :mod:`.mapping_fields`
        - ``available.models`` / ``available.tools`` (the run's) are always valid
        - Node output references point to nodes that are dependencies
        - Loop context references are valid (for nodes in loop group_nodes)

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        nodes = workflow_definition.get("nodes", [])
        node_ids = self._get_all_node_ids(nodes)
        for node in nodes:
            node_id = node.get("node_id", "unknown")
            dependencies = set(node.get("dependencies", []))
            input_mapping = node.get("input_mapping", {})
            sources = [
                (field_name, mapping, source)
                for field_name, mapping in input_mapping.items()
                for source in dict.fromkeys(mapping_paths(mapping))
            ]
            for field_name, mapping, source in sources:
                if "value" in mapping and not _SOURCE_PATH.fullmatch(source):
                    template = source if source.startswith("${") else f"${{{source}}}"
                    errors.append(
                        f"Node '{node_id}' input mapping '{field_name}' has an invalid template "
                        f"'{template}': write ${{workflow_input.<field>}} or "
                        "${<node_id>.output.<field>}, and \\${ for a literal ${"
                    )
                    continue
                if source.startswith("workflow_input"):
                    # Valid workflow input reference
                    continue
                if source.split(".")[:2] in [["available", kind] for kind in AVAILABLE_KINDS]:
                    # The run's available models, tools or workflows
                    continue
                elif "." in source:
                    # Node output reference
                    parts = source.split(".")
                    source_node_id = parts[0]

                    # Check if this is a valid loop context reference
                    if self._is_valid_loop_context_reference(node_id, source_node_id, nodes):
                        # Valid loop context reference
                        continue

                    if source_node_id not in node_ids:
                        errors.append(
                            f"Node '{node_id}' input mapping '{field_name}' references "
                            f"non-existent node '{source_node_id}'"
                        )
                    elif source_node_id not in dependencies and not mapping.get("optional", False):
                        # Source node should be a dependency (unless optional)
                        errors.append(
                            f"Node '{node_id}' input mapping '{field_name}' references "
                            f"node '{source_node_id}' which is not listed as a dependency"
                        )
                else:
                    errors.append(
                        f"Node '{node_id}' has invalid input mapping source format: '{source}'"
                    )
        is_valid = len(errors) == 0
        return is_valid, errors

    def validate_config_templates(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Validate ``${...}`` templates in agent component configurations.

        Templates in ``execution_config`` values and in
        ``model_requirements.selected_model`` are resolved when the node runs.
        Each must reference ``workflow_input`` or ``<node_id>.output`` of an
        existing node upstream of the referencing node (see
        ``upstream_node_ids``), or be a valid loop context reference.

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        nodes = workflow_definition.get("nodes", [])
        node_ids = self._get_all_node_ids(nodes)
        for node in nodes:
            agent_config = node.get("agent_component")
            if not isinstance(agent_config, dict):
                continue
            node_id = node.get("node_id", "unknown")
            templates = [
                (f"execution_config.{key}", value)
                for key, value in (agent_config.get("execution_config") or {}).items()
            ]
            templates.append(
                (
                    "model_requirements.selected_model",
                    (agent_config.get("model_requirements") or {}).get("selected_model"),
                )
            )
            upstream: Optional[List[str]] = None
            for field, template in templates:
                if not DataRouter.is_template_string(template):
                    continue
                parts = template[2:-1].split(".")
                prefix = f"Node '{node_id}' {field} template '{template}'"
                if parts[0] == "workflow_input":
                    continue
                if len(parts) < 2 or parts[1] != "output":
                    errors.append(f"{prefix} must reference 'workflow_input' or '<node_id>.output'")
                    continue
                source = parts[0]
                if self._is_valid_loop_context_reference(node_id, source, nodes):
                    continue
                if source not in node_ids:
                    errors.append(f"{prefix} references non-existent node '{source}'")
                    continue
                if upstream is None:
                    upstream = upstream_node_ids(nodes, node_id)
                if source not in upstream:
                    errors.append(
                        f"{prefix} references node '{source}' which is not upstream of it "
                        "(not a dependency, directly or transitively)"
                    )
        return len(errors) == 0, errors

    def validate_aggregation_sources(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Validate that aggregator nodes have valid source configurations.

        Checks:
        - All source_nodes exist
        - Source nodes are dependencies of the aggregator
        - Aggregation strategy is valid for the configuration

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        nodes = workflow_definition.get("nodes", [])
        node_ids = self._get_all_node_ids(nodes)
        for node in nodes:
            if node.get("node_type") != "aggregator":
                continue
            node_id = node.get("node_id", "unknown")
            dependencies = set(node.get("dependencies", []))
            aggregation_config = node.get("aggregation_config", {})
            source_nodes = aggregation_config.get("source_nodes", [])
            for source_id in source_nodes:
                if source_id not in node_ids:
                    errors.append(
                        f"Aggregator '{node_id}' references non-existent source node '{source_id}'"
                    )
                elif source_id not in dependencies:
                    errors.append(
                        f"Aggregator '{node_id}' source node '{source_id}' is not listed as a dependency"
                    )
            # Validate strategy-specific requirements
            strategy = aggregation_config.get("strategy", "")
            if strategy == "best_score" and not aggregation_config.get("score_field"):
                errors.append(
                    f"Aggregator '{node_id}' uses 'best_score' strategy but has no 'score_field'"
                )
        is_valid = len(errors) == 0
        return is_valid, errors

    def validate_node_configs(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Check that every task, group, conditional, aggregator and loop node has the
        config it runs from (the other node types have their own checks)."""
        errors = [
            f"{node_type.capitalize()} node '{node.get('node_id', 'unknown')}' is missing {key}"
            for node in workflow_definition.get("nodes", [])
            for node_type, key in _NODE_CONFIG_KEYS.items()
            if node.get("node_type") == node_type and node.get(key) is None
        ]
        return not errors, errors

    def validate_tool_nodes(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Check that every tool node has a tool_config and only tool nodes do (which
        servers exist is the engine's to check)."""
        return _config_errors(workflow_definition, "tool")

    def validate_function_nodes(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Check that every function node has a function_config and only function
        nodes do (which functions exist is the engine's to check)."""
        return _config_errors(workflow_definition, "function")

    def validate_workflow_nodes(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Check that every workflow node has a workflow_config and only workflow
        nodes do (whether its workflow can be loaded is the engine's to check)."""
        return _config_errors(workflow_definition, "workflow")

    def validate_human_nodes(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate the human_config of human nodes.

        Checks that every human node has a human_config and only human nodes
        do, that action IDs are unique, that ``timeout_seconds`` and
        ``on_timeout`` come together and ``on_timeout`` names an action, and
        that inline response schemas are valid JSON Schemas. An action that
        ``approves`` calls must continue, and name tool nodes that run after the
        human node, in the same iteration of the loops around it. An ``auto_reject``
        entry must reject, with a response that a person could give, and name an input of the
        node (:mod:`.mapping_fields` compares the field with its schema).
        """
        errors: List[str] = []
        nodes = {node["node_id"]: node for node in workflow_definition.get("nodes", [])}
        for node in workflow_definition.get("nodes", []):
            node_id = node.get("node_id", "unknown")
            config = node.get("human_config")
            if node.get("node_type") != "human":
                if config is not None:
                    errors.append(f"Node '{node_id}' has a human_config but is not a human node")
                continue
            if not isinstance(config, dict):
                errors.append(f"Human node '{node_id}' is missing human_config")
                continue
            ids = [action.get("id") for action in config.get("actions", [])]
            duplicates = sorted({i for i in ids if ids.count(i) > 1})
            if duplicates:
                errors.append(f"Human node '{node_id}' has duplicate action IDs: {duplicates}")
            if ("timeout_seconds" in config) != ("on_timeout" in config):
                errors.append(
                    f"Human node '{node_id}' needs timeout_seconds and on_timeout together"
                )
            on_timeout = config.get("on_timeout")
            if on_timeout is not None and on_timeout not in ids:
                errors.append(
                    f"Human node '{node_id}' on_timeout '{on_timeout}' is not one of its "
                    f"actions {ids}"
                )
            broken = set()  # the actions with an invalid schema
            for action in config.get("actions", []):
                where = f"Human node '{node_id}' action '{action.get('id')}'"
                if action.get("approves") and action.get("outcome") != "continue":
                    errors.append(f"{where} approves calls, which needs outcome 'continue'")
                for name in action.get("approves") or []:
                    if name not in nodes:
                        errors.append(f"{where} approves non-existent node '{name}'")
                    elif nodes[name].get("node_type") != "tool":
                        errors.append(f"{where} approves '{name}', which is not a tool node")
                    elif node_id not in finished_before(workflow_definition, name):
                        errors.append(
                            f"{where} approves '{name}', which doesn't run after it "
                            "(in the same loop iteration)"
                        )
                source = action.get("response_schema") or {}
                if source.get("source_type") != "inline":
                    continue
                try:
                    check_schema(source.get("inline") or {})
                except SchemaError as e:
                    errors.append(
                        f"Human node '{node_id}' action '{action.get('id')}' response_schema "
                        f"is not a valid JSON Schema: {e.message}"
                    )
                    broken.add(action.get("id"))
            entries = config.get("auto_reject") or []
            fields = [entry.get("if_empty") for entry in entries]
            for field in sorted({f for f in fields if fields.count(f) > 1}):
                errors.append(f"Human node '{node_id}' has several auto_reject for '{field}'")
            for entry in entries:
                if entry.get("action") in broken:
                    continue
                errors += [
                    f"Human node '{node_id}' auto_reject for '{entry.get('if_empty')}' {error}"
                    for error in entry_errors(node, entry)
                ]
        return not errors, errors

    def validate_wait_for_human(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Validate error handling that waits for a person (``wait_for_human``).

        Checks that ``wait_for_human`` and ``escalation`` come with the
        strategy ``escalate`` (``escalation`` also needs ``wait_for_human``),
        that ``timeout_seconds`` and ``on_timeout`` come together, and that
        ``on_timeout`` is one of the offered ``actions``.
        """
        errors: List[str] = []
        global_config = workflow_definition.get("global_config") or {}
        owners = [
            ("global_config.default_error_handling", global_config.get("default_error_handling"))
        ]
        owners += [
            (f"Node '{node.get('node_id')}' error_handling", node.get("error_handling"))
            for node in workflow_definition.get("nodes", [])
        ]
        for owner, handling in owners:
            if not isinstance(handling, dict):
                continue
            waits = handling.get("wait_for_human") is True
            config = handling.get("escalation")
            if (waits or config is not None) and handling.get("strategy") != "escalate":
                errors.append(f"{owner}: wait_for_human and escalation need strategy 'escalate'")
            if config is not None and not waits:
                errors.append(f"{owner}: escalation needs wait_for_human true")
            if not isinstance(config, dict):
                continue
            if ("timeout_seconds" in config) != ("on_timeout" in config):
                errors.append(f"{owner}: escalation needs timeout_seconds and on_timeout together")
            offered = config.get("actions") or ["retry", "provide_output", "skip", "fail"]
            if "on_timeout" in config and config["on_timeout"] not in offered:
                errors.append(
                    f"{owner}: escalation on_timeout '{config['on_timeout']}' is not one of "
                    f"its actions {offered}"
                )
        return not errors, errors

    def validate_single_task(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate that a single_task workflow has at most one top-level node.

        The single_task strategy runs only the first top-level node (one that no
        group, loop, conditional, switch or fallback runs), so any other
        top-level node would silently never run.

        Args:
            workflow_definition: The workflow definition
        Returns:
            Tuple of (is_valid, error_messages)
        """
        if workflow_definition.get("execution_strategy") != "single_task":
            return True, []
        child_ids = collect_child_node_ids(workflow_definition)
        top_level = [
            node["node_id"]
            for node in workflow_definition.get("nodes", [])
            if node["node_id"] not in child_ids
        ]
        if len(top_level) <= 1:
            return True, []
        return False, [
            f"execution_strategy 'single_task' runs only one top-level node, but the "
            f"workflow has {len(top_level)}: {', '.join(top_level)} (extra: "
            f"{', '.join(top_level[1:])}); use 'sequential', 'parallel' or 'dag' instead"
        ]

    def validate_switch_nodes(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate that switch nodes have required switch_config configuration.

        Checks:
        - All switch nodes have switch_config
        - switch_config has required switch_field
        - switch_config has at least one case or a default
        - All case values are valid strings

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        nodes = workflow_definition.get("nodes", [])
        for node in nodes:
            if node.get("node_type") != "switch":
                continue
            node_id = node.get("node_id", "unknown")
            switch_config = node.get("switch_config")
            if not switch_config:
                errors.append(f"Switch node '{node_id}' is missing switch_config configuration")
                continue
            # Check required switch_field
            switch_field = switch_config.get("switch_field")
            if not switch_field:
                errors.append(f"Switch node '{node_id}' switch_config is missing 'switch_field'")
            # Check that cases is a dict
            cases = switch_config.get("cases")
            if cases is None:
                errors.append(f"Switch node '{node_id}' switch_config is missing 'cases'")
            elif not isinstance(cases, dict):
                errors.append(f"Switch node '{node_id}' switch_config 'cases' must be an object")
            elif (
                len(cases) == 0
                and not switch_config.get("default")
                and not (switch_config.get("control") or {}).get("cases")
            ):
                errors.append(f"Switch node '{node_id}' must have at least one case or a default")
        is_valid = len(errors) == 0
        return is_valid, errors

    def _get_loops_around(self, node_id: str, nodes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Get the loop nodes that run the given node, directly or through other containers.

        Args:
            node_id: ID of the node to check
            nodes: List of all node definitions
        Returns:
            Loop node definitions, innermost first
        """
        loops: List[Dict[str, Any]] = []
        pending, seen = [node_id], {node_id}
        while pending:
            child = pending.pop(0)
            for node in nodes:
                if node.get("node_id") not in seen and child in get_child_node_ids(node):
                    seen.add(node.get("node_id", ""))
                    pending.append(node.get("node_id", ""))
                    if node.get("node_type") == "loop":
                        loops.append(node)
        return loops

    def _is_valid_loop_context_reference(
        self, node_id: str, source_node_id: str, nodes: List[Dict[str, Any]]
    ) -> bool:
        """Check if a 'from' path is a valid loop context reference.

        Valid loop context references include:
        1. References to {loop_id}_current_item from nodes inside that loop
        2. References to sibling nodes within the same loop's loop_body

        Args:
            node_id: ID of the node making the reference
            source_node_id: ID of the node being referenced
            nodes: List of all node definitions
        Returns:
            True if this is a valid loop context reference, False otherwise
        """
        for loop in self._get_loops_around(node_id, nodes):
            # Allow references to {loop_id}_current_item
            if source_node_id == f"{loop.get('node_id', '')}_current_item":
                return True
            # Allow references to sibling nodes in the same loop body
            if source_node_id in loop.get("loop_config", {}).get("loop_body", []):
                return True
        return False

    def _get_all_node_ids(self, nodes: List[Dict[str, Any]]) -> Set[str]:
        """Extract all node IDs from nodes list.

        Args:
            nodes: List of node definitions
        Returns:
            Set of all node IDs
        """
        return {node.get("node_id", "") for node in nodes if node.get("node_id")}

    def get_workflow_id(self, workflow_definition: Dict[str, Any]) -> str:
        """Extract workflow ID from definition.

        Args:
            workflow_definition: The workflow definition
        Returns:
            Workflow ID or "unknown" if not present
        """
        return cast("str", workflow_definition.get("workflow_id", "unknown"))

    def validate_loop_nodes(self, workflow_definition: Dict[str, Any]) -> Tuple[bool, List[str]]:
        """Validate loop node configuration.

        Checks:
        - filter_condition and max_parallel_iterations are only used with condition_type
          'for_each'
        - a 'for_each' loop names what to iterate over (iterate_over)

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors: List[str] = []
        for node in workflow_definition.get("nodes", []):
            if node.get("node_type") != "loop":
                continue
            node_id = node.get("node_id", "unknown")
            loop_config = node.get("loop_config", {})
            condition_type = loop_config.get("condition_type")
            for setting in ("filter_condition", "max_parallel_iterations"):
                if setting in loop_config and condition_type != "for_each":
                    errors.append(
                        f"Loop node '{node_id}' has a {setting}, which only applies to "
                        f"condition_type 'for_each' (got '{condition_type}')"
                    )
            if condition_type == "for_each" and not loop_config.get("iterate_over"):
                errors.append(f"Loop node '{node_id}' (for_each) has no iterate_over")
        return len(errors) == 0, errors

    def validate_orchestration_hints(
        self, workflow_definition: Dict[str, Any]
    ) -> Tuple[bool, List[str]]:
        """Reject nodes whose orchestration_hints are both can_fail_gracefully and
        critical_for_success (contradictory: critical_for_success would override).

        Args:
            workflow_definition: The workflow definition to validate
        Returns:
            Tuple of (is_valid, error_messages)
        """
        errors = [
            f"Node '{node.get('node_id', 'unknown')}' sets both orchestration_hints "
            "can_fail_gracefully and critical_for_success to true; a critical node "
            "cannot fail gracefully, so set at most one of them"
            for node in workflow_definition.get("nodes", [])
            if (node.get("orchestration_hints") or {}).get("can_fail_gracefully") is True
            and (node.get("orchestration_hints") or {}).get("critical_for_success") is True
        ]
        return len(errors) == 0, errors

    def validate_and_raise(self, workflow_definition: Dict[str, Any]) -> None:
        """Validate workflow and raise exception if invalid.

        Args:
            workflow_definition: The workflow definition to validate
        Raises:
            WorkflowValidationError: If validation fails
        """
        is_valid, errors = self.validate(workflow_definition)
        if not is_valid:
            raise WorkflowValidationError(
                errors=errors,
                workflow_id=self.get_workflow_id(workflow_definition),
                workflow_definition=workflow_definition,
            )


def _config_errors(workflow_definition: Dict[str, Any], node_type: str) -> Tuple[bool, List[str]]:
    """Nodes of ``node_type`` without a ``<node_type>_config``, and other nodes with one."""
    key = f"{node_type}_config"
    errors: List[str] = []
    for node in workflow_definition.get("nodes", []):
        node_id = node.get("node_id", "unknown")
        has_config = isinstance(node.get(key), dict)
        if node.get("node_type") == node_type and not has_config:
            errors.append(f"{node_type.capitalize()} node '{node_id}' is missing {key}")
        elif node.get("node_type") != node_type and key in node:
            errors.append(f"Node '{node_id}' has a {key} but is not a {node_type} node")
    return not errors, errors

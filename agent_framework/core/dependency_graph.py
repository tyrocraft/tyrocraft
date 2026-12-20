"""DependencyGraph: execution order, parallel groups and critical path of a workflow.

This module provides dependency graph construction and traversal for workflow nodes.
"""

from collections import deque
from typing import Any, Dict, Iterator, List, Optional, Set, cast

from .workflow_exceptions import DependencyCycleError, NodeNotFoundError


def get_child_node_ids(node: Dict[str, Any]) -> List[str]:
    """Get the IDs of the nodes that a container node executes itself.

    Group, loop, conditional and switch nodes run their child nodes through
    the engine callbacks. Those children must not also be scheduled as
    independent top-level nodes, otherwise they would run twice (and every
    branch of a conditional/switch would run regardless of the condition).
    Likewise, a node's error_handling.fallback_node only runs in its place.

    Args:
        node: Node definition
    Returns:
        List of child node IDs (may be empty)
    """
    node_type = node.get("node_type")
    children: List[str] = []
    if node_type == "group":
        children.extend(node.get("group_nodes", []))
    elif node_type == "loop":
        children.extend(node.get("loop_config", {}).get("loop_body", []))
    elif node_type == "conditional":
        config = node.get("conditional_config", {})
        children.extend(
            target for target in (config.get("if_true"), config.get("if_false")) if target
        )
    elif node_type == "switch":
        config = node.get("switch_config", {})
        children.extend(config.get("cases", {}).values())
        if config.get("default"):
            children.append(config["default"])
    children.append(node.get("error_handling", {}).get("fallback_node"))
    return [child for child in children if isinstance(child, str)]


def upstream_node_ids(nodes: List[Dict[str, Any]], node_id: str) -> List[str]:
    """The nodes upstream of a node, nearest first.

    Upstream are the node's dependencies, the nodes its input_mapping reads
    from and the containers that run it (group, loop, conditional, switch,
    or the node a fallback stands in for), followed transitively. A loop
    body node is therefore downstream of whatever its loop depends on, but
    not of a later node in the same body.

    Args:
        nodes: All node definitions of the workflow
        node_id: The node ID
    Returns:
        Upstream node IDs, nearest first
    """
    by_id = {n["node_id"]: n for n in nodes if n.get("node_id")}
    containers: Dict[str, List[str]] = {}
    for container in by_id.values():
        for child in get_child_node_ids(container):
            if child:
                containers.setdefault(child, []).append(container["node_id"])

    order: List[str] = []
    seen = {node_id}
    queue = deque([node_id])
    while queue:
        node = by_id.get(queue.popleft(), {})
        neighbors = list(node.get("dependencies", []))
        for mapping in (node.get("input_mapping") or {}).values():
            if isinstance(mapping, dict):
                neighbors.append(str(mapping.get("from", "")).split(".", 1)[0])
        neighbors.extend(containers.get(node.get("node_id", ""), []))
        for neighbor in neighbors:
            if neighbor in by_id and neighbor not in seen:
                seen.add(neighbor)
                order.append(neighbor)
                queue.append(neighbor)
    return order


def collect_child_node_ids(workflow_definition: Dict[str, Any]) -> Set[str]:
    """Collect all node IDs that are executed by a container node.

    Args:
        workflow_definition: The workflow definition
    Returns:
        Set of child node IDs
    """
    child_ids: Set[str] = set()
    default_error_handling = workflow_definition.get("global_config", {}).get(
        "default_error_handling", {}
    )
    if isinstance(default_error_handling.get("fallback_node"), str):
        child_ids.add(default_error_handling["fallback_node"])
    for node in workflow_definition.get("nodes", []):
        child_ids.update(get_child_node_ids(node))
    return child_ids


def top_level_containers(workflow_definition: Dict[str, Any]) -> Dict[str, str]:
    """Map every contained node to the top-level node that runs it.

    Contained nodes are the children of group, loop, conditional and switch
    nodes and fallback nodes (see :func:`get_child_node_ids`), at any depth:
    a node in a loop inside a group maps to the group.

    Args:
        workflow_definition: The workflow definition
    Returns:
        Contained node ID -> top-level node ID
    """
    nodes = [n for n in workflow_definition.get("nodes", []) if isinstance(n.get("node_id"), str)]
    child_ids = collect_child_node_ids(workflow_definition)
    contained = {node["node_id"]: get_child_node_ids(node) for node in nodes}
    owner: Dict[str, str] = {}
    for node in nodes:
        if node["node_id"] in child_ids:
            continue
        pending = list(contained.get(node["node_id"], []))
        while pending:
            child = pending.pop()
            if child not in owner:
                owner[child] = node["node_id"]
                pending.extend(contained.get(child, []))
    return owner


class DependencyGraph:
    """Builds and manages the dependency graph for workflow execution.

    This class is responsible for:
    - Building a directed graph from workflow node dependencies
    - Performing topological sorting for execution order
    - Identifying nodes ready for execution (all dependencies satisfied)
    - Finding parallel execution opportunities
    - Supporting different execution strategies (sequential, parallel, dag)

    The graph is represented using adjacency lists for both forward
    (dependency) and reverse (dependent) relationships.

    Attributes:
        nodes: Dictionary mapping node_id to node definition
        dependencies: Forward adjacency list (node -> its dependencies)
        dependents: Reverse adjacency list (node -> nodes that depend on it)
        execution_order: Topologically sorted list of node IDs

    Example:
        >>> graph = DependencyGraph(workflow_definition)
        >>> order = graph.get_execution_order()
        >>> ready = graph.get_ready_nodes(completed_nodes=set())
    """

    def __init__(self, workflow_definition: Dict[str, Any]):
        """Initialize the DependencyGraph from a workflow definition.

        Args:
            workflow_definition: The workflow definition containing nodes
        Raises:
            DependencyCycleError: If circular dependencies are detected
        """
        self._workflow_definition = workflow_definition
        self._workflow_id = workflow_definition.get("workflow_id", "unknown")
        self._execution_strategy = workflow_definition.get("execution_strategy", "sequential")

        # Build graph structures
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.dependencies: Dict[str, List[str]] = {}
        self.dependents: Dict[str, List[str]] = {}
        self._build_graph(workflow_definition.get("nodes", []))
        self._execution_order: Optional[List[str]] = None

    def _build_graph(self, nodes: List[Dict[str, Any]]) -> None:
        """Build the dependency graph from workflow nodes.

        Args:
            nodes: List of node definitions from workflow
        Raises:
            DependencyCycleError: If circular dependencies are detected
        """
        # Index nodes by ID
        for node in nodes:
            node_id = node.get("node_id", "")
            if node_id:
                self.nodes[node_id] = node
                self.dependencies[node_id] = node.get("dependencies", [])
                self.dependents[node_id] = []

        # Build reverse adjacency list (dependents)
        for node_id, deps in self.dependencies.items():
            for dep_id in deps:
                if dep_id in self.dependents:
                    self.dependents[dep_id].append(node_id)

    def get_execution_order(self) -> List[str]:
        """Get the topologically sorted execution order.
        Returns a list of node IDs in an order where all dependencies
        of a node appear before that node.

        Returns:
            List of node IDs in execution order
        Raises:
            DependencyCycleError: If circular dependencies are detected
        """
        if self._execution_order is not None:
            return self._execution_order

        self._execution_order = self._topological_sort()

        return self._execution_order

    def _topological_sort(self) -> List[str]:
        """Perform topological sort using Kahn's algorithm.

        Returns:
            Topologically sorted list of node IDs
        Raises:
            DependencyCycleError: If circular dependencies are detected
        """
        # Calculate in-degree for each node
        in_degree: Dict[str, int] = {node_id: 0 for node_id in self.nodes}

        for node_id in self.nodes:
            for dep_id in self.dependencies.get(node_id, []):
                if dep_id in in_degree:
                    in_degree[node_id] += 1

        # Find all nodes with no dependencies (in-degree 0)
        queue = deque([node_id for node_id, degree in in_degree.items() if degree == 0])
        result: List[str] = []

        while queue:
            node_id = queue.popleft()
            result.append(node_id)

            # Reduce in-degree for dependents
            for dependent_id in self.dependents.get(node_id, []):
                in_degree[dependent_id] -= 1
                if in_degree[dependent_id] == 0:
                    queue.append(dependent_id)

        # Check if all nodes are processed (no cycle)
        if len(result) != len(self.nodes):
            # Find nodes involved in cycle
            remaining = [n for n in self.nodes if n not in result]

            raise DependencyCycleError(cycle_nodes=remaining, workflow_id=self._workflow_id)

        return result

    def get_ready_nodes(self, completed_nodes: Set[str]) -> List[str]:
        """Get nodes that are ready for execution.
        A node is ready when all its dependencies have completed.

        Args:
            completed_nodes: Set of node IDs that have completed execution
        Returns:
            List of node IDs ready for execution
        """
        ready: List[str] = []
        for node_id in self.nodes:
            if node_id in completed_nodes:
                continue

            # Check if all dependencies are complete
            deps = self.dependencies.get(node_id, [])
            if all(dep in completed_nodes for dep in deps):
                ready.append(node_id)

        return ready

    def get_parallel_groups(self) -> List[List[str]]:
        """Get groups of nodes that can execute in parallel.
        Nodes in the same group have no dependencies on each other
        and can be executed concurrently.

        Returns:
            List of lists, where each inner list contains node IDs
            that can execute in parallel
        """
        groups: List[List[str]] = []
        completed: Set[str] = set()
        all_nodes = set(self.nodes.keys())

        while completed != all_nodes:
            ready = self.get_ready_nodes(completed)
            if not ready:
                break  # Should not happen if no cycles
            groups.append(ready)
            completed.update(ready)

        return groups

    def get_node(self, node_id: str) -> Dict[str, Any]:
        """Get a node definition by ID.

        Args:
            node_id: The node ID to look up
        Returns:
            The node definition dictionary
        Raises:
            NodeNotFoundError: If node doesn't exist
        """
        if node_id not in self.nodes:
            raise NodeNotFoundError(node_id=node_id, workflow_id=self._workflow_id)

        return self.nodes[node_id]

    def get_node_dependencies(self, node_id: str) -> List[str]:
        """Get the dependencies of a specific node.

        Args:
            node_id: The node ID to look up
        Returns:
            List of node IDs that this node depends on
        Raises:
            NodeNotFoundError: If node doesn't exist
        """
        if node_id not in self.nodes:
            raise NodeNotFoundError(node_id=node_id, workflow_id=self._workflow_id)

        return self.dependencies.get(node_id, [])

    def get_node_dependents(self, node_id: str) -> List[str]:
        """Get the nodes that depend on a specific node.

        Args:
            node_id: The node ID to look up
        Returns:
            List of node IDs that depend on this node
        Raises:
            NodeNotFoundError: If node doesn't exist
        """
        if node_id not in self.nodes:
            raise NodeNotFoundError(node_id=node_id, workflow_id=self._workflow_id)

        return self.dependents.get(node_id, [])

    def get_root_nodes(self) -> List[str]:
        """Get nodes with no dependencies (entry points).
        Returns:
            List of node IDs with no dependencies
        """
        return [node_id for node_id in self.nodes if not self.dependencies.get(node_id, [])]

    def get_leaf_nodes(self) -> List[str]:
        """Get nodes with no dependents (exit points).

        Returns:
            List of node IDs with no dependents
        """
        return [node_id for node_id in self.nodes if not self.dependents.get(node_id, [])]

    def get_workflow_output_nodes(self, exclude: Optional[Set[str]] = None) -> List[str]:
        """Get nodes that contribute to workflow output.

        Args:
            exclude: Nodes that can't be fallback output nodes (e.g. the children
                of group, loop, conditional and switch nodes, which their
                container runs)

        Returns:
            The node IDs marked as workflow output (output_mapping.is_workflow_output);
            if none is marked, the leaf nodes (no dependents) that are not
            excluded. A dependency on a contained node counts as one on its
            top-level container (see :func:`top_level_containers`), so a
            container whose child has a dependent outside it is not a leaf.
        """
        output_nodes = [
            node_id
            for node_id, node in self.nodes.items()
            if node.get("output_mapping", {}).get("is_workflow_output", False)
        ]
        if output_nodes:
            return output_nodes
        excluded = exclude or set()
        owner = top_level_containers(self._workflow_definition)
        depended_on: Set[str] = set()
        for node_id, dependencies in self.dependencies.items():
            for dependency in dependencies:
                depended_on.add(dependency)
                # Not within the same container: that leaves the container a leaf
                if owner.get(dependency, dependency) != owner.get(node_id, node_id):
                    depended_on.add(owner.get(dependency, dependency))
        return [
            node_id
            for node_id in self.nodes
            if node_id not in depended_on and node_id not in excluded
        ]

    def get_node_type(self, node_id: str) -> str:
        """Get the type of a specific node.

        Args:
            node_id: The node ID to look up
        Returns:
            Node type (task, group, aggregator, conditional, loop)
        Raises:
            NodeNotFoundError: If node doesn't exist
        """
        node = self.get_node(node_id)
        return cast("str", node.get("node_type", "task"))

    def get_all_node_ids(self) -> Set[str]:
        """Get all node IDs in the graph.

        Returns:
            Set of all node IDs
        """
        return set(self.nodes.keys())

    def get_subgraph(self, node_ids: Set[str]) -> "DependencyGraph":
        """Create a subgraph containing only specified nodes.

        Args:
            node_ids: Set of node IDs to include in subgraph
        Returns:
            New DependencyGraph containing only the specified nodes
        """
        filtered_nodes = [self.nodes[node_id] for node_id in node_ids if node_id in self.nodes]

        # Create a new workflow definition with filtered nodes
        subworkflow = {
            "workflow_id": f"{self._workflow_id}_subgraph",
            "workflow_name": "Subgraph",
            "version": "1.0.0",
            "execution_strategy": self._execution_strategy,
            "workflow_input": {"schema": {"source_type": "inline", "inline": {}}},
            "workflow_output": {"schema": {"source_type": "inline", "inline": {}}},
            "nodes": filtered_nodes,
        }
        return DependencyGraph(subworkflow)

    def get_execution_strategy(self) -> str:
        """Get the workflow execution strategy.

        Returns:
            Execution strategy (sequential, parallel, dag, single_task)
        """
        return cast("str", self._execution_strategy)

    def is_parallelizable(self, node_ids: List[str]) -> bool:
        """Check if a set of nodes can execute in parallel.
        Nodes can execute in parallel if none of them depends on another.

        Args:
            node_ids: List of node IDs to check
        Returns:
            True if nodes can execute in parallel
        """
        node_set = set(node_ids)

        for node_id in node_ids:
            deps = set(self.dependencies.get(node_id, []))
            if deps & node_set:
                return False

        return True

    def get_critical_path(self) -> List[str]:
        """Get the critical path (longest path) through the workflow.
        This is useful for understanding the minimum execution time
        in a parallel execution scenario.

        Returns:
            List of node IDs on the critical path
        """
        # Calculate longest path to each node
        longest_to: Dict[str, int] = {}
        predecessors: Dict[str, Optional[str]] = {}

        for node_id in self.get_execution_order():
            deps = self.dependencies.get(node_id, [])
            if not deps:
                longest_to[node_id] = 1
                predecessors[node_id] = None
            else:
                max_path = 0
                max_pred = None
                for dep in deps:
                    if dep in longest_to and longest_to[dep] > max_path:
                        max_path = longest_to[dep]
                        max_pred = dep
                longest_to[node_id] = max_path + 1
                predecessors[node_id] = max_pred

        # Find node with longest path
        if not longest_to:
            return []

        end_node = max(longest_to, key=lambda n: longest_to[n])

        # Reconstruct path
        path: List[str] = []
        current: Optional[str] = end_node
        while current is not None:
            path.append(current)
            current = predecessors.get(current)

        return list(reversed(path))

    def __len__(self) -> int:
        """Get the number of nodes in the graph.

        Returns:
            Number of nodes
        """
        return len(self.nodes)

    def __contains__(self, node_id: str) -> bool:
        """Check if a node exists in the graph.

        Args:
            node_id: The node ID to check
        Returns:
            True if node exists
        """
        return node_id in self.nodes

    def __iter__(self) -> Iterator[str]:
        """Iterate over node IDs in execution order.

        Returns:
            Iterator over node IDs
        """
        return iter(self.get_execution_order())


def execution_plan(workflow_definition: Dict[str, Any]) -> Dict[str, Any]:
    """The plan the engine follows for a valid workflow definition.

    Like the scheduler, the plan covers only top-level nodes: the children of
    group, loop, conditional and switch nodes and fallback nodes run inside
    their container, so they are left out of ``execution_order``,
    ``parallel_groups``, ``root_nodes``, ``leaf_nodes`` and ``critical_path``
    and listed under ``contained_nodes`` instead. A dependency on such a child
    counts as a dependency on its top-level container. Needs no engine; the
    definition must be valid (see ``WorkflowValidator``).

    Args:
        workflow_definition: A valid workflow definition
    Returns:
        ``workflow_id``, ``execution_strategy``, ``execution_order``,
        ``parallel_groups``, ``root_nodes``, ``leaf_nodes``, ``output_nodes``,
        ``critical_path``, ``contained_nodes`` (each container's direct
        children, in definition order) and ``total_nodes`` (all nodes,
        contained ones included)
    """
    nodes = workflow_definition.get("nodes", [])
    child_ids = collect_child_node_ids(workflow_definition)
    contained = {
        node["node_id"]: list(dict.fromkeys(children))
        for node in nodes
        if (children := get_child_node_ids(node))
    }
    owner = top_level_containers(workflow_definition)
    top_level_nodes = [
        {
            **node,
            "dependencies": [
                dep
                for dep in dict.fromkeys(
                    owner.get(dep, dep) for dep in node.get("dependencies", [])
                )
                if dep != node["node_id"]
            ],
        }
        for node in nodes
        if node["node_id"] not in child_ids
    ]
    full_graph = DependencyGraph(workflow_definition)
    graph = DependencyGraph({**workflow_definition, "nodes": top_level_nodes})
    return {
        "workflow_id": workflow_definition.get("workflow_id"),
        "execution_strategy": workflow_definition.get("execution_strategy"),
        "execution_order": graph.get_execution_order(),
        "parallel_groups": graph.get_parallel_groups(),
        "root_nodes": graph.get_root_nodes(),
        "leaf_nodes": graph.get_leaf_nodes(),
        "output_nodes": full_graph.get_workflow_output_nodes(exclude=child_ids),
        "critical_path": graph.get_critical_path(),
        "contained_nodes": contained,
        "total_nodes": len(full_graph),
    }

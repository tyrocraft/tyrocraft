# Workflow Visualization

`to_mermaid` renders a workflow definition as a [Mermaid](https://mermaid.js.org) flowchart, which GitHub, many editors and the browser render without extra dependencies. Pass the statuses of a recorded run to colour its nodes:

```python
from agent_framework.visualization import input_rejected, node_status, to_mermaid

print(to_mermaid(workflow))  # the definition

result = engine.execute(workflow, workflow_input)  # engine with a status_logger
runs = status.get_node_runs(result.metadata["run_id"])
print(to_mermaid(workflow, node_status(runs), input_rejected(runs)))  # the run
```

- **BPMN style**: a start event (thin circle) before every top-level node without dependencies and an end event (thick circle) after each workflow output node; tasks as rounded rectangles (an LLM task marked `💬`, an aggregator `Σ`, a human task `👤`, a function node `ƒ`, a tool node `⚒`, a workflow node `⧉`); conditional and switch nodes as exclusive gateways (diamonds marked `×`); a parallel group as a `+` split gateway before its members and a `+` join gateway after them; a sequential group as a light dashed box with its members chained in order, and a loop as such a box marked `↻`.
- **Edges**: `dependencies` are solid arrows; conditional branches (`true`/`false`) and switch cases (and `default`) are labelled; a conditional without `if_false` goes on to the nodes that depend on it, so their edge is its `false` branch; `fallback_node` is a dotted `fallback` edge.
- **Run status**: `node_status` takes the status logger's node runs (nested nodes and loop iterations included) and gives one status per node: a node that ran several times takes the first of `failed`, `waiting`, `running`, `skipped`, `succeeded` that any run has. An execution lost when its worker stopped (`error_cause` `WorkerStopped`) doesn't count once the node ran again. Nodes without a status are shown as not run (e.g. branches not taken). An end event takes its output node's colour, a parallel group's split and join gateways the group's, and a sequential group or loop box shows its status in its border only.
- **Edge status**: with a run's statuses, an edge whose two ends succeeded is green (data passed) and an edge whose source succeeded but whose target failed or was skipped because it rejected its input is red (input rejected); both are drawn thicker. `input_rejected` takes the node runs and returns those nodes: their `error_cause` is `InputValidationError` or `DataRoutingError`. Other edges keep the default colour. The start event counts as succeeded.

`python examples/run_workflow_offline.py --mermaid` prints the diagram of an offline run.

`to_graph` returns the same graph as plain data, for tools that draw it themselves (the Workflow Studio's API returns it as `graph`); `to_mermaid` is built on it. It takes the same arguments and returns `{"nodes": [...], "edges": [...]}`, in the format of the JSON Schema [`workflow_graph_schema.json`](../../agent_framework/schemas/workflow_graph_schema.json):

```python
from agent_framework.visualization import to_graph

graph = to_graph(workflow, node_status(runs), input_rejected(runs))
# {"id": "JOIN_gather_context", "kind": "parallel_join", "label": "", "marker": "+",
#  "node_id": "gather_context", "parent": None, "status": "succeeded"}, ...
# {"source": "route_by_category", "target": "handle_billing", "kind": "branch",
#  "label": "billing", "status": "succeeded"}, ...
```

- **Elements** (`nodes`), in drawing order with each box before its contents: `start` and `end` events, `task`, `exclusive_gateway`, `parallel_split` and `parallel_join`, and `box` (a sequential group or loop with members). Their IDs are those of the diagram (`START`, `END_<node>`, `JOIN_<group>`, otherwise the node ID); `node_id` is the workflow node an element belongs to, `parent` the box it is drawn in, `marker` one of `💬`, `Σ`, `↻`, `👤`, `ƒ`, `⧉`, `×`, `+`.
- **Edges**: `sequence`, `branch` (labelled with the case) and `fallback`.
- **Status**: `null` without `node_status`; otherwise the node's status or `not_run`, the same colours the diagram shows. Each edge's `status` is `succeeded`, `rejected` (see *Edge status* above; pass `input_rejected(runs)` as the third argument) or `null`. The graph has no layout and no colours.

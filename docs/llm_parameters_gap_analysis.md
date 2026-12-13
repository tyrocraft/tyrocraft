# LLM Parameters and Model Selection: Remaining Work

Open gaps in how task nodes and components get their model and LLM parameters. What works today (`execution_config`, `selected_model`, `${...}` templates, automatic injection from model recommender nodes, global defaults and registry selection) is documented in the [Model Recommender Integration Guide](./model_recommender_integration_guide.md) and the [README](../README.md#node-types). Engine-level gaps are in [Workflow Engine: Remaining Work](./WORKFLOW_ENGINE_GAP_ANALYSIS.md).

Last reviewed: 2026-12-13. Each item links to a GitHub issue with the details needed to implement it; close the issue and remove the item when it is done.

## High Priority

### 2. Nodes can only reach one endpoint

**Issue:** [#128](https://github.com/mn567250/agent-framework/issues/128)

Every node is sent to the engine's single `llm_client`. Deployment configs and registry entries carry an `endpoint_url` (the bundled examples use two different hosts), but the engine never reads it, so a workflow whose nodes are assigned models on different servers sends all requests to one server.

**To do:** route each node to the endpoint of its selected model (a client per `deployment_config.endpoint_url`, created lazily and cached per run), with the engine's client as the default.

## Medium Priority

### 5. Template references are not validated

**Issue:** [#115](https://github.com/mn567250/agent-framework/issues/115)

A `${...}` template that names a missing or non-upstream node passes validation and fails at run time. Tracked as item 3 in [Workflow Engine: Remaining Work](./WORKFLOW_ENGINE_GAP_ANALYSIS.md#3--templates-are-not-checked-before-running).

### 6. No way to turn off automatic injection

**Issue:** [#131](https://github.com/mn567250/agent-framework/issues/131)

A task node downstream of a model recommender always receives its model and parameters for the keys it doesn't set itself. A workflow can only avoid this by setting every key explicitly or by not depending on the recommender. The roadmap called for an opt-in or opt-out switch.

**To do:** add a per-node switch (for example `agent_component.inject_recommendation: false`) and, if wanted, a `global_config` default; document it in the integration guide.

## Low Priority

### 8. Fixed set of execution parameters

**Issue:** [#133](https://github.com/mn567250/agent-framework/issues/133)

`execution_config` accepts `temperature`, `max_tokens`, `top_p`, `frequency_penalty`, `presence_penalty` and `stop_sequences`. Parameters that OpenAI-compatible servers support, such as `seed` (reproducible runs), can't be set per node (the request timeout follows the node's `timeout`, see the README's Failure Semantics).

**To do:** add the parameters that are worth supporting (at least `seed`) to `node_execution_config` and to the recommender's `execution_parameters`, with ranges.

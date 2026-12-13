# LLM Parameters and Model Selection: Remaining Work

Open gaps in how task nodes and components get their model and LLM parameters. What works today (`execution_config`, `selected_model`, `${...}` templates, automatic injection from model recommender nodes, global defaults and registry selection) is documented in the [Model Recommender Integration Guide](./model_recommender_integration_guide.md) and the [README](../README.md#node-types). Engine-level gaps are in [Workflow Engine: Remaining Work](./WORKFLOW_ENGINE_GAP_ANALYSIS.md).

Last reviewed: 2026-12-13. Each item links to a GitHub issue with the details needed to implement it; close the issue and remove the item when it is done.

## High Priority

### 1. Requests silently fall back to the model name `gpt-4`

**Issue:** [#127](https://github.com/mn567250/agent-framework/issues/127)

`AgentComponent` sends `llm_parameters.get("model", "gpt-4")`. Whenever nothing chooses a model (no `selected_model`, no upstream recommender, no model registry), the request names `gpt-4`. Local vLLM or SGlang servers usually don't serve a model under that name, so the call fails with a server error that doesn't point at the missing configuration. None of the bundled example workflows sets a model.

**To do:** add an engine-level default (for example `WorkflowEngine(default_model=...)`, also used by `build()`), and fail with a clear error naming the node when no model is chosen, instead of the hard-coded name.

### 2. Nodes can only reach one endpoint

**Issue:** [#128](https://github.com/mn567250/agent-framework/issues/128)

Every node is sent to the engine's single `llm_client`. Deployment configs and registry entries carry an `endpoint_url` (the bundled examples use two different hosts), but the engine never reads it, so a workflow whose nodes are assigned models on different servers sends all requests to one server.

**To do:** route each node to the endpoint of its selected model (a client per `deployment_config.endpoint_url`, created lazily and cached per run), with the engine's client as the default.

### 3. `suggested_model` is ignored without a model registry

**Issue:** [#129](https://github.com/mn567250/agent-framework/issues/129)

Registry selection (node `suggested_model`, then `global_config.default_model_requirements.suggested_model`, then the best-scoring registry model) only runs when the engine has a `model_registry_path`. Without one, both `suggested_model` values are ignored and item 1 applies.

**To do:** without a registry, use the node's (else the global) `suggested_model` as the model, unvalidated, and log that it couldn't be checked against the requirements.

## Medium Priority

### 4. Bundled components can't be given a model

**Issue:** [#130](https://github.com/mn567250/agent-framework/issues/130)

The component classes (`TaskDecomposer(llm_client)`, `RicePromptBuilder(llm_client)`, ...) accept `llm_client`, loaders and `max_retries`, but not `llm_parameters`, so standalone use always requests `gpt-4`. The workaround is `PrebuiltAgentComponent("task_decomposer", llm_client, llm_parameters={"model": ...})`.

The same applies to `scripts/populate_model_registry.py`: it has no `--model` (curation requests name `gpt-4`) and no `--base-url` (only the `OPENAI_BASE_URL` environment variable points it at a local server).

**To do:** add `llm_parameters` to every component class, and `--model` and `--base-url` options to the script.

### 5. Template references are not validated

**Issue:** [#115](https://github.com/mn567250/agent-framework/issues/115)

A `${...}` template that names a missing or non-upstream node passes validation and fails at run time. Tracked as item 3 in [Workflow Engine: Remaining Work](./WORKFLOW_ENGINE_GAP_ANALYSIS.md#3--templates-are-not-checked-before-running).

### 6. No way to turn off automatic injection

**Issue:** [#131](https://github.com/mn567250/agent-framework/issues/131)

A task node downstream of a model recommender always receives its model and parameters for the keys it doesn't set itself. A workflow can only avoid this by setting every key explicitly or by not depending on the recommender. The roadmap called for an opt-in or opt-out switch.

**To do:** add a per-node switch (for example `agent_component.inject_recommendation: false`) and, if wanted, a `global_config` default; document it in the integration guide.

### 7. Injected `additional_params` fail the node

**Issue:** [#132](https://github.com/mn567250/agent-framework/issues/132)

The model recommender's output schema allows `execution_parameters.additional_params`, but a node's `execution_config` doesn't (`additionalProperties: false`). Injection copies every key, so if a recommender returns `additional_params`, the downstream node fails with `Invalid execution_config after resolving templates: ... 'additional_params' was unexpected` (verified against the schema check in `NodeExecutor._validate_execution_config`).

**To do:** either inject only the keys `execution_config` supports (logging the rest), or drop `additional_params` from the recommender's output schema.

## Low Priority

### 8. Fixed set of execution parameters

**Issue:** [#133](https://github.com/mn567250/agent-framework/issues/133)

`execution_config` accepts `temperature`, `max_tokens`, `top_p`, `frequency_penalty`, `presence_penalty` and `stop_sequences`. Parameters that OpenAI-compatible servers support, such as `seed` (reproducible runs) or a request timeout, can't be set per node.

**To do:** add the parameters that are worth supporting (at least `seed`) to `node_execution_config` and to the recommender's `execution_parameters`, with ranges.

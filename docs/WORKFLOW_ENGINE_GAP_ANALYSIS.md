# Workflow Engine: Remaining Work

Open gaps between the workflow definition schema, the documentation and the implementation. Implemented features are documented in the [README](../README.md) and the [Workflow Definition Schema](../agent_framework/docs/workflow_definition_schema.md); this page only lists what is left to do. Model selection and LLM parameters are covered in [LLM Parameters and Model Selection: Remaining Work](./llm_parameters_gap_analysis.md).

Last reviewed: 2026-12-13. Each item links to a GitHub issue with the details needed to implement it; close the issue and remove the item when it is done.

## High Priority

### 1. `SchemaLoader` fails with a relative directory

**Issue:** [#113](https://github.com/mn567250/agent-framework/issues/113)

`SchemaLoader("./my_schemas").get_resolved_schema(...)` raises `ValueError: relative path can't be expressed as a file URI` (`schema_loader.py`, `schema_path.as_uri()`). `load_schema()` works, and the default (bundled) directory is absolute, so only custom directories given as relative paths are affected, which is how the documentation passes them. The docs currently tell users to pass an absolute path.

- **Fix:** resolve the directory in `__init__` (`Path(schema_directory).resolve()`), then drop the workaround notes from the README, the Infrastructure Guide and Schema Management.
- **Test:** a relative directory in `test_schema_loader.py`.

### 2. Timeouts don't interrupt running nodes

**Issue:** [#114](https://github.com/mn567250/agent-framework/issues/114)

- The workflow timeout (`timeout_seconds`, `global_config.workflow_timeout`, `default_timeout_seconds`) is only checked between top-level nodes. A hanging LLM call, or a long loop or group, runs past it.
- The inherited constraint `max_node_execution_time_seconds` is checked after a node finishes; the slow attempt then counts as failed and is retried. It is also read from free text in `inherited_constraints.other_constraints` (`"max_node_execution_time_seconds: 30"`).
- The node-level `timeout` (`{"value", "unit"}`) is accepted by the schema and ignored.

**To do:** pass a request timeout to the LLM client per call (the OpenAI client supports `timeout=`), enforce node `timeout` and the remaining workflow budget per node, check the workflow budget inside containers (each loop iteration, each group member), and replace the free-text constraint with a typed field.

### 3. `${...}` templates are not checked before running

**Issue:** [#115](https://github.com/mn567250/agent-framework/issues/115)

`execution_config` values and `model_requirements.selected_model` may be `${node_id.output.path}` templates. Validation only checks their syntax; a template naming a missing node, or a node that is not upstream, passes `engine.validate()` and fails the node at run time with a `DataRoutingError`. Verified: a workflow whose template names a non-existent node validates as `(True, [])`.

**To do:** in `WorkflowValidator.validate_data_flow`, check that every template's node exists and is upstream (a dependency, or reachable through dependencies or the node's container), as `input_mapping` sources already are.

## Medium Priority

### 4. The `validation` block is ignored

**Issue:** [#116](https://github.com/mn567250/agent-framework/issues/116)

`validation.validate_data_flow`, `validate_dependencies` and `validate_schemas` are accepted by the schema, but every check always runs (verified: a dependency on a missing node is still reported with all three set to `false`). The builder (`rebuild_workflow_builder.py`) and `simple_sequential_workflow.json` set the block.

**Decide:** honor the flags in `WorkflowValidator.validate()` (never skipping the JSON Schema check, which later steps rely on), or remove the block from the schema and the examples. The documentation currently says the flags are ignored.

### 5. `single_task` runs only the first node

**Issue:** [#117](https://github.com/mn567250/agent-framework/issues/117)

With `execution_strategy: "single_task"`, the engine runs the first top-level node in execution order; other top-level nodes are neither run nor reported, and validation doesn't warn.

**To do:** reject `single_task` workflows with more than one top-level node in `WorkflowValidator`.

### 6. `orchestration_hints.critical_for_success` has no effect

**Issue:** [#118](https://github.com/mn567250/agent-framework/issues/118)

Only `can_fail_gracefully` decides whether a failure stops the workflow. A node marked `can_fail_gracefully: true` and `critical_for_success: true` is treated as non-critical.

**Decide:** either make `critical_for_success: true` override `can_fail_gracefully` (and reject the contradictory combination in validation), or document the field as informational in the schema description.

### 7. `inherited_constraints` are mostly unused

**Issue:** [#119](https://github.com/mn567250/agent-framework/issues/119)

Of `inherited_constraints`, only the free-text time limit (item 2) has an effect. `domain`, `tone`, `audience`, `token_budget` and `error_tolerance` are only reflected as `metadata.inherited_constraints_applied` on node results.

**To do:** decide which constraints the engine enforces (`token_budget` against `max_tokens` and reported usage; the others could be added to the prompt) and document the rest as descriptive.

### 8. A sequential group keeps going after a failed member

**Issue:** [#120](https://github.com/mn567250/agent-framework/issues/120)

In a `group` with `group_execution: "sequential"`, later members still run after one fails; the group fails at the end. A member that depends on the failed one then fails as well (or runs with its default input), which costs LLM calls and adds misleading errors.

**To do:** stop a sequential group at the first failure that isn't `can_fail_gracefully`, as the top-level sequential strategy does.

## Low Priority

### 9. Hooks and escalation handlers

**Issues:** [#108](https://github.com/mn567250/agent-framework/issues/108), [#121](https://github.com/mn567250/agent-framework/issues/121)

- A failing hook is reported with `print()`; use the `agent_framework` logger (as the status logger does). ([#108](https://github.com/mn567250/agent-framework/issues/108))
- Hooks and `escalation_handler` are `module.function` paths imported from the workflow definition, so a definition can run any importable function. Consider an allowlist (for example, functions registered on the engine, as for custom aggregators) for definitions that come from users or from `build()`. ([#121](https://github.com/mn567250/agent-framework/issues/121))

### 10. Package hygiene

**Issue:** [#122](https://github.com/mn567250/agent-framework/issues/122)

- `TaskClarifier` is not exported from `agent_framework.components` (import it from `agent_framework.components.task_clarifier`).
- The docstrings of `agent_framework/__init__.py`, `agent_framework/core/__init__.py` and `agent_framework/components/__init__.py` mention the removed `BaseLLMComponent`, `LLMComponent` and `PrebuiltLLMComponent`.
- `AgentComponent.get_execution_metadata()` returns an `ExecutionMetadata` dataclass, but its docstring (and the `execute()` example) describes a dictionary.
- `PrebuiltAgentComponent` only accepts the bundled component names, so it can't be used for an application's own file-based components; `AgentComponent` with loaders works instead. Consider accepting any name when custom loaders are given.
- `pyproject.toml` declares the MIT license while `LICENSE` is Apache 2.0; the README follows `LICENSE`. Make `pyproject.toml` match (confirm the intended license with the maintainer first).
- The description of `workflow_definition_schema.json` mentions "recursive" execution patterns, which aren't supported.

### 11. `WorkflowAssembler` is unused

**Issue:** [#123](https://github.com/mn567250/agent-framework/issues/123)

`build()` assembles workflows in Python (`workflow_assembly.py`); the LLM-based `WorkflowAssembler` component, its prompt and schemas are kept for direct use only, and `workflow_builder_template.json` still shows the older LLM-assembled layout. Decide whether to keep them (and test them) or remove them.

### 12. Planned features

From [Future Implementations](../README.md#future-implementations):

- **Workflow visualization**: render the DAG (`examples/run_workflow_offline.py` prints a text trace today). [#124](https://github.com/mn567250/agent-framework/issues/124)
- **Data retrieval nodes**: native SQL/NoSQL query nodes (today: an MCP server for the database). [#125](https://github.com/mn567250/agent-framework/issues/125)
- **Python code execution nodes**: sandboxed code nodes (today: a sandboxed Python MCP server with tool approval). [#126](https://github.com/mn567250/agent-framework/issues/126)

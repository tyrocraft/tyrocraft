# Cleanup handover

The living handover between the tasks of the cleanup umbrella (#434 to #444): scope, decisions, status and lessons learned. **Read this whole file first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/cleanup-integration`. Each task has its own branch `claude/cleanup-<n>-<topic>`, created from the latest integration branch, and a PR **into the integration branch**, never into `main`. The user merges the umbrella PR into `main`.
- **Strictly sequential**, in the order of the status table. Before a task, check its instructions and its issue against the code as it is now (line numbers in the issues are of `ddb0102`); after it, correct the instructions of the next tasks here.
- **Gate.** All checks must pass for the last commit; post the summary as a PR comment, then squash-merge. Never skip or weaken a test to get there. If one part of pytest fails, a serial `scripts/ci_local.sh` decides.
- **Never lose work.** Commit and push after every step.
- **Token efficiency.** Targeted `grep` and partial reads; while iterating, only the relevant tests.
- **Stay in scope.** Behaviour changes only where the issue or a decision says so. Every fix and feature has a test that fails without it.
- **Release notes.** Add what library users will notice to the list below.

## Decisions of the user

1. **Scheduling, improvement and recommendations are Studio extras** (#441). `schedules`, `improvement`, `leases` and `workflow_export` leave `core`, **without aliases** for the old import paths. Recommendations after a run are off by default for library users; the Studio turns them on.
2. **Input preview and partial runs** (`get_node_input_preview`, `get_subgraph`): remove, ideas dropped, no new issues.
3. **`strict`** (#435) and **`retry_failed_workflow`** (#437): drop them from the schemas, no deprecation.
4. **Unknown model capability** (`null`, #442): not supported; the log names the model.
5. **Parallel loops** (#443): own limit per loop, default 1, no run-wide cap. `workflow_builder` (one iteration per subtask) and `summarize_history` in `support_ticket_triage` use a limit of 3; `improve_target` stays sequential.
6. **Public API** (#441): `agent_framework.core` exports only supported names. Internal ones stay importable from their modules.
7. **Handovers**: the four old ones are removed; this one goes with the last task.
8. **Kept on purpose**: `WorkflowAssembler` (#123), `NoSQLEngine`, `vision_understanding` (#380), the documented loader, validator and comparator helpers, `set_llm_client`, `get_workflow_schema`, blocking and async versions side by side, the separate prompts and output schemas of the seven prompt builders. `app.js` is not split.

## Status

| # | Task | Issue | Status | PR |
|---|---|---|---|---|
| 1 | Remove the four old handovers | #441 step 7 | done | #445 |
| 2 | `validate()` refuses nodes without their config | #438 | done | #446 |
| 3 | Curated models: tools and temperature | #442 | done | #447 |
| 4 | Packaging: declare `pydantic` and `anyio`, no tests in the wheel | #439, #440 | done | #448 |
| 5 | Workflow builder generator: `--check`, tests, CI | | done | #449 |
| 6 | Drop `strict` and `retry_failed_workflow`; implement `coerce_types` | #435, #437, #434 | done | #450 |
| 7 | Remove unused code | #441 step 4 | done | #451 |
| 8 | Share duplicated code, `RunLimits`, simpler type checks | #441 step 5 | done | #452 |
| 9 | Component constructors and test helpers | #441 step 5 | done | #453 |
| 10 | Split `node_executor.py` by node type | #441 step 6 | done | #454 |
| 11 | `accumulate_results` | #436 | done | #455 |
| 12 | Parallel `for_each` iterations | #443 | done | #456 |
| 13 | Studio extras out of `core`, recommendations opt-in | #441 steps 2, 3 | done | #457 |
| 14 | Public API of `agent_framework.core` | #441 step 1 | done | #458 |
| 15 | Recommend how to make a workflow faster | #444 | done | #459 |
| 16 | Final check, remove this handover | | open | |

## Tasks

1. Done. Rules for code and tests are in `docs/DEVELOPMENT.md`, open ends in `docs/ROADMAP.md` (*Smaller ideas*).
2. Done: `WorkflowValidator.validate_node_configs`.
3. Done: `ModelRegistry.capability_score` and `meets_capability`.
4. Done: `pyproject.toml`, held by `test_packaging.py`.
5. Done: *Changing the workflow builder* in `docs/DEVELOPMENT.md`.
6. Done: `SchemaValidator.coerce_types`, `_REMOVED_SETTINGS` in `core/workflow_validator.py`.
7. Done: nothing to look up, only removals.
8. Done: `get_value_by_path` (`core/schema_utils.py`), `call_hook` (`core/node_executor.py`), `_jsonpath_values` (`core/nodes/conditions.py`), `RunLimits` (`core/limits.py`), `_check_argument` (`core/workflow_engine.py`).
9. Done: `BundledComponent` (`core/prebuilt_agent_component.py`), a component sets only `component_name`.
10. Done: `core/nodes/`, one module for each node type; its `__init__.py` says how to add one.
11. Done: `_loop_output` in `core/nodes/loop.py`; `loop_body` is required in `common/workflow.json`.
12. Done: `_execute_for_each` and `_run_side_by_side` in `core/nodes/loop.py`, `DataRouter.own_layer`, `_loop` in `core/resume.py`; tests in `test_parallel_loops.py`.
13. Done: `runtime/scheduler.py`, `runtime/leases.py`, `application/workflow_export.py`, `application/improvement_targets.py`; `test_layers.py` holds what `core` and `runtime` may import.
14. Done: `__all__` in `core/__init__.py`, listed in `docs/guide/public-api.md`, held by `test_public_api.py`.
15. Done: `_speed_rules` in `core/recommendations.py`, `node_durations` in `core/analytics.py`, `scheduling_graph` and `named_nodes` in `core/dependency_graph.py`, `_by_remaining_chain` in `core/workflow_engine.py`; *Speed* in `docs/guide/analytics.md`.
16. Check the docs against the code, fold the release notes into the umbrella PR, delete this file.

## Release notes

- **Validation** (#438): `validate()`, `preflight()` and `execute()` refuse a task, group, conditional, aggregator or loop node without its `agent_component`, `group_nodes`, `conditional_config`, `aggregation_config` or `loop_config`. Such a task node used to fail mid-run; the others did nothing and reported success. `WorkflowValidator.validate_task_nodes` is removed.
- **Curated models** (#442): models added by the curator can run nodes with tools (`supports_function_calling`, `supports_streaming` count where there is no score), and their temperature may be a number. Unknown support (`null` or missing) of a required capability counts as not supported, and a warning names the model. A model with a high score in a dimension that is not a `model_capability`, such as `ocr_quality`, no longer makes the model recommender refuse its input.
- **Packaging** (#439, #440): `pydantic>=2.1,<3` and `anyio>=3.5,<5` are declared dependencies, so an environment with `pydantic` 1 is refused at installation. The wheel no longer contains `agent_framework/tests/`.
- **Removed settings** (#435, #437): `workflow_input.validation.strict` and `global_config.retry_failed_workflow`, which never had an effect, are gone. A workflow that sets one is refused, and the error says to delete it. Unknown settings in `workflow_input.validation` are refused too.
- **Input given as strings** (#434): `workflow_input.validation.coerce_types: true` works now: strings become the integer, number or boolean the input schema asks for (`"5"` becomes `5`) before validation.
- **Removed methods** (#441), which nothing in the framework used: `DependencyGraph.is_parallelizable` (it missed indirect dependencies), `get_node_dependencies` and `get_node_dependents` (use the attributes `dependencies` and `dependents`), `get_execution_strategy`, `get_subgraph`; `DataRouter.has_output` (use `node_outputs`), `clear_all_outputs`, `get_context_snapshot`, `restore_context`, `get_node_input_preview`; `ResultAggregator.aggregate_with_metadata`; `EscalationStore.cancel_escalations` (`cancel_run` cancels the run and its escalations).
- **Removed schemas** (#441): `common/confidence.json` and `transformer_input_schema.json`. A schema of your own that refers to the first can use `confidence_level` and `confidence_score` of `common/enums.json`.
- **Old field names** (#441): `group_execution_strategy`, `condition` in `loop_config` and `component_name` in a prompt source, which the workflow schema already refused, no longer work in `NodeExecutor` and `SchemaResolver` either. Use `group_execution`, `success_condition` and `component`.
- **Deprecated** (#441): `WORKFLOW_BUILDER_DEFINITION`; use `get_workflow_builder_definition()`. It is no longer in `__all__`, so `from agent_framework.core import *` doesn't bring it along.
- **`NodeExecutor`** (#441), internal to the engine: its six arguments for time and token limits are one, `limits=RunLimits(...)`. The arguments of `WorkflowEngine` are unchanged. The node types are in `core/nodes/`, one module each: `task_prompt_template` and `INPUT_PLACEHOLDER` are in `core.nodes.task` now, without an alias in `core.node_executor`.
- **Loops** (#436): `loop_config.accumulate_results: false` works now: the output's `results` holds only the last iteration's entry, `iterations` is still the full count. A loop without `loop_body`, which did nothing and reported success, is refused; an empty list stays valid.
- **Loops that wait for a condition** (#443): an `until_condition` loop that ends because its condition is met no longer counts that check as an iteration: `iterations` and `actual_iterations` were one too high.
- **Parallel iterations** (#443): `loop_config.max_parallel_iterations` (default 1) lets a `for_each` loop run several iterations at the same time, each with its own data. The bundled `workflow_builder` handles three subtasks at a time, and the template `support_ticket_triage` summarizes three messages at a time.
- **Studio extras** (#441): `core.schedules` is `agent_framework.runtime.scheduler` now, `core.leases` is `runtime.leases`, `core.workflow_export` is `application.workflow_export` and `core.improvement` is `application.improvement_targets`. The old import paths are gone. The scheduler's log records have the new module name too.
- **Recommendations after a run are opt-in** (#441): `WorkflowEngine` refreshes the workflow's recommendations Inbox item only with `recommendations=True` or a mapping of options; it used to by default, given a status logger and an escalation store. Nothing changes for runs of the Studio, worker, CLI and MCP server. `agent_framework.core.recommendations` can still be called directly.
- **Public API** (#441): `agent_framework.core` exports only supported names, listed in `docs/guide/public-api.md`. Five internal ones are no longer exported and have to be imported from their modules: `DataRouter` (`agent_framework.core.data_router`), `DependencyGraph` (`core.dependency_graph`), `NodeExecutor` (`core.node_executor`), `ResultAggregator` (`core.result_aggregator`) and `SchemaResolver` (`core.schema_resolver`). New exports, so far only in their modules: `EscalationStore` and its errors (`EscalationError`, `EscalationNotFound`, `EscalationConflict`, `EscalationValidationError`), `CheckpointStore`, `LessonConflict`, `ExecutionMetadata`, `FunctionContext`, `FunctionError`, `execution_plan`, `discover_models`, `ModelDiscoveryError`, `analytics_overview`, `workflow_history`, `node_analysis` and the schema helpers `build_field_path`, `extract_field_paths`, `get_field_schema_by_path`, `normalize_type`, `traverse_schema_properties`.
- **Speed recommendations** (#444): `recommendations(..., definition=workflow)` also says what would make a run faster (kind `speed`): the strategy `dag` for independent nodes, a dependency to check, parallel loop iterations. One about the whole workflow has `node_id: null`. As every recommendation, they make `agent-framework analytics` exit with 1. `DependencyGraph.get_critical_path` takes durations.
- **Order of ready nodes** (#444): when more nodes are ready than `max_parallel` allows, the one with the longest chain of nodes after it starts first; `parallel_candidate` now only decides between equal ones. After a failure that stops the run, nodes that still waited for a free slot no longer start, as documented; they used to run.

## Lessons learned

- **#1.** Read *Writing code* and *Writing tests* in `docs/DEVELOPMENT.md` first. The README's index takes each page's title and first sentence: after a new, renamed or removed page run `generate_docs`.
- A test that patches a name in a module breaks when the logic moves: patch the module that uses it now (tasks 8, 10, 13).
- **#2.** `method_recommender_parallel` in `examples/workflows/workflow_builder_template.json` is a loop node with an `agent_component` that never runs, so a config of another node type is not refused for the five types of #438. Many tests use a minimal workflow schema of their own; a node there still needs its config key (`"agent_component": {}` is enough for a validation test).
- **#3.** `test_curated_models.curated()` builds a registry entry that is valid by the curator's schema; use it instead of a handwritten one.
- **#4.** The wheel has everything in `agent_framework/` except `tests/`: code that the package needs at run time must not live there (task 9). `test_packaging.py` fails if a module imports a package that `pyproject.toml` doesn't declare. `test_save_needs_json_a_size_limit_and_a_folder` (`test_studio.py`) sometimes fails in an environment without `mcp` (two Studio apps on one TinyDB file); not seen in `.venv`.
- **#5.** Change `workflow_builder.json` only in `scripts/rebuild_workflow_builder.py`, then run it; `test_rebuild_workflow_builder.py` fails otherwise. The script validates the definition with the bundled schemas, so change a schema first (task 12: the new limit in `loop_config`).
- **#6.** To remove a setting that users may have saved, add it to `_REMOVED_SETTINGS`: the schema's own error doesn't say what to do. In `_execute`, `workflow_input` is the input as given (status, checkpoints) and `typed_input` the one the nodes get; a resumed parent finds its child run by the input as given. `test_workflow_input.py` has a small workflow of one function node that needs no model.
- **#7.** `core/__init__.py` has a module `__getattr__` for the deprecated constant, hidden from mypy by `TYPE_CHECKING`: otherwise mypy accepts any name imported from `agent_framework.core`. Add another deprecated name there (task 14).
- **#8.** `call_hook` gets the caller's logger, because a test holds that workflow hooks are logged by `core.workflow_engine` and node hooks by `core.node_executor` (task 10: keep the logger names, or say why they change). `DataRouter._navigate_path` stays apart from `get_value_by_path`: it also follows list indices. `ruff` and `pytest` don't see a missing annotation: run `mypy` before each commit.
- **#9.** No two `_workflow` or `_task` test builders are the same, so they stay in their files. Tests import a shared helper from the test file that has it (`ScriptedLLM` of `test_mcp_tools`, `SchemaClient` of `test_human_in_the_loop`). `BundledComponent` is internal: `core/__init__.py` doesn't export it (task 14).
- **#10.** `NodeExecutor` inherits one class per node type; what more than one type needs is in `NodeBase` (`core/nodes/base.py`: the run's state, limits, tools, questions to people) and `ConditionBase` (`core/nodes/conditions.py`). Retries, `error_handling`, hooks and cancelling stay in `core/node_executor.py`. Modules in `core/nodes/` must not import `core.node_executor` (a cycle). They log as `agent_framework.core.node_executor`, through `logger` of `nodes/base.py`. Tests patch `AgentComponent` and `in_control_group` in `core.nodes.task`, but `RETRY_BACKOFF_SECONDS` and `importlib` still in `core.node_executor`. `generate_docs` lists a subpackage of `core` with one line (task 13).
- **#11.** A new setting of a node also needs a look at `core/resume.py`: whatever isn't in `_IGNORED` or `_LOOP_END` makes an unfinished loop start over.
- **#12.** What a run keeps by node ID belongs in `DataLayer` (`core/data_router.py`), not in a dictionary of the executor: iterations of a parallel loop run the same nodes at the same time. A finished loop iteration may come after an unfinished one, in checkpoints too. `ItemClient` in `test_parallel_loops.py` orders answers by node and item. For task 15: a loop is a candidate for `max_parallel_iterations` only if no body node reads an output of the iteration before and none has side effects.
- **#13.** The package constructs a `WorkflowEngine` only in `application/runs.engine`; its `recommendations` may be an empty mapping, which means on: compare with `is not False`, never by truth value. The engine imports `refresh_recommendations` when it needs it, so tests patch it in `core.recommendations`. A module's logger name is stored in log records: after a move, `logOrigin` (`studio/static/lib.js`) has to know both names.
- **#14.** `records`, `recommendations` and `decisions` stay public under their own path: the package attribute of a submodule shadows a function of the same name. So task 15 needs no new export: the critical path by time is reached through `recommendations()`. A name that users need goes into `__all__` and the page; a function of `analytics` also into `__getattr__`, so that it loads on first use.
- **#15.** The engine schedules by `DependencyGraph.scheduling_graph()`: top-level nodes only, with the undeclared reads as dependencies. `named_nodes` counts every word in a node's definition that is a node ID, so it may see a read too many, never one too few: right for advice, not for scheduling. A test that replaces `refresh_recommendations` has to accept `definition`.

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
| 5 | Workflow builder generator: `--check`, tests, CI | | open | |
| 6 | Drop `strict` and `retry_failed_workflow`; implement `coerce_types` | #435, #437, #434 | open | |
| 7 | Remove unused code | #441 step 4 | open | |
| 8 | Share duplicated code, `RunLimits`, simpler type checks | #441 step 5 | open | |
| 9 | Component constructors and test helpers | #441 step 5 | open | |
| 10 | Split `node_executor.py` by node type | #441 step 6 | open | |
| 11 | `accumulate_results` | #436 | open | |
| 12 | Parallel `for_each` iterations | #443 | open | |
| 13 | Studio extras out of `core`, recommendations opt-in | #441 steps 2, 3 | open | |
| 14 | Public API of `agent_framework.core` | #441 step 1 | open | |
| 15 | Recommend how to make a workflow faster | #444 | open | |
| 16 | Final check, remove this handover | | open | |

## Tasks

1. Done. Rules for code and tests are in `docs/DEVELOPMENT.md`, open ends in `docs/ROADMAP.md` (*Smaller ideas*).
2. Done: `WorkflowValidator.validate_node_configs`.
3. Done: `ModelRegistry.capability_score` and `meets_capability`.
4. Done: `pyproject.toml`, held by `test_packaging.py`.
5. `scripts/rebuild_workflow_builder.py` has no test. Its output differs from the shipped `workflow_builder.json` only in the timestamp, so add `--check` (as `generate_docs` has): exit 1 if the shipped file is out of date, ignoring the timestamp, and don't rewrite the file when only the timestamp would change. A test runs the check, so CI and `ci_local.sh` protect it. Bring the script up to date where its docstring or options no longer fit. Document it where `generate_docs` is (`docs/DEVELOPMENT.md`). From then on, change the workflow builder in the script only.
6. Removing the settings makes the schema refuse workflows that set them, saved ones and templates too: check what the bundled files, the assembler, the Studio's editor and saved workflows of users contain, and give a helpful error or drop the two keys on load if they are common there (the assembler's output schema offered `strict`). Then `coerce_types` as in #434.
7. As listed in #441 step 4, with decision 2. Tests of the removed methods go too; where a test only used one as a helper, keep the test.
8. As listed in #441 step 5, except constructors and test helpers. Also the `WorkflowEngine` constructor: about 100 lines of repeated type checks become one small helper; the error messages stay the same.
9. The 15 bundled components differ only in `component_name`: a class attribute, signatures unchanged. Shared test builders for `_workflow` (11 files) and `_task` (8) only where they are really the same.
10. Move only, no behaviour change, `NodeExecutor` stays importable from `core.node_executor`. A PR that can be reviewed as a move. Tests patch names in `core.node_executor` (`AgentComponent`, `RETRY_BACKOFF_SECONDS`, `importlib`): patch them where they are used after the move.
11. See the issue. Also refuse a loop whose `loop_config` has no `loop_body` (left over from #438): it validates, runs empty iterations and reports success. Check the Studio's template for a new loop first; an empty list may have to stay valid, as `group_nodes: []` does.
12. See the issue and decision 5. The builder's limit is set in the generator script. The checkpoint path and iteration are in the context variable `current_path`. For cancel and resume see `_lose_worker` and `KeptCheckpoints` in `test_checkpoints.py`: a checkpoint is written after the answer, so wait for it before cancelling.
13. See decision 1. Suggested: a package that doesn't pull the Studio extra into the use cases; check what `runtime` and `application` may import (ADR 0001). `core` must not import the moved modules. Settle where #444 goes.
14. See decision 6. Documented imports from submodules (e.g. `EscalationStore`) are exported. A test holds the list, and the docs and examples use only it.
15. See the issue. Recommendations live where task 13 put them.
16. Check the docs against the code, fold the release notes into the umbrella PR, delete this file.

## Release notes

- **Validation** (#438): `validate()`, `preflight()` and `execute()` refuse a task, group, conditional, aggregator or loop node without its `agent_component`, `group_nodes`, `conditional_config`, `aggregation_config` or `loop_config`. Such a task node used to fail mid-run; the others did nothing and reported success. `WorkflowValidator.validate_task_nodes` is removed.
- **Curated models** (#442): models added by the curator can run nodes with tools (`supports_function_calling`, `supports_streaming` count where there is no score), and their temperature may be a number. Unknown support (`null` or missing) of a required capability counts as not supported, and a warning names the model. A model with a high score in a dimension that is not a `model_capability`, such as `ocr_quality`, no longer makes the model recommender refuse its input.
- **Packaging** (#439, #440): `pydantic>=2.1,<3` and `anyio>=3.5,<5` are declared dependencies, so an environment with `pydantic` 1 is refused at installation. The wheel no longer contains `agent_framework/tests/`.

## Lessons learned

- **#1.** Read *Writing code* and *Writing tests* in `docs/DEVELOPMENT.md` first. The README's index takes each page's title and first sentence: after a new, renamed or removed page run `generate_docs`.
- A test that patches a name in a module breaks when the logic moves: patch the module that uses it now (tasks 8, 10, 13).
- **#2.** `method_recommender_parallel` in `examples/workflows/workflow_builder_template.json` is a loop node with an `agent_component` that never runs, so a config of another node type is not refused for the five types of #438. Many tests use a minimal workflow schema of their own; a node there still needs its config key (`"agent_component": {}` is enough for a validation test).
- **#3.** `test_curated_models.curated()` builds a registry entry that is valid by the curator's schema; use it instead of a handwritten one.
- **#4.** The wheel has everything in `agent_framework/` except `tests/`: code that the package needs at run time must not live there (task 9). `test_packaging.py` fails if a module imports a package that `pyproject.toml` doesn't declare. `test_save_needs_json_a_size_limit_and_a_folder` (`test_studio.py`) sometimes fails in an environment without `mcp` (two Studio apps on one TinyDB file); not seen in `.venv`.

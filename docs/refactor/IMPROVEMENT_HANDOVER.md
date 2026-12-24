# Improvement handover

The living handover between the tasks of the improvement umbrella (scheduled workflows that improve the agent memory): scope, decisions, status and lessons learned. **Read this whole file first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/improvement-integration`. Each task has its own branch `claude/improvement-<n>-<topic>`, created from the latest integration branch, and a PR **into the integration branch**, never into `main`. The user merges the umbrella PR into `main`.
- **Strictly sequential**, in the order of the status table. Before a task, check its instructions below against the code as it is now; after it, correct those of the next tasks.
- **Gate.** The checks of `scripts/ci_local.sh` must pass for the current commit (five ✅); post the summary as a PR comment, then squash-merge.
- **Never lose work.** Commit and push after every step.
- See also the lessons learned of the [memory handover](MEMORY_HANDOVER.md).

## Decisions of the user

1. **Two workflows, shared core**: workflow level and node level, both call one sub-workflow per target.
2. **Participation**: every workflow with memory on; a memory setting opts out.
3. **Node level**: only nodes with the same prompt and output schema in two or more workflows. Lessons cross over only as suggestions a person approves.
4. **Approved lessons are measured** (control group); pinning is a separate choice. Lessons approved before stay pinned.
5. **Prompt and schema fixes** go to the Inbox as recommendations, through a new MCP tool.
6. **Real MCP**: the improvement workflows call the Studio's `/mcp` through a default `mcp.json`, never the use cases directly. The Studio serves it by default; a setting switches it off, which pauses improvement. Its tools are not offered to the workflow builder.
7. **Schedules are shipped**: nothing to set up; the user only changes or turns them off. A deleted one stays deleted.
8. **Tool node**: a node that calls one MCP tool without an LLM, with the approval rules of task nodes.

## Status

| # | Task | Status | PR |
|---|---|---|---|
| 1 | Decision log and acceptance rates | done | #424 |
| 2 | Approved lessons are measured | done | #425 |
| 3 | Prompt and schema fixes as recommendations, with an MCP tool | done | #426 |
| 4 | MCP server on by default, default `mcp.json`, setting | done | #427 |
| 5 | Tool node | done | #428 |
| 6 | Shared core and workflow-level improvement, with its schedule | done | #429 |
| 7 | Node-level improvement, with its schedule | done | #430 |

## Tasks

1. One collection for decisions on lessons, suggestions and recommendations: kind, source, workflow, node, decision, person, time and what was decided on. It survives a deleted lesson and a returned recommendation. Acceptance rates per kind and source: shown only, nothing is tuned by them. `get_lessons` or a new MCP tool gives the declined ones, so that nobody suggests them again in other words. The Studio records when a recommendation is applied.
2. `review(approve=True)` no longer pins. An approved lesson has no error to count, so it never retires by itself, holds for any fingerprint and takes part in the control group.
3. A recommendation with `source`, suggested wording and evidence, next to the rules' ones: it survives `refresh_recommendations`, can be dismissed and counts in the acceptance rate.
4. `/mcp` on the Studio's port. Default `mcp.json` with `${AGENT_FRAMEWORK_MCP_URL}` (new: `${...}` in `url`), merged with the user's file, whose entries win. `mcp` joins the `studio` extra.
5. See decision 8.
6. An MCP tool lists the targets (weakest first, without those that have no new runs since their last review), a loop runs the shared core on each; 20 targets, 3 suggestions per target. The improvement workflows never improve themselves. Schedule: Mondays 10:07 local time, made once per project, runs once at the next start if it was missed, and waits without failing while there is no model or the MCP server is off.
7. The same per fingerprint. Schedule: Tuesdays 10:07.

## Lessons learned

- **#1.** `core/decisions.py` (`record_decision`, `decisions`, `acceptance_rates`). `NodeMemory.review` and `review_suggestion` and `recommendations._decide` log. `proposed_by` `mcp` or `mcp:<name>` is an own source, every other name counts as `person`. An applied recommendation (`accept`) stays in the item's `dismissed` with `accepted: true` and is judged by the runs since then (`recommendations(since=)`). A new kind of proposal needs a name in `PROPOSALS` or `RECOMMENDATION_KINDS` of `analytics.js`.
- `uv pip install -p .venv pytest-xdist`, then `PYTEST_ADDOPTS="-n 4"` runs the whole suite in a fraction of the time, also in `scripts/ci_local.sh`.
- **#2.** `approved: true` on a lesson: used with any fingerprint, never retires, in the control group. Lessons approved before have `pinned` and no `approved`; one with neither and an empty fingerprint is switched off. `recurred` says nothing about an approved lesson: only the node's comparison of `lessons` and `control` does.
- **#3.** Proposed recommendations are in the item's `proposed` as well as in `recommendations`; `refresh_recommendations` adds them to what the rules found. Their ID is `<kind>:<node>:<hash of the words>`, so the same one is not made twice. The MCP tools and their number are checked in `test_mcp_server` and `test_generate_docs`.
- **#4.** `studio/mcp.py` serves `/mcp` (stateless; the setting is read per request), `AppContext.mcp_config()` is the bundled `agent_framework/mcp.json` plus the project's servers. Tests that call it need the app's lifespan on uvicorn's loop: `serving` in `test_studio_mcp`. `builder: false` also keeps `available_tools` from connecting to a server that isn't there.
- An approved lesson lands in the control group in 10% of the executions: a test that expects it in a prompt sets `control_share: 0`.
- `test_a_node_starts_once_its_dependencies_are_done` depends on timing and fails now and then on a busy machine, also on `main` before this umbrella.
- **#5.** `NodeToolbox.result_async` calls a tool without a model; `ToolResult.structured` is never cut. A call that is not approved is not retried. A dry run calls no tool.
- **#6.** `core/improvement.py` (`Improvement`: `targets`, `evidence`, `reviewed`), `application/improvement.py`, `workflows/improve_workflows.json` and `improve_target.json`, prompt `improvement_analyst`. The evidence replaces tools for the model, so it needs no tool calling and sees no run data. `check_items` fails the run at the end if a review failed. `application/schedules.BUNDLED` ships schedules (`ship_schedules`); `ScheduleWaits` keeps one due. An app with a scheduler writes them into its store: tests that count documents or schedules see them.
- **#7.** The scope `nodes` groups the latest state of each node by fingerprint: two or more workflows make it a target `node:<fingerprint>`, which leaves the targets of its workflows. The shared core, `improve_target.json`, is the same.

## Open ends

- A prompt that several workflows share inline has to be changed in each: a recommendation belongs to one workflow.
- Nodes with the same prompt but another output schema are not seen as shared.
- The acceptance rates are only shown; nothing stops a source whose suggestions are always declined.

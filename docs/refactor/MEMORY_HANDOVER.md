# Memory handover

The living handover between the tasks of the agent memory umbrella: scope, decisions, status and lessons learned. **Read this whole file first. Update it in your PR before you finish.**

## Rules

- **Branches.** The integration branch is `claude/memory-integration`. Each task has its own branch `claude/memory-<n>-<topic>`, created from the latest integration branch, and a PR **into the integration branch**, never into `main`. The user merges the umbrella PR into `main`.
- **Strictly sequential**, in the order of the status table. Before a task, check its instructions below against the code as it is now; after it, correct those of the next tasks.
- **Gate.** The checks of `scripts/ci_local.sh` must pass for the current commit (five ✅); post the summary as a PR comment, then squash-merge:
  `gh api -X PUT repos/mn567250/agent-framework/pulls/<PR>/merge -f merge_method=squash`.
- **Never lose work.** Commit and push after every step.
- **Token efficiency.** Targeted `grep` and partial reads; while iterating, only the relevant tests.
- See also the lessons learned of the [performance handover](PERFORMANCE_HANDOVER.md) (tests, stores).

## Decisions of the user

1. **Human feedback** becomes a lesson only if the workflow opts in (`global_config.memory`), and only after a person approved it.
2. **Control group.** By default 10% of the node executions that have lessons run without them; configurable per workflow, 0 switches it off.
3. **Lessons stored before this umbrella** may quote output values: never put them in a prompt again, but delete them only on request.

## Status

| # | Task | Status | PR |
|---|---|---|---|
| 1 | Lessons without output values, one per mistake; atomic counts | done | #411 |
| 2 | Attempts 2 and 3 quote the previous errors | done | #412 |
| 3 | Lessons follow the node's prompt and schema; ranking, effect, retirement | done | #413 |
| 4 | Control group; analytics and recommendations based on it | done | #414 |
| 5 | Lessons for the upstream node that caused invalid input | done | #415 |
| 6 | Lessons from people, with approval | done | #416 |
| 7 | Lessons over the API, the client and the command line | done | #417 |
| 8 | Studio: view, edit, pin, approve and delete lessons | done | #418 |

## Tasks

1. `extract_lessons` stores the validator's messages, which quote the rejected value: a data leak, and one mistake gives a new lesson per value. Build the text from the output schema (field and rule) only; dynamic object keys are values too. Drop "flagged for human review" (it only means 3 or more attempts). `NodeMemory.record` reads and writes in `store.transaction()` (4 processes gave 4 documents instead of 1). Mark new documents with `format: 2`; `recall` skips others, `clear` deletes them too.
2. `AgentComponent._execution` quotes the errors only from attempt 4, and nodes make 3 attempts by default. Record them as `correction_errors` too.
3. Key lessons by `fingerprint` (hash of the node's resolved system prompt and output schema) instead of `version`: Studio's Edit bumps the version. Keep a state document per workflow, node and fingerprint that counts runs. Rank by a score that halves every 10 runs without the mistake; retire a lesson after `retire_after` (30) clean runs, it returns when the mistake does. Count per lesson the executions it was `injected` in and those in which the mistake `recurred`. Executions without an answer (LLM error) are not clean runs. `pinned` lessons come first, never retire and follow the node, not the fingerprint.
4. `global_config.memory.control_share` (0.1). Draw per node execution, the same for its retries. The group is that of the **first** attempt (`lessons` or `control`): a retry gets the lesson of its own failure. Executions without lessons to give belong to no group. Pinned lessons are always given. Replace the buckets by number of lessons in `analytics` and the `lessons` rule by this comparison, with a significance test: with lessons without any effect the old rule fired in 4–33% of simulated nodes. The `error` rule says when lessons did not prevent the error (a permanent fix is due).
5. When a node's input is invalid, give the lesson to the node whose output the field was mapped from.
6. `global_config.memory.learn_from_people` (false): the note of a retry that then succeeded and an output provided by a person are stored as `proposed`; approved lessons are pinned.
7. `application/lessons.py`, `/api/lessons`, client operations, `agent-framework lessons`: list, approve, reject, change, delete, delete those of the first format.
8. Studio: a workflow's lessons (effect, current or not, pinned) with reword, pin and delete; proposals in the Inbox with approve (optionally reworded) and reject, counted there; the settings `retire_after`, `control_share` and `learn_from_people` in the memory card; user guide.

## Lessons learned

- `pytest` in three parts side by side takes a third of the time: files up to `test_status_logger`, `test_studio*`, the rest.
- **#1.** `lesson_from_error(error, schema)` reads field and rule from the schema at the error's schema path; it never copies text of the error. Use it for every new source of lessons that starts from a validation error. The text is also the lesson's identity.
- **#2.** `correction_errors` are now recorded from attempt 2 on, so analytics (`errors`) and the `error` recommendation also see mistakes a retry fixed.
- **#3.** `NodeMemory.recall(workflow_id, node_id, fingerprint=None, ...)` and `record(workflow_id, node_id, fingerprint, lessons, run_id, node_run_id, used)`: the version is gone. `record` is called for clean executions too. `_stored` finds a node's lesson (a pinned one under any fingerprint). Node prompts are static (only `execution_config` and the model take `${...}`), so the fingerprint is stable between runs. `NodeMemory.prompt` was unused and is gone.
- The Studio's memory card has no `retire_after` yet: task 7 adds all new settings (`memoryForm` in `app.js`, `MEMORY_DEFAULTS` in `edit.js`).
- **#4.** Runs with a status logger draw a control group: tests that expect a lesson in a prompt wrap the workflow in `without_control_group` (`test_agent_memory_engine`). The `lessons` rule, simulated over 400 runs and checked every 10: fires in 0–3% of nodes when lessons have no effect (4–33% before), in 91–99% when they add 30–40 points of failures. `memory.group` on the node record says which group an execution was in.
- **#5.** `NodeMemory.teach` stores a lesson for a node that ran before (`used` counts `recurred`); `record` stays for the node's own execution. The executor keeps each node's fingerprint and lessons of the run in `_recalled`. A lesson for another node shows as `[node_id] ...` under *learned* of the execution that found it.
- **#6.** `NodeMemory` has `propose`, `lessons`, `get`, `review`, `change` and `delete` by `lesson_id`. A person's words go to `text` (`lesson_text`); `lesson` stays what identifies the mistake. A proposal has the status `proposed` and an empty fingerprint. Only lessons of the first format have no `lesson_id`; `clear` deletes them with the others, so task 7 needs a way to delete only them.
- **#7.** An operation of the client protocol needs a call in `tests/client_contract.py`, its module in `MODULES` of `test_client_local` and its route in the count of `test_api`. Optional booleans are flags on the command line, hence `lessons pin` and `unpin`.
- **#8.** `studio/static/lessons.js`; `STUDIO_TEST_SHOTS=<dir>` makes its browser test write screenshots.

## Open ends

Not part of this umbrella:

- What a person provides teaches only for failed nodes; edits and rejections at human nodes do not.
- Timeouts, LLM errors and tool errors teach nothing: a prompt can hardly prevent them.
- A shared store over several projects would mix lessons of workflows with the same `workflow_id`.
- The control group is per execution, not per lesson: it shows whether a node's lessons help together; `injected` and `recurred` hint at single ones.

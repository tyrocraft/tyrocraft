# Running Workflows

`engine.execute()` validates a workflow definition, runs it and returns its result; this page covers the run itself, its execution plan, failures, intermediate outputs and agent memory.

```python
import json
from openai import OpenAI
from tyrocraft.core import WorkflowEngine

# Initialize
llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
engine = WorkflowEngine(
    llm_client=llm_client,
    model_registry_path="./data/model_registry.db",
    max_parallel=10,  # Max concurrent node executions
    default_timeout_seconds=1800  # for workflows that set no timeout (this is the default)
)

# Load workflow
with open("./workflows/customer_feedback_pipeline.json") as f:
    workflow = json.load(f)

# Validate before execution
is_valid, errors = engine.validate(workflow)
if not is_valid:
    print(f"Validation errors: {errors}")
    exit(1)
# Or check everything execute() checks before the first node runs, the input included
problems = engine.preflight(workflow, {"feedback_items": [...]})  # [] if the run can start

# Execute with timeout
result = engine.execute(
    workflow_definition=workflow,
    workflow_input={
        "feedback_items": [...],
        "analysis_focus": ["quality", "support"]
    },
    timeout_seconds=600.0
)
# In async code: result = await engine.execute_async(workflow, workflow_input)
# (cancelling the task cancels the run; nodes run as tasks on its loop). llm_client
# may also be an async client such as openai.AsyncOpenAI: its requests then share
# one event loop thread (and connection pool), awaited from the run's loop.

# Check results
print(f"Success: {result.success}")
print(f"Execution time: {result.execution_time_ms:.2f}ms")
print(f"Nodes executed: {result.nodes_executed}")
print(f"Nodes failed: {result.nodes_failed}")

# Access individual node results
for node_id, node_result in result.node_results.items():
    print(f"  {node_id}: {'OK' if node_result.success else 'FAILED: ' + str(node_result.error)}")
    if node_result.metadata.get("requires_human_review"):
        print(f"    -> Flagged for review (confidence: {node_result.confidence:.2f})")

# Get the final output
if result.success:
    print(json.dumps(result.output, indent=2))
```

### Without a model

Only `task` nodes call a model. A workflow without them (`function`, `tool`, `human` and control-flow nodes) runs on an engine without an `llm_client`:

```python
engine = WorkflowEngine()
engine.register_function("double", lambda data, context: {"y": data["x"] * 2})
```

If the workflow has a task node, `preflight()` and `execute()` refuse it before its first node and name the node. That includes a task node in a branch that may not run and one in a workflow run by a `workflow` node (`call > classify`: node `classify` of the workflow that `call` runs), and holds even if `model_endpoints` has a client for its model. `build()` always needs a client. The Studio, its API, the CLI and schedules follow the same rule for each workflow, as do resumed runs, even if only nodes without a model are left to run.

The bundled [`expense_approval`](../../tyrocraft/workflows/templates/expense_approval.json) is an example, also a template in the Studio: a loop, calculations with the [basic tools](mcp.md#basic-tools), a condition and an approval.

`engine.get_execution_plan(workflow)` returns the execution order, parallel groups and critical path without running anything. Like the scheduler, it covers only top-level nodes: the children of group, loop, conditional and switch nodes and fallback nodes run inside their container, so they are listed under `contained_nodes` (`{container_id: [direct child ids]}`, in definition order) instead, and a dependency on such a child counts as one on its top-level container. The plan's keys are `valid`, `workflow_id`, `execution_strategy`, `execution_order`, `parallel_groups`, `root_nodes`, `leaf_nodes`, `output_nodes`, `critical_path`, `contained_nodes` and `total_nodes` (all nodes, contained ones included); an invalid workflow returns `{"valid": false, "errors": [...]}`. Without an engine, `execution_plan(workflow)` from `tyrocraft.core` returns the same plan (without `valid`) for a valid definition.

## Failure Semantics

- A node failure is recorded in `result.node_results[node_id]` (with `error`), never raised out of `execute()`.
- If a failed node has `orchestration_hints.can_fail_gracefully: true` (and not `critical_for_success: true`, which overrides it; validation rejects setting both), the workflow continues and `result.success` stays `true` as long as no other node failed. Its dependents still run but get no output from it, so map such inputs with `"optional": true` (and a `default`) or the dependent fails as well.
- Any other failure stops scheduling new nodes and sets `result.success` to `false`; results of nodes that already ran are kept.
- Token limits:
  - `max_tokens` of a task node's requests is the first that is set of the engine's `limits.max_tokens_override`, the node's own value (`execution_config`, an upstream model recommender's or `default_execution_config`) and the engine's `default_max_tokens`; with none it isn't sent and the server decides. The override is lowered to the model's output limit if the model registry (`constraints.max_tokens_limit`) or the server's `/models` gives one; without either it is sent as is.
  - The run's token budget is the first that is set of the engine's `limits.token_budget_override`, an integer `inherited_constraints.token_budget` (a label is none) and the engine's `default_token_budget` (default: no limit). A child run of a [workflow node](../../tyrocraft/docs/workflow_definition_schema.md) has its own budget.
  - An unusable answer that ended at the limit (`finish_reason: "length"`) is reported as `LLM response cut off by the token limit`, with the `max_tokens` sent, instead of as invalid JSON; it is retried like any other invalid answer.
- A run's token budget caps each task node's `max_tokens` at the tokens left. Once it is used up, no further node starts (no retry or error handling applies) and the run ends like a failure: results of nodes that already ran are kept, `result.success` is `false`, `result.error` says the token budget was exhausted (also in the status log) and `result.metadata["token_budget_exhausted"]` is `true`. See [Inherited Constraints](../../tyrocraft/docs/workflow_definition_schema.md#inherited-constraints).
- The hint works the same for a member of a [group](../../tyrocraft/docs/workflow_definition_schema.md#group-node) or a [loop's](../../tyrocraft/docs/workflow_definition_schema.md#loop-node) body: the group or iteration goes on and can succeed without it. Any other failed member fails its container, whose `error_handling` then applies. The branch of a conditional or switch always fails it; set the hint on the conditional or switch instead.
- Timeouts bound running nodes:
  - The workflow timeout is the first that is set of `execute(timeout_seconds=...)`, the engine's `limits.timeout_override_seconds`, the workflow's `global_config.workflow_timeout` and the engine's `default_timeout_seconds` (1800). It covers the whole run, e.g. all turns of a conversation, except the time spent waiting for people. It is checked before every node attempt, including each group member and loop iteration; once it is used up, the workflow fails with a timeout error and no error handling applies.
  - A node's `timeout` (`{"value": 30, "unit": "seconds"}`) and `inherited_constraints.max_node_execution_time_seconds` limit each attempt of a node (the smaller one applies). For task nodes only, the engine's `node_timeout_override_seconds` replaces both, and its `default_node_timeout_seconds` applies where neither is set (default: no limit). An attempt that runs past it fails with an error naming the node and goes through the node's `error_handling` like any other failure; a retry gets the full limit again. The free-text form `"max_node_execution_time_seconds: 30"` in `other_constraints` still works but logs a deprecation warning.
  - Every LLM request gets the time left (the earliest of the workflow deadline and the limits of the node and the nodes around it) as its `timeout`, so a hanging call is cut off. A task node with tools passes the time left to each request of its tool-calling loop; MCP tool calls keep their own `timeout_seconds`. Other work (e.g. a slow hook or tool call) is not interrupted: it is caught by the next check. The OpenAI client retries a timed-out request (`max_retries`, default 2), so for a hard bound create it with `OpenAI(max_retries=0)`.

## Intermediate Outputs

With `global_config.preserve_intermediate_outputs` (default `true`), `result.metadata["intermediate_outputs"]` holds the output of every node that ran, including nodes inside groups, loops and branches. With `false`, only nodes that feed the workflow output keep their output in `node_results`, which keeps large results small. Outputs are always kept in memory while the workflow runs, because conditions, templates and parameter injection may read them.

## Agent Memory

> **Experimental.** Agent memory may change in any version ([levels](public-api.md#stable-and-experimental)).

Pass a `NodeMemory` so task nodes learn from their earlier runs. After each run of a task node, lessons about the execution process are recorded, one for each rule of the output schema that an output broke (even when a retry fixed it), for example ``` `answer` must be one of: "yes", "no". ``` On the node's next run, its most relevant lessons are appended to its system prompt under "Lessons from previous runs".

```python
from tyrocraft.core import NodeMemory, WorkflowEngine, open_store

memory = NodeMemory(store=open_store("./data/agent_memory.sqlite"))
engine = WorkflowEngine(llm_client=llm_client, memory=memory)

memory.recall("feedback_pipeline", "summarize")            # a node's top lessons
memory.clear("feedback_pipeline", node_id="summarize")     # forget them
```

```json
"global_config": {"memory": {"enabled": true, "max_injected": 5, "workflow_scope": false, "retire_after": 30, "learn_from_people": false, "improve": true}}
```

- **Process only.** Unless a workflow learns from people (below), lessons come from execution metadata, never from workflow input, node inputs or node outputs: a lesson names the field and the rule of the output schema, not the value that was rejected (list indices and keys of dynamic objects become `*`). Lessons stored by earlier versions did quote values: they are never used, and stay in the store until `memory.delete_old()` or `tyrocraft lessons delete-old`.
- **Between nodes.** When a node's input is invalid, the lesson goes to the node whose output it is (by `input_mapping`; not for mappings with a `transform`, a `default` or a text around the value), e.g. ``` `answer` must meet the rule minLength: 10 (node `second` takes it as input). ```
- **Isolated.** Lessons are kept per `workflow_id` and `node_id`: a node never sees the lessons for another node or workflow. Projects that share a store and a `workflow_id` share them: use [one store per project](stores.md#choosing-a-store). With `workflow_scope: true` a node also gets the lessons of the other nodes of its workflow, marked `[node_id]`.
- **Current.** A lesson holds for the system prompt and output schema it was learned with, whatever the workflow's `version`: change one of them and the node starts without lessons, change it back and they are there again. After `retire_after` runs in a row without the mistake (default 30, 0: never) a lesson is no longer used, until the mistake is made again.
- **Relevance.** A lesson counts at most once per workflow run (`run_id`), so a loop repeating an error does not inflate it. A node gets up to `max_injected` lessons: those of the most frequent mistakes first, a run counting half as much 10 runs later.
- **Effect.** Each lesson counts the node executions that had it in their prompt (`injected`) and those of them that made the mistake all the same (`recurred`). Executions whose LLM request failed count for nothing.
- **From people, once approved.** With `learn_from_people: true`, what a person did for a failed task node that [waits for one](human-in-the-loop.md) is proposed as a lesson: the note of a retry that then succeeded, and an output they provided (as an example). Both may hold business data, so a proposal is not used until a person approves it: `memory.lessons(status="proposed")`, then `memory.review(lesson_id, approve=True, responder="ana", text=None)` (`text` replaces its words). An `approved` lesson is used whatever the node's prompt and schema and never retires, as it names no mistake to count (`recurred` stays 0): delete it when it doesn't help. It ranks like a mistake just made once, and the control group runs without it. A rejected one is not proposed again. Independent of this setting, `tyrocraft lessons propose` and the MCP tool [`propose_lesson`](mcp.md#mcp-server) propose a lesson from what a task node did in a run.
- **From human nodes.** With `learn_from_people: true`, a person's answer at a [human node](human-in-the-loop.md) is proposed as a lesson too, for the task node whose output they were shown (by the human node's `input_mapping`), if that node ran with memory:
  - Their reason: the text field `reason` (or `note`) of the response, whatever the action's outcome. Only if all node outputs shown come from the same node, and not if the field is itself part of what was shown.
  - Their edits: a response field with the name of a shown one and another value, once it was edited in 3 runs with the node's latest prompt and schema, as a single edit may just add what the model couldn't know. The lesson names the field, never its values, e.g. ``` People often correct `reply` before it is used: check it with extra care. ``` Approve it in other words to say what was wrong. Filling an empty field is no edit, and mappings with a `transform`, a `default` or a text around the value don't count.
- **Lesson changes.** `memory.propose_change(lesson_id, action, reason, proposed_by, text, duplicates)` attaches a [lesson change](glossary.md) to a lesson: `reword`, `merge` (delete `duplicates`, other lessons of the node, in its favour), `delete`, or `approve` or `reject` for a proposed one. Nothing changes until a person accepts it (`memory.review_change(lesson_id, change_id, accept=True, responder="ana")`, `tyrocraft lessons accept`, the Inbox). At most one change per lesson is open, a declined one is not made again, and a person's own rewording or review ends it. A merge deletes only duplicates whose text hasn't changed since; the lesson is then pinned or approved if one of them was.
- **Managed.** `memory.lessons(workflow_id)` lists the lessons with their effect, `memory.change(lesson_id, text=..., pinned=...)` rewords or pins one, `memory.delete(lesson_id)` deletes it. On a project's store, `tyrocraft lessons` ([commands](cli.md)) and `/api/lessons` do the same. Unpinning a lesson from a person leaves it approved. (Versions that pinned every approved lesson switched it off instead: such a lesson stays off until it is pinned again.) Pinned lessons come first, never retire, stay when the prompt changes and are given to the control group too.
- **Control group.** With a status logger, a random share of the node executions that have lessons runs without them, the retries of an execution like its first attempt. Of a node's first 500 executions with a system prompt and output schema it is half, to tell soon whether lessons help, and then 10%; it falls to 10% earlier if lessons clearly help. A lesson learned later or another model doesn't start this again. While lessons help, a larger group costs quality: `control_share` (0 to 0.5, 0: none) sets a fixed share instead. [Analytics](analytics.md) compares the two groups and recommends switching memory off for a node only if lessons make it worse by more than chance.
- **Improved.** The Studio's [scheduled improvement](improvement.md) reviews lessons and proposes changes, unless `improve` is `false`.
- **Traceable.** Each lesson keeps `count` (runs with the mistake), `first_seen`, `last_seen`, `last_run_id` and, with a status logger, `node_run_id`. With a status logger, each node execution also keeps the lessons its prompt got (`used`, as they were then, with the `attempt` that first got each) and those it learned, in the `workflow_node_memory` collection (`status.get_node_memory(run_id, node_run_id)`), and its record has the counts (`"memory": {"used": 1, "learned": 0, "group": "lessons", "share": 0.5, "fingerprint": "…"}`; `group` is `control` for the control group, `share` the probability of that, `fingerprint` that of the prompt and output schema; without a group if there were no lessons to give; no `memory` when memory was off for the node).
- **Opt out** per node with `"agent_component": {"memory": false}`, or for the workflow with `"enabled": false`.
- **Storage.** In-memory TinyDB by default; pass any `NoSQLEngine` (`open_store(path)` or your own backend). Recording is safe between threads and, with SQLite, between processes. For a file, use a SQLite store (see [Choosing a store](stores.md)).
- **Never breaks a workflow.** A failing memory store is logged as a warning; the node still runs.

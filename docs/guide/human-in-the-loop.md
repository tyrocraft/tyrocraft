# Human-in-the-Loop

A `human` node asks a person and the run waits, `suspended`, until they answer. Example: a task drafts a reply, then a person approves, edits or rejects it before it is sent (the bundled [`reply_approval`](../../tyrocraft/workflows/templates/reply_approval.json) workflow).

The node's fields (`human_config`: title, message, severity, timeout, actions and their outcomes) are in the [Human Node](../../tyrocraft/docs/workflow_definition_schema.md#human-node) reference.

The engine needs an **escalation store**, where the question waits and anyone sharing the store can answer it:

```python
from tyrocraft.core import EscalationStore, WorkflowEngine, WorkflowStatusLogger, open_store

store = open_store("./data/workflow_status.sqlite")
escalations = EscalationStore(store)
engine = WorkflowEngine(llm_client=llm_client, default_model="...",
                        status_logger=WorkflowStatusLogger(store=store), escalations=escalations)
result = engine.execute(workflow, workflow_input)   # blocks while the person decides

# Elsewhere (another thread, process or application sharing the store):
for escalation in escalations.query(status="open"):
    escalations.claim(escalation.escalation_id, "alex")         # optional: nobody else answers meanwhile
    escalations.resolve(escalation.escalation_id, "edit", {"reply": "..."}, responder="alex")
```

[`examples/approval_offline.py`](../../examples/approval_offline.py) runs this end to end without a model.

- **What the person sees.** An escalation has a `title`, `message`, `severity`, the `context` (the node's mapped input, redacted like captured payloads), the workflow, run and node, and the `actions`.
- **Actions and outcomes.** `resolve` checks the response against the action's `response_schema`, then the action's outcome applies (see [Human Node](../../tyrocraft/docs/workflow_definition_schema.md#human-node)). A decision that fails the node is [never retried](../../tyrocraft/docs/workflow_definition_schema.md#error-handling), also inside branches, groups, loops and child runs. With agent memory, reasons and edits can [teach the node that wrote the draft](running-workflows.md#agent-memory).
- **Lifecycle.** An escalation is `open`, then optionally `claimed` (by one responder; `release` gives it back), then `resolved`, `expired` (its `timeout_seconds` passed and `on_timeout` was taken, with responder `"timeout"`) or `cancelled`. Every change is appended to an event history (`escalations.events(id)`) that is never modified. Resolving is idempotent with an `idempotency_key`; any other second resolution raises `EscalationConflict`.
- **Statuses.** While a node waits, the run is `suspended` and the node `waiting`; both go back to `running` once it is answered.
- **From the command line.** `runs start` ends with exit code 7 when a person is asked, and prints the commands that answer and go on ([CLI](cli.md)).
- **Timeouts.** Waiting doesn't count against the workflow's or a node's timeout: the run's clock stops while it waits for a person. Without `timeout_seconds`, the node waits until it is answered or the run is cancelled.
- **Cancelling.** `escalations.cancel_run(run_id, by)` cancels the run's open escalations, and the run stops at once if it is waiting, or before its next node starts. Within about a second (`run.CANCEL_POLL_SECONDS`) a running engine also cancels the tasks running its nodes: in-flight LLM requests (async clients such as `openai.AsyncOpenAI`), MCP tool calls, hooks, waits and retry backoffs end, so a running node stops too (requests of synchronous LLM clients and synchronous hooks run in threads that can't be aborted: they finish on their own, and their result is discarded). The run ends `cancelled`, with `result.metadata["cancelled"]`.
- **Runs live in their process.** The run waits in the process that executes it, refreshing its `heartbeat_at`. If that process stops, `escalations.mark_abandoned()` turns suspended runs without a recent heartbeat into `abandoned` ones and cancels their escalations, unless a worker will resume them (`resumable`; the Studio passes "the run's job is not done"). A run a worker resumes from its checkpoints takes over the escalations its lost attempt asked, so an answer given meanwhile is used. A [workflow node's](../../tyrocraft/docs/workflow_definition_schema.md#workflow-node) child run waits, heartbeats and is abandoned or resumed with the run at the top of its parent runs.
- **Without a store.** A workflow with human nodes (or `wait_for_human`) is still valid, but `engine.preflight()` and `execute()` refuse to run it. A dry run (`DryRunClient`) needs no store: each human node takes its first action, with a placeholder response, and failures escalate without waiting.
- **Claimed for whoever starts the run.** With a [login](access.md), the requests of a run, and of runs its workflow nodes start, can be claimed for its starter as they come: *Claim its requests for me* when starting it, `--claim` on the command line, `claim` in the API and for MCP clients, or once for all under **Settings** > **You**. They are never open in between. If the starter can't answer (any more), they are open.
- **Taking over.** Creators and admins can take over a claim, for example of somebody who is away. The history says who took it from whom. A request with a timeout takes its action also while somebody holds it.
- **Several processes.** Claims and resolutions are atomic within one process, and across processes on a SQLite store (`open_store("./data/status.sqlite")`, see [Choosing a store](stores.md)). A TinyDB file may only be used by one process.

## Asking less often

When a condition with a limit decides whether a person is asked, and people nearly always approve (take the first action), the workflow's recommendations [include a new limit](analytics.md#decision-limits). If a switch asks about some categories, they can say to [stop asking about one](analytics.md#categories). Nothing changes until a person applies it. Afterwards a random share of the exempted cases still comes to a person, so that a mistake is noticed: the Studio says so on the request, and the escalation has `control: true`. `human_config.suggest_changes` switches the suggestions off for a node, or on for one that approves tool calls. For [stricter limits](analytics.md#stricter-limits), a project can let people check a few of the cases that nobody is asked about.

### Reasons for a rejection

Let people choose the reason for a rejection from a list. If the same one is frequent, the recommendations [include a check](analytics.md#reasons-for-rejection) before anyone is asked:

```json
{"id": "reject", "label": "Reject", "outcome": "fail",
 "response_schema": {"source_type": "inline", "inline": {
   "type": "object", "required": ["reason"],
   "properties": {
     "reason": {"type": "string", "enum": ["Receipt is missing", "Too expensive", "Other"]},
     "note": {"type": "string"}}}}}
```

The [workflow builder](building-workflows.md) gives every approval such a list, with reasons from the task. In your own code, `reasons_schema(["Receipt is missing"])` of `tyrocraft.core.rejection_reasons` returns the inner schema.

### Rejecting without asking

If people always reject when some field is empty, a human node can do so itself. The recommendations [include it](analytics.md#reasons-for-rejection) once enough decisions speak for it, or write it yourself:

```json
"human_config": {
  "title": "Approve the expense",
  "actions": [...],
  "auto_reject": [
    {"if_empty": "request.receipt", "action": "reject",
     "response": {"reason": "Receipt is missing"}, "check_share": 0.2}]
}
```

- **When.** `if_empty` is a field of what the person would be shown, from the names in `input_mapping` on. It is empty if it is null, blank, or an empty list or object. The first entry whose field is empty applies.
- **Missing fields.** A field that isn't there, or only has the `default` of its input, is empty only if the schema of its source (the workflow's input, or a step's output) lists it in exactly that place. Otherwise it may be misspelled or have moved, so a person is asked, and the workflow's page warns of it. A person is also asked if the schema doesn't tell: it has an `allOf` there, the field is in a list, or the source is a loop's item or a step without an output schema.
- **Steps that failed.** If an input comes from a step that gave nothing, for example because it failed and was skipped, a person is asked. In a workflow that another one runs, that may have happened there, so a missing field is never empty, even if a recommendation counted it as such. But if a step in between, or the workflow that runs this one, passes on an empty value (such as a `default` or the whole output of a skipped step), the node can't tell where it is from, and it counts as empty.
- **What happens.** The node takes `action` with `response`, as if a person had, with `auto-reject` as the `responder`. There is no escalation. A run that fails by it counts as rejected, and its error names the field.
- **Random checks.** `check_share` (0 to 1) of these cases still goes to a person, picked at random. The Studio says so on the request, and the escalation has the field as `checked_field`. If people don't reject enough of them, the recommendations say to always ask again, also at a node that approves tool calls, but not with `suggest_changes: false`.
- **Only rejections.** `action` must have the outcome `fail` or the ID `reject`, and must not be the first action. `response` must match its `response_schema`: if a schema in a file doesn't fit, a person is asked.
- **Never instead of** the random check of a [new limit](analytics.md#decision-limits), nor of a person who was asked in this run before, as when an `until_success` loop around the node starts over or a worker takes the run over. A run that someone resumes is a new one: if nobody had answered yet, the node may reject the case itself. A dry run ignores `auto_reject`.

## When a node fails

With the error handling strategy `escalate` and `"wait_for_human": true`, a node whose retries are used up waits for a person instead of failing (the `escalation_handler`, if any, is still called first, e.g. to notify someone):

```json
"error_handling": {
  "strategy": "escalate",
  "max_retries": 1,
  "wait_for_human": true,
  "escalation": {"title": "Ticket classification failed", "severity": "high",
                 "actions": ["retry", "provide_output", "fail"], "timeout_seconds": 3600, "on_timeout": "fail"}
}
```

The escalation (kind `node_failure`) shows the error, the error type and the attempts so far. The person chooses one of these actions (`escalation.actions` offers a subset; the default is all four):

- `retry`: the node runs once more. An optional `{"note": "..."}` is added to a task node's system prompt as "Reviewer Note". If the node fails again, the person is asked again.
- `provide_output`: the response, checked against the node's output schema, becomes the node's output.
- `skip`: the node is skipped.
- `fail`: the node fails.

The node's metadata records the `action`, the `responder` and `human_retries`.

## Approving tool calls

An engine with an escalation store and no `tool_approval_handler` asks a person before every call to a side-effecting [MCP tool](mcp.md#mcp-tools), unless a decision [approved it before](#approving-a-decision-and-its-calls-at-once) or the tool runs [unattended](mcp.md#mcp-tools). The escalation (kind `tool_approval`, severity `high`) shows the server, the tool and the arguments, and offers `approve` and `reject` (with an optional `{"reason": "..."}`). A rejection, with its reason, goes back to the model as the tool's result. The run's clock stops while the call waits, including the model's request deadline.

The run's record of a tool call (`tool_calls`, and *Tool calls* on the run page) has the `escalation_id` of its question and `approved_by`.

### Approving a decision and its calls at once

A [human node](../../tyrocraft/docs/workflow_definition_schema.md#human-node)'s action can also approve the calls of the [tool nodes](../../tyrocraft/docs/workflow_definition_schema.md#tool-node) after it, so that nobody is asked twice for the same thing:

```json
{"id": "approve", "label": "Approve", "outcome": "continue", "approves": ["book"]}
```

The escalation's `calls` show each call (`node_id`, `server`, `tool`, `arguments`), as the node will make it. Before the call, the engine compares it with what the person approved:

| Situation | Asked again? |
|---|---|
| Same node, server, tool and arguments | no |
| The arguments differ | yes |
| They weren't known when the person was asked (`arguments` is null), as the node reads the output of a step after the question, or the answer itself | yes |
| Another action was taken, or `on_timeout` | yes |
| The human node didn't run | yes |

- **Once.** An approval counts for one call, also if that call fails: a retry asks again. In a loop it counts for its own iteration. If the human node runs again, only its latest answer counts.
- **Kept with the question.** It survives a restart and a takeover by another worker, and a run that [resumes](studio.md) a failed one can use an approval that is left.
- **Hidden values.** Redacted arguments show as `"[redacted]"`; the approval counts for them too, and a changed value asks again.
- **Traceable.** `calls[].used_at` and the event `approval_used` say when an approval was used.
- **Handlers come first.** An engine's `tool_approval_handler` decides on every call, whatever a person approved.

[`examples/expenses_without_model.py`](../../examples/expenses_without_model.py) runs this without a model. The workflow builder sets `approves` on the approvals it plans ([Control Flow](building-workflows.md#control-flow)). To let a tool run without any question, e.g. in scheduled runs, see [unattended tools](mcp.md#mcp-tools).

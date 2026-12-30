# Workflow Analytics

`workflow_analytics` turns the status records into KPIs of a workflow and its nodes over its last finished runs, all versions, to see whether executions degrade and why:

```python
from tyrocraft.core import workflow_analytics

kpis = workflow_analytics(status, "feedback_pipeline", last=50)
kpis["workflow"]["success_rate"], kpis["workflow"]["duration_ms"]["p95"]
node = kpis["nodes"]["classify"]
node["first_pass_rate"], node["trend"]   # e.g. [{"metric": "first_pass_rate", "recent": 0.7, "earlier": 0.95, "direction": "worse"}]
kpis = workflow_analytics(status, "feedback_pipeline", run_id=run_id)   # kpis["run"]: what of this run is above p95
```

- **Runs counted.** Succeeded and failed runs, the last `last` of them (default 50); dry runs (`dry_run` in the run's record; those recorded before that field existed, with only the tag `dry-run`, count as real), cancelled, suspended and running runs are not counted, abandoned ones are counted apart (`abandoned`), and a run given as `run_id` is left out of its own baseline. `versions` lists the versions of the runs counted, newest first, with their `runs` and since when (`since`).
- **Workflow.** `success_rate`, `duration_ms` and `tokens` per run (summed over its node executions), each as `p50` and `p95`.
- **Rejections.** A run or node execution that failed because a person rejected it keeps the status `failed` and has `rejected: true`. It isn't a failure of the workflow: `success_rate` leaves such runs out, `failure_rate` doesn't count such executions, and `rejection_rate` is their share.
- **Nodes.** Every node execution counts, each loop iteration too (a retried node once): `executions`, `failure_rate`, `skip_rate`, `escalation_rate`, `first_pass_rate` (succeeded with one LLM attempt in one node attempt), `mean_llm_attempts` and `llm_attempts` (p50, p95), `correction_rate` (4+ LLM attempts: correction prompts), `cap_rate` (`max_tokens` lowered by the token budget), `human_review_rate`, `mean_confidence`, `duration_ms` and `tokens` (p50, p95), `tool_calls` and `tool_error_rate`. LLM KPIs need the [last LLM request](status-logging.md) fields, so records from before they were recorded don't count for them.
- **Small samples.** Below `min_sample` executions (default 5) a rate, mean or percentile is `None` rather than, say, 50% from one failure in two.
- **Trends.** The newest `recent` runs (default 10) against the older ones: a node's failure or first-pass rate, or the workflow's success or first-pass rate, that moved by `delta` (default 0.10, i.e. 10 percentage points) or more, with `min_executions` (default 10) in both parts, is listed in `trend` as `better` or `worse`. With so few runs a trend can be chance: look at the runs before you act on it.
- **A run.** With `run_id`, `run` lists its `marks` (`duration_ms`, `tokens` above the workflow's p95) and, in `nodes`, those of its node executions (`duration_ms`, `tokens`, `llm_attempts` above the node's p95).

Over a longer history, and for one node in depth:

```python
from tyrocraft.core import analytics_overview, node_analysis, workflow_history

analytics_overview(status)                     # one row per workflow, degrading ones first
history = workflow_history(status, "feedback_pipeline", last=200)   # last=None: all runs
history["nodes"][0]["points"][-1]["first_pass_rate"]
node = node_analysis(status, "feedback_pipeline", "classify")
node["segments"]["model"]["comparisons"]       # models compared, the other settings equal
node["errors"][0]                              # {"source": "response", "field": "answer", "rule": "required", ...}
```

- **History.** Over the last `last` counted runs (default 200), one point per run from the `window`-th (default 10) on, over that window: the workflow's `success_rate`, `first_pass_rate` (runs whose task nodes all passed first time), `duration_p95` and `tokens` per run, and each node's `failure_rate`, `first_pass_rate`, `mean_llm_attempts` and `mean_lessons_used`. `versions` gives the run `index` where each version starts.
- **Segments.** A node's executions compared by `model` and `system_prompt` among those whose other recorded settings (model, system prompt, LLM parameters but `max_tokens`, tool definitions) are equal, and by `capped` (`max_tokens` lowered by the token budget) and `lessons` (executions with their [lessons](running-workflows.md#agent-memory) in the prompt, `lessons`, against the control group without, `control`; executions that had none to get are left out) among those whose settings are all equal, for `lessons` also the share of the control group (`control_share`). Each comparison lists what it `held` equal and its segments' executions, failure and first-pass rate, mean LLM attempts, duration and tokens; `not_comparable` counts executions without another value to be compared with.
- **Top errors.** Grouped by `source` (`response`: the last response's validation errors, `correction`: those its prompt quoted from the response before, on a retry, `failure`: the error type a failed execution ended with), `field` and `rule` (`error_group`: array indices become `*`, quoted values are left out), most executions first, with `share`, `with_lessons` (executions that got the error with lessons in their prompt), `last_seen` and an `example`. Of the errors that retries fixed, those of the response before the last are recorded.

The [Workflow Studio](studio.md) shows them on each run's page (`GET /api/analytics/workflows/{workflow_id}?last=&run_id=`), with the project settings `analytics_last_runs`, `degradation_delta` (percentage points) and `degradation_min_executions`, and in its **Analytics** section.

## Do lessons help?

`workflow_history` and `node_analysis` answer this in `lessons`, for the workflow and for one node, over the same runs as their other numbers. They compare the first-pass rate of the executions with [lessons](running-workflows.md#agent-memory) in their prompt with that of the control group, which ran without (but for pinned lessons, which all executions get):

| `answer` | `title` | When |
|---|---|---|
| `help` | Lessons help | The confidence interval of the difference is above 0 |
| `harm` | Lessons do harm | It is below 0 |
| `no_difference` | No clear difference | It includes 0, but no difference of more than `delta` (10 points) either way |
| `not_enough` | Not enough runs yet | It is wider than that, or a group has fewer than `min_executions` (10) |
| `None` | No answer | There is nothing to compare; `reason` says why: `no_model`, `not_recorded` (by an earlier version), `memory_off`, `no_lessons`, `no_control_group`, `only_control_group` or `no_equal_settings` |

- **Numbers.** `difference` (with lessons minus without; 0.1 is 10 percentage points), its `interval` and `certainty` (95%), the `executions` and `first_pass_rate` of `with_lessons` and `control`, and for `not_enough` roughly how many `more_executions` it takes if the rates stay as they are. `text` says all this in a few sentences.
- **How many runs it takes.** With a first-pass rate around 80% and half of the executions in the [control group](running-workflows.md#agent-memory), as at first, a difference of 10 points takes about 300 executions, with 10% in it about 700. The default range of 200 runs is often too short: choose a longer one (`last`).
- **Equal settings.** Executions are only compared with others of the same node, model, system prompt, parameters and tools, and from a time with the same share of the control group: that share changes, and so may other things meanwhile. Of several such `comparisons`, the differences are combined, weighted by size (Mantel-Haenszel); the rates are weighted in the same way. `not_comparable` counts the executions left out because the other group had none with their settings.
- **An average.** Lessons can help one node and harm another, and the workflow's answer may then be *No clear difference*. So for several nodes, `steps` lists those with a clear answer of their own, under `help` and `harm`, and `text` names up to five of each. Each step has its own chance of a false alarm: without any effect, at least one of 20 steps is named in more than half of the cases.
- **Interval.** Newcombe's for the difference of two proportions, from Wilson's intervals. It also works for small groups and rates near 0% or 100%. For several comparisons it uses the weighted rates, and as size of each group the number of executions that would be as precise in a single one.
- **Thresholds.** `delta`, `min_executions` and `certainty` are those of the [recommendations](#thresholds), with the same project settings. *Lessons do harm* can still come without the recommendation to switch memory off: that needs a difference of at least half of `delta`, and [more evidence](#harm-by-lessons) at first. It looks at a node's last 2,000 executions, not at the range of runs. It also looks at the failure rate, so it can come without *Lessons do harm* too.
- **Valid, not good.** The rates say how often an answer was valid, [not whether it was good](#valid-and-good). Looking after every run gives [chance many tries](#chance).

The Studio shows the answer on a workflow's analytics page, above its lessons, and in each step's details. It is also in `tyrocraft analytics WORKFLOW_ID` (`history.lessons`) and with `--node NODE` (`lessons`), in `GET /api/analytics/workflows/{workflow_id}/history` and `…/nodes/{node_id}`, and in the MCP tool `get_workflow_analytics`.

## Recommendations

> **Experimental.** Recommendations may change in any version ([levels](public-api.md#stable-and-experimental)).

`recommendations` turns the analytics into [recommendations](glossary.md): what to change, each with its `evidence`, the `value` it rests on and, where the change is clear, an `action` (changes to a copy of the workflow definition):

```python
from tyrocraft.core.recommendations import recommendations

for found in recommendations(status, "feedback_pipeline"):   # over the last 200 runs
    print(found["kind"], found["title"])   # e.g. model  Switch classify from gpt-4 to gpt-4o
```

| Kind | When | Recommends | Action |
|---|---|---|---|
| `error` | The same validation error (field and rule) in `error_share` of a node's executions | Tighten the system prompt or schema for that field; says so when lessons in the prompt did not prevent it | – |
| `model` | Under otherwise equal settings, another model's first-pass or failure rate is better than the model in use, by more than chance, and people don't correct its answers more often, see [below](#valid-and-good) | Switch | `selected_model` set |
| `capping` | Executions whose `max_tokens` the token budget lowered do worse than the others, by more than chance | Raise the budget | `token_budget` × 1.5 |
| `lessons` | Executions with lessons in their prompt do worse than the control group without, by more than chance, see [below](#harm-by-lessons) | No lessons for the node | the node's `memory` off |
| `change` | The node's newest system prompt, workflow version or tool definitions do worse than the ones before, by more than chance | Review or revert the change | – |
| `speed` | A run would take at least 10% (`delta`) and half a second less, see [below](#speed) | Run nodes or loop iterations at the same time, or check a dependency | the strategy or loop limit set, where nothing speaks against it |
| `limit` | People nearly always approve the cases that a condition's limit sends them, or don't approve random checks of the others, see [below](#decision-limits) | Raise (or lower) the limit, or set it back | the condition's `condition` and `control` set |
| `category` | People nearly always approve a category of cases that a switch sends them, or don't approve the random checks since that changed, see [below](#categories) | Send it to another route, ask about it again, or add it to the cases | the switch's `cases` and `control` set; with several routes, a person chooses one |
| `tool` | The calls of a tool node often fail with the same kind of error, such as a timeout, see [below](#unreliable-tools) | Decide what happens then, or allow more time | the node's `error_handling` or `timeout` set; if there are several ways, a person chooses one |
| `reason` | People often reject at a human node for the same reason, or often reject without a list of reasons, see [below](#reasons-for-rejection) | Check it before a person is asked, always ask again, or offer a list | an entry of the human node's `auto_reject` added or removed; for a list, the `response_schema` of the action set |

Each rule needs enough evidence, by [thresholds](#thresholds) that you can set.

- **Inbox item.** With a status logger and an escalation store (`escalations`), the engine refreshes the workflow's recommendations after each run if asked to: `WorkflowEngine(recommendations=True)`, or a mapping of options instead of `True` (default `False`; dry runs never). Runs of the Studio, its workers, the CLI and the MCP server always do. The recommendations are one item per workflow in the store's `workflow_recommendations` collection (`refresh_recommendations`, `recommendation_items`): `open` while it holds a recommendation not yet acknowledged, `acknowledged` after `acknowledge_recommendations(status, workflow_id, responder)`, `closed` when none are left; no item while there is nothing to recommend. `dismiss_recommendation(status, workflow_id, id, responder)` hides one until its value moves by `delta` from the dismissed one.
- **Proposed.** `propose_recommendation(status, workflow_id, node_id, kind, change, reason, proposed_by, system_prompt)` adds a recommendation the rules can't make: to change the node's system prompt (`prompt`, optionally with the whole new prompt, which the Studio opens in a copy of the workflow) or output schema (`schema`). It joins the workflow's Inbox item, stays until a person applies or dismisses it, and is not made again then. At most one of each kind waits per node. The use case, API and MCP tool also record which prompt a `prompt` recommendation replaces, and list the nodes that still have it as its `uses` ([how to change them all](improvement.md#what-is-reviewed)). Also `tyrocraft recommendations propose`, `POST /api/recommendations/{workflow_id}` and the MCP tool [`propose_recommendation`](mcp.md#mcp-server).
- **Applied.** `mark_applied(status, workflow_id, id, responder)` records that the change was made. It hides the recommendation until the runs since then speak for it again on their own. The Studio records it when a copy with the recommended change is saved (for a prompt that several nodes use: when the last of them is changed, also by [changing them all at once](improvement.md#what-is-reviewed)), or with **Mark as applied**.
- **Decisions.** What people decide on recommendations, and on [proposed lessons and lesson changes](running-workflows.md#agent-memory), is kept in the store's `workflow_decisions` collection, also after the lesson is deleted or the recommendation returns. `decisions(store, workflow_id)` of `tyrocraft.core.decisions` lists them, newest first, with what it was `about` (`lesson`, `lesson_change`, `recommendation`), its `kind`, `source` (`rules`, `person`, `mcp` or `mcp:<name>`), `accepted` and `by`; `acceptance_rates` counts them by these. For an applied recommendation, `applied_effect(status, decision)` compares the node's first-pass and failure rate (all nodes', if the recommendation is about the whole workflow) in the up to 50 runs before and after; for `speed` also the median run time (`run_ms`) of the `timed_runs` among them: succeeded, without a wait for people and not resumed. Inputs may differ in size, so read it with the number of runs. Also `tyrocraft decisions`, `GET /api/decisions?workflow_id=&limit=`, the MCP tool `get_decisions` and the end of a workflow's analytics page.
- **Held back.** When people keep declining what a source suggests, the Inbox stops showing its suggestions of that kind for that workflow: once less than 10% of its last 10 decisions there were accepted (project settings `hold_back_below`, in percent, and `hold_back_decisions`). They are kept, and still listed on the workflow's analytics page, which says so beside the acceptance rate (`held_back` in `GET /api/decisions?workflow_id=`). This applies to proposed lessons, lesson changes and recommendations, those of the rules included, but never to what people suggest themselves. The source gets another chance, with its decisions counted afresh, 30 days after the last one, or at once with **Show again** (`tyrocraft show-again`, `POST /api/decisions/show-again`). In Python: `held_back(store, workflow_id)` and `show_again(store, workflow_id, (about, kind, source), by)` of `tyrocraft.core.decisions`.
- **Command line.** `tyrocraft analytics` (on the project of `--settings`/`--store`, as every command) prints every workflow's KPIs and recommendation count as JSON; with a `WORKFLOW_ID`, its KPIs, history and recommendations; with `--node NODE` too, the node's segments, top errors, trend and recommendations. `--last N` or `all` sets the runs of history, node analysis and recommendations (default 200). The numbers are the Studio API's: the overview counts each workflow's Inbox item, and the project's analytics settings apply (`--settings FILE`, default: the `studio.json` next to `--store`, as for the other commands). With `--server URL` the numbers come from a running Studio instead. The exit code is 1 when a workflow (or the node) degrades or has recommendations, for a cron job or CI step; an error prints `error: ...` and exits with the other commands' error codes:

```bash
tyrocraft analytics feedback_pipeline --store sqlite:///data/status.sqlite > analytics.json \
  || echo "feedback_pipeline needs attention"
```

### Thresholds

Every recommendation says in `evidence["needs"]` which thresholds it met, and the Studio shows it. The options are those of `recommendations` and of `WorkflowEngine(recommendations={...})`. For the Studio, its workers, the CLI and the MCP server they are [project settings](studio.md#project-settings), together under *Recommendations*:

| From | Rules | Option | Project setting | Default | Meaning |
|---|---|---|---|---|---|
| Comparisons | `model`, `capping`, `lessons`, `change`, `speed` | `delta` | `degradation_delta` | 10 points | Difference in first-pass or failure rate, or the share of the run time to gain; for `lessons`, [half of it](#harm-by-lessons) is enough; also of a [trend](#workflow-analytics) |
| | the same, `error` and `tool` | `min_executions` | `degradation_min_executions` | 10 | Executions on each side, or with the error; also of a trend |
| | `model`, `capping`, `lessons`, `change` | `certainty` | `recommendation_certainty` | 95% | How certain it must be that the difference isn't chance (two-proportion z-test), see [below](#chance); also of the [interval for lessons](#do-lessons-help) |
| Errors | `error`, `tool` | `error_share` | `recommendation_error_share` | 20% | Share of a node's executions that got the same error, from the validation of a model's answer or from a tool |
| People's decisions | `limit`, `category` | `limit_cases` | `recommendation_limit_cases` | 10 | Decisions between the old and the new limit, or on the category |
| | `limit`, `category`, `reason` | `limit_share` | `recommendation_limit_share` | 90% | Share of them that must be approvals; to name an [empty field](#reasons-for-rejection), share of the cases with it that were rejected for the reason |
| | `limit`, `category`, `reason` | `check_share` | `recommendation_check_share` | 20% | Share of the cases that nobody needs to decide any more which still goes to a person: not a threshold, but what the recommended change sets |
| | `limit` | `extra_check_share` | `recommendation_extra_check_share` | 0 | Share of the cases that a limit asks nobody about which goes to a person all the same; without it, no [stricter limits](#stricter-limits) are recommended |
| | `limit` | `extra_checks_per_week` | `recommendation_extra_checks_per_week` | 10 | The most of these extra questions in seven days, in all workflows of the store together |
| | `reason` | `reason_cases` | `recommendation_reason_cases` | 10 | Rejections for the same reason; for a list of reasons, all rejections |
| | `reason` | `reason_share` | `recommendation_reason_share` | 20% | Share of all decisions at the node that these must be |

Shares are fractions as options (`0.2`) and percentages as settings (`20`).

#### Chance

Two groups that are equally good rarely have the same rate, above all when they are small. `certainty` decides how much of a difference is put down to chance. The rules look again after every run, so chance gets many tries, and more false alarms get through than the percentage suggests (but for [`lessons`](#harm-by-lessons)). Simulated for a new version over its first 100 executions, against 100 of the version before, with the other thresholds at their defaults:

| `certainty` | False alarm, if both have a first-pass rate of 80% | Drop from 90% to 70%: typically noticed after | Drop from 90% to 80%: noticed at all |
|---|---|---|---|
| 0 (no test, Python only) | 41% | 10 executions | 85% |
| 95% (default) | 12% | 11 executions | 71% |
| 99% | 4% | 17 executions | 47% |

If too many recommendations turn out to be nothing, raise it.

#### Harm by lessons

Lessons from validation errors are used without asking anyone, so harm by them should be noticed soon, and the `lessons` rule differs from the others:

- **Which executions.** Those of the node's last 2,000 that have the model, system prompt, output schema, parameters and tools of its newest one, whatever the range of runs. They are compared within times of the same share of the [control group](running-workflows.md#agent-memory).
- **All looks together.** `certainty` holds for all looks at a node's first 500 executions together, not for each: early ones need far more evidence. All later looks add less than that again. For the failure rate it is stricter, so that a second rate adds hardly any false alarms.
- **Half of `delta`** is enough. If lessons lower a rate by exactly `delta`, half of the measurements show less.

Simulated with a look after every execution and the default thresholds, noticed within 500 / 2,000 executions. *Before* had 10% in the control group and tested each look on its own, over the last 200 runs:

| | False alarm at 80% | False alarm at 90% | Drop from 80% to 70% | Drop from 90% to 80% | Drop from 90% to 70% |
|---|---|---|---|---|---|
| Before | 16% / 57% | 2% / 12% | 65% / 99% | 59% / 99% | 96% / 100% |
| Now | 5% / 6% | 5% / 6% | 80% / 92% | 92% / 98% | 100% / 100% |
| Now, `control_share: 0.1` | 0% / 5% | 0% / 4% | 3% / 88% | 3% / 96% | 38% / 100% |

With a fixed `control_share` of 10%, 500 executions tell too little, and the rule waits for more. The simulation is `python -m tyrocraft.scripts.simulate_lessons`.

### Valid and good

The first-pass and failure rates say how often a model's answers were valid: they fit the output schema and passed its checks. They don't say whether the content was good. The same holds for the effect of lessons and for `applied_effect`. So read some answers before you follow a recommendation.

For `model`, people's decisions count as well, if you pass the `definition` and a human node shows people what the task node wrote:

- An answer counts as corrected if a person rejected it (an action with the ID `reject`, or an `outcome` other than `continue`) or edited a field of it that they were shown, under the same name. Editing something else, such as the workflow's input, doesn't count. An action of your own such as `revise` with the outcome `continue` isn't recognized as a rejection.
- A model isn't recommended if people corrected its answers more often than those of the model in use, by the [thresholds](#thresholds) of the other comparisons. So it takes enough decisions on both models. A `certainty` above 95% doesn't apply here: it would weaken the objection.
- If there are decisions on both models, the recommendation names both shares, also in `evidence["people"]` (`executions` and `corrected_rate` by model). A model is never recommended because of them.
- Decisions don't count if the human node shows the output of several nodes, if the task node ran more than once in the run (as in a loop), or if the human node has `suggest_changes: false` or approves tool calls. If you change which node a shown field comes from, give it another name: else decisions on the old one still count. Without such a human node, only the valid answers are compared.

The comparison isn't an experiment: the models may have had other inputs or another time, and a person may have rejected the request itself, such as an expense, not the answer.

### Speed

The `speed` rule compares the recorded durations with the workflow's structure, so it needs the definition: `recommendations(status, workflow_id, definition=workflow)`. The engine passes the one it ran, the Studio and the CLI the version that ran last, if one of the project's files has it.

The run time is that of the critical path: the chain of nodes with the largest sum of median durations (`DependencyGraph.get_critical_path(durations)`), or all nodes of a `sequential` workflow. The recommendation names each node's share of it, in `evidence["critical_path"]` too. There are four findings:

| Finding | Recommends |
|---|---|
| A `sequential` workflow has nodes that don't depend on each other | The strategy `dag`, unless a node reads an output that it doesn't depend on |
| A node on the critical path depends on a node whose output it doesn't seem to read | Only to check whether the dependency is needed: it may be there on purpose, e.g. to run last |
| A `for_each` loop runs its iterations one after another, and none reads an output of the one before | `max_parallel_iterations: 3` (see [Parallel iterations](../../tyrocraft/docs/workflow_definition_schema.md#parallel-iterations)); only to check it if the loop runs tools, functions or workflows, which may have side effects |
| A `sequential` group's members don't read each other's output | `group_execution: "parallel"`, unlike `sequential` also after a member failed; only to check it if members depend on each other or may have side effects |

- **Estimates are upper limits.** `max_parallel` and a model server that handles one request at a time leave less of the gain. `value` is the share of the run time to gain.
- **Inside nodes.** Loops and groups inside groups, branches and loop bodies count too, by their share of the time of the top-level node that runs them, over all its runs. So a branch that rarely runs promises little, and so does a member of a parallel group that isn't its longest. They need `min_executions` runs as well.
- **What is measured.** Top-level nodes, each with at least `min_executions` executions; otherwise there is no `speed` recommendation. Time spent waiting for people is left out, as are dry runs and nodes that a resumed run restored in part.
- **Side effects.** At the same time also means in another order. Check nodes that write or send something before you apply a change.

### Unreliable tools

If the calls of a [tool node](../../tyrocraft/docs/workflow_definition_schema.md#tool-node) often fail with the same kind of error, the `tool` rule says so and recommends what to change:

> 15 of 40 executions (37.5%) got an error from the tool. 12 of them failed in the end, 3 went on, for example after a retry or with a fallback.

It needs no model, and like `speed` the `definition`. Tools that a model calls in a task node don't count: the model sees the error and can react.

| Error | Meaning |
|---|---|
| `timeout` | The call reached the `timeout_seconds` of its [server](mcp.md) |
| `connection` | The server couldn't be reached, or the connection was lost |
| `tool_error` | The tool answered with an error |
| `step_timeout` | The call succeeded, but took longer than the node's `timeout`, or the workflow's limit for each node |
| `invalid_output` | The result doesn't match the node's `output_schema` |

- **Enough evidence.** At least `min_executions` executions got the same kind of error, `error_share` of all ([thresholds](#thresholds)), also those where a retry then succeeded. Calls that a person rejected don't count, nor do those of another tool that an earlier version called. Records of version 0.1.1 and before have timeouts as `tool_error`.
- **When it fails in the end.** If that is as frequent, and neither the node nor one around it does something else than fail, you choose: [ask a person](human-in-the-loop.md#when-a-node-fails) (the run then waits, also a scheduled one), go on without the result, or retry, if nothing does yet. Going on is only offered if no other node needs the result, or that of a node around it, without a `default` or `optional`, and if it isn't marked as the workflow's output. A `fallback` node is a choice too, but yours to add ([error handling](../../tyrocraft/docs/workflow_definition_schema.md#error-handling)).
- **Side effects.** After a timeout, a lost connection, or a result that came too late or is invalid, the call may have gone through all the same, and a retry does it twice. So a retry is only recommended if the tool is known to change nothing: by `"side_effects": false` in [`mcp.json`](mcp.md#mcp-tools), or because its server marks it as read-only (`readOnlyHint`). If calls with side effects are retried without a person who approves each, the recommendation is to stop that. What the node does then stays, such as a `fallback`; if it only fails, a person is asked instead.
- **Retries further out.** A call that succeeded isn't repeated because another step failed: a retry [keeps what worked](../../tyrocraft/docs/workflow_definition_schema.md#error-handling). Only the iterations of an `until_success` loop run all their steps again; the rule doesn't look for that.
- **Time limits.** The server's limit is for all workflows, so there is only a hint: how often it was reached, and how long 95% of the successful calls took, which shows whether a longer one may help. A node's own `timeout` can be raised with a button, to one and a half times the longest successful call, at most to the workflow's `max_node_execution_time_seconds`. If that is the limit, there is only a hint too.

### Decision limits

A [conditional node](../../tyrocraft/docs/workflow_definition_schema.md#conditional-node) such as `reimbursement.output.results.0.value > 100` sends the cases over its limit to a [human node](human-in-the-loop.md). If people nearly always approve up to some higher value, the `limit` rule recommends that value as the new limit:

> 38 of 38 cases (decided by 3 people from 2026-10-01 to 2026-12-20, UTC) between 100 and 150 got the answer “Approve” at approve.

It counts decisions, so it needs no model, and like `speed` it needs the `definition`. The escalations must be in the status logger's store.

- **Enough evidence.** At least `limit_cases` decisions between the two limits, `limit_share` of them approvals ([thresholds](#thresholds)). This must also hold for the last `limit_cases` decisions up to each value on the way (decisions on the same value count by their share of approvals), so that a cluster of rejections ends the range, and half of `limit_cases` must lie in the outer half of the range, so that a single high value doesn't stretch it.
- **Which conditions.** Those that compare one value with a number (`>`, `>=`, `<`, `<=`) and have exactly one human node as a branch, whose `input_mapping` shows people that value or an object it is in.
- **Which decisions.** Of the last 200 at the human node (`last`), those that this condition asked for: if other nodes ask at the same human node, they share the 200. Several approvals of the same value in one run, as in a loop, count once, but every exception counts, except for one repeated by a retry. Decisions by timeout don't count. An approval is the node's **first** action, if its outcome is `continue`: the one a dry run takes too. So put the approval first. Every other action is an exception, and so is an approval with an edit or a note, since the run would miss it. Decisions under earlier versions of the workflow count too.
- **Values.** The recommendation names the old and the new limit, which may be the value of a case, and how many people decided when. Exceptions are only links to their requests (`evidence["exceptions"]`), without values or names.
- **Switching it off or on.** `human_config.suggest_changes: false` leaves a human node out, here, for [categories](#categories) and for [reasons](#reasons-for-rejection). One that [approves tool calls](human-in-the-loop.md#approving-a-decision-and-its-calls-at-once) (`approves`) is left out unless it is `true`.
- **Random checks.** With the new limit, the recommendation sets the conditional's [`control`](../../tyrocraft/docs/workflow_definition_schema.md#conditional-node): the old condition and `check_share`. That share of the cases between the two limits still goes to a person, marked as a check (`control` of the escalation). If at least 2 checks, and more than `limit_share` allows, aren't approved, the rule recommends to set the limit back, and recommends none again that exempts too many of these checks while they are among the last decisions.
- **The answer stays.** If a person answered a check and a group around it is retried, or someone resumes the run, the answer counts. Only if an `until_success` loop around it starts over, the same person is asked again, instead of a new draw.
- **Not past a check.** A human node that [rejects cases itself](human-in-the-loop.md#rejecting-without-asking) gets no new limit: beyond it, these cases would pass. Nor does one whose condition sends the other cases to a person too.

#### Stricter limits

Nobody is asked about the cases that a limit lets pass, so nobody notices if people wouldn't approve them. With `extra_check_share`, off by default, runs send a few of them to the human node all the same, picked at random:

> 15 cases (decided by 3 people from 2026-10-01 to 2026-12-20, UTC) that nobody would have been asked about were picked at random to check the limit. At approve, people didn't simply approve 4 of the 4 beyond 70, and 0 of the other 11. With the new limit, a person decides about every such case beyond 70.

- **What changes for people.** They get questions that they didn't get before, marked as random checks. The run waits for the answer, and a rejection stops it, as for any other question. If the human node has a timeout, its `on_timeout` action applies, so one that rejects stops a run that would have passed. There are none in a dry run.
- **How many.** `extra_checks_per_week` is the most in seven days, in all workflows of the store together; when it is reached, cases pass as before. Only a case that was asked before, and is asked again since an `until_success` loop around it starts over, goes beyond it. A case whose input lacks a field that the human node shows passes as before. The Studio's settings and `tyrocraft extra-checks` estimate how many cases there are to pick from, by the last 30 days (the last 7 at least). If a changed limit has random checks already, the estimate is too high.
- **Which limits.** Those of the [conditions above](#decision-limits) whose human node takes part. `suggest_changes: false` leaves a node out here too. The cases between an old and a new limit keep the share of their `control`.
- **Enough evidence.** At least `limit_cases` random checks, at least 2 of them and more than `limit_share` allows not approved, and a value from which on people stop approving: beyond it, most checks aren't approved, and within it `limit_share` are, of at least half of `limit_cases`. The recommendation is a round value between the last approved and the first other case, if there is one. It looks for the checks among the last 2,000 decisions at the human node (10 times `last`), and other decisions there on the same values count too: if people mostly approved the newest of them, old checks don't speak for a stricter limit any more. The value is where people stop now, by the newest checks and what was decided since; older decisions only make it more precise. After people changed their mind, enough new checks have to outweigh the older ones first: about as many as there were, so a few chance rejections don't pass for a change.
- **Between two limits.** If people approve only up to 130 after a limit was raised from 100 to 150, the recommendation is 130. Without a clear value, or without `extra_check_share`, it is the old limit.
- **One at a time.** While a stricter limit is recommended, no looser one is, unless someone dismisses it.

### Categories

A [switch node](../../tyrocraft/docs/workflow_definition_schema.md#switch-node) sends some of its cases to a [human node](human-in-the-loop.md). If people nearly always approve one category, the `category` rule recommends to stop asking about it:

> The answer “Approve” was given at approve in 38 of 38 cases (decided by 3 people from 2026-10-01 to 2026-12-20, UTC) with “travel”.

Which decisions count, what an approval is, and switching it off or on are as for [limits](#decision-limits). Each category is counted on its own: at least `limit_cases` decisions, `limit_share` of them approvals. The human node's `input_mapping` has to show people the value of `switch_field`, or an object it is in; the `default` of that input doesn't count.

- **Where the cases go.** To another route of the switch without a human node, also in a node inside it. A route that runs another workflow is offered too, although that one may ask a person itself. If there are several, the Studio lets you choose: the `action` then has `options`, each with a `label` and its `changes`. For a switch without a `default`, one of them is to run no step. If every route asks a person, there is no button.
- **Names.** A category can be a real name, such as a customer. The recommendation only names one that the workflow itself has: in the switch's `cases`, or as an allowed value (`enum`, `const`) of an inline schema. If others are nearly always approved, a hint says how many, with a link to the latest request of up to 10 of them (`evidence["examples"]`), and you can add them to the `cases`.
- **Random checks.** The recommendation sets the switch's [`control`](../../tyrocraft/docs/workflow_definition_schema.md#switch-node): `check_share` of the category still goes to the person. If at least 2 of these checks, and more than `limit_share` allows, aren't approved, the rule recommends to ask again. There is no button if nothing else leads to the route that the category takes now: without this case it would run every time. It doesn't recommend the same change again while they are among the last decisions.
- **Not past a check.** As for limits, nothing is recommended for a human node that [rejects cases itself](human-in-the-loop.md#rejecting-without-asking).

### Reasons for rejection

If people often reject at a [human node](human-in-the-loop.md) for the same reason, the `reason` rule recommends to check it before a person is asked:

> 12 of 40 decisions at approve (30%) were rejections for “Receipt is missing” (by 3 people from 2026-10-01 to 2026-12-20, UTC). In all of them the field request.receipt was empty, and in none of the other 28.

It needs no model, and like `limit` the `definition` and the last 200 decisions at the node (`last`).

- **What is a rejection.** An action with the outcome `fail` or the ID `reject`. Decisions by timeout don't count.
- **What is its reason.** The `reason` in the response, else its `note`: the [list of reasons](human-in-the-loop.md#reasons-for-a-rejection) or a text field of the action's `response_schema`. Typed reasons are the same whatever their case and spaces, but nothing else is compared, so a list finds far more. The recommendation quotes the reason (up to 100 characters), also a typed one, so names that people typed can appear if they are in enough rejections. *Other* counts as the note typed with it.
- **Empty fields.** Of what people were shown, the field that was empty in at least `reason_cases` of these cases, while as many others had it filled in, and hardly any had it empty (`limit_share`). The recommendation has its name (`evidence["empty_field"]`), never a value, and only one that the workflow itself has, in an `input_mapping` or an inline schema: a key of the data can be a person's name. What [counts as empty](human-in-the-loop.md#rejecting-without-asking) is the same as for the check, but schemas in files aren't read here. Decisions under versions that didn't have the field yet are left out.
- **The check.** With an empty field, the recommendation's button lets the node [reject such cases itself](human-in-the-loop.md#rejecting-without-asking), with the same action and reason as people did, but for `check_share` of them. A note typed with a listed reason isn't taken over. Without a clear field, if several fields were empty in these cases, or if the action's form needs more than the reason, the check is yours to add, for example as a [conditional node](../../tyrocraft/docs/workflow_definition_schema.md#conditional-node).
- **Asking again.** If at least 2 of these random checks, and more than `limit_share` allows, aren't rejected, the rule recommends to always ask again. It doesn't recommend the same check again while they are among the last decisions.
- **A list of reasons.** If people often reject and the action's form has no field with choices, the rule recommends one, and its button adds it: the frequent typed reasons, then general ones to replace with your own.

# How Workflows Learn

Workflows learn from their own runs and from the people who work with them, and people decide what changes. This page shows how the parts fit together, where you can step in, and how to start.

> **Experimental.** Agent memory, recommendations and scheduled improvement may change in any version ([levels](public-api.md#stable-and-experimental)).

```mermaid
flowchart LR
    run["<b>1. Collect</b><br/>errors, rates, times,<br/>people's decisions"]
    suggest["<b>2. Suggest</b><br/>lessons, models, prompts,<br/>limits, speed"]
    decide["<b>3. Decide</b><br/>a person in the Inbox"]
    check["<b>4. Check</b><br/>control group,<br/>before and after"]
    run --> suggest --> decide --> check --> run
    run -. "lessons from validation errors" .-> check
```

1. **Collect.** Every run records which answers were invalid and why, how long each step took and what people approved, edited or rejected.
2. **Suggest.** From these records come [suggestions](glossary.md): a lesson for a step, another model, a better prompt, a new limit, or steps that could run at the same time.
3. **Decide.** A person accepts or declines each one. Declined ones don't come back unless the evidence changes, and what people keep declining is [held back](analytics.md#recommendations).
4. **Check.** Some runs go without lessons on purpose, some cases still go to a person, and the numbers before and after a change are compared.

## What changes by itself, and what doesn't

| What | Used without asking? | Because |
|---|---|---|
| Lesson from a validation error, such as ``` `answer` must be one of: "yes", "no" ``` | Yes | It repeats a rule of your output schema and quotes no data |
| Lesson from a person's reason or edit | No, a person approves it | It may hold business data, or only be true for one case |
| Rewording, merging or deleting a lesson | No, a person accepts it | It changes what a step is told |
| Another model, prompt, schema, limit or order of steps | No, a person applies it | It changes the workflow |

A lesson from an error goes away by itself once the mistake stays away. To do without such lessons, [switch memory off](running-workflows.md#agent-memory) for a step or a workflow.

## An example

A workflow asks a person about every expense over 100.

1. After some weeks, people have approved nearly all expenses up to 150. The Inbox recommends 150 as the new limit and shows the decisions behind it.
2. Someone opens the copy with the new limit, and saves it.
3. From now on nobody is asked about 120, except for a random share of these cases.
4. If people often reject these, the next recommendation is to go back.

This works [without a model](running-workflows.md#without-a-model) too.

## What it learns from

| From | It learns | More |
|---|---|---|
| Validation errors | Lessons for the step that made the mistake | [Agent memory](running-workflows.md#agent-memory) |
| People's reasons, notes and edits | Proposed lessons, if the workflow opts in | [Agent memory](running-workflows.md#agent-memory) |
| Repeated errors, models and versions compared | Which prompt, schema or model to change | [Recommendations](analytics.md#recommendations) |
| Durations | What could run at the same time | [Speed](analytics.md#speed) |
| Failing tools | What to do when a tool fails | [Unreliable tools](analytics.md#unreliable-tools) |
| People's approvals and rejections | When nobody needs to be asked, and when somebody does | [Limits](analytics.md#decision-limits), [categories](analytics.md#categories), [reasons](analytics.md#reasons-for-rejection) |
| All of it, reviewed by a model once a week | Better lessons, prompts and output schemas | [Scheduled improvement](improvement.md) |

## How it knows whether it helped

- **Lessons**: a random share of the executions runs without them, the [control group](running-workflows.md#agent-memory). [Do lessons help?](analytics.md#do-lessons-help) gives one answer from both groups, for a step and for the workflow, and says when it is too early to tell. If the step does better without, the recommendation is to switch them off.
- **On test cases**: an [evaluation](evaluation.md) compares runs with and without lessons, correct answers included, for a model of your choice.
- **Models and prompts** are compared under otherwise equal settings, versions as a whole. A difference has to be [more than chance](analytics.md#chance).
- **Applied recommendations** show the numbers [before and after](analytics.md#recommendations).
- **Limits and categories** keep sending a share of the cases to a person.

These numbers mostly say whether answers were [valid, not whether they were good](analytics.md#valid-and-good). That is for people to judge.

## Your project's evidence

`tyrocraft learning report` answers from your real runs whether learning works for you, as Markdown to share or with `--json`:

| Question | From | Mind |
|---|---|---|
| Do lessons help? | The [control group](analytics.md#do-lessons-help), over all workflows | Valid isn't correct |
| Do improvements help? | First answers before and after each [applied recommendation](analytics.md#recommendations) | Weaker evidence: other things may have changed too |
| Do people agree? | The decision log, by who suggested | The scheduled improvement counts as such under its own name, `improvement` |
| How long has it been in use? | Calendar weeks with real runs with memory | Dry runs and the framework's own workflows don't count |

It also says which goals are met: at least 8 weeks of use, and at least 50% of the scheduled improvement's suggestions accepted over at least 20 decisions. What a project can't tell is marked "–".

The report has no names, prompts, lessons or data. `--names` adds the answers for each workflow, with its ID. It only knows what is still in the store. Also `GET /api/analytics/learning?names=` and `client.learning_report()`.

## How to start

**In the Studio, on the command line and through the MCP server** it is on: run your workflows, then look at the [Inbox and the Analytics page](../../tyrocraft/studio/static/guide/track-quality.md). The weekly review also needs a model and a running Studio.

**In Python** you choose the parts. They share one store:

```python
from tyrocraft.core import EscalationStore, NodeMemory, WorkflowEngine, WorkflowStatusLogger, open_store
from tyrocraft.core.recommendations import recommendation_item

store = open_store("./data/project.sqlite")
status = WorkflowStatusLogger(store=store)
engine = WorkflowEngine(
    llm_client=llm_client,
    status_logger=status,                # collects the runs
    memory=NodeMemory(store=store),      # lessons
    escalations=EscalationStore(store),  # people's decisions
    recommendations=True,                # refreshed after each run
)
engine.execute(workflow, workflow_input)

item = recommendation_item(status, workflow["workflow_id"])  # None while there is nothing
for found in item.recommendations if item else []:
    print(found.title, "-", found.detail)
```

Two parts are off until you ask for them:

- **Lessons from people**: `"global_config": {"memory": {"learn_from_people": true}}` in the workflow.
- **Stricter limits**: a [project setting](analytics.md#stricter-limits) that sends a few more cases to a person.

Most comparisons need at least 10 executions on each side, so a new workflow has no recommendations yet. All [thresholds](analytics.md#thresholds) can be set.

## Your data

Everything stays in your [store](stores.md). Lessons from errors never quote values; lessons from people may hold business data. The weekly review sends prompts, error rules and lessons to the project's model, also the lessons from people. Apart from that, it sends no inputs or outputs of runs. Use [one store per project](stores.md#choosing-a-store), or projects with the same workflow ID share their lessons.

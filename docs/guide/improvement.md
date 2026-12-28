# Scheduled Improvement

> **Experimental.** Scheduled improvement may change in any version ([levels](public-api.md#stable-and-experimental)).

The framework reviews your workflows on a schedule and suggests better lessons, prompts and output schemas, which people decide on. It is one part of [how workflows learn](learning.md). This page covers what is reviewed, how to change or switch it off, and the workflows and tools behind it.

It needs nothing to set up: the [Workflow Studio](studio.md) ships the schedules, and the reviews run with the project's model. Nothing changes by itself. Every suggestion waits in the Studio's Inbox.

## What is reviewed

A workflow takes part if its task nodes ran with [agent memory](running-workflows.md#agent-memory) in the version it ran last, and a file of that version is listed in the project. It is reviewed when there is something new since its last review:

- validation errors in at least 3 executions of a node with its latest prompt,
- a proposed lesson that waits for a person, without a lesson change yet,
- or a new lesson for a node that has others, as they may say the same.

A **shared node** is reviewed on its own, with all its uses: one with the same system prompt and output schema in two or more workflows. It is left out of the reviews of its workflows. The model sees how each use does, so it can recommend a better prompt for all of them, or propose a lesson that helps one use for the others. Lessons still belong to one workflow: nothing is shared before a person approves it.

**Related nodes** have the same system prompt but another output schema, such as one extra field. They are reviewed separately, but the model sees them beside the node under review and can propose lessons from one for the other. A lesson about a field is only meant for nodes that have the field.

**Changing a prompt that several nodes use.** The recommendation lists every node that still has the old prompt, in the newest version of each of your workflows, with a link to it: also related nodes and workflows that are not reviewed. With the project's assets [in the store](project-assets.md), tick the nodes to change, choose a name for the prompt and click **Use in the ticked nodes** (also `tyrocraft recommendations apply` and `POST /api/recommendations/{workflow_id}/apply`). It saves the prompt and makes the nodes refer to it: a new revision, with the next version, of each workflow that did not yet, under the same name, so schedules use it too. If the nodes already share a prompt, only the prompt gets a new revision. Later changes are then one edit. Nodes with another output schema are not ticked at first: check that the prompt fits them. Everything is checked before anything is saved. It asks before it changes an existing prompt, naming the workflows that refer to it, and refuses the names of the package's prompts and workflows whose version a [workflow node](../../tyrocraft/docs/workflow_definition_schema.md#workflow-node) pins. With assets in files, edit the prompt file the nodes share, or else save the new prompt as a prompt file and use it in each node listed. Nodes you changed drop off the list. The recommendation stays until a save in the Studio changes the last of them, or until you choose **Mark as applied**, for example after editing files by hand. **Try this prompt** changes only the one workflow, with the prompt inline. Lessons learned from errors belong to the prompt they were learned with, so they no longer apply to a changed one; approved lessons from people or reviews do. Moving the same text to a file changes nothing for them.

The workflows (or shared nodes) whose nodes gave the fewest valid first answers come first. A run without anything to review makes no LLM request.

The model gets the node's system prompt and output schema, its rates with and without lessons, the fields and rules of its errors, its lessons, and what people decided before. It gets no input or output of a run, and no rejected value. Proposed lessons from people are included as they are, so they may hold business data.

## What is suggested

Each is a [suggestion](glossary.md) of one kind:

| Suggestion | Where it waits |
|---|---|
| Lesson change: merge, reword or delete a lesson; approve or reject a proposed one | *Lessons to review* in the Inbox |
| Proposed lesson: a new one | *Lessons to review* in the Inbox |
| Recommendation: a changed system prompt or output schema | The workflow's [recommendations](analytics.md#recommendations) |

What people decided is kept in the [decision log](analytics.md#recommendations), from the source `mcp:improvement`. The next review reads it, so that it doesn't suggest what was declined, and the acceptance rates show whether the suggestions are any good. Kinds of suggestions that people keep declining in a workflow are [held back](analytics.md#recommendations) from the Inbox.

## Changing or switching it off

- **When and how much.** The *Schedules* page lists *Improve workflows*, Mondays at 10:07 local time, and *Improve shared nodes*, Tuesdays at 10:07. Change their time, their input (`max_targets`, default 20 per run; `max_suggestions`, default 3 per target), switch them off or delete them. A deleted one does not come back. Each covers its own part: without *Improve shared nodes*, nodes that several workflows use are not reviewed.
- **One workflow.** `"global_config": {"memory": {"improve": false}}` leaves a workflow out (the *Memory* card on the Create page). So does switching its memory off.
- **Missed and waiting runs.** Unlike other schedules, these catch up: if the Studio was not running when one came due, it runs once at the next start. Without a model, or with the [MCP server](mcp.md#mcp-server) switched off, they wait, say so on the *Schedules* page, and start once they can.

## How it works

Three prebuilt workflows use the framework's own [MCP server](mcp.md#mcp-server), like any other MCP client would:

- `prebuilt:improve_workflows.json` and `prebuilt:improve_nodes.json` list the targets (`get_improvement_targets`, with the scope `workflows` or `nodes`) and run a review of each. A review that fails doesn't stop the others, but the run fails at the end, and its target is tried again the next time.
- `prebuilt:improve_target.json` reviews one target: it loads the evidence (`get_improvement_evidence`), asks the model once, sends each suggestion (`propose_lesson_change`, `propose_lesson`, `propose_recommendation`) and records the review (`record_improvement_review`). A suggestion that is refused, such as one for a lesson that already has one waiting, is skipped.

Only the `analyse` node uses a model; the others are [tool nodes](../../tyrocraft/docs/workflow_definition_schema.md#tool-node), so the model needs no tool calling. They have agent memory of their own, but are never reviewed themselves.

An AI assistant connected to the MCP server can do the same with these tools. `tyrocraft improvement targets`, `evidence` and `review` and `/api/improvement/targets` give the same data. In Python, `tyrocraft.application.improvement` has the use cases and `tyrocraft.application.improvement_targets` what counts as a reason for a review.

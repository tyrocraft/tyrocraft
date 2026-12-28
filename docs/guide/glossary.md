# Glossary

What the framework calls the improvements that it, a person or an AI assistant thinks of, and that a person decides on.

| Term | Meaning | What people do | More |
|---|---|---|---|
| **Suggestion** | Any improvement that waits for a person's decision: one of the three below | decide on it in the Studio's Inbox | [Decisions](analytics.md#recommendations) |
| **Recommendation** | A suggestion to change a workflow, such as a model, a prompt or a limit. From the rules that read the recorded runs, or proposed | apply or dismiss it | [Recommendations](analytics.md#recommendations) |
| **Proposed lesson** | A suggestion to add a lesson: something a step is told in later runs | approve or reject it | [Agent memory](running-workflows.md#agent-memory) |
| **Lesson change** | A suggestion to reword, merge or delete a lesson, or to approve or reject a proposed one | accept or decline it | [Agent memory](running-workflows.md#agent-memory) |

To **propose** is to hand in one of the three, as a person or through the [MCP server](mcp.md#mcp-server). Nothing changes until a person decides. The decision log calls the kinds `recommendation`, `lesson` and `lesson_change`, and whatever people did with one, it was `accepted` or not.

Names that sound alike but mean something else:

- `suggested_model` is the model that a workflow [prefers for a step](../../tyrocraft/docs/workflow_definition_schema.md). Nobody has to decide on it.
- `method_recommender`, `model_recommender` and `workflow_recommender` are steps of the [workflow builder](building-workflows.md). They choose for the workflow being built.

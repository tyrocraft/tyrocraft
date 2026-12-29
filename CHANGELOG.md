# Changelog

What changes for users, newest first. Versions follow [semantic versioning](https://semver.org): before 1.0, a minor version may break what is [stable](docs/guide/public-api.md#stable-and-experimental), with an entry here.

## Unreleased

- **Users, roles and tokens** (experimental): `tyrocraft users` and `tyrocraft tokens` [manage who may do what](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/access.md).
- **Runs have the rights of whoever starts them**, once they log in with a token: their calls to the Studio's own MCP server [are limited by that person's role](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/access.md#runs).
- **Encrypted stores** (experimental): [`sqlcipher:///path`](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/stores.md#encrypted-stores) keeps a project's data in an encrypted SQLite file. `tyrocraft store backup` copies a SQLite store, encrypted or not, while it is in use.
- **Changed: a command that only reads refuses a missing `--store`**, such as a mistyped one, with exit code 2. Before, it created an empty store there and said that there was nothing. This also goes for the store that `assets export` and `store copy` read. **Scripts that read a store before anything was written to it now get an error.** Commands that write, the Studio, `worker` and `mcp` still create a new store, and a project's own store may still be missing before its first run.
- **Fixed:** `assets import --dry-run` created the store if it was missing.

## 0.2.0 (2026-12-29)

- **Learning without a model** (experimental): when a condition asks a person and they nearly always approve, the recommendations [suggest a new limit](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#decision-limits). They also suggest to stop asking about [a category](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#categories) that people nearly always approve. After the change, a random share of the cases still goes to a person. When people often reject for the same reason, they [suggest to check it first](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#reasons-for-rejection). If a field was empty in these cases, a button lets the step [reject them without asking](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/human-in-the-loop.md#rejecting-without-asking), but for a random share.
- **Stricter limits** (experimental), off by default: a [project setting](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#stricter-limits) sends a few of the cases that a condition's limit asks nobody about to a person. If people often don't approve them, the recommendations suggest a stricter limit. The setting page estimates how many more questions there will be, and a second setting limits them.
- **Unreliable tools** (experimental): when a tool step often fails with the same kind of error, such as a timeout, the recommendations [suggest what to do then](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#unreliable-tools), for example to ask a person. They warn of retries that may repeat a call with side effects.
- **Tool calls that time out** have the `error_type` `timeout` in the records, no longer `tool_error`. The Studio's settings show how long a call to each server may take.
- **Fewer false alarms** (experimental): recommendations about another model, a change or the token budget now need a difference that is more than chance. Small real differences take more runs to show up. The new setting `recommendation_certainty` (default 95%) decides [how certain](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#chance) it must be.
- **Valid isn't good** (experimental): a recommendation to switch the model now says that it compares [valid answers, not good ones](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#valid-and-good). A model whose answers people reject or edit clearly more often is no longer recommended.
- **A guide to learning**: [how workflows learn](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/learning.md), what changes only when a person agrees, and how to start.
- **Reasons for a rejection.** In workflows from the builder, a person who rejects chooses the reason from a list. It is required: an answer through the API or the command line needs it too.
- **Thresholds of recommendations** are project settings, together in the Studio's settings, and each recommendation says which it met: [all thresholds](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/analytics.md#thresholds).
- **Changed, please check your workflows: a retry keeps what worked.** If a sequential group, a loop, a branch or a workflow that runs as a step is retried, it goes on at the step that failed. Before, it ran all its steps again, so a booking could be made twice because the mail after it failed. **If you relied on that**, for example so that a model writes a new draft when the check after it fails, the retry now checks the same draft again: put such steps into an [`until_success` loop](https://github.com/tyrocraft/tyrocraft/blob/main/tyrocraft/docs/workflow_definition_schema.md#error-handling), which runs all of them in each iteration. Such a loop now also starts over when a failed run is resumed.
- **Changed: one word for each kind of suggestion** (experimental features, without a transition), as the [glossary](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/glossary.md) defines them. If you use the old names, change them:
  - Command line: `lessons suggest` is `lessons propose-change`, `recommendations accept` is `recommendations mark-applied`.
  - MCP server: the tool `suggest_lesson_change` is `propose_lesson_change`. Change it also in your own copy of `improve_target.json`.
  - API: `/api/lessons/{id}/suggestions` is `/api/lessons/{id}/changes`, `/api/recommendations/{id}/accept` is `.../mark-applied`. A lesson's `suggestion` is `proposed_change`, with `change_id` and `proposed_at`. In the evidence for an improvement, `suggestion_waits` is `change_waits`: change it also in your own copy of the prompt `improvement_analyst/system.md`. Decisions are about a `lesson_change`, no longer a `suggestion`.
  - Python: `NodeMemory.suggest` is `propose_change`, `NodeMemory.review_suggestion` is `review_change`, `accept_recommendation` is `mark_applied`.
  - Stores are upgraded when this version first opens them: lessons, changes that wait for a person and earlier decisions stay. **Version 0.1.1 can't open a store after that**, so [back it up](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/deployment.md#backup-upgrade-and-going-back) before you update, and stop the Studio and all workers. An old store that can only be read is refused: open a copy.
- **Changed: new stores are SQLite**, whatever their name, unless it ends in `.json`: that asks for TinyDB. Before, a new store with another name, such as `status.db`, was a TinyDB file, which a second process can destroy, for example a command while the Studio is open. Existing stores open as what they are, and [can be copied](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/stores.md#moving-to-another-store) to SQLite. The Studio and the command line now also create a store whose name has another ending, or none, so check the path if a project looks empty.
- **For code that extends the engine:** `NodeExecutor.set_retry_callback` and `CheckpointStore.new_attempt` are gone. If a run failed in a retry before the update, resuming it goes on from that retry, not from the attempt that got furthest. If it failed in a fallback, the steps that had finished there run again.
- **Fixed:** a run waited forever if a timeout took an action whose form has required fields.
- **Fixed:** a child workflow that failed before its first node, for example because of an invalid input, called the `on_error` hook of the workflow that runs it.

## 0.1.1 (2026-12-27)

- **Verifiable packages.** The files on PyPI have attestations: they show that this repository's release workflow built them.
- **Vulnerabilities** can be reported in private: see the [security policy](https://github.com/tyrocraft/tyrocraft/blob/main/SECURITY.md).

## 0.1.0 (2026-12-27)

The first public release. Tyrocraft is in beta: [what is stable and what is experimental](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/public-api.md#stable-and-experimental).

- **Workflows of AI, tools and people.** Steps call a language model, a tool or a function, ask a person, or branch, loop and group. Inputs and outputs are checked against JSON schemas, and a model's invalid answers are corrected in retries. Workflows also run [without a model](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/running-workflows.md#without-a-model).
- **Learning under your control** (experimental). With [agent memory](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/running-workflows.md#agent-memory), steps that call a model learn from their validation errors, and from people once a person has approved the lesson. A [weekly review](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/improvement.md) suggests better lessons, prompts and output schemas. Steps without a model don't learn yet.
- **People decide.** A run [waits for a person](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/human-in-the-loop.md) to approve, edit or reject, and goes on afterwards. Tools with side effects ask first.
- **Workflow Studio**, a [local web view](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/studio.md) to build, run, schedule and follow workflows, answer requests and see how well they do.
- **Command line and MCP.** Every operation is also a [command](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/cli.md). Workflows call tools of [MCP servers](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/mcp.md), and MCP clients can build and run workflows.
- **Your own models**: vLLM, SGLang, LM Studio, TGI and other servers with an OpenAI-compatible API.

Needs Python 3.11 to 3.14 on Linux or macOS. The Studio has no login: see [running it as a service](https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/deployment.md) before you let others reach it.

# Development

How to set up a development environment, run the checks, add a component and keep the documentation current.

## Setup and checks

```bash
uv pip install -e ".[dev]"

pytest                                   # tests (with coverage; pyproject.toml adds -v)
pytest -q --no-cov tyrocraft/tests/test_schema_loader.py   # one file, quieter
ruff check . && ruff format --check .    # lint and formatting (line length 100)
mypy tyrocraft                     # strict type checking (targets Python 3.11)
python -m tyrocraft.scripts.generate_docs --check   # generated docs current, links valid
```

CI runs in two parts:

- **For every pull request and every commit on `main`** ([`ci.yml`](../.github/workflows/ci.yml)): lint, types and documentation; the tests on Python 3.11 and 3.14; their coverage; the tests marked `browser` in a real browser; generated requests to the API (`scripts/fuzz_api.sh`: no answer may be a 500); the built package in a clean environment. A change of documentation only skips the tests. The job *All checks* sums them up: it is the one check that [branch protection](#the-repositorys-settings) requires.
  - The tests on 3.11 run in two parts, the *interfaces* (Studio, API, MCP server, command line, clients) and the *engine* (every other file). A job of its own combines their coverage and fails below `fail_under` in `pyproject.toml`.
  - *Known vulnerabilities* checks the dependencies in `uv.lock` with `pip-audit` (`scripts/check_vulnerabilities.sh`), also every night. It isn't one of *All checks*: one that became known today must not stop other changes. Usually `uv lock --upgrade-package <name>` fixes it.
  - GitHub scans the code itself with CodeQL.
- **Every night** ([`nightly.yml`](../.github/workflows/nightly.yml)): what is too slow or too fickle for that: all Python versions, macOS, the lowest and the newest dependencies that `pyproject.toml` allows, and known vulnerabilities. Dependabot proposes newer versions of the packages and actions weekly.

A test in a browser takes `@needs_browser` from `tyrocraft/tests/helpers.py`, the place for helpers that several test files share. It is skipped where Node.js, Playwright or Chromium is missing, except with `REQUIRE_BROWSER=1`, as in CI.

`scripts/ci_local.sh` runs the same checks in an isolated Python 3.11 `.venv` and writes a Markdown summary to `.ci_local.md`, with a remark for everything that makes its result differ from CI's (uncommitted changes, another Python, skipped tests). It also runs `scripts/check_codeql.sh`, so that alerts show up before the pull request. That downloads CodeQL (0.7 GB, 1.4 GB unpacked) to `~/.cache/tyrocraft` on first use; where that isn't possible, the summary says so. Raise the version in the script now and then: GitHub always scans with the newest.

`uv.lock` pins the dependencies for development and CI, so that a new release elsewhere can't break a pull request; users of the package get the ranges of `pyproject.toml`. Run `uv lock` after changing those, and `uv lock --upgrade` for newer versions.

Bulk-formatting commits are listed in `.git-blame-ignore-revs`; run `git config blame.ignoreRevsFile .git-blame-ignore-revs` to skip them in `git blame`.

## Writing code

- **Blocking and async versions side by side.** The engine is async; the blocking API (`execute`, `wait`, `call`) stays for library users. Write logic that both need once, as a step function of [`core/effects.py`](../tyrocraft/core/effects.py). It must not catch `BaseException`, or a cancellation gets lost.
- **No blocking calls in `async def`.** Ruff's `ASYNC` rules don't see store or file access inside our own functions: run those with `asyncio.to_thread`, and code that users provide with `effects.in_thread`.
- **Stores.** Users have their own `NoSQLEngine`s: give it no new abstract methods or arguments. Add a method with a default built on `find`, and override it in `SQLiteEngine` where SQL is faster. After a change to queries or indexes, measure all frequent queries, not only the one to fix.
- **Models.** Responses are validated, so a field typed too narrowly turns a correct answer into a 500: use `Optional[...] = None` for what may be missing and `Number` for what may be whole.
- **Dependencies.** Declare every package the code imports in `pyproject.toml`, also one that another dependency brings along (`test_packaging.py`).
- **Public API.** `tyrocraft.core` exports only what users need, listed on [its page](guide/public-api.md). Import anything else from its module, and change the export and the page together (`test_public_api.py`).
- **Node settings.** A new one also needs a look at `core/resume.py`: unless `_IGNORED` or `_LOOP_END` lists it, a change of it makes a resumed run execute the node again, and an unfinished loop start over.
- **Dropped settings.** Add one that saved workflows may contain to `_REMOVED_SETTINGS` in `core/workflow_validator.py`, so that the error says what to do.
- **Data by node ID.** What a run keeps for each node belongs in `DataLayer` (`core/data_router.py`), not in a dictionary of the executor: parallel iterations of a loop run the same nodes at the same time.
- **Logger names** are stored with the log records. If a module moves, keep its logger's name, or teach `logOrigin` (`studio/static/lib.js`) the new one besides the old.
- **Not dead code.** Nothing in the package uses `WorkflowAssembler`, the engine's `set_llm_client` and `get_workflow_schema`, or some helpers of `PromptLoader`, `SchemaLoader`, `SchemaValidator` and `SchemaComparator`: they are for library users.
- **JSON Schemas.** Check them with `schema_validator.check_schema`, which remembers valid ones, not with `Draft7Validator.check_schema`.
- **Lessons from errors** ([agent memory](guide/running-workflows.md#agent-memory)) must not quote output values, which may be personal data: build their text with `agent_memory.lesson_from_error`.

## Writing tests

Add tests for new behavior in `tyrocraft/tests/test_<module>.py`. `AgentComponent` accepts any object with a callable `chat.completions.create`, so a test double only needs that method:

```python
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from tyrocraft.core import AgentComponent


def make_client(reply: dict) -> MagicMock:
    client = MagicMock()
    message = SimpleNamespace(content=json.dumps(reply), tool_calls=None)
    response = SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None)
    client.chat.completions.create.return_value = response
    return client


def test_component_execution():
    component = AgentComponent(
        input_schema={"type": "object", "properties": {"input": {"type": "string"}}},
        output_schema={"type": "object", "required": ["result"],
                       "properties": {"result": {"type": "string"}}},
        system_prompt="Return the result.",
        llm_client=make_client({"result": "test"}),
    )
    assert component.execute({"input": "test"}) == {"result": "test"}
```

[`examples/fake_llm.py`](../examples/fake_llm.py) has reusable stand-ins (`scripted_llm`, `schema_llm`) for whole workflows.

- **Order, not time.** Control the order of parallel work with events or `GatedClient` (`test_workflow_engine_async.py`), not with sleeps, and count work instead of asserting durations.
- **Threads.** A blocking test double must be released inside its coroutine: `asyncio.run` waits for its threads. A helper thread that raises while a run waits for its answer makes the test hang, not fail.
- **Several processes** need a SQLite store; TinyDB works in one process only. A finished run doesn't mean that its job is finished: wait for the job (`_finished_job` in `test_worker.py`).
- **Agent memory.** The control group withholds lessons from some executions: set `control_share: 0` where a test expects a lesson in a prompt.
- **A new [operation](ARCHITECTURE.md#layers)** needs a call in `client_contract.py`, its module in `MODULES` of `test_client_local.py` and its route in the count of `test_api.py`.
- **Shared helpers.** What several test files need is in `helpers.py` (the browser) and `studio_helpers.py` (a Studio with runs, waiting for them); records, the client contract and an MCP server have modules of their own (`records.py`, `client_contract.py`, `mcp_test_server.py`). Don't import from another `test_*.py` in new tests: splitting that file would break yours.
- **Any order, side by side.** The tests run in random order (`pytest-randomly`), and with `-n auto --dist loadgroup` spread over all cores (`pytest-xdist`), so a test can't rely on another one. Repeat an order with the seed that pytest prints: `--randomly-seed=N`. Tests that need each other belong in one class with `@pytest.mark.xdist_group("name")`.
- **Time limit.** A test that takes more than 180 seconds fails with the stack of every thread (`pytest-timeout`).

**Do the tests notice a mistake?** Coverage doesn't say so. Before a release, try it for the modules where a mistake is expensive (resume, approvals, tools, schedules): change one comparison or condition at a time (`<` to `<=`, `and` to `or`), by hand or with a tool such as [mutmut](https://mutmut.readthedocs.io) run through `uvx`, and run the module's tests. A change that no test notices needs a test, or is one that doesn't matter. There is no percentage to reach: it would lead to tests written for the number.

## Adding a bundled component

A new bundled component needs:

1. Input/output schemas `schemas/{name}_input_schema.json` and `schemas/{name}_output_schema.json`
2. A system prompt `prompts/{name}/system.md` (optionally `correction.md`)
3. The name added to `AvailablePrebuiltComponents` in `core/prebuilt_agent_component.py`
4. A `BundledComponent` subclass in `components/{name}.py` that sets `component_name`, exported from `components/__init__.py`
5. Tests in `tests/`

For a component that only your application uses, `PrebuiltAgentComponent` with your own `SchemaLoader` and `PromptLoader` (or `AgentComponent` with your own schemas and prompt) is enough; see the [LLM Components Guide](../tyrocraft/docs/README_LLM_COMPONENTS.md).

Write docstrings (Google style) for public classes and functions.

## Changing the workflow builder

`tyrocraft/workflows/workflow_builder.json` is generated. Change it in [`tyrocraft/scripts/rebuild_workflow_builder.py`](../tyrocraft/scripts/rebuild_workflow_builder.py), never by hand, then regenerate:

```bash
python -m tyrocraft.scripts.rebuild_workflow_builder           # rewrite the file if it is stale
python -m tyrocraft.scripts.rebuild_workflow_builder --check   # exit 1 if it is stale
```

Both validate the definition and ignore the timestamp in its `metadata`. `test_rebuild_workflow_builder.py` runs the check, so a change by hand or a forgotten regeneration fails in CI.

**After changing a prompt** in `tyrocraft/prompts/`, check it with a real model, which no test does: before and after the change run

```bash
python -m tyrocraft.scripts.check_prompts --base-url http://localhost:8000/v1 --model NAME
```

It has five typical workflows built, judges them with code (valid, dry run, the steps the task needs) and prints a table with the number of answers and tokens they took. Models vary, so run it twice before you conclude something from a small difference. It isn't part of CI.

**After changing how lessons are made or worded**, [evaluate them](guide/evaluation.md) with a real model, before and after the change. The bundled cases are in `tyrocraft/evaluations/`.

## Documentation

The documentation describes what the code does today, and changes in the same pull request as the code.

- **One topic, one page.** Each fact is written once, on the page of its topic, and other pages link to it. The [README](../README.md) only introduces the framework, installs it and points to the pages; guides for using the framework are in [`docs/guide/`](guide/), the guide for people who use the Studio in [`tyrocraft/studio/static/guide/`](../tyrocraft/studio/static/guide/), which the Studio shows as its [Help](guide/studio.md#help) (tasks in plain words: no API, flags or files; those are in the [Studio's developer page](guide/studio.md)), field references next to the code in [`tyrocraft/docs/`](../tyrocraft/docs/), design notes in `docs/`, and planned work only in the [Roadmap](ROADMAP.md).
- **Generated sections.** What the code can say itself is generated into the pages: the CLI reference from the `tyrocraft` parser, the MCP server's tools from their signatures and docstrings, the execution strategies and node types from `schemas/common/enums.json`, the control flow the workflow builder can build from `CONTROL_FLOW_TYPES` in `core/control_flow.py` (also into the prompts of the task clarifier and the task decomposer), each page's table of contents and the README's documentation index (each page's title and first sentence, so start a page with a sentence that says what it covers). A generated section sits between `<!-- BEGIN GENERATED: name -->` and `<!-- END GENERATED: name -->`; change the code, then regenerate:

  ```bash
  python -m tyrocraft.scripts.generate_docs           # rewrite stale sections
  python -m tyrocraft.scripts.generate_docs --check   # CI: fail if one is stale
  ```

  Both fail on a relative link whose file or heading anchor doesn't exist, so a renamed heading or moved page shows up in CI. To generate a new kind of section, add a function to `GENERATORS` in [`tyrocraft/scripts/generate_docs.py`](../tyrocraft/scripts/generate_docs.py) and a test to `tyrocraft/tests/test_generate_docs.py`.
- **New page.** Add it under `docs/guide/` (or another documented folder in `DOC_GLOBS`); the index picks it up when you regenerate.
- **Screenshots, at a release only.** A page of the Studio's user guide asks for a screenshot with a comment on a line of its own, `<!-- screenshot: inbox | The Inbox with one open request -->`: a name in `SHOTS` of [`tyrocraft/scripts/studio_screenshots.py`](../tyrocraft/scripts/studio_screenshots.py) and the alternative text. Don't take or commit images in other pull requests, and write the text so that it works without them. For a release, run

  ```bash
  python -m tyrocraft.scripts.studio_screenshots   # needs the studio extra, Node.js and Playwright
  ```

  and commit what it changes: the images in its `images/` folder that look different from the last release's, and the links to new ones below their comments.

## Issue numbers in the history

The project moved here from a private repository, `agent-framework`. Its issues and pull requests stayed there: commit messages name them `agent-framework#123`, and comments in the code and tests name them `#123`.

## Releases

What changes for users goes into the *Unreleased* section of [`CHANGELOG.md`](../CHANGELOG.md), in the pull request that changes it. Before 1.0, a minor version may break something, a patch version doesn't.

1. Take the [screenshots](#documentation), and repeat the sample of deliberate mistakes if resuming, approvals, tools or schedules changed much.
2. Set `__version__` in `tyrocraft/__init__.py` (its only place) and rename *Unreleased* to `## X.Y.Z (date)`, with a new empty *Unreleased* above it. Merge that.
3. Push the tag: `git tag vX.Y.Z && git push origin vX.Y.Z`. [`release.yml`](../.github/workflows/release.yml) builds the package, checks that tag, version and changelog agree, runs the tests, tries the built wheel in a clean environment (`scripts/check_package.sh`) and creates the GitHub release with the same files. With the repository variable `PUBLISH_TO_PYPI` set to `true` it also publishes them to PyPI, as a trusted publisher without a stored token and with [attestations](https://docs.pypi.org/attestations/).
4. Approve the publishing: the job *PyPI* waits for it on the page of the workflow run.

A bad release is withdrawn, not replaced: *yank* it on PyPI, mark the GitHub release as a pre-release with a note, and release a fixed patch version.

**PyPI, set up once.** The repository has to be public and called `tyrocraft`. On PyPI, under *Your account → Publishing*, add a pending publisher for GitHub: project `tyrocraft`, owner as in the repository's address, repository `tyrocraft`, workflow `release.yml`, environment `pypi`. On GitHub, create the environment `pypi` ([settings](#the-repositorys-settings)) and set the repository variable `PUBLISH_TO_PYPI` to `true`. The first upload creates the project; until then the name is not reserved.

**The store format.** When a change makes stored data unreadable for older versions, or needs it changed, raise `STORE_FORMAT` in `core/nosql_engine.py`, add a step to `UPGRADES`, and keep a store of the previous format in `tests/fixtures/`. What learning stores (lessons, decisions, recommendations) follows the same rule: `test_learning_store.py` fails if one of its fields is renamed without a step.

## The repository's settings

What GitHub has to be set to, so that it can be checked or set up again. *All checks* and the workflows rely on it.

| Where | Setting |
|---|---|
| Rules, `main` | No deletion or force push. Changes only by pull request, with the status check *All checks* (from GitHub Actions) and the results of CodeQL. No approval is required as long as there is one maintainer: nobody can approve their own pull request |
| Rules, tags `v*` | Only administrators create, change or delete them: pushing one starts a release |
| Environments, `pypi` | Only for tags `v*`, and a maintainer has to approve |
| Actions | The token may only read by default, and can't approve pull requests. Workflows of outside contributors wait for approval. Allowed are the actions of GitHub, `astral-sh/setup-uv` and `pypa/gh-action-pypi-publish`, pinned to a commit |
| Security | CodeQL (default setup), secret scanning with push protection, Dependabot alerts and security updates, private vulnerability reporting |
| Releases | Immutable |

A new action in a workflow has to be allowed there first.

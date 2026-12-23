# Development

How to set up a development environment, run the checks, add a component and keep the documentation current.

## Setup and checks

```bash
uv pip install -e ".[dev]"

pytest                                   # tests (with coverage; pyproject.toml adds -v)
pytest -q --no-cov agent_framework/tests/test_schema_loader.py   # one file, quieter
ruff check . && ruff format --check .    # lint and formatting (line length 100)
mypy agent_framework                     # strict type checking (targets Python 3.11)
python -m agent_framework.scripts.generate_docs --check   # generated docs current, links valid
```

CI (`.github/workflows/ci.yml`) runs the lint job, the documentation check and the tests on Python 3.11–3.14 for every push and pull request. `scripts/ci_local.sh` runs the same checks in an isolated Python 3.11 `.venv`, after regenerating the documentation, and writes a Markdown summary to `.ci_local.md`.

Bulk-formatting commits are listed in `.git-blame-ignore-revs`; run `git config blame.ignoreRevsFile .git-blame-ignore-revs` to skip them in `git blame`.

## Writing tests

Add tests for new behavior in `agent_framework/tests/test_<module>.py`. `AgentComponent` accepts any object with a callable `chat.completions.create`, so a test double only needs that method:

```python
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

from agent_framework.core import AgentComponent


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

## Adding a bundled component

A new bundled component needs:

1. Input/output schemas `schemas/{name}_input_schema.json` and `schemas/{name}_output_schema.json`
2. A system prompt `prompts/{name}/system.md` (optionally `correction.md`)
3. The name added to `AvailablePrebuiltComponents` in `core/prebuilt_agent_component.py`
4. A `PrebuiltAgentComponent` subclass in `components/{name}.py`, exported from `components/__init__.py`
5. Tests in `tests/`

For a component that only your application uses, `PrebuiltAgentComponent` with your own `SchemaLoader` and `PromptLoader` (or `AgentComponent` with your own schemas and prompt) is enough; see the [LLM Components Guide](../agent_framework/docs/README_LLM_COMPONENTS.md).

Write docstrings (Google style) for public classes and functions.

## Documentation

The documentation describes what the code does today, and changes in the same pull request as the code.

- **One topic, one page.** Each fact is written once, on the page of its topic, and other pages link to it. The [README](../README.md) only introduces the framework, installs it and points to the pages; guides for using the framework are in [`docs/guide/`](guide/), the guide for people who use the Studio in [`agent_framework/studio/static/guide/`](../agent_framework/studio/static/guide/), which the Studio shows as its [Help](guide/studio.md#help) (tasks in plain words: no API, flags or files; those are in the [Studio's developer page](guide/studio.md)), field references next to the code in [`agent_framework/docs/`](../agent_framework/docs/), design notes in `docs/`, and planned work only in the [Roadmap](ROADMAP.md).
- **Generated sections.** What the code can say itself is generated into the pages: the CLI reference from the `agent-framework` parser, the MCP server's tools from their signatures and docstrings, the execution strategies and node types from `schemas/common/enums.json`, each page's table of contents and the README's documentation index (each page's title and first sentence, so start a page with a sentence that says what it covers). A generated section sits between `<!-- BEGIN GENERATED: name -->` and `<!-- END GENERATED: name -->`; change the code, then regenerate:

  ```bash
  python -m agent_framework.scripts.generate_docs           # rewrite stale sections
  python -m agent_framework.scripts.generate_docs --check   # CI: fail if one is stale
  ```

  Both fail on a relative link whose file or heading anchor doesn't exist, so a renamed heading or moved page shows up in CI. To generate a new kind of section, add a function to `GENERATORS` in [`agent_framework/scripts/generate_docs.py`](../agent_framework/scripts/generate_docs.py) and a test to `agent_framework/tests/test_generate_docs.py`.
- **New page.** Add it under `docs/guide/` (or another documented folder in `DOC_GLOBS`); the index picks it up when you regenerate.
- **Screenshots, at a release only.** A page of the Studio's user guide asks for a screenshot with a comment on a line of its own, `<!-- screenshot: inbox | The Inbox with one open request -->`: a name in `SHOTS` of [`agent_framework/scripts/studio_screenshots.py`](../agent_framework/scripts/studio_screenshots.py) and the alternative text. Don't take or commit images in other pull requests, and write the text so that it works without them. For a release, run

  ```bash
  python -m agent_framework.scripts.studio_screenshots   # needs the studio extra, Node.js and Playwright
  ```

  and commit what it changes: the images in its `images/` folder that look different from the last release's, and the links to new ones below their comments.

# Handover: roadmap #658

Working notes for the integration branch `integration/roadmap-658`. Read this first, then only the issues of the next package. **Delete this file before the merge to `main`.**

## Way of working
- Strictly one package after the other. Branch `roadmap/<nn>-<topic>` from the integration branch, PR into it, merge when `scripts/ci_local.sh` is green for the head commit (summary as PR comment), then update this file.
- Commit and push after every issue. Read issues with `gh api repos/mn567250/agent-framework/issues/<n> --jq .body`.
- Issues are closed by the final PR into `main` ("Closes #…" there), not by the package PRs.
- Rules: `CLAUDE.md`, `docs/DEVELOPMENT.md`. Don't take screenshots.

## Decisions
1. The repository goes public (owner does it, after packages 1 and 3). CI: hosted runners.
2. The name isn't settled. Package 10 delivers a rename **script**, not a rename.
3. Rejections: option 1 of #561 (stored status stays `failed`, shown and counted separately).
4. `TaskClarifier.execute_conversation` is removed (#643, closes #646).
5. Left-behind runs: Studio, worker and MCP server take them over; a command runs only what it started or was told to resume.
6. #634: `api_key_env` never changes through the API; `unattended_tools` and `mcp` only from the same machine; the key isn't sent to a new `base_url` host without confirmation on the machine.
7. `openai>=1.90.0,<4.0.0`, `mcp>=2.4.0`. Tests: `-n auto --dist load` in random order, no split of `test_studio.py`.
8. Stable/experimental: the suggestion in #641. Windows: not tested, WSL recommended (#657).

## Status
Branches are **stacked**: each starts from the one before, so a fix in an early one is merged forward through all later ones. Merge PRs in order.

| Package | Branch | State |
|---|---|---|
| 1 Close the Studio's API | `roadmap/01-close-studio-api` | merged, #659 |
| 2 Local check | `roadmap/02-local-check` | merged, #660 |
| 3 Approvals, dry runs | `roadmap/03-approvals` | merged, #661 |
| 4 Hosted CI | `roadmap/04-hosted-ci` | merged, #662 |
| 5 Who carries on with a run | `roadmap/05-run-ownership` | merged, #663 |
| 6 First hour with the CLI | `roadmap/06-first-hour` | merged, #664 |
| 7 Library | `roadmap/07-library` | merged, #665 |
| 8 Studio shows the truth | `roadmap/08-studio-truth` | merged, #666 |
| 9 Dependencies | `roadmap/09-dependencies` | merged, #667 |
| 10 Release, rename script | `roadmap/10-release` | merged, #668; the renamed copy still has to pass the whole suite |
| 11 Safety net for the Studio | `roadmap/11-studio-safety` | done; needs a green check |
| 12 Follow runs over MCP | `roadmap/12-mcp-follow` | done and reviewed; needs a green check |
| 13 Validation before a run | `roadmap/13-validation` | done and reviewed; needs a green check |
| 14 Write workflows over MCP | `roadmap/14-mcp-authoring` | done and reviewed; needs a green check |
| 15 Requests, results, run search | `roadmap/15-studio-requests` | done and reviewed; needs a green check |
| 16 Accessibility | `roadmap/16-accessibility` | done; needs a green check |
| 17 CLI comfort | `roadmap/17-cli-comfort` | done; needs review and a green check |
| 18 Studio comfort | `roadmap/18-studio-comfort` | done; needs review and a green check |
| 19 Tests | `roadmap/19-tests` | done; needs a green check |
| 20 Engine and limits | `roadmap/20-engine` | done; needs review and a green check |
| 21 Tool sets, workflow tools, init, container | `roadmap/21-serving` | done; needs review and a green check |

Left open on purpose: of #638 the checkpoints and the node classes (the builder has its own module, and functions with too many branches are refused); of #631 the Python layer, which the issue ties to people writing workflows by hand.

## Lessons
- **A fresh reviewer pays off.** For packages 1, 3 and 5 to 7 it found 17 real problems that all tests missed. Paths: `CLAUDE.md`.
- **One heavy run at a time.** The suite takes 3 to 4 minutes on 4 cores. Tests with short waits fail when something else runs beside it.
- **Studio tests:** `TestClient` comes from `127.0.0.1` (`tests/conftest.py`). Browser tests use `in_browser()` in `tests/helpers.py`; actions are in `test_studio_actions.py`.
- **A run belongs to its own copy of the engine:** patch `WorkflowEngine` as a class in tests, not an instance.
- **Regenerate the docs** after every change of a command, an MCP tool, a schema or `StudioSettings`; the check fails on stale ones.
- **Statuses:** use `shownStatus(run)` in the Studio, never `run.status`, for what people see.
- New user-visible changes go into `CHANGELOG.md`.

- **A failing check in a branch below:** fix it there and merge forward, never only on top. Stop at a merge conflict: markers were once committed because the next command ran anyway.
- **`uv.lock`** can be wrong after a merge without a conflict: `uv lock --check`.
- **The lowest dependency versions** in `pyproject.toml` are only true if the tests ran with them: four weren't.

## For the owner
- Make the repository public (or fix the billing): then CI runs. Protect `main` with the check *All checks* (#597, #598).
- *Settings → General → Automatically delete head branches*, and delete the old merged ones (#612).
- Choose a name, then `python scripts/rename_project.py NAME` (#614). For PyPI: a trusted publisher and the variable `PUBLISH_TO_PYPI`.
- Try `openai` 3 once against a real server (#622).
- Try the builder's prompts with a real model: `python -m agent_framework.scripts.check_prompts --base-url URL --model NAME` (#653).
- New screenshots for the Studio's guide before a release: `python -m agent_framework.scripts.studio_screenshots`. The current ones show the old wording.
- For a container image on ghcr.io: the variable `PUBLISH_IMAGE` (#611).

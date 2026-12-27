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
| 5 Who carries on with a run | `roadmap/05-run-ownership` | done and reviewed; needs a green check |
| 6 First hour with the CLI | `roadmap/06-first-hour` | done and reviewed; needs a green check |
| 7 Library | `roadmap/07-library` | done and reviewed; needs a green check |
| 8 Studio shows the truth | `roadmap/08-studio-truth` | done; needs a green check |
| 9 Dependencies | `roadmap/09-dependencies` | done; needs a green check, and one run with `--resolution lowest-direct` |
| 10 Release, rename script | `roadmap/10-release` | done; the renamed copy still has to pass the whole suite |
| 11 Safety net for the Studio | `roadmap/11-studio-safety` | done; needs a green check |
| 12 to 21 | | open |

## Lessons
- **A fresh reviewer pays off.** For packages 1, 3 and 5 to 7 it found 17 real problems that all tests missed. Paths: `CLAUDE.md`.
- **One heavy run at a time.** The suite takes 3 to 4 minutes on 4 cores. Tests with short waits fail when something else runs beside it.
- **Studio tests:** `TestClient` comes from `127.0.0.1` (`tests/conftest.py`). Browser tests use `in_browser()` in `tests/helpers.py`; actions are in `test_studio_actions.py`.
- **A run belongs to its own copy of the engine:** patch `WorkflowEngine` as a class in tests, not an instance.
- **Regenerate the docs** after every change of a command, an MCP tool, a schema or `StudioSettings`; the check fails on stale ones.
- **Statuses:** use `shownStatus(run)` in the Studio, never `run.status`, for what people see.
- New user-visible changes go into `CHANGELOG.md`.

## For the owner
- Make the repository public (or fix the billing): then CI runs. Protect `main` with the check *All checks* (#597, #598).
- *Settings → General → Automatically delete head branches*, and delete the old merged ones (#612).
- Choose a name, then `python scripts/rename_project.py NAME` (#614). For PyPI: a trusted publisher and the variable `PUBLISH_TO_PYPI`.
- Try `openai` 3 once against a real server (#622).

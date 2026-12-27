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
| Package | Branch / PR | State |
|---|---|---|

## Lessons

## For the owner

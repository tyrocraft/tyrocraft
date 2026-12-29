# Handover: logins, roles, groups and encrypted data (#10)

Working document of the branch `integration/access`; removed before its pull request to `main`.
Plan and decisions: the plan comment in #10. One task at a time, each on a branch `access/<issue>`
with a pull request to `integration/access`, merged when CI passes.

**Order:** #47, #48, #50, #51, #52, #53, #54, #61, #55, #62, #56 (with #6), #57, #58, open ends, final PR.

## How to work

- Read this file, the issue, `CLAUDE.md`. Update "State", "Lessons" and "Open ends" in the task's PR.
- `scripts/ci_local.sh` before the PR, its summary as a comment; a second look for the files `CLAUDE.md` lists.

## State

| Issue | PR | Notes for the next tasks |
|---|---|---|
| #47 | access/47 | `application/roles.py`: role table `OPERATIONS`, `Caller` (`role_in(group)`, `check(operation, group)`), `caller()` (a context variable; unset = whoever runs the process = super admin), `acting_as(caller)`. `application/access.py`: class `Access` (`ctx.access`, `authenticate(token)`, `person(user_id, only_group, max_role)`, `note()`), use cases, error `Unauthorized` (401). `ctx.group` is `default`. `/api/users...` answers this machine only (`_only_here` in `interfaces/api/access.py`): #52 removes that. Docs: `docs/guide/access.md` (starts with "Not enforced yet") |

## Lessons

- `scripts/ci_local.sh` takes 7 minutes: run it in the background with everything committed. Tests alone: `.venv/bin/pytest -q --no-cov -n 4 --dist loadgroup FILES`.
- A new operation needs: use case, `Operations`, route, `commands.COMMANDS`, `command_help`, the role table, a test in `client_contract.py`, the number of routes in `test_api.py`, `WRITES` in `test_cli.py`; then `generate_docs`. Helpers in a use case module: `HELPERS` in `test_client_local.py`.
- `.venv/bin/ruff check --fix` and `ruff format` before mypy.

## Open ends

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
| #48 | access/48 | `core/sqlcipher_engine.py`: `SQLCipherEngine`, `store_key()` (from `TYROCRAFT_STORE_KEY`, the one place for #55 to find a default key), errors `StoreKeyError` < `StoreFormatError`. In `nosql_engine.py`: `SQLCIPHER_SCHEME`, `_scheme()`; `SQLiteEngine.driver` and `backup()`. `tyrocraft store backup [SOURCE] TARGET`. `Access` still always uses `sqlite:///`: #55 changes `application/access.py: location` |
| #50 | access/50 | Runs have `started_by` (name) and the hidden `_starter` (user ID, `core/events.py: STARTER`), which child runs, escalations and events get too: #62 filters by it. The job's spec has `starter` with the token's limits. `application/run_tokens.py`: `issue`, `revoke`, `run_caller(ctx, token)` (prefix `tyrorun_`). `Caller.run_id` is set for calls of runs; `roles.NOT_FOR_RUNS`. `LocalClient.send` checks `call.operation` against the role table for the current caller, so `/mcp` is covered once #52 sets the caller there (`studio/mcp.py: _caller`; other tokens pass unchecked so far) |
| #51 | access/51 | `Access.start_session/session/end_session/add_link/use_link/studio_id`, `access.log_in`, `whoami`, `local_user(ctx)` (the super admin of whoever starts the Studio). Routes `/api/session` (on `access.login`, a router without `_only_here`; names in `roles.WITHOUT_LOGIN`). `interfaces/guard.py: LoginGuard` (ASGI): session cookie -> `acting_as`, 401 for an ended one, other websites, headers; #52 adds bearer tokens and makes it required there. `static/login.js`: `session.name`, login page and dialog; it wraps `window.fetch`, so any 401 asks for the login and repeats the request. `cli._show_login` |
| #52 | access/52 | Login required: `create_app(login=True)`, `--no-login`, `ctx.login`. `LoginGuard` puts the caller in `scope[CALLER]` and how to find them again in `scope[FIND_CALLER]`; `api/base.py: authorize` checks the route's name for every router; `still_allowed(request)` for streams. `/mcp`: `bearer(ctx, header, mcp=True)`. `roles.signed(name)`: names come from the login. `interfaces/client/tokens.py`: `config_folder()` (`~/.config/tyrocraft`, for #55 too), `token_for`, `keep_token`. `access.renew_local_token`. `is_local` still decides in `api/settings.py` (`LOCAL_ONLY`, copies) until #53. Tests: `conftest.py` makes `create_app` default to `login=False`; `test_access_control.py` goes through every route and tool |
| #53 | access/53 | `project_settings.py`: `SERVER_SETTINGS`, `ADMIN_SETTINGS` (all others are a super admin's), `stored_settings/store_settings/with_stored`, `with_mcp_document`; `mcp` is a path (files) or JSON text (store). `ctx.refresh_settings()` runs before every route and job. `settings.save_settings(ctx, document, send_key, replaces)`, `sees_all()`, `keep_settings`. `roles.confirm()` and `ConfirmationNeeded` (403 with `confirm: true`; the browser asks and repeats the request with `X-Confirm-Token`); `Caller.confirmed`. `is_local` is only left for `--no-login`. A new group setting (#62): add the field and put it into `ADMIN_SETTINGS` |
| #54 | access/54 | `guard.py: ProxyLogin` (before `LoginGuard`) puts the name into `scope[PROXY_USER]`; `Access.by_name`; `Caller.by_proxy`, `session.by_proxy`. Tried with a real nginx |
| #61 | access/61 | Runs keep `_claim` (`core/events.py: CLAIM`: the starter with limits); `EscalationStore(may_claim=...)`, `take_over`, `release_claims`; `access._release_claims` after role changes (one store so far: #56 must do it in each group's). `runs._claiming`. `PUT /api/session` keeps preferences with the user. `heldNote` in `app.js` |
| #55 | access/55 | `core/user_folder.py` (`config_folder`, `write_private`); `sqlcipher_engine.py`: `key_file`, `key_place`, `ensure_key`; `project_settings.create_served_project(path, store)`; `cli._create_served`. `access.location` follows the store's scheme, `_encrypt` converts the users once. `FILE_PROJECT_USERS` (1; tests: 1000 in `conftest.py`). Image: `--settings /data/studio.json`. One key per account, for #56 too |
| #62 | access/62 | `application/visibility.py`: `rule(ctx)`, `for_caller(ctx, store)` (a read-only store without others' runs: collections not named there show nothing), `check_may_act`, `may_act`. `ctx.status()` is filtered, `ctx.status(everything=True)` for totals. Runs of schedules have the starter `schedule`. A new collection with documents about runs goes into `_BY_STARTER` or `_BY_RUN`; one for everybody into `_FOR_ALL`. `sender(request)` for streams. Idempotency keys are per user |
| #56 | access/56 | `application/groups.py`: `Groups` (`ctx.groups`; `names()` ID -> name, `find(name)`, `open(id)` -> its `AppContext`, `every()`, `start/stop/sync`), use cases. Roles, `only_group` and folders go by the ID, answers show names. `LoginGuard` puts the project into `scope[PROJECT]`; `base.context` returns it. `ctx.group` is the ID. Server log: `server.sqlite`, `logs?source=server`. `max_server_jobs`. For #57: `GET /api/groups` has `role`, `open_count`, `problem`; every request of the pages needs `?group=` |
| #57 | access/57 | `studio/static/users.js`: `GROUP`, `inGroup(url)` (the wrapped `fetch` and the event stream add it), `mayDo(role)`, `PAGE_ROLES`, pages `#/members`, `#/users`, tokens on `#/settings`. `el(tag, { needs: "creator" })` greys out what the role doesn't allow. `data-unsaved` on a form: leaving asks. `DELETE /api/session?everywhere=1`. `tests/test_studio_users.py` presses everything as each role. Screenshots with a login: `Shot(team=True)` |
| #58 | access/58 | `core/postgres_engine.py`; in `nosql_engine.py`: `is_database`, `store_exists`, `same_store`, `beside`, `drop_store` (use these instead of `Path(store_file(...))`). ADR 0002. Tests: `tests/postgres_server.py` starts a server (`REQUIRE_POSTGRES` in CI) |

## Lessons

- Run the whole suite before the first push of a PR: tests that list all scripts, header parts, files or routes fail for every new one.
- Before the PR also run `scripts/check_codeql.sh` and `scripts/fuzz_api.sh` (3 minutes; servers in scripts and subprocess tests need `login=False`): variables named `secret` or `password` that reach a cookie, log or file are alerts.
- `scripts/ci_local.sh` takes 7 minutes: run it in the background with everything committed. Tests alone: `.venv/bin/pytest -q --no-cov -n 4 --dist loadgroup FILES`.
- A new operation needs: use case, `Operations`, route, `commands.COMMANDS`, `command_help`, the role table, a test in `client_contract.py`, the number of routes in `test_api.py`, `WRITES` in `test_cli.py`; then `generate_docs`. Helpers in a use case module: `HELPERS` in `test_client_local.py`.
- `store.transaction()` holds the engine's lock: never take another lock inside it that is held around `close()`.
- POST and PUT routes need a documented JSON body (`test_api.py`); routes that aren't operations need a test in `TestResponsesMatchTheirModels`.
- A new parameter of an MCP tool needs its text in the dictionary at the top of `mcp_server.py`.
- See each new test fail: switch the protection off and run it. The first MCP test of #62 passed without the filter, as its arguments were refused before.
- Pydantic answers leave out unset fields (`exclude_unset`): give every field of a view a value, or scripts get `undefined`.
- The header of the Studio has no room: new things go into the menu `#me`.
- `.venv/bin/ruff check --fix` and `ruff format` before mypy.
- What runs in another project (opening it, copying to it) needs its own log context: `logged_for(project)` or a fresh `Context()`; else names of one group are in the other's log.
- `uvicorn.Config` closes log handlers that exist already: tests that look at stored logs start the project after it (`ctx.close()` before `serving`).
- In a browser test, another `#hash` alone doesn't reload: what is read right after it is still of the page before (`about:blank` first).

## Open ends

- #53 differs from the issue: after a one-time link, a browser needs no second token for 15 minutes; the local super admin has none at hand. Tell the user.
- #52: without a login, a proxy on the same machine that hides itself completely can't be noticed (documented).
- #52, #55: the container was not tried (no Docker here), only its commands; `release.yml` starts the image and gives it a key.

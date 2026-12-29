# Users, Roles and Tokens

Who may use a Studio and what they may do there: users have a role, and log in with personal tokens.

> **Not enforced yet.** The Studio doesn't ask for a login so far. Whoever logs in, is recorded with what they do; their role isn't checked yet.

## Users and roles

```bash
tyrocraft users add alex --role runner      # prints a first token, only now
tyrocraft users list
tyrocraft users set-role alex creator       # none: take the role away
tyrocraft users disable alex                # their tokens stop working at once
```

| Role | May |
|---|---|
| `viewer` | see workflows, runs, the Inbox and analytics, change nothing |
| `runner` | also start and cancel runs, and answer requests |
| `creator` | also change workflows, schedules, lessons and recommendations, and read the logs |
| `admin` | also change settings and the roles of members |
| `super_admin` | everything, on the whole server: also users and the server's files |

The first four are roles in a group; so far there is one group, `default`. Which operation needs which role is one table, `OPERATIONS` in [`application/roles.py`](../../tyrocraft/application/roles.py). Somebody without a role gets the answer *not found*, for everything. The last super admin can't be removed, disabled or demoted.

## Logging in with the browser

`tyrocraft studio` creates the first super admin, named like your account, and opens the browser logged in, so locally there is nothing to type. Where it can't open one (a container, a service, `--no-browser`), it only prints the link. Such a link works once, for 15 minutes; `tyrocraft users link alex` makes one for anybody. Others paste a token once, at `#/login`.

- The browser gets a session, not the token: a cookie that scripts can't read. The session ends after 12 hours without use, after 30 days at the latest, with *Log out*, and when the user is disabled or the token it began with is revoked or expires. It has the limits of that token.
- If it ends while you fill in a form, the page asks for the login and keeps what you typed.
- Other websites can't change anything with your session, nor show the Studio in a frame.
- Over plain HTTP, everyone on the way can read the cookie: put HTTPS before a Studio that other machines reach.

## Tokens

A token is random, starts with `tyro_` and is shown once. It expires after 90 days unless you choose otherwise. Its user's role counts at the moment of each use.

```bash
tyrocraft tokens create laptop --user alex --expires 30
tyrocraft tokens create "MCP client" --user alex --max-role viewer --only-group default
tyrocraft tokens list
tyrocraft tokens revoke TOKEN_ID
```

A limited token (`--max-role`, `--only-group`) may do the lower of its limit and its user's role. It can't manage users or tokens and never counts as super admin.

## Runs

A run shows who started it, and may do no more than they may. When it calls the Studio's own MCP server, for example to save a workflow, that person's role at that moment counts, with the limits of the token they started it with. If the role is too low, the call fails and says why, also after somebody approved it. No run can answer requests.

- The runs of a workflow node belong to whoever started the run at the top, a resumed run to whoever resumed it.
- Scheduled runs belong to nobody and act as `creator` of their group. So do runs of commands, and those that an earlier version started.
- For its calls, a run has a token of its own, which ends with it. Other MCP servers never get it, also not one that replaces `tyrocraft` in the project's `mcp.json`.

## Where it is kept

In `access.sqlite` beside the project's `studio.json` (without one, beside its store), created with the first user and readable by your account only. It holds only a hash (SHA-256) of each token. `store copy` doesn't copy it. `tyrocraft users changes` lists who changed what.

Commands that work on the files themselves, without `--server`, don't ask for a login: whoever can read the files has full access.

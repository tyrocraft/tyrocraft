# Users, Roles and Tokens

Who may use a Studio and what they may do there: users have a role, and log in with personal tokens.

> **Not enforced yet.** The Studio doesn't ask for a login so far; users and tokens can only be prepared.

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

## Tokens

A token is random, starts with `tyro_` and is shown once. It expires after 90 days unless you choose otherwise. Its user's role counts at the moment of each use.

```bash
tyrocraft tokens create laptop --user alex --expires 30
tyrocraft tokens create "MCP client" --user alex --max-role viewer --only-group default
tyrocraft tokens list
tyrocraft tokens revoke TOKEN_ID
```

A limited token (`--max-role`, `--only-group`) may do the lower of its limit and its user's role. It can't manage users or tokens and never counts as super admin.

## Where it is kept

In `access.sqlite` beside the project's `studio.json` (without one, beside its store), created with the first user and readable by your account only. It holds only a hash (SHA-256) of each token. `store copy` doesn't copy it. `tyrocraft users changes` lists who changed what.

Commands that work on the files themselves, without `--server`, don't ask for a login: whoever can read the files has full access.

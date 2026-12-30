# Users, Roles and Tokens

Who may use a Studio and what they may do there: users have a role, and log in with personal tokens.

The Studio, its API and its MCP server ask everybody for a login and check their role. Commands that open the project's files themselves (without `--server`), workers, `tyrocraft mcp` over stdio and Python code don't: whoever can read the files has full access.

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

A project with files (`tyrocraft init`) is for one person: a second user needs a [served project](stores.md#from-a-project-with-files-to-a-served-one). The first four are roles in a [group](#groups). Which operation needs which role is one table, `OPERATIONS` in [`application/roles.py`](../../tyrocraft/application/roles.py). Somebody without a role gets the answer *not found*, for everything; from MCP tools with the possible reasons, but not which one it is. What people do is recorded under the name they log in with; a request that names somebody else is refused. The last super admin can't be removed, disabled or demoted.

## Logging in with the browser

`tyrocraft studio` creates the first super admin, named like your account, and opens the browser logged in, so locally there is nothing to type but the [key of an encrypted project](stores.md#encrypted-stores). Where it can't open one (a container, a service, `--no-browser`), it only prints the link. Such a link works once, for 15 minutes; `tyrocraft users link alex` makes one for anybody. Others paste a token once, at `#/login`, or log in at a [proxy of your organisation](deployment.md#behind-the-login-of-your-organisation).

- The browser gets a session, not the token: a cookie that scripts can't read. The session ends after 12 hours without use, after 30 days at the latest, with *Log out*, and when the user is disabled or the token it began with is revoked or expires. It has the limits of that token.
- If it ends while you fill in a form, the page asks for the login and keeps what you typed.
- Other websites can't change anything with your session, nor show the Studio in a frame.
- Over plain HTTP, everyone on the way can read the cookie: put HTTPS before a Studio that other machines reach.

## Commands, programs and MCP clients

They send a token as `Authorization: Bearer TOKEN`, to `/api` and `/mcp` alike.

```bash
export TYROCRAFT_TOKEN=tyro_...
tyrocraft runs list --server https://studio.example.com
```

An MCP client gets a [limited token](#tokens) of its own. In single quotes, as here, Claude Code keeps the name of the variable in its configuration, not the token, and reads the variable (`STUDIO_TOKEN` is any name) when it connects:

```bash
tyrocraft tokens create "MCP client" --user alex --max-role viewer
claude mcp add --transport http tyrocraft https://studio.example.com/mcp --header 'Authorization: Bearer ${STUDIO_TOKEN}'
```

Without a login, requests get 401, or 403 if the role is too low.

### On the computer that runs the Studio

Commands need no token there: `tyrocraft studio` keeps one for the super admin who started it in `~/.config/tyrocraft/tokens.json` (`$XDG_CONFIG_HOME`), readable by your account only. `--server` sends it to that Studio only.

- **It may do what an admin may, in every group.** For users, tokens, groups, copies and the settings of super admins, run the command on the project itself, without `--server`, or set `TYROCRAFT_TOKEN` to a token without limits.
- **It ends with the Studio**, which removes it from the file. The Studio renews it every hour. If it is killed, the last one is valid for up to 24 hours. What was started with it goes on, such as runs and schedules.

## Without a login

`tyrocraft studio --no-login` asks nobody: whoever uses the machine is super admin. It starts only on an address of this machine and without `--allowed-host`, and refuses requests that came through a proxy. A proxy on the same machine that hides this completely (HTTP/1.1, the Studio's own address as `Host`, no `X-Forwarded-*` or `Via`) can't be noticed: never put one before a Studio without a login.

In Python, `create_app(...)` asks for a login too; `login=False` is the same as `--no-login`.

## Tokens

A token is random, starts with `tyro_` and is shown once. It expires after 90 days unless you choose otherwise, or the setting `max_token_days` allows less. Its user's role counts at the moment of each use.

```bash
tyrocraft tokens create laptop --user alex --expires 30
tyrocraft tokens create "MCP client" --user alex --max-role viewer --only-group default
tyrocraft tokens list
tyrocraft tokens revoke TOKEN_ID
```

A limited token (`--max-role`, `--only-group`) may do the lower of its limit and its user's role. It can't manage users or tokens and never counts as super admin.

Everybody makes and revokes their own tokens, whatever their role; for others, a super admin does. So that a leaked token or an open browser gives nobody lasting access:

- **A browser's session asks for a token again** before it creates one, also a limited one. So does adding or enabling a user and making a login link. In the first 15 minutes after a one-time link it doesn't. Nor does it for somebody whom a [proxy](deployment.md#behind-the-login-of-your-organisation) logs in, unless they are super admin, as they may have no token.
- **A token ends with the one it was made with**, be it with a command, in a browser that logged in with that one, or by entering it when the browser asked for a token. If both the login and the confirmation used one, it is the one that expires first. It expires no later, even if you ask for more, and revoking the first revokes them all. The same goes for a login link that a super admin makes for themselves with a token.
- **For a new start**, log in without a token: with a login link (`tyrocraft users link alex`, run by a super admin) or through the proxy. What you create in the first 15 minutes after the link, or through the proxy without being super admin, depends on no other token, unless the link itself was made with one. A script can't renew its own access for ever.
- **What a super admin makes for others** doesn't depend on their token. If the token of a super admin leaks, also look at `tyrocraft users changes`.

- **Runs outlive the token.** A run goes on with the rights of its user when the token that started it ends. `tyrocraft tokens runs TOKEN_ID` lists the unfinished ones, also those started with tokens made with it, and `tokens revoke TOKEN_ID --stop-runs` stops them, also for a token that you revoked in the last 90 days. The answer says how many go on. A run doesn't count here if it was started after a login without a token (a link, a proxy), by a schedule, or by an earlier version. Schedules, workflows and lessons that somebody saved with a leaked token stay: look at them, too.
- **Everybody sees who changed their access**, in the Studio below their tokens or with `tyrocraft tokens changes`: tokens, login links, roles and logins that were ended. Changes that an earlier version made are missing there; `users changes` has them.

### Where they are used

The Studio shows everybody where their tokens and logins were used, below their tokens, and `tyrocraft logins list` does with `--server`: the address, the program, first and last use, and how many requests were refused as not allowed. It is one record for each place, not a log of requests: nothing of what was asked is kept.

- **Warnings**, also as a red dot on the person icon: a token was made for you by somebody or from somewhere else than where you are looking; a token is still tried after it was revoked or has expired; a token was tried from [where it doesn't work](#only-from-certain-addresses); a token tried five times what it may not do. The first is a reason to revoke it if it isn't yours. The second is often a program of your own that nobody told.
- **I know about this** (`logins seen UNTIL`) ends the warnings so far, for the address where you say so: whoever stole a token can't silence the warning for you. At another address, you see them once more. A token that has ended, or doesn't work somewhere, only warns again if it is tried from a new place, one that tries what it may not do again at a new place, or at ten times as many. The record stays, and the changes to your access say when and from where that was said.
- **Browsers** in which you are logged in are listed, and each can be logged out (`logins end LOGIN_ID`). That also covers logins with a link, which have no token.
- **Who sees it:** everybody their own, super admins also that of others (`logins list --user alex`). A token with limits doesn't.
- **How long:** 90 days after the last use, also what is known of revoked tokens. Deleting a user deletes it at once.
- **What it can't tell.** Programs say themselves what they are. Somebody on your own computer or network has your address. Of an IPv6 address the network is kept (`/64`), as computers change the rest. For each token or login, 50 places are kept apart; those unused the longest are counted together.
- **Behind a proxy**, the address is the one that the proxy adds last to `X-Forwarded-For`, which only counts if it comes from `--trusted-proxy`, or without that option from this machine. In a container without it, everybody has the address of the proxy: then somebody else can also end the warnings for you.

### Only from certain addresses

A token for a program that always runs on the same computers can be limited to their addresses. Whoever steals it can't use it elsewhere, and its user [is warned](#where-they-are-used) at the first try:

```bash
tyrocraft tokens create nightly --user alex --only-from 192.0.2.7 --only-from 2001:db8:1::/48
```

- The limit also holds for logins with the token, and for tokens and login links that somebody makes for themselves with it. A new token can have fewer addresses, not others.
- It can't be changed later: make another token. If the address of the computer changes, the token stops working.
- A super admin's token can make users, and tokens for others, which don't have its limit.
- Runs that were started with the token go on from the server, wherever that is.
- The address that counts is the one under **Where you are logged in**: the Studio shows yours there. On the server's own computer that is `127.0.0.1` or `::1`. If it isn't known, the token doesn't work.
- **Behind a proxy**, the limit is only as good as the address that the proxy reports: it has to set `X-Forwarded-For` itself, not pass on what the client sent, as in [the example](deployment.md). Without `--trusted-proxy` (which also makes the proxy log people in, so read there what that needs), only a proxy on the same machine is believed, and with any other everybody has the proxy's address. The same goes for `tyrocraft mcp --http`, which has no such option.
- Whoever has an account on the server's own computer can claim any address.
- An earlier version of Tyrocraft doesn't know the limit and ignores it, if you go back to one.

### A limit for the whole server

With the setting `max_token_days`, no new token is valid for longer, in any group, and `never` is refused. If several settings files share the users, the [lowest limit counts](#several-settings-files). If the store that the settings file names is missing, nobody knows the limit, so no tokens are made and no settings saved. If you moved it for good, put its new place into the file. Tokens that exist keep their end: `tyrocraft tokens list` shows it. A server that others reach should have one:

```bash
tyrocraft settings import '{"max_token_days": 90}'
```

#### Several settings files

- **Files in one folder** share the users, whatever their names (`tyrocraft studio --settings prod.json`). The limit of each counts, once a process with it has used the users, and that of `studio.json` always. A file that was deleted doesn't count; one that can't be read stops new tokens until it is put right or deleted.
- **Files with the same store in PostgreSQL** share the users too, also on several machines. A limit in a file (`assets: files`) is copied beside the users when it is saved in the Studio or with `tyrocraft settings`. If you edit the file, a running server copies it within a few seconds, any other process when it uses the users. With `assets: store`, the limit is in the shared store. It stays there if you change the file to `assets: files` by hand, so do that on the Settings page.

Lift a limit where you set it. In PostgreSQL, the copy of a machine or file that is gone stays, also that of a replaced container whose file was edited meanwhile, as containers change their names. The refusal says then that the limit is that of another settings file. Lift it for all files from any of them; this takes it out of the settings in the shared store too. A file that still has a limit brings it back when it is used again:

```bash
tyrocraft settings import '{"max_token_days": null}'
```

## Settings and files

An admin changes the settings that only concern how the group works: limits, retention, analytics, recommendations, the default model, which tools are on. The others can start programs, read files, send secrets or switch off approvals: the MCP configuration, the model registry, `base_url`, `api_key_env`, `unattended_tools`, the store and the directories. Only super admins see and change them, and copy assets or stores to files.

With a browser's session, such a change asks for a personal token again, each time, so that a session somebody else got hold of isn't enough. So does what [lets somebody in](#tokens), and making a super admin. Whoever becomes super admin has to log in again, with a new token or link: the earlier ones without limits end, with what was made with them. A super admin who logs in through a proxy makes the first token with `tyrocraft tokens create` on the server. A request that sends a token as its login needs nothing more. Nor do commands on the project itself, or a browser in the first 15 minutes after a one-time link, as when `tyrocraft studio` opened it.

## Runs

A run shows who started it, and may do no more than they may. When it calls the Studio's own MCP server, for example to save a workflow, that person's role at that moment counts, with the limits of the token they started it with. If the role is too low, the call fails and says why, also after somebody approved it. No run can answer requests.

- The runs of a workflow node belong to whoever started the run at the top, a resumed run to whoever resumed it.
- Scheduled runs belong to nobody and act as `creator` of their group. So do runs of commands, and those that an earlier version started.
- For its calls, a run has a token of its own, which ends with it. Other MCP servers never get it, also not one that replaces `tyrocraft` in the project's `mcp.json`.

### Runs of others

By default, everyone in a group sees its runs, and every runner can cancel them and answer their requests. The project setting `runs_of_others` limits that for viewers and runners, for example where people send in their own expenses:

| Value | Runs that others started |
|---|---|
| `act` (default) | as the role allows |
| `view` | they see them, but don't cancel or resume them, nor claim or answer their requests |
| `hidden` | they don't see them, their requests, events or what quotes them (lessons, recommendations, errors). Totals still count everybody's; the analysis of a single step, which quotes errors, only theirs |

- **Creators and admins are exempt.** So a workflow in which somebody else should approve needs a creator or admin for that with `view` or `hidden`.
- A run that somebody else resumes stays whose it was.
- Scheduled runs are nobody's and stay visible. Runs without a starter, from before the login, count as somebody else's. Viewers start none, so with `hidden` they only see scheduled ones.
- It applies at once, to earlier runs too. A token limited to `runner` is treated as a runner.
- `hidden` is a filter within one store. What has to be strictly apart belongs in a group of its own.

## Groups

In the Studio, the menu behind the person icon has pages for all of this: your tokens, the members of a group, and users and groups. The [user guide](../../tyrocraft/studio/static/guide/roles-and-groups.md) explains them.

A group is **a project of its own**, with its own encrypted store, settings, MCP servers, schedules, worker and log. Whoever has no role in a group learns nothing of it: every request gets the same 404, whether there is something or not. Groups need a [served project](stores.md#encrypted-stores); what is there already is the group `default`.

```bash
tyrocraft groups create sales
tyrocraft users add sam --role admin --group sales
tyrocraft runs list --group sales
```

- **Super admins** create, rename and delete groups. The admins of a group manage its members and [their settings](#settings-and-files) of it.
- **The address names the group**: `?group=sales` with the API and with `/mcp`, `--group` with commands. Without it, it is `default`. Each MCP client is set up for one group.
- **Workers:** `tyrocraft worker` executes the runs of all groups, also of new ones; with `--group`, those of one. The setting `max_jobs` counts per group; `--max-server-jobs` limits all of them together. When several groups start runs at once, there can be a few more for a moment.
- **Copying a workflow** to another group (`tyrocraft workflows copy FILE GROUP`) needs the role `creator` there. The copy brings the schemas and prompts it uses.
- **Deleting a group** asks for its name, stops its runs and removes its data for good, and the roles and tokens for it. A request to it that is still under way leaves nothing behind in it and is answered with 404, also if another process deletes the group. What changes something else, such as a token or a copy to another group, stays done and is answered so. An export of its assets to files is answered with 404 too, but the files stay.
- **If a group's store is damaged**, the others go on. `tyrocraft groups list` tells super admins which one it is, and why.
- **Backups** are per group: `tyrocraft store backup --group sales TARGET`.
- **The log of the server** holds what belongs to no group, once there are several. Super admins read it with `tyrocraft logs --source server`.

**MCP servers run with the rights of the server's process.** One that reads files can read those of every group, thus only super admins set them up.

## Where it is kept

In `access.sqlite` beside the project's `studio.json` (without one, beside its store), created with the first user and readable by your account only; [encrypted](stores.md#encrypted-stores) if the store is. It holds only a hash (SHA-256) of each token. `store copy` copies it only [with `--with-groups`](stores.md#a-whole-server). `tyrocraft users changes` lists who changed what.

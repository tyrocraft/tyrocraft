# Roles, Tokens and Groups

Who may do what in the Studio, how you work in several groups, and how you let commands and AI assistants in with a token. This page is for Studios with a login. If yours shows no person icon at the top right, everybody who opens it may do everything.

## What your role allows

You have one role in each group. Each role may do everything that the ones above it may:

| Role | May |
|---|---|
| **Viewer** | See workflows, runs, requests and analytics |
| **Runner** | Start, resume and cancel runs, and answer requests |
| **Creator** | Make and change workflows, schedules and lessons, and read the logs |
| **Admin** | Manage the group's members and settings |
| **Super admin** | Manage the server, all users and all groups |

Your role is in the menu behind the person icon. What it doesn't allow is greyed out: point at it, or press it, and the Studio says which role it takes. A form or page that you can't use says so instead of opening. An admin of your group can change your role. The Studio takes that over within seconds, and what you are typing stays.

A group can also limit what viewers and runners do with [runs that others started](run-workflows.md#follow-a-run).

## Work in several groups

Each group has its own workflows, runs, Inbox and settings. If you are in more than one, the group's name is at the top left:

1. Click it. The list shows your role in each group, and how many requests wait there.
2. Choose a group. The page opens again with its content.

<!-- screenshot: groups | The list of groups with open requests -->
![The list of groups with open requests](images/groups.webp)

The group is part of the page's address. So a link that you send opens in the right group, and two tabs can show two groups. Somebody who isn't in the group sees that nothing was found.

## Make a token

Commands, programs and AI assistants log in with a **token** instead of you. Whoever has it can do what you can, so treat it like a password.

1. Open the menu behind the person icon and choose **Your roles and tokens**.
2. Say what the token is for, such as the name of the computer.
3. Limit it if you can: to one group, or to a lower role than yours.
4. If the program always runs on the same computers, you can write their IP addresses under **Only from**. The token doesn't work from elsewhere, and you are warned if somebody tries. Leave it empty for a laptop.
5. Click **Create token**. The Studio may ask for a token that you have, to be sure that it is you.
6. Click **Copy**. The Studio shows the new token only this once.

If you logged in with a token, the new one ends with that one, at the latest. For one that lasts longer, ask a super admin for a login link, and make the token after you logged in with the link.

<!-- screenshot: tokens | The form for a new token, and the list of tokens -->
![The form for a new token, and the list of tokens](images/tokens.webp)

The list shows when each token was last used. **Revoke** ends one at once, with those that were made with it, for example if you lost the computer. Two weeks before one expires, or later if it was made for a short time, the person icon gets a red dot.

If runs that were started with the token aren't finished, the Studio asks whether to stop them as well. Stop them if you don't know them: without the token, they go on.

Below your tokens, **Changes to your access** says who made or revoked a token for you, made a login link for you or changed your role. If you don't know a token that was made there, revoke it, and the one it was made with.

## See where you are logged in

On the same page, **Where you are logged in** lists the browsers you are logged in with, and from which addresses and with which programs your tokens and logins were used in the last 90 days. Look for what you don't know: an address marked **new**, a program you don't use, or many refused requests.

A red dot on the person icon means that you should look: somebody made a token for you, a token that has ended is still tried, a token was tried from an address that you didn't allow, or a token tried what it may not do.

1. If you don't know it, revoke the token, with its runs. **Log out** ends a browser's login.
2. If it was you, or once you did that, click **I know about this**. The dot goes, and the list stays. In another network, the Studio shows the warnings once more: somebody else can't hide them from you.

Often it is harmless: a program on another computer that still has the old token, or your laptop in another network.

**Log out everywhere**, on the same page, ends your login in all browsers. Tokens go on working.

## Add people to your group

For admins. The person needs a user first, which a super admin makes.

1. Open the menu behind the person icon and choose **Members of the group**.
2. Type the name exactly as the person logs in, and choose a role.
3. Click **Add**.

<!-- screenshot: members | The members of a group with their roles -->
![The members of a group with their roles](images/members.webp)

You can change a role in the list. **Remove** takes the person out of the group at once. Requests that they had claimed are open again.

## Users and groups

For super admins: **Users and groups** in the same menu.

- **Add user** makes a user with a role in a group, and shows their first token once. Instead of the token you can send them a **Login link**, which works once and for a short time.
- **Disable** logs somebody out and stops their tokens until you enable them again. **Delete** removes them for good. What they did keeps their name.
- **Add group** makes a group with its own empty project.
- Deleting a group stops its runs and deletes all of its data, which can't be undone. So you have to type its name.

<!-- screenshot: users | The users with their roles, and the groups -->
![The users with their roles, and the groups](images/users.webp)

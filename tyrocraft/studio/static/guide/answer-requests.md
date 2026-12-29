# Answer Requests

How to answer what runs ask people in the Inbox: approve, edit, reject, or decide what happens after a problem. The first time, the Studio asks for your name there.

## Find what is waiting

Open **Inbox**. The number beside it shows how many items are open.

<!-- screenshot: inbox | The Inbox with one open request -->
![The Inbox with one open request](images/inbox.webp)

- **Open** shows everything that waits, **Mine** what you have claimed, **Unassigned** what nobody has claimed yet, and **Resolved** what is done.
- **Critical**, **High**, **Medium** and **Low** show one severity only. Click it again to see all.

There are three kinds of request:

| Kind | What it asks |
|---|---|
| **question** | A question that is part of the workflow, such as approving a draft |
| **failed step** | A step failed: decide how the run goes on |
| **tool call to approve** | The run wants to do something with an effect outside the Studio: allow it or not |

The Inbox may also list **Workflow recommendations**: suggestions for improving a workflow, for the people who maintain it. No run waits for them. **Acknowledge** takes one off the open list.

## Review lessons

A workflow can learn from what people do for its failed steps: a note that made a step succeed, or an output someone entered. It can also learn from the answers to its requests: a reason you give, or a field that people edited in several runs. An AI assistant connected to the framework can propose lessons too. The Inbox lists them under **Lessons to review**. No run waits for them, and none is used before someone approves it.

1. Read the lesson. Take out names and other confidential data, because it would be sent to the model with every run.
2. Change its words if you like, then click **Approve**. The step is told it from the next run on.
3. **Reject** what was only right for that one run.

An AI assistant can also propose a change, with its reason: other words for a lesson, merging several that say the same, deleting one that doesn't help, or whether to approve a new one. **Accept** makes the change, with your words if you edit them. **Decline** leaves everything as it is. Lessons that a merge would delete are listed first.

## See which runs finished

You don't have to watch a long run: once it ends, **Open** lists it under **Finished runs**. Click it to open the run with its result or its error. **Mark all as read** clears the list.

Failed runs are listed unless you switch them off. For successful ones too, switch on **List successful runs in the Inbox** in **Settings**, under **You**. Both, and what you have read, are kept in this browser only, so others still see the runs in theirs. Dry runs and cancelled runs are not listed.

## Answer a request

1. Click the request. Its question is at the top, with the information you need to decide below it.
2. If several people share the Inbox, click **Claim**, so that nobody else answers at the same time. **Release** gives the request back. You can also answer without claiming. If you log in, tick **Claim its requests for me** when you start a run, or switch it on for all your runs in **Settings**, under **You**. If somebody who holds a request is away, a creator or admin can **Take over**.
3. Click your answer.

<!-- screenshot: request | A request with its question, its answers and the button to claim it -->
![A request with its question, its answers and the button to claim it](images/request.webp)

The buttons depend on the workflow. The run goes on as soon as you have answered, and an answer can't be changed afterwards.

**What an answer also allows.** Some requests say *Approve also approves* and show what the run will do next, such as a booking with its amount. If you approve, exactly that is done without another request. If something about it changes, or its values aren't known yet, you are asked again.

**Answers with a form.** Some answers, such as *Edit and approve*, open a form first. Fields may already be filled in, for example with the draft, and those marked * are required. The small buttons beside a field's name copy its value, paste into it, or fill a text field from a text file. Nothing is sent until you click **Submit**; if something is missing or wrong, the Studio says what.

<!-- screenshot: edit-answer | The form of Edit and approve, filled in with the drafted reply -->
![The form of Edit and approve, filled in with the drafted reply](images/edit-answer.webp)

**Red answers**, such as *Reject*, stand apart because they make the step fail, which usually ends the run as *failed*. If there is no form to fill in, you are asked to confirm.

## Answer on the run's page

If you are already on the page of a run that waits, its question is at the top: answer it there, with the same buttons. Some workflows ask in a **chat** instead. Type your answer in the message box and send it; other choices show as buttons.

## If you can't answer

- **"Claimed by …: only they can answer"**: someone else has it. Ask them to answer or to click **Release**.
- **Times out** beside the request says until when you can answer, and what happens then.
- **The request is gone from Open**: it was answered, timed out, or its run was cancelled. Look under **Resolved**; the request's **History** shows who did what.

# Getting Started with the Studio

What the Workflow Studio is for, the words it uses and your first steps in it. You need a web browser and the Studio's address, which the person who set it up can give you (setting it up: [Workflow Studio](../../../../docs/guide/studio.md)).

## What the Studio does

The Studio runs **workflows**: step-by-step tasks in which an AI model does part of the work and people decide where it matters. This guide uses *Reply Approval* as its example: the model drafts a reply to a customer's message, then a person approves, edits or rejects it. Your Studio lists other workflows, but they all work the same way.

Workflows learn from use: steps learn from their mistakes, and the Studio suggests improvements from what happened in the runs. [You decide](track-quality.md#use-the-recommendations) which ones to make.

| Word | Meaning |
|---|---|
| **Workflow** | The recipe: which steps run, in which order |
| **Step** | One part of a workflow: a task for the AI, a tool, a question to you. Definitions call it a *node* |
| **Run** | One execution of a workflow, with its own input and result |
| **Dry run** | A trial with placeholder answers, without a model |
| **Inbox** | Where runs wait for a person's answer |
| **Request** | One thing in the Inbox that waits for a person. The API calls it an *escalation* |

A new Studio lists the **First steps** on its Runs page: your name, a model, and a first run. Each one is ticked off when it is done, and the list goes away with the first run.

## Set your name

If you log in, the Studio knows your name: skip this. Your name and **Log out** are behind the icon at the top right. What you may do depends on [your role](roles-and-groups.md).

Without a login, do this first: without a name you can't answer requests or cancel runs.

1. Open **Settings** (the gear at the top right).
2. Type it under **Your name**. It is saved as soon as you leave the field.

<!-- screenshot: your-name | The settings under You, with a name filled in -->
![The settings under You, with a name filled in](images/your-name.webp)

Your name is recorded with everything you claim, answer or cancel. It is not a login: the Studio doesn't check who you are. It is kept in this browser only, so set it again when you use another browser or computer.

On the same page you can choose a light or dark theme, and **Notify me of new Inbox items** to get a browser notification while the Studio is open in a tab.

## Set up a model

Steps that an AI does need a model. Without one you can still start dry runs, and workflows that only use tools and people.

1. Open **Settings** and click **Project**.
2. Under **Model**, enter the **Base URL** of the server, such as `http://localhost:8000/v1`, and click **Save**.
3. The Studio lists the models that the server offers: choose the **Default model** and save again. If the server can't be reached, the page says why.

If the server needs a key, whoever runs the Studio sets it before starting it: it never goes through the browser.

## Find your way around

| Section | What you find there |
|---|---|
| **Runs** | Everything that ran or is running, newest first |
| **Workflows** | The workflows you can start |
| **Schedules** | Workflows that start by themselves |
| **Analytics** | How well each workflow does over time |
| **More** | Logs (technical messages, for whoever looks after the Studio) and Schemas |
| **Inbox** | Requests waiting for a person, and runs that finished; the number shows how many items are open |
| **Settings** (the gear) | **You**: your name and preferences. **Project**: the model, folders and limits, for everyone |

In a narrow window the sections show as icons, and on a phone they are at the bottom of the screen.

The **?** at the top right opens the part of this guide for the page you are on, in a new tab.

Left of it, **Live** means that the page updates by itself, so you don't need to reload it. **Reconnecting…** means that the Studio can't be reached at the moment, and **Idle** that this page doesn't change by itself.

## Try a dry run

A dry run is a safe way to see how a workflow behaves: no model is used, and every AI step gives a placeholder answer. Tools that change something are never called; calculations and conversions with the basic tools are real.

1. Open **Workflows** and click **Run** beside a workflow.
2. Choose **Dry run**.
3. Leave the example input as it is and click **Start dry run**.

The run's page opens and shows each step as it finishes. If the workflow asks a person, the question appears on the same page: answer it there and the run goes on.

## Next steps

- [Answer requests](answer-requests.md) in the Inbox
- [Run a workflow](run-workflows.md) with your own input, or on a schedule

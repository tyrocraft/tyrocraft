# Create a Workflow

How to make a workflow of your own: describe it in a chat or start from an existing one, adapt it, try it and save it. Open **Workflows** and click **New workflow** to begin. In a Studio with [roles](roles-and-groups.md#what-your-role-allows), this takes the role *creator*.

<!-- screenshot: new-workflow | The ways to start a new workflow -->
![The ways to start a new workflow](images/new-workflow.webp)

| Start with | When |
|---|---|
| **Describe it** | You know what you want done, but not how to build it. The best way for a first workflow |
| **Start from a template** | One of the ready-made templates, from *Starter* to *Advanced*, or a workflow of yours is close to what you need. You get a copy; the original stays as it is |
| **Blank canvas** | You want to build it step by step yourself |
| **Import JSON** | Someone sent you a workflow as a file or text |
| **Import BPMN** | You have a drawing of the process from [bpmn.io](https://bpmn.io) or another BPMN tool |

## Describe it in a chat

This needs an AI model: without one, only a dry run can start, which doesn't build anything useful.

1. Click **Describe it**. The page of *Clarify and build a workflow* opens: choose **Real run** and start it.
2. Describe the task in your own words and click **Send**. Say what goes in, what should come out, and where a person should decide.
3. Answer the questions. The number beside the message box shows how clear the task is, up to 100.
4. When the assistant proposes the task, click **Build**, or write what to change.
5. Wait until **Your workflow** shows the finished workflow. You can leave the page and come back to it from **Runs**.
6. Click **Create as new workflow**. It opens in the editor: check it, try it and save it as described below.

After 20 messages the assistant builds from what it knows so far.

### A workflow without a model

Tick **without_model** before you start if the finished workflow must run without an AI model: it then only calls tools, asks people, and follows conditions and loops. This suits work with exact rules, such as calculating, converting or looking things up. The assistant asks for the exact rules and values. If a step still needs a model, for example to write a text, the build fails and names the step and the reason. Building needs a model in any case.

**Import BPMN** has the same choice: **Must run without a model**.

### Use workflows you already have

A new workflow can run one of yours as a step, instead of having the step built again. Say which ones may be used:

1. Open **Settings** and find **Workflow builder**.
2. Switch on the workflows that others may use as a step, and click **Save**. One that can't be used says why.
3. Describe the new task as usual. The assistant's result uses a workflow if it does a part of the task, and you can ask for it: *first clarify the request with our clarification workflow*.

A workflow is chosen by its name and description, so write into the description what it is for. If you improve it later, the workflows that use it get the new version by themselves, as long as what goes in and what comes out stays the same.

## Import a BPMN process

This needs an AI model, which writes the instructions for each step. The steps, their order and the branches are taken from your drawing.

1. Click **Import BPMN** and upload the `.bpmn` file. The steps found in it are listed.
2. Check **The workflow will not have**, if it is there: these parts of the drawing can't be built, such as a timer or an arrow back to an earlier step. Change the drawing and upload it again, or go on without them.
3. If the drawing calls other processes, check **Calls of other processes**: choose the workflow that each call runs, or **Leave out**. You can choose from the workflows switched on under **Settings**, **Workflow builder**.
4. Click **Clarify and build**. A chat asks about what the drawing leaves open, such as what goes in and how a decision is made. Answer, and click **Build** when you are done. The chat can't add or remove steps: change the drawing for that, or edit the finished workflow. To skip the chat, click **Build without questions**.
5. Wait until **Your workflow** shows the result, and click **Create as new workflow** to check, try and save it.

A file downloaded with **BPMN** from a workflow's page needs neither a model nor a build, as long as its steps and arrows weren't changed: click **Open in the editor**.

To get a good result:

- Give every task a name that says what happens, and write details into its documentation.
- Name every gateway as a question, such as *Amount over 1,000?*, and its arrows as the answers.
- Use a **user task** for what a person does. They are [asked in the Inbox](answer-requests.md). All other tasks are done by the AI model.

## Edit the steps

The editor shows the steps as a graph. Everything you change is checked at once: **valid** at the top means that the workflow can run, **problems** are listed on the right. Click one to go to its step.

<!-- screenshot: editor | The editor with a workflow's graph -->
![The editor with a workflow's graph](images/editor.webp)

| To | Do this |
|---|---|
| Change a step | Click it and edit its form on the right, such as its instructions to the model (the system prompt) |
| Add a step | Click its type under **Add a step**. It is placed after the selected step |
| Reuse a step | Choose a workflow and a step under **Reuse** and click **Copy**. Then check where its input comes from |
| Make a step wait for another | Drag the earlier step onto the later one |
| Put a step into a group or loop | Drag it onto the group or loop and choose **Move … into …**. Drag it onto the empty canvas to take it out |
| Remove a step or a line | Click it and press Delete |
| Undo | Ctrl+Z, or the arrow at the top |

The types you need most are **Task (LLM)**, a step the AI model does, and **Human**, a step that [asks a person](answer-requests.md). What is passed from step to step is under **Inputs** in a step's form: each input copies something (**from**) or is fixed (**value**). For branches you also need the **JSON** view: ask a developer if you aren't used to it.

Your draft is kept in this browser until you save or discard it, also when you close the page. There is only one draft at a time, so save it before you start another.

## Try it and save it

1. Click **Dry run** to [try the steps](getting-started.md#try-a-dry-run) without a model.
2. Click **Save as…**, check the name and click **Save**.
3. Open the saved workflow and [start a real run](run-workflows.md#start-a-run).

Both buttons work only while the workflow is valid.

## Change a saved workflow

Open it under **Workflows**:

- **Edit** opens a copy with the next version number. Save it as a new version.
- **Edit a copy** is the same for a prebuilt workflow or an example, which can't be changed itself.
- **More**, then **Duplicate** opens a copy as a separate workflow.

A [schedule](run-workflows.md#run-on-a-schedule) keeps using the workflow file chosen in it, so choose the new version there if you saved it under a new name.

To see a workflow in bpmn.io or another BPMN tool, use **More**, then **Download as BPMN** on its page. The file has the whole workflow in it, also the instructions to the model, so others can import it too. You can rename and move steps there and bring it back with **Import BPMN**. If you add, remove or reconnect steps, it has to be built anew. **Download the BPMN diagram** gives just the drawing, to share it.

To give a workflow to someone else, use **More**, then **Download self-contained** on its page: the file it downloads has everything the workflow needs. They open it with **Import JSON**.

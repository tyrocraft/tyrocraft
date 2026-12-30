# Track Quality

How to see whether your workflows do well, notice when one gets worse, and use the Studio's recommendations. Open **Analytics**.

## See how all workflows do

Each row is a workflow with its last finished runs. Dry runs, cancelled runs and runs that aren't finished don't count.

| Column | Meaning |
|---|---|
| **Success rate** | How many of the finished runs succeeded. Runs that a person rejected don't count: they worked. They are shown as *rejected*, and a step's rejections have a rate of their own |
| **Duration p50 / p95** | Half of the runs were faster than the first value, and 95 of 100 were faster than the second |
| **Tokens p50 / p95** | The same for the amount of text the AI model processed, which usually decides the cost |
| **Degrading** | The steps that do worse than before |
| **Recommendations** | How many recommendations there are for this workflow |

Workflows that are getting worse come first. **–** means that there are too few runs to say, not that something is wrong: give it a few more runs.

An arrow beside a rate means that it moved clearly in the newest 10 runs compared with those before. Red means worse. Point at it to see both values.

## Look at one workflow

Click a workflow to see how it developed. Beside the heading **Workflow** you choose how many runs the charts cover.

<!-- screenshot: analytics | The Analytics page of one workflow, with its charts -->
![The Analytics page of one workflow, with its charts](images/analytics.webp)

- Each point in a chart sums up 10 runs. A chart is red while its value is getting worse, and a dashed line marks a new version of the workflow. If a rate drops right after one, that change is the likely cause.
- **First-pass rate** shows how often the model's answers were usable at the first attempt. When it falls, runs may still succeed, but they take longer and cost more.
- **Steps** lists the steps, with those getting worse first. Click one to see its charts and its most frequent errors.

## Use the recommendations

When the runs show clearly enough what would help, the workflow's page lists it under **Recommendations**, with the evidence. New ones also appear in the **Inbox**.

- **A button with the change**, such as *Try …* with the name of a model, opens a copy of the workflow with that change made. Nothing changes until you [save it](create-workflows.md#try-it-and-save-it).
- **Another model** is recommended because its answers had the right form more often. That doesn't mean that they were better: read some answers of both models first. If a step shows people these answers, and they edit or reject the other model's clearly more often, the Studio doesn't recommend it. It needs at least 10 decisions on each model for that.
- **A new limit**, such as *Raise it to 150*, is recommended when a condition asks a person and they nearly always approve. After the change some cases, picked at random, still go to a person. If too many of them aren't approved, the Studio recommends to go back.
- **A check before asking** is recommended when people often reject for the same reason, such as a missing receipt. If a field was empty in these cases, a button lets the step reject them itself; some, picked at random, still go to a person. It works best when they choose the reason from a list: if a step has none, the Studio recommends one, with a button to add it.
- Recommendations without such a button, for example to improve a step's instructions, need someone to edit the workflow.
- **Speed** recommendations say how much time a run could save at best, and which steps take the most. Before you apply one, check that steps which write or send something may run in another order.
- A recommendation can also come from an AI assistant: its reason is shown below it, and it may include the whole new instructions for the step. Read them before you save the copy, and take out confidential data.
- **Use in the ticked steps** gives new instructions to every step you tick, also in other workflows, and saves those workflows at once. The steps then share the instructions, under the name you choose. You see this when the Studio keeps your workflows in its store.
- **Mark as applied** tells the Studio that you made such a change yourself. The recommendation only returns if the runs after it show the same problem. When you save a copy opened with the button, this happens by itself.
- **Dismiss** hides one recommendation until the numbers behind it change clearly.
- If too many of them turn out to be nothing, raise **Certainty** in the settings, under *Recommendations*. It then takes more runs to notice a real difference.
- **Acknowledge** takes the workflow's recommendations off the open Inbox list, and they stay on this page.

After a change, look here again once the new version has run at least 10 times. **Decisions**, at the end of the page, compares the step before and after each change you applied. For a speed recommendation it also compares the typical run time, with the number of runs: longer inputs take longer too. It also shows how often people agreed with the Studio's suggestions. If they declined nearly all of the latest ones of a kind, the Inbox no longer shows new ones, and this list says *Held back*. Choose **Show again** to give them another chance; after 30 days they get one by themselves.

## Look after the lessons

Steps learn from their mistakes: when a model's answer had to be rejected, the step is told so in later runs. The workflow's page lists these **Lessons** at the end, with how often the mistake was made and whether the lesson helped. A lesson is dropped by itself once the mistake stays away.

- **Reword** changes what the step is told.
- **Pin** keeps a lesson for good, even after someone changes the step's instructions. The step is always told it, so the Studio can't tell whether it helps.
- A lesson you approved in the Inbox stays until you delete it. If the step does no better with its lessons than without them, delete it.
- **Delete** removes it. If the mistake is made again, it is learned again.
- If the page offers to delete lessons from an earlier version, do so: they may quote data of your runs. They are not used any more.

## Let the Studio suggest improvements

Once a week, the Studio reviews the workflows that have new errors or new lessons, and suggests what would help: clearer lessons, fewer duplicates, or better instructions for a step. You find the suggestions in the **Inbox** and on the workflow's page, with the reason for each. Nothing changes until someone accepts them.

- It uses the model from the settings. Without one, it waits.
- **Schedules** lists it as *Improve workflows*. *Improve shared nodes* does the same for steps that several workflows have in common. Change their time there, or switch them off.
- To leave out one workflow, open a copy on the **Create** page and clear *Review this workflow on a schedule* in its **Memory** card.

## See whether learning works

Admins open **Learning** in the menu **More**. The page has two parts, which are never added up:

- **Your real workflows**: whether lessons help, whether improvements that you applied help, and whether people accept suggestions, from your own runs. For improvements it compares before with after, so something else that changed at the same time counts too. **Download to share** saves a report without names, prompts or data.
- **Evaluation**: runs test cases that come with the Studio, with and without learning, on your model. It says nothing about your own workflows, but it doesn't need weeks of work for an answer.

To evaluate:

1. Choose the question: whether lessons help, or whether the suggestions of the scheduled improvement would help if somebody accepted them all. Then the cases and the model. The page says how many runs that takes at most. Each asks the model at least once, which can cost money.
2. Click **Start evaluation** and confirm. One evaluation runs at a time, and you can leave the page.
3. Read the report once it has ended. **No clear difference** is an answer too. **Compare with** shows it next to another evaluation, and **Download** saves it.

**Cancel** stops after the run in progress. **Continue** goes on where a cancelled or failed evaluation stopped, unless the Studio was updated or its model server changed since.

Evaluations never show up in your runs, numbers, lessons or Inbox.

## Why some executions run without lessons

Some executions run without their lessons on purpose, so that the Studio can tell whether lessons help: about half of a step's first 500, later one in ten. Their page says *control group*. If lessons do harm, the Inbox recommends switching memory off for the step. To choose another share for a workflow, open a copy on the **Create** page and change it in the **Memory** card.

The workflow's analytics page gives the answer under **Do lessons help?**, and so do the details of each step: *Lessons help*, *Lessons do harm*, *No clear difference* or *Not enough runs yet*. It often takes several hundred executions to tell, so choose a longer range of runs if there are more. The answer is about how often the model's answers were valid at the first attempt, not about how good they were.

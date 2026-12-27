# When a Run Fails

How to find out why a run stopped, and whether to resume it, start it again or ask for help.

## Find the reason

Open the run under **Runs**; **Failed** shows only those that failed. The box at the top names the step it failed at and the cause. **Full error** shows all of the message, if there is more.

<!-- screenshot: failed-run | The page of a failed run, with the reason and the buttons to go on -->
![The page of a failed run, with the reason and the buttons to go on](images/failed-run.webp)

The failed step is already selected: beside the graph you see what it received and its error.

| What you see | What it usually means | What to do |
|---|---|---|
| *… chose 'reject', which fails the node* | A person rejected it: nothing is broken, and the run is shown as *rejected* | Start again with a better input, or leave it |
| The model or its server can't be reached, or an error with a number such as (429) or (503) | The AI service is down or overloaded | Wait a little, then **Resume** |
| An error with (401) or (403) | The Studio may not use the AI service | Ask the person who looks after your Studio |
| The answer doesn't fit the schema, or a required field is missing | The model's answer wasn't usable | **Resume**. If it happens often, the step's instructions need work |
| A timeout or a used-up token budget | The run took too long or too much | **Resume**: both limits start afresh |
| **Abandoned** | The program that ran it stopped | **Resume** |

## Go on, or start again

| Button | What it does | Use it when |
|---|---|---|
| **Resume** | Goes on where the run ended. Finished steps and given answers are kept | The cause was temporary or is fixed |
| **Resume from…** | Goes on from an earlier step, or with a changed version of the workflow | An earlier step gave a poor result, or the workflow was corrected |
| **Re-run** | Opens the workflow with the same input, to start from the beginning | The input was wrong |

**Resume** and **Resume from…** start a new run, which links to the old one. The old one stays as it is.

With **Resume from…** you first see a list of the steps: **Reused** steps keep their result, those marked **Runs** run again, and **Why** says why. Nothing starts until you click **Resume with version …**.

If a notice above the graph says that a step **may repeat what it already did**, it had already done something outside the Studio, such as sending a message. Check whether that may happen twice before you resume.

There is no **Resume** if the run ended before its first step or too long ago (after 30 days, unless your Studio is set differently). Use **Re-run** then.

## Stop a run

Click **Cancel run** on the run's page. A run that waits for a person stops at once, any other before its next step, and its open requests are withdrawn. What it has already done outside the Studio is not undone. You can resume a cancelled run later.

## Ask for help

Send the person who looks after your Studio the address of the run's page, or its ID: the long code at the end of the box at the top. With it they can find everything that was recorded.

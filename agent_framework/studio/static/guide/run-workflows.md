# Run a Workflow

How to start a workflow with your own input, follow it, read its result, and run it on a schedule.

## Start a run

1. Open **Workflows**. Search by name or description, or narrow the list to **Yours**, **Prebuilt** (the workflow builders that come with the Studio) or **Examples** (small workflows to try and copy).
2. Click **Run** beside the workflow. Its page opens, with **Run this workflow** on it.
3. Choose **Real run**, which does the work, with the AI model if the workflow needs one, or **Dry run**, which only [tries the steps](getting-started.md#try-a-dry-run).
4. Fill in the input. Fields marked * are required.
5. Click **Run with …** (the name of the model; only **Run** if the workflow needs none) or **Start dry run**.

<!-- screenshot: run-panel | The panel Run this workflow, with its input filled in -->
![The panel Run this workflow, with its input filled in](images/run-panel.webp)

You don't have to type everything:

- **Example** fills in the workflow's example.
- **From a past run…** uses the input of an earlier run.
- **Paste** and **Upload** above the form fill in the whole input, if someone gave you one as JSON. **JSON** instead of **Form** shows it as text.
- The small buttons beside a field's name copy its value, paste into it, or fill a text field from a text file such as `.txt` or `.md`. A long text can be downloaded too.

If the run can't start, the reasons are listed under the button. **Run (needs a model)** means that the workflow has AI steps but no model is set up: ask the person who looks after your Studio.

## Follow a run

The run's page opens by itself, and the run goes on if you close it. To come back, open **Runs**.

<!-- screenshot: runs | The Runs page with a waiting, a failed and a succeeded run -->
![The Runs page with a waiting, a failed and a succeeded run](images/runs.webp)

| Status | Meaning |
|---|---|
| **queued** | Waiting to start |
| **running** | Working |
| **waiting** | Waiting for a person: [answer the request](answer-requests.md) |
| **succeeded** | Finished, with a result |
| **failed** | Stopped by an error or by an answer such as *Reject* |
| **cancelled** | Stopped by a person |
| **abandoned** | The program that ran it stopped before it was finished |

The buttons above the list show one group at a time: **Running** includes queued runs, **Waiting** shows those that wait for a person, and **Failed** includes abandoned ones. **Hide dry runs** leaves out the trials. The small shapes under **Route** are the run's steps: green is done, red failed and orange waiting. Point at them to see their names.

## Read the result

<!-- screenshot: run-result | The page of a run that succeeded, with its graph -->
![The page of a run that succeeded, with its graph](images/run-result.webp)

The box at the top of the run's page says what happened. Below it:

- **Input & output** has what went in and the result, as a form with a copy button for each field, or as **JSON**. **Copy** and **Download** for all of it are in the corner of each.
- **Graph** shows the steps. Click one to see what it received and what it answered.
- **Timeline** shows how long each step took.

The result of a dry run contains placeholders: don't use it as an answer.

To run the workflow again, click **Re-run**: its page opens with the same input filled in, so that you can change it first.

## Run on a schedule

A schedule starts a real run by itself, such as every weekday at 9:00.

1. Open **Schedules** and click **New schedule**.
2. Choose the **Workflow**.
3. Choose under **When** how often it runs, and at what time. The Studio shows the next times.
4. Choose your **Time zone**, such as `Europe/Berlin`, unless the one shown is right.
5. Check the **Input**, filled in as for a single run: every run gets the same.
6. Click **Create schedule**.

<!-- screenshot: schedule | The form of a new schedule for every weekday at 9:00 -->
![The form of a new schedule for every weekday at 9:00](images/schedule.webp)

For other times choose **Custom (cron)**. Its five parts are minute, hour, day of the month, month and day of the week; `*` means every:

| Cron | Runs |
|---|---|
| `0 9 * * *` | Every day at 9:00 |
| `0 9 * * 1-5` | Every weekday at 9:00 |
| `30 7 * * 1` | Every Monday at 7:30 |
| `0 8 1 * *` | On the first of every month at 8:00 |
| `0 * * * *` | Every hour |

Good to know:

- Schedules only work while the Studio is running. Runs missed while it was stopped are not made up.
- *Improve workflows* and *Improve shared nodes* come with the Studio: they [suggest improvements](track-quality.md#let-the-studio-suggest-improvements) once a week. They are the exception to the rule above: a missed run starts with the Studio. You can change them, switch them off or delete them.
- If the last run is still active when the next one is due, the next one is skipped, unless you choose **Allow overlapping runs**.
- If a workflow usually takes longer than the time between its runs, the schedule is refused: choose a longer interval or allow overlapping runs.
- Switch a schedule off under **Enabled** to pause it, or **Delete** it. **Last run** shows whether it started, and why not.

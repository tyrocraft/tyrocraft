# Evaluating Lessons

An evaluation shows for a model whether [lessons](running-workflows.md#agent-memory) or [suggested improvements](#evaluate-the-improvement-workflow) help, on test cases and under equal conditions. This page says how to run one, how to read its report and how to bring your own cases.

> **Experimental.** Evaluations may change in any version ([levels](public-api.md#stable-and-experimental)).

The [analytics](analytics.md#do-lessons-help) answer the same question from your real runs. An evaluation can be repeated, also compares *correct* answers, and doesn't have to wait for real work. It says nothing about whether people can live with learning.

## Run it

```bash
python -m tyrocraft.scripts.check_lessons --base-url http://localhost:8000/v1 --model NAME
```

1. **Learn.** The model works on the training cases with memory on. If it makes no mistake there, nothing is learned and that workflow's comparison is left out.
2. **Compare.** Each test case runs without and with these lessons, in turns. Nothing more is learned now.
3. **Judge.** Code judges each run, never a model.
4. **Report.** `report.md` and `report.json` in the folder `--out` (default `lessons-check`).

The three bundled workflows take up to 240 runs, so mind the cost. `--only support_ticket` evaluates one of them, `--repeat` sets how often each test case runs with and without lessons (default 3). The API key comes from the variable `OPENAI_API_KEY`.

**Going on.** After an interruption the same command goes on where it stopped; a test case that got no answer from the model is tried again. A training case isn't once the comparison has begun, as the lessons have to stay the same; the report names it. With another model, version, server, number of repeats or other cases, it refuses: take another `--out`.

**Comparing two evaluations.** `--compare other/report.json` adds what differs between the two reports, their settings included.

**In the Studio**, admins start and read evaluations of the bundled cases under [Learning](studio.md#does-learning-work).

The exit code is 0 when the report is complete, whatever its answer, else 1.

## Evaluate the improvement workflow

With `--evaluate improvements`, and another `--out`, the question is whether what [scheduled improvement](improvement.md) suggests helps, if a person accepted it all:

1. **Learn** from the training cases, as above.
2. **Suggest.** The model step of `improve_target.json` reviews each workflow, once, with the evidence and the limit (3 suggestions) of a scheduled review. It is left out where a schedule would find nothing to review.
3. **Apply** its suggestions to a copy: lesson changes, new lessons and prompts. A change of an output schema isn't applied, as the workflow describes it only in words. So both sides are judged by the same schemas, and a looser one can't pass for an improvement.
4. **Compare** the original with the copy, both with their lessons. Lessons learned from errors belong to a prompt, so a new prompt starts without them, as it would in your project.

The report lists every suggestion, whether it was applied, and why not. "No suggestion was applied" is a result too. Whether people accept suggestions is in [your project's evidence](learning.md#your-projects-evidence). The three bundled workflows take up to 243 runs.

## Read the report

| Title | Meaning |
|---|---|
| Lessons help | Clearly more answers were valid at the first try, and there was no clear drop of correct ones |
| Valid more often, but correct less often | Don't rely on these lessons |
| Lessons do harm | Clearly fewer answers were valid at the first try, or fewer were correct |
| No clear difference | A difference of more than 10 points either way is unlikely |
| Not enough cases to tell | Fewer than 10 test cases, or they vary too much. More cases help, more repeats hardly do |

- **Valid at first try**: every step's first answer satisfied its output schema. This is what lessons from errors are for.
- **Valid in the end**: also after retries. **Answers** and **Tokens** say what that cost.
- **Correct**: the output has the case's expected values. "Not checked" means that no case has any.
- **The interval** (95%) is that of the mean difference per case (Student's t). Each case counts once, as repeats of one case tell little about others. The answer for a single workflow rests on fewer cases, and among several some differ by chance.
- **Check these cases** lists those that were never correct: they are too hard, or their expected values are wrong.

A result holds for this model and these cases. It says that first answers are valid more often, not that they get better in content. Change cases only by what runs *without* lessons show: whoever adapts them to the comparison picks the result.

## Your own cases

Make a folder with two files, or several such folders in one, and name it with `--cases`:

- `workflow.json`: the workflow. It has to be deterministic apart from the model: human, tool, function and workflow nodes, steps with tools and random checks (`control`) are refused. Schemas and prompts are best inline ([export](project-assets.md) does that).
- `cases.json`: at least one training case, and at least 10 test cases for an answer:

```json
{
  "training": [{"name": "late refund", "input": {"ticket": "My refund is late."}}],
  "test": [
    {
      "name": "double charge",
      "input": {"ticket": "I was charged twice."},
      "expected": {"category": "billing"}
    }
  ]
}
```

- `expected` is optional: the fields of the workflow's output that have **one** right value, set by a person. Other fields are ignored, lists have to be equal. Leave out what can be said in several ways.
- What holds for every answer, such as a length or a pattern, belongs in the output schema.
- No input may appear twice, least of all in both lists: that would only show that the model repeats itself.
- Take cases that the model gets wrong at times. Where every answer is valid at the first try, lessons can't help.

The lessons, runs and results are in `evaluation.sqlite` in the folder `--out`. Your project's store isn't touched.

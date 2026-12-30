# Handover: learning evaluation (umbrella #140)

Temporary: removed before `integration/learning-evaluation` goes to `main`. Plan and decisions:
the plan comment on #140. Each step: branch `task/<issue>-<topic>` from the integration branch,
PR into it, `scripts/ci_local.sh` green on the head, summary as PR comment, second look if
CLAUDE.md asks for it, merge, update this file. Steps are strictly sequential.

| Step | Issue | State |
|---|---|---|
| 1 Evaluation core, script, cases | #133 | merged (PR 147); real run open |
| 2 A project's own evidence | #134 | in progress, `task/134-learning-report` |
| 3 Studio page | #145 | open |
| 4 Improvement workflow's suggestions | #146 | open |

## What the next step needs to know

### From step 1 (#133)

- Core: `application/evaluation.py`. `Evaluation(store, case_sets, client, model, repeat, base_url)`
  checks and claims the store when made; `run()` is an iterator with one `Progress` per run (to
  cancel: stop iterating; to go on: make it again on the same store); `report()` works at any time,
  `as_markdown(report, earlier)` renders it. `load_case_sets(BUNDLED_CASES, only)`.
- For another kind of evaluation: override `_variants` (definition and memory of the baseline and
  the variant), `titles` and `kind`. The texts of `as_markdown` still say lessons.
- The store must be the evaluation's own; one with runs but no evaluation is refused (`_claim`).
  Results are records of their own (`evaluation_results`), as payloads of runs may be cut.
- `control_share` is at most 0.5 by schema: the baseline uses the memory `NoLessons`.
- Public now: `analytics.run_first_pass`, `lessons_effect.verdict`, `paired_interval`, `t_score`.
- A failed request is no answer: not stored, tried again; 3 in a row stop the evaluation.

### Lessons learned

- `ci_local.sh` takes about 10 minutes, pytest 8 of them: run it in the background, don't touch
  the working tree meanwhile (it tests what is there), and prepare the next step by reading.
- Run `mypy` and the touched tests first; docs need `generate_docs` (README's index).
- New bundled JSON is packaged by itself; the pull request template has three headings.

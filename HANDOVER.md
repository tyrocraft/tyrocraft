# Handover: learning evaluation (umbrella #140)

Temporary: removed before `integration/learning-evaluation` goes to `main`. Plan and decisions:
the plan comment on #140. Each step: branch `task/<issue>-<topic>` from the integration branch,
PR into it, `scripts/ci_local.sh` green on the head, summary as PR comment, second look if
CLAUDE.md asks for it, merge, update this file. Steps are strictly sequential.

| Step | Issue | State |
|---|---|---|
| 1 Evaluation core, script, cases | #133 | merged (PR 147); real run open |
| 2 A project's own evidence | #134 | merged (PR 148) |
| 3 Studio page | #145 | merged (PR 149) |
| 4 Improvement workflow's suggestions | #146 | in progress, `task/146-evaluate-improvements` |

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

### From step 2 (#134)

- `application/learning.py` gives the report of a project (operation `learning_report`, route
  `GET /api/analytics/learning`, CLI `tyrocraft learning report`): what admins see on the page.
- It is about real runs only: whatever an evaluation stores must stay out of it.
- A new operation needs: model, use case, protocol, route, role, contract test, MODULES/HELPERS in
  `test_client_local.py`, route count in `test_api.py`, a call in `test_api_models.py`,
  `generate_docs`.

### From step 3 (#145)

- `application/evaluations.py` runs an evaluation as a job of the worker, in `PartOfStore`
  (`<evaluation_id>/…`). Every write of the worker checks that the evaluation is still this job's.
- `_active` and `_stop` stand for it where runs are stopped (token revoked, group deleted).
- Page: `studio/static/learning.js`; its tables share the page's grid (`gridColumns`).

### Lessons learned

- Run all `test_studio*.py`, `test_resume_runs.py` before the full CI: a new page or script is listed
  in `test_studio.py` and `test_studio_ui.py`, and tests call `execute_job` directly.
- A browser test that logs in waits for `?group=` before it reads the page.
- What changes the form of a stored record or report reads the earlier form too, with a test.

- Read `.ci_local.md`, not only the exit code of a wrapper, before calling a run green.
- Tests with `-n` need `--dist loadgroup` where they count routes; don't load the machine while CI runs.
- Responses with a time of their own have to be left out where `test_runs_of_others.py` compares.
- Old records lack new fields: use `.get`, and test one without them.
- In `test_studio_users.py` new pages go last in `_pages`.

- `ci_local.sh` takes about 10 minutes, pytest 8 of them: run it in the background, don't touch
  the working tree meanwhile (it tests what is there), and prepare the next step by reading.
- Run `mypy` and the touched tests first; docs need `generate_docs` (README's index).
- New bundled JSON is packaged by itself; the pull request template has three headings.

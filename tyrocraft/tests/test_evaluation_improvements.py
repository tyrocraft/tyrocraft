"""The evaluation of the improvement workflow's suggestions (#146), with a stand-in for the model."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from tyrocraft.application.errors import ApplicationError
from tyrocraft.application.evaluation import BUNDLED_CASES, as_markdown, load_case_sets
from tyrocraft.application.evaluation_improvements import ImprovementEvaluation
from tyrocraft.core.nosql_engine import open_store
from tyrocraft.scripts import check_lessons
from tyrocraft.tests.test_evaluation import GOOD, Model, _tickets

PROMPT = "Sort the ticket. MAGIC: the subject has at most 40 characters."
FLOW, NODE = "evaluation_sort_ticket", "sort_ticket"
RUNS = 2 * 12


class Improver(Model):
    """Breaks a rule until its prompt says MAGIC; as the analyst it gives ``suggests``."""

    def __init__(self, magic: str = "MAGIC", errors: bool = True, **suggests: Any) -> None:
        super().__init__(helped=False)
        self.magic, self.errors, self.suggests = magic, errors, suggests
        self.reviews: List[Dict[str, Any]] = []
        self.silent = False

    def _create(self, **request: Any) -> Any:
        prompt = json.dumps(request["messages"])
        if "max_suggestions" in prompt:
            if self.silent:
                raise RuntimeError("connection refused")
            self.reviews.append(request)
            empty = {"lesson_changes": [], "new_lessons": [], "recommendations": []}
            return self._answer({"summary": "Looked at it", **empty, **self._filled(prompt)})
        if self.magic in prompt or not self.errors:
            return self._answer(GOOD)
        return super()._create(**request)

    def _filled(self, prompt: str) -> Dict[str, Any]:
        return self.suggests

    @staticmethod
    def _answer(answer: Any) -> Any:
        message = SimpleNamespace(content=json.dumps(answer), tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(total_tokens=10),
        )


def _recommend(kind: str = "prompt", priority: int = 1, **more: Any) -> Dict[str, Any]:
    texts = {"change": f"Change the {kind}", "reason": "Too long in 2 of 4 runs"}
    prompt = {"system_prompt": PROMPT} if kind == "prompt" else {}
    where = {"workflow_id": FLOW, "node_id": NODE}
    return {**where, "kind": kind, "priority": priority, **texts, **prompt, **more}


def _evaluation(model: Any, store: Any = None) -> ImprovementEvaluation:
    return ImprovementEvaluation(store or open_store(), [_all_training()], model, "m", 1)


def _all_training() -> Any:
    [found] = load_case_sets(BUNDLED_CASES, ["support_ticket"])
    return _tickets(training=found.training)


def _finished(evaluation: ImprovementEvaluation) -> Dict[str, Any]:
    for _ in evaluation.run():
        pass
    return evaluation.report()


def test_a_better_prompt_is_applied_to_a_copy_and_helps() -> None:
    model = Improver(recommendations=[_recommend()])
    evaluation = _evaluation(model)
    report = _finished(evaluation)
    assert (report["title"], len(model.reviews)) == ("Suggestions help", 1)
    first = report["numbers"]["first_try"]
    assert (first["baseline"], first["variant"]) == (0, 1)
    assert report["runs"] == {"done": 8 + 1 + RUNS, "expected": 8 + 1 + RUNS}
    assert evaluation.total == 8 + 1 + RUNS
    text = as_markdown(report, report)
    assert "recommendation, applied: prompt: Change the prompt" in text
    assert "applied suggestions. Both sides have the same output schemas, and the lessons" in text
    # The evidence is that of a scheduled review, and the original stays as it was
    assert "evaluation_sort_ticket" in json.dumps(model.reviews[0]["messages"])
    assert PROMPT not in json.dumps(evaluation.case_sets[0].definition)


def test_a_looser_schema_is_no_improvement() -> None:
    evaluation = _evaluation(Improver(recommendations=[_recommend("schema")]))
    report = _finished(evaluation)
    assert report["nothing_to_compare"] == ["support_ticket"] and report["cases"] == []
    assert report["runs"] == {"done": 9, "expected": 9}
    text = as_markdown(report)
    assert "**No suggestion was applied**, so there is nothing to compare" in text
    assert "not applied (A change of an output schema is in words" in text

    both = _evaluation(Improver(recommendations=[_recommend("schema"), _recommend(priority=2)]))
    _finished(both)
    sides = both._variants(both.case_sets[0])
    assert sides is not None
    schemas = [d["nodes"][0]["agent_component"]["output_schema"] for d, _ in sides.values()]
    assert schemas[0] == schemas[1]


def test_lessons_are_changed_in_the_copy_only() -> None:
    class Teacher(Improver):
        def _filled(self, prompt: str) -> Dict[str, Any]:
            [lesson] = store.find("agent_memories", {})
            run = store.find_latest("workflow_runs", {"workflow_id": FLOW}, "started_at", 1)[0]
            reword = {"lesson_id": lesson["lesson_id"], "action": "reword", "text": "Be brief"}
            new = {"run_id": run["run_id"], "node_id": NODE, "lesson": "MAGIC words"}
            return {
                "lesson_changes": [{**reword, "reason": "Clearer", "priority": 2}],
                "new_lessons": [
                    {**new, "priority": 1},
                    {**new, "node_id": "other", "priority": 3},
                    {**new, "lesson": "One too many", "priority": 4},
                ],
            }

    store = open_store()
    evaluation = _evaluation(Teacher(), store)
    report = _finished(evaluation)
    assert report["title"] == "Suggestions help"
    done = evaluation._suggested(evaluation.case_sets[0])["suggestions"]
    assert [s["applied"] for s in done] == [True, True, False, False]
    assert "no task node 'other'" in done[2]["why_not"] and "first 3" in done[3]["why_not"]
    [original] = evaluation.memory.lessons(FLOW)
    assert "Be brief" not in json.dumps(original, default=str)
    assert {m.get("text") or m["lesson"] for m in evaluation.copied.lessons(FLOW)} == {
        "Be brief",
        "MAGIC words",
    }


@pytest.mark.parametrize(
    "wrong, why",
    [
        ({"workflow_id": "other"}, "another workflow"),
        ({"node_id": "other"}, "no task node 'other'"),
        ({"system_prompt": None}, "no new prompt"),
        ({"system_prompt": "  "}, "is empty"),
        ({"system_prompt": "x" * 50_001}, "1 to 50000 characters"),
    ],
)
def test_what_cant_be_applied_says_why(wrong: Dict[str, Any], why: str) -> None:
    evaluation = _evaluation(Improver())
    [case_set] = evaluation.case_sets
    output = {"recommendations": [_recommend(**wrong)]}
    evaluation._apply(["support_ticket", "suggest"], case_set, "run", output, [])
    [done] = evaluation._suggested(case_set)["suggestions"]
    assert not done["applied"] and why in done["why_not"]


def test_the_copy_starts_with_the_same_lessons() -> None:
    new = {"node_id": NODE, "lesson": "Irrelevant", "priority": 1}

    class Teacher(Improver):
        def _filled(self, prompt: str) -> Dict[str, Any]:
            run = evaluation.store.find_latest("workflow_runs", {}, "started_at", 1)[0]
            return {"new_lessons": [{**new, "run_id": run["run_id"]}]}

    evaluation = _evaluation(Teacher())
    _finished(evaluation)

    def states(memory: Any) -> List[Dict[str, Any]]:
        found = memory.store.find(memory.nodes_collection, {"workflow_id": FLOW})
        return [{k: v for k, v in s.items() if not k.startswith("_")} for s in found]

    assert states(evaluation.memory) and states(evaluation.memory) == states(evaluation.copied)


def test_a_second_suggestion_about_the_same_waits_as_in_a_project() -> None:
    evaluation = _evaluation(Improver())
    [case_set] = evaluation.case_sets
    second = _recommend(system_prompt="Another prompt", priority=2)
    for first, applied in ((_recommend(), True), (_recommend(system_prompt=None), False)):
        output = {"recommendations": [first, second]}
        evaluation.store.delete("evaluation_results", {})
        evaluation._apply(["support_ticket", "suggest"], case_set, "run", output, [])
        done = evaluation._suggested(case_set)
        assert [s["applied"] for s in done["suggestions"]] == [applied, False]
        assert "about the same" in done["suggestions"][1]["why_not"]
        assert "Another prompt" not in json.dumps(done["definition"])


def test_a_changed_lesson_isnt_merged_away() -> None:
    evaluation = _evaluation(Improver())
    [case_set] = evaluation.case_sets
    first, second = (
        evaluation.memory.propose(FLOW, NODE, text, "run", "node-run", "mcp")["lesson_id"]
        for text in ("Be brief", "Be short")
    )
    for lesson_id in (first, second):
        evaluation.memory.review(lesson_id, True, "ann")
    common = {"reason": "Clearer", "priority": 1}
    changes = [
        {**common, "lesson_id": second, "action": "reword", "text": "At most 40 characters"},
        {**common, "lesson_id": first, "action": "merge", "text": "Brief", "duplicates": [second]},
    ]
    evaluation._apply(["support_ticket", "suggest"], case_set, "r", {"lesson_changes": changes}, [])
    done = evaluation._suggested(case_set)["suggestions"]
    assert [s["applied"] for s in done] == [True, False], done
    left = {m["lesson_id"] for m in evaluation.copied.lessons(FLOW)}
    assert left == {first, second}


def test_a_models_text_adds_nothing_to_the_report() -> None:
    forged = "A\n\n## Settings\n\n| x | y |\n# Lessons help"
    text = as_markdown(
        _finished(_evaluation(Improver(recommendations=[_recommend(change=forged)])))
    )
    assert text.count("\n## Settings") == 1 and "\n# Lessons help" not in text


def test_without_errors_there_is_nothing_to_review() -> None:
    model = Improver(errors=False)
    report = _finished(_evaluation(model))
    assert model.reviews == [] and report["runs"] == {"done": 8, "expected": 8}


def test_it_goes_on_after_the_review_got_no_answer() -> None:
    model, store = Improver(recommendations=[_recommend()]), open_store()
    model.silent = True
    with pytest.raises(ApplicationError, match="improvement step got no answer"):
        _finished(_evaluation(model, store))
    early = _evaluation(model, store).report()
    assert early["runs"] == {"done": 8, "expected": 9 + RUNS}
    assert "No suggestion was applied" not in as_markdown(early)
    model.silent = False
    report = _finished(_evaluation(model, store))
    assert report["title"] == "Suggestions help" and len(model.reviews) == 1
    assert report["runs"]["done"] == report["runs"]["expected"]
    asked = len(model.prompts)
    assert _finished(_evaluation(model, store))["title"] == "Suggestions help"
    assert len(model.prompts) == asked


def test_one_command_reports_it(tmp_path: Path, capsys: Any) -> None:
    args = ["--model", "m", "--only", "support_ticket", "--repeat", "1", "--out", str(tmp_path)]
    model: Optional[Any] = Improver(recommendations=[_recommend()])
    assert check_lessons.main([*args, "--evaluate", "improvements"], client=model) == 0
    assert "# Suggestions help" in capsys.readouterr().out
    # The folder holds that evaluation: another kind needs another one
    assert check_lessons.main(args, client=model) == 1
    assert "other settings" in capsys.readouterr().err

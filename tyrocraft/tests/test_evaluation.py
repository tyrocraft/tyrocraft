"""The evaluation of lessons (#133), with a stand-in for the model that breaks a rule."""

import json
import random
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from tyrocraft.application.errors import ApplicationError, Conflict, Invalid, NotFound
from tyrocraft.application.evaluation import (
    BUNDLED_CASES,
    CaseSet,
    Evaluation,
    as_markdown,
    load_case_sets,
    matches,
)
from tyrocraft.core import NodeMemory
from tyrocraft.core.lessons_effect import paired_interval, t_score
from tyrocraft.core.nosql_engine import open_store
from tyrocraft.scripts import check_lessons

GOOD = {"category": "billing", "subject": "A subject", "tags": ["one", "two"]}
BROKEN = {**GOOD, "subject": "A subject line that is far too long for the rule of the schema"}


class Model:
    """Breaks a rule at first, unless it has a lesson (``helped``)."""

    def __init__(self, helped: bool = True, taught: Optional[Dict[str, Any]] = None) -> None:
        self.helped, self.taught, self.fails_after = helped, taught or GOOD, 10**9
        self.prompts: List[str] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **request: Any) -> Any:
        if len(self.prompts) >= self.fails_after:
            raise RuntimeError("connection refused")
        prompt = json.dumps(request["messages"])
        self.prompts.append(prompt)
        with_lesson = "Lessons from previous runs" in prompt
        again = "far too long" in prompt or "is too long" in prompt
        answer = GOOD if again else BROKEN
        if with_lesson and self.helped:
            answer = self.taught
        message = SimpleNamespace(content=json.dumps(answer), tool_calls=None)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason="stop")],
            usage=SimpleNamespace(total_tokens=10),
        )


def _tickets(**changes: Any) -> CaseSet:
    [found] = load_case_sets(BUNDLED_CASES, ["support_ticket"])
    cases = [{**c, "expected": {"category": "billing"}} for c in found.test]
    values = {"training": found.training[:2], "test": cases, **changes}
    return CaseSet(found.name, values.pop("definition", found.definition), **values)


def _evaluation(model: Any, store: Any = None, **options: Any) -> Evaluation:
    sets = options.pop("sets", None) or [_tickets()]
    return Evaluation(store or open_store(), sets, model, "m", options.pop("repeat", 1), **options)


def _finished(model: Any, **options: Any) -> Dict[str, Any]:
    evaluation = _evaluation(model, **options)
    for _ in evaluation.run():
        pass
    return evaluation.report()


def test_lessons_that_help_are_reported_as_such() -> None:
    model = Model()
    evaluation = _evaluation(model)
    steps = list(evaluation.run())
    report = evaluation.report()
    assert (steps[-1].done, steps[-1].total) == (26, 26)
    assert report["runs"] == {"done": 26, "expected": 26}
    assert report["title"] == "Lessons help"
    first = report["numbers"]["first_try"]
    assert (first["baseline"], first["variant"], first["cases"]) == (0, 1, 12)
    assert report["numbers"]["valid"]["difference"] == 0  # a retry repairs it either way
    assert report["numbers"]["attempts"]["difference"] == -1
    assert "Lessons help" in as_markdown(report)


def test_lessons_dont_change_during_the_comparison() -> None:
    evaluation = _evaluation(Model(helped=False))
    seen = []
    for step in evaluation.run():
        if step.done >= 2:
            memory = NodeMemory(evaluation.store)
            seen.append(
                json.dumps([memory.lessons(), evaluation.store.find(memory.nodes_collection)])
            )
    assert len(seen) == 25 and len(set(seen)) == 1


def test_only_the_variant_has_the_lessons() -> None:
    evaluation = _evaluation(Model())
    list(evaluation.run())
    results = evaluation.store.find("evaluation_results", {"run_id": {"$exists": True}})
    with_lessons = {
        (r["variant"], r["with_lessons"]) for r in results if r["variant"] != "training"
    }
    assert with_lessons == {("baseline", False), ("variant", True)}


def test_no_clear_difference_is_a_result() -> None:
    sets = [_tickets(test=[*_tickets().test, *_many(30)])]
    report = _finished(Model(helped=False), sets=sets)
    assert report["title"] == "No clear difference"


def _many(count: int) -> List[Dict[str, Any]]:
    return [{"name": f"case {i}", "input": {"ticket": f"Ticket {i}"}} for i in range(count)]


def test_few_cases_are_not_enough() -> None:
    report = _finished(Model(), sets=[_tickets(test=_many(9))], repeat=2)
    assert report["title"] == "Not enough cases to tell"


def test_valid_but_wrong_answers_rule_out_that_lessons_help() -> None:
    report = _finished(Model(taught={**GOOD, "category": "account"}))
    assert report["title"] == "Valid more often, but correct less often"


def test_nothing_learned_ends_it_before_the_comparison() -> None:
    model = Model()
    model._create = None  # type: ignore[assignment, method-assign]
    good = SimpleNamespace(content=json.dumps(GOOD), tool_calls=None)
    answer = SimpleNamespace(choices=[SimpleNamespace(message=good, finish_reason="stop")])
    model.chat.completions.create = lambda **_: answer
    report = _finished(model)
    assert report["runs"] == {"done": 2, "expected": 2}
    assert report["nothing_to_compare"] == ["support_ticket"]
    assert "Nothing was learned" in as_markdown(report)


def test_a_stopped_evaluation_goes_on(tmp_path: Path) -> None:
    location = tmp_path / "evaluation.sqlite"
    with open_store(location) as store:
        steps = _evaluation(Model(), store).run()
        done = [next(steps).done for _ in range(7)]
        assert done[-1] == 7
    model = Model()
    with open_store(location) as store:
        evaluation = _evaluation(model, store)
        assert [step.done for step in evaluation.run()][0] == 8
        assert evaluation.report()["runs"]["done"] == 26
        assert not list(evaluation.run())  # nothing is left
        with pytest.raises(Conflict, match="repeat"):
            _evaluation(model, store, repeat=2)
        with pytest.raises(Conflict, match="base_url"):
            _evaluation(model, store, base_url="http://elsewhere/v1")


def test_a_model_that_doesnt_answer_isnt_a_wrong_answer() -> None:
    model = Model()
    model.fails_after = 6
    evaluation = _evaluation(model)
    with pytest.raises(ApplicationError, match="in a row got no answer"):
        list(evaluation.run())
    before = evaluation.report()["runs"]["done"]
    model.fails_after = 10**9
    list(evaluation.run())
    report = evaluation.report()
    assert before < report["runs"]["done"] == 26 and report["numbers"]["valid"]["baseline"] == 1


def test_a_projects_store_is_refused() -> None:
    evaluation = _evaluation(Model())
    list(evaluation.run())
    evaluation.store.delete("evaluation", {})
    with pytest.raises(Conflict, match="runs of a project"):
        _evaluation(Model(), evaluation.store)


@pytest.mark.parametrize("kind", ["human", "tool", "function", "workflow"])
def test_only_steps_of_a_model_are_evaluated(kind: str) -> None:
    definition = json.loads(json.dumps(_tickets().definition))
    definition["nodes"].append({"node_id": "other", "node_type": kind})
    with pytest.raises(Invalid) as refused:
        _evaluation(Model(), sets=[_tickets(definition=definition)])
    assert f"Step 'other': {kind} nodes" in str(refused.value.errors)


def test_what_isnt_deterministic_or_waits_for_people_is_refused() -> None:
    def refused(**changes: Any) -> str:
        definition = json.loads(json.dumps(_tickets().definition))
        component = changes.pop("component", {})
        definition["nodes"][0].update(changes)
        definition["nodes"][0]["agent_component"].update(component)
        with pytest.raises(Invalid) as error:
            _evaluation(Model(), sets=[_tickets(definition=definition)])
        return str(error.value.errors)

    assert "tools" in refused(component={"tools": [{"server": "s", "tool": "t"}]})
    assert "random checks" in refused(conditional_config={"control": {"share": 0.1}})
    escalate = {"strategy": "escalate", "escalation": {}, "wait_for_human": True}
    assert "waits for a person" in refused(error_handling=escalate)


def test_training_and_test_cases_are_separate() -> None:
    tickets = _tickets()
    with pytest.raises(Invalid) as refused:
        _evaluation(Model(), sets=[_tickets(training=[{**tickets.test[0], "name": "other"}])])
    assert "same input" in str(refused.value.errors)


def test_an_input_that_doesnt_fit_is_found_before_anything_runs() -> None:
    model = Model()
    with pytest.raises(Invalid) as refused:
        _evaluation(model, sets=[_tickets(test=[{"name": "bad", "input": {}}])])
    assert "Case 'bad'" in str(refused.value.errors) and not model.prompts


def test_bundled_cases_can_be_evaluated() -> None:
    sets = load_case_sets(BUNDLED_CASES)
    assert [s.name for s in sets] == ["invoice", "meeting_notes", "support_ticket"]
    assert all(len(s.training) == 8 and len(s.test) == 12 for s in sets)
    assert _evaluation(Model(), sets=sets, repeat=3).total == 240


def test_expected_values() -> None:
    assert matches({"a": {"b": 1}}, {"a": {"b": 1.0, "c": 2}, "d": 3})
    assert matches({"a": [1, 2]}, {"a": [1, 2]}) and not matches({"a": [1]}, {"a": [1, 2]})
    assert not matches({"a": 1}, {"a": True}) and not matches({"a": 1}, None)
    assert not matches({"a": None}, {})


def test_files_that_arent_cases(tmp_path: Path) -> None:
    with pytest.raises(NotFound, match="workflow.json"):
        load_case_sets(tmp_path)
    (tmp_path / "workflow.json").write_text("{}")
    (tmp_path / "cases.json").write_text('{"training": [], "tests": []}')
    with pytest.raises(Invalid) as refused:
        load_case_sets(tmp_path)
    assert "'tests'" in str(refused.value.errors)
    with pytest.raises(NotFound, match="there are invoice"):
        load_case_sets(BUNDLED_CASES, ["invoices"])


def test_students_t() -> None:
    known = {1: 12.706, 2: 4.303, 3: 3.182, 10: 2.228, 35: 2.030}
    assert {n: round(t_score(0.95, n), 3) for n in known} == known


def test_chance_rarely_looks_like_an_effect() -> None:
    draw = random.Random(1)

    def difference() -> float:
        rate = draw.random()  # each case is differently hard
        return sum((draw.random() < rate) - (draw.random() < rate) for _ in range(3)) / 3

    alarms = 0
    for _ in range(2000):
        low, high = paired_interval([difference() for _ in range(12)], 0.95)
        alarms += low > 0 or high < 0
    assert alarms / 2000 < 0.06


def test_the_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def run(out: str, *more: str) -> int:
        arguments = ["--model", "m", "--only", "support_ticket", "--repeat", "1"]
        return check_lessons.main([*arguments, "--out", str(tmp_path / out), *more], Model())

    assert run("a") == 0
    assert "# Lessons help" in capsys.readouterr().out
    report = json.loads((tmp_path / "a" / "report.json").read_text())
    assert report["started_at"].endswith("+00:00")
    assert run("b", "--compare", str(tmp_path / "a" / "report.json")) == 0
    assert "Both have the same settings." in (tmp_path / "b" / "report.md").read_text()
    assert run("b", "--repeat", "2") == 1
    assert "other settings (repeat)" in capsys.readouterr().err
    assert run("c", "--compare", str(tmp_path / "missing.json")) == 1
    assert not (tmp_path / "c").exists()


def test_an_answer_that_stays_invalid_counts_as_one() -> None:
    model = Model()
    broken = SimpleNamespace(content=json.dumps(BROKEN), tool_calls=None)
    answer = SimpleNamespace(choices=[SimpleNamespace(message=broken, finish_reason="stop")])
    model.chat.completions.create = lambda **_: answer
    report = _finished(model)
    assert report["runs"]["done"] == 26
    assert report["numbers"]["valid"]["variant"] == report["numbers"]["correct"]["variant"] == 0
    assert len(report["never_correct"]) == 12


def test_a_report_from_before_can_still_be_compared_with() -> None:
    report = _finished(Model())
    before = {k: v for k, v in report.items() if k not in ("left_out", "nothing_to_compare")}
    before["nothing_learned"] = []
    before["sets"] = {
        name: {**{k: v for k, v in found.items() if k != "changes"}, "lessons": found["changes"]}
        for name, found in report["sets"].items()
    }
    assert as_markdown(before, before)
    assert as_markdown(report, before)

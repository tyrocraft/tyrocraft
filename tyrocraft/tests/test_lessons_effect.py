"""Tests for whether lessons help: the interval, the four answers, and why there is none."""

import random
from typing import Any, Dict, List

import pytest

from tyrocraft.core.analytics import node_analysis, workflow_history
from tyrocraft.core.lessons_effect import (
    NO_ANSWER,
    VALID_NOT_GOOD,
    lessons_effect,
    newcombe_interval,
    repeated_z,
    wilson_interval,
    z_score,
)
from tyrocraft.scripts import simulate_lessons
from tyrocraft.tests.test_analytics import Recorder, _task

Z = z_score(0.95)


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


def _record(
    rec: Recorder, group: str, valid: int, invalid: int, node: str = "a", **settings: Any
) -> None:
    for index in range(valid + invalid):
        attempts = 1 if index < valid else 2
        memory = {"used": 1, "learned": 0, "group": group}
        rec.run([_task(node_id=node, memory=memory, llm_attempts=attempts, **settings)])


def _node(rec: Recorder, **options: Any) -> Dict[str, Any]:
    found: Dict[str, Any] = node_analysis(rec.status, "flow", "a", **{"last": None, **options})
    return found["lessons"]  # type: ignore[no-any-return]


def _workflow(rec: Recorder, **options: Any) -> Dict[str, Any]:
    found = workflow_history(rec.status, "flow", **{"last": None, **options})
    return found["lessons"]  # type: ignore[no-any-return]


class TestInterval:
    @pytest.mark.parametrize(
        ("passed", "size", "other", "other_size", "low", "high"),
        [  # Newcombe (1998), Statistics in Medicine 17, 873-890, table II, method 10
            (56, 70, 48, 80, 0.0524, 0.3339),
            (9, 10, 3, 10, 0.1705, 0.8090),
            (6, 7, 2, 7, 0.0582, 0.8062),
            (5, 56, 0, 29, -0.0381, 0.1926),
            (0, 10, 0, 20, -0.1611, 0.2775),
            (0, 10, 0, 10, -0.2775, 0.2775),
            (10, 10, 0, 20, 0.6791, 1.0),
            (10, 10, 0, 10, 0.6075, 1.0),
        ],
    )
    def test_newcombes_published_examples(
        self, passed: int, size: int, other: int, other_size: int, low: float, high: float
    ) -> None:
        interval = newcombe_interval(passed / size, size, other / other_size, other_size, Z)
        assert interval == pytest.approx((low, high), abs=6e-5)
        found = lessons_effect([(passed, size, other, other_size)], 0.1, 1, 0.95)
        assert found["interval"] == pytest.approx([low, high], abs=6e-5)

    def test_wilson(self) -> None:
        # Newcombe (1998), Statistics in Medicine 17, 857-872, table I, method 3
        assert wilson_interval(81 / 263, 263, Z) == pytest.approx((0.2553, 0.3662), abs=6e-5)
        assert wilson_interval(0, 20, Z) == pytest.approx((0, 0.1611), abs=6e-5)

    def test_split_strata_are_as_wide_as_the_whole(self) -> None:
        whole = lessons_effect([(160, 200, 40, 80)], 0.1, 10, 0.95)
        parts = lessons_effect([(40, 50, 10, 20)] * 4, 0.1, 10, 0.95)
        assert parts["interval"] == pytest.approx(whole["interval"])

    @pytest.mark.parametrize("strata", [[(11, 11, 18, 18), (18, 18, 19, 19)], [(0, 9, 0, 7)] * 3])
    def test_several_strata_that_were_all_valid_or_all_invalid(self, strata: Any) -> None:
        found = lessons_effect(strata, 0.1, 10, 0.95)
        assert found["difference"] == 0
        assert found["interval"][0] < 0 < found["interval"][1]

    @pytest.mark.parametrize(
        "groups",  # (with lessons, without, rate of both)
        [
            [(9, 1, 0.5)] * 5 + [(720, 80, 0.99)],
            [(720, 80, 0.02), (9, 1, 0.99)],
            [(9, 9, 0.8)] * 5 + [(720, 80, 0.99)],
            [(9, 1, 0.98)] * 40,
        ],
    )
    def test_chance_is_rarely_an_effect(self, groups: List[Any]) -> None:
        """Also with small strata whose rate is far from the others'."""
        rng = random.Random(1)

        def passed(size: int, rate: float) -> int:
            return sum(rng.random() < rate for _ in range(size))

        wrong = 0
        for _ in range(400):
            strata = [(passed(n, rate), n, passed(m, rate), m) for n, m, rate in groups]
            low, high = lessons_effect(strata, 0.1, 1, 0.95)["interval"]
            wrong += low > 0 or high < 0
        assert wrong / 400 < 0.075

    def test_differences_between_strata_are_no_uncertainty(self) -> None:
        """Lessons add 10 points to an easy and to a hard step."""
        found = lessons_effect([(706, 720, 70, 80), (86, 720, 2, 80)], 0.1, 10, 0.95)
        assert found["answer"] == "help"
        low, high = found["interval"]
        assert high - low < 0.12  # 0.17 from the average rates alone


class TestAnswers:
    def test_help(self, rec: Recorder) -> None:
        _record(rec, "lessons", 36, 4)
        _record(rec, "control", 10, 10)
        for found in (_node(rec), _workflow(rec)):
            assert (found["answer"], found["title"]) == ("help", "Lessons help")
            assert found["difference"] == pytest.approx(0.4)
            assert 0 < found["interval"][0] < 0.4 < found["interval"][1]
            assert found["with_lessons"] == {"executions": 40, "first_pass_rate": 0.9}
            assert found["control"] == {"executions": 20, "first_pass_rate": 0.5}
            assert found["more_executions"] is None
            assert "90.0% of 40 executions" in found["text"]
            assert found["text"].endswith(VALID_NOT_GOOD)

    def test_harm(self, rec: Recorder) -> None:
        _record(rec, "lessons", 20, 20)
        _record(rec, "control", 20, 0)
        for found in (_node(rec), _workflow(rec)):
            assert (found["answer"], found["title"]) == ("harm", "Lessons do harm")
            assert found["interval"][1] < 0

    def test_no_difference_is_not_the_same_as_not_enough(self, rec: Recorder) -> None:
        _record(rec, "lessons", 36, 4)
        _record(rec, "control", 18, 2)
        few = _node(rec)
        assert (few["answer"], few["difference"]) == ("not_enough", 0)
        assert few["more_executions"] > 60
        assert f"roughly {few['more_executions']} more executions" in few["text"]
        _record(rec, "lessons", 180, 20)
        _record(rec, "control", 180, 20)
        for found in (_node(rec), _workflow(rec)):
            assert (found["answer"], found["title"]) == ("no_difference", "No clear difference")
            assert "More than 10 points either way is unlikely" in found["text"]
        assert _node(rec, delta=0.02)["answer"] == "not_enough"  # a stricter margin

    def test_the_estimate_is_enough(self) -> None:
        uneven = [(175, 180, 19, 20), (4, 9, 1, 1), (5, 9, 0, 1)]
        for strata in [(160, 200, 14, 20)], [(90, 100, 9, 10)], [(4, 5, 1, 1)], uneven:
            found = lessons_effect(strata, 0.1, 10, 0.95)  # type: ignore[arg-type]
            assert found["answer"] == "not_enough"
            total = sum(sum(s[1::2]) for s in strata)
            for share, enough in ((1.05, True), (0.8, False)):
                growth = 1 + share * found["more_executions"] / total
                grown = lessons_effect(
                    [tuple(n * growth for n in s) for s in strata], 0.1, 10, 0.95
                )  # type: ignore[arg-type, list-item]
                assert (grown["answer"] != "not_enough") is enough

    def test_too_small_a_group_gives_no_answer_yet(self, rec: Recorder) -> None:
        _record(rec, "lessons", 0, 40)
        _record(rec, "control", 9, 0)
        assert _node(rec)["answer"] == "not_enough"
        assert _node(rec, min_executions=9)["answer"] == "harm"

    def test_certainty(self, rec: Recorder) -> None:
        _record(rec, "lessons", 36, 4)
        _record(rec, "control", 13, 7)
        assert _node(rec)["answer"] == "help"
        strict = _node(rec, certainty=0.99)
        assert (strict["answer"], strict["certainty"]) == ("not_enough", 0.99)
        with pytest.raises(ValueError):
            _node(rec, certainty=95)

    def test_a_longer_range_is_only_suggested_if_there_may_be_one(self, rec: Recorder) -> None:
        _record(rec, "lessons", 20, 0)
        _record(rec, "control", 5, 0)
        assert "longer range" in _node(rec, last=25)["text"]
        assert "longer range" not in _node(rec, last=26)["text"]
        assert "longer range" not in _workflow(rec)["text"]

    def test_differences_are_combined_not_executions(self, rec: Recorder) -> None:
        """Added up, lessons look good: most of them were used by the better step."""
        _record(rec, "lessons", 180, 0)
        _record(rec, "control", 20, 0)
        _record(rec, "lessons", 4, 16, node="b")
        _record(rec, "control", 36, 144, node="b")
        found = _workflow(rec)
        assert found["difference"] == pytest.approx(0)
        assert (found["comparisons"], found["answer"]) == (2, "not_enough")
        assert _node(rec)["with_lessons"]["executions"] == 180  # only the node's own

        # The averages are no shares of the executions: 184 of 200 were valid, not 60%
        assert "On average over 2 comparisons" in found["text"]
        assert "of 200 executions" not in found["text"]

    def test_opposite_effects_are_named(self, rec: Recorder) -> None:
        _record(rec, "lessons", 180, 20)
        _record(rec, "control", 120, 80)
        _record(rec, "lessons", 120, 80, node="b")
        _record(rec, "control", 180, 20, node="b")
        found = _workflow(rec)
        assert (found["answer"], found["steps"]) == (
            "no_difference",
            {"help": ["a"], "harm": ["b"]},
        )
        assert "lessons help in: a." in found["text"]
        assert "lessons do harm in: b." in found["text"]
        assert _node(rec)["steps"] is None

    def test_the_text_says_what_is_missing(self) -> None:
        few = lessons_effect([(180, 200, 5, 9)], 0.1, 10, 0.95)
        assert "Each group needs at least 10 executions." in few["text"]
        never = lessons_effect([(5, 10, 5, 10)], 0, 10, 0.95)
        assert never["more_executions"] is None and "no realistic number" in never["text"]
        steps = {"help": [f"s{i}" for i in range(7)], "harm": []}
        many = lessons_effect([(9, 10, 9, 10)], 0.1, 10, 0.95, steps=steps)
        assert "help in: s0, s1, s2, s3, s4 and 2 more." in many["text"]

    def test_other_settings_are_not_mixed(self, rec: Recorder) -> None:
        _record(rec, "lessons", 30, 0)
        _record(rec, "control", 10, 0)
        _record(rec, "lessons", 0, 30, system_prompt_hash="p2")
        found = _node(rec)
        assert (found["difference"], found["not_comparable"]) == (0, 30)
        assert "Left out: 30 executions" in found["text"]

    def test_dry_runs_do_not_count(self, rec: Recorder) -> None:
        for group in ("lessons", "control"):
            rec.run([_task(memory={"used": 1, "group": group})], tags=["dry-run"])
        rec.run([_task(memory={"used": 0})])
        assert _node(rec)["reason"] == _workflow(rec)["reason"] == "no_lessons"


class TestNoAnswer:
    @pytest.mark.parametrize(
        ("nodes", "reason"),
        [
            ([{"node_type": "tool", "llm_attempts": None}], "no_model"),
            ([_task()], "memory_off"),
            ([{}], "not_recorded"),  # by an earlier version
            ([_task(memory={"used": 0})], "no_lessons"),
            ([_task(memory={"used": 1, "group": "lessons"})], "no_control_group"),
            ([_task(memory={"used": 0, "group": "control"})], "only_control_group"),
            (
                [
                    _task(memory={"used": 1, "group": "lessons"}),
                    _task(memory={"used": 0, "group": "control"}, system_prompt_hash="p2"),
                ],
                "no_equal_settings",
            ),
        ],
    )
    def test_it_says_why(self, rec: Recorder, nodes: List[Dict[str, Any]], reason: str) -> None:
        rec.run(nodes)
        for found in (_node(rec), _workflow(rec)):
            assert (found["answer"], found["reason"]) == (None, reason)
            assert found["text"] == NO_ANSWER[reason]

    def test_without_runs(self, rec: Recorder) -> None:
        assert _workflow(rec)["reason"] == "no_model"


def test_z_for_repeated_looks_counts_most_after_500_executions() -> None:
    _, whole = repeated_z([(175, 250, 200, 250)])
    assert whole == pytest.approx(-2.582, abs=1e-3)  # as of a single look
    difference, early = repeated_z([(35, 50, 40, 50)])
    assert difference == pytest.approx(-0.1)
    assert early == pytest.approx(whole / 5)  # 1/sqrt(5) for the evidence, the same for the look
    _, late = repeated_z([(700, 1000, 800, 1000)])
    assert late == pytest.approx(whole)  # more evidence, but later looks need more too
    halves = repeated_z([(90, 125, 100, 125), (85, 125, 100, 125)])
    assert halves[0] == pytest.approx(-0.1)
    assert repeated_z([]) == repeated_z([(5, 5, 7, 7)]) == repeated_z([(1, 9, 0, 0)]) == (0, 0)


@pytest.mark.parametrize("share", ["Now", "Now, `control_share: 0.1`"])
def test_simulated_false_alarms(share: str) -> None:
    alarms = simulate_lessons.noticed(share, (0.8, 0.8), 300, simulate_lessons.SOON)
    assert len(alarms) / 300 < 0.08  # 5%, and what 300 may differ by


def test_simulated_harm_is_noticed() -> None:
    found = simulate_lessons.noticed("Now", (0.8, 0.7), 300, simulate_lessons.SOON)
    assert len(found) / 300 > 0.75  # 80%, the same


def test_simulation_prints_its_table(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(simulate_lessons, "LATE", 30)
        patch.setattr(simulate_lessons, "CASES", ((0.9, 0.7),))
        assert simulate_lessons.main(["--nodes", "2"]) == 0
    assert "| | Drop from 90% to 70% |" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        simulate_lessons.main(["--nodes", "0"])

"""Stricter limits: extra random checks of cases a limit asks nobody about, and what they
lead to."""

import copy
import json
import random
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from tyrocraft.application.analytics import extra_checks
from tyrocraft.application.context import AppContext
from tyrocraft.core import EscalationStore, WorkflowEngine, WorkflowStatusLogger
from tyrocraft.core.checkpoints import CheckpointStore
from tyrocraft.core.decision_limits import ExtraChecks, _between, _Limit, extra_check_at
from tyrocraft.core.nosql_engine import SQLiteEngine, TinyDBEngine
from tyrocraft.core.recommendations import (
    accept_recommendation,
    dismiss_recommendation,
    recommendation_item,
    refresh_recommendations,
)
from tyrocraft.core.run import Run
from tyrocraft.dry_run import DryRunClient
from tyrocraft.tests.test_decision_limits import (
    ACTIONS,
    Desk,
    Runs,
    _applied,
    _conditions,
    _workflow,
)

ON = {"extra_check_share": 0.05}
#: The control of a limit that was raised from 100
CONTROL = {"condition": "workflow_input.amount > 100", "share": 0.2}


@pytest.fixture
def desk() -> Desk:
    return Desk()


def _checks(desk: Desk, approved: Any, rejected: Any, **ask: Any) -> None:
    desk.decide(approved, control=True, **ask)
    desk.decide(rejected, "reject", control=True, **ask)


class TestRule:
    def test_the_evidence_and_the_change(self, desk: Desk) -> None:
        _checks(desk, [*range(5, 69, 3), 80], range(75, 100, 4))
        [found] = desk.suggested(**ON)
        assert found["id"] == "limit:check:stricter:100"
        assert found["title"] == "Lower the limit of check from 100 to 70"
        assert found["action"]["label"] == "Lower it to 70"
        assert found["evidence"]["cases"] == 30
        assert len(found["evidence"]["exceptions"]) == 7
        assert "At ask, people didn't simply approve 7 of the 8 beyond 70" in found["detail"]
        assert ", and 0 of the other 22." in found["detail"]
        needs = "10 random checks, 2 of them and more than 10% not approved"
        assert found["evidence"]["needs"] == needs
        changed = _applied(_workflow(), found)
        assert (
            changed["nodes"][0]["conditional_config"]["condition"] == "workflow_input.amount > 70"
        )
        assert "control" not in changed["nodes"][0]["conditional_config"]
        assert desk.suggested(changed, **ON) == []

    def test_not_without_the_setting(self, desk: Desk) -> None:
        _checks(desk, range(5, 69, 3), range(75, 100, 4))
        assert desk.suggested() == []

    @pytest.mark.parametrize(
        "condition, branch, approved, rejected, expected",
        [
            ("> 100", "if_true", range(10, 69, 5), range(75, 100, 5), "> 70"),
            (">= 100", "if_true", range(10, 69, 5), range(75, 100, 5), ">= 70"),
            ("< 0.8", "if_true", (0.95, 0.99), (0.81, 0.86), "< 0.9"),
            ("<= 0.8", "if_true", (0.95, 0.99), (0.81, 0.86), "<= 0.9"),
            ("<= 100", "if_false", range(10, 69, 5), range(75, 100, 5), "<= 70"),
            (">= 0.8", "if_false", (0.95, 0.99), (0.81, 0.86), ">= 0.9"),
            ("> -10", "if_true", range(-99, -40, 5), range(-30, -10, 5), "> -40"),
        ],
    )
    def test_each_kind_of_limit(
        self, desk: Desk, condition: str, branch: str, approved: Any, rejected: Any, expected: str
    ) -> None:
        many = 1 if isinstance(approved, range) else 5
        _checks(desk, [*approved] * many, rejected)
        definition = _workflow(f"workflow_input.amount {condition}", branch=branch)
        assert _conditions(desk.suggested(definition, **ON)) == [
            f"workflow_input.amount {expected}"
        ]

    @pytest.mark.parametrize(
        "approved, rejected",
        [
            (range(40, 47), (90, 95)),  # 9 checks
            (range(10, 60), (90,)),  # one rejection
            (range(10, 60), (80, 90, 95, 96, 97)),  # 9% of them
            (range(10, 100, 3), range(11, 100, 6)),  # mixed
            ((), range(10, 90, 4)),  # nobody approves: no place where it stops
            ((10, 12), range(20, 90, 4)),  # too few to know where
            (range(60, 100, 2), range(10, 50, 4)),  # the small ones are wrong
            ([50] * 20, [50] * 8),  # one value
            ([50] * 10 + [99] * 3, [99] * 2),  # beyond it, most are approved
            (range(10, 90, 7), (20.5, 95)),  # only one beyond it isn't
        ],
    )
    def test_no_clear_limit(self, desk: Desk, approved: Any, rejected: Any) -> None:
        _checks(desk, approved, rejected)
        assert desk.suggested(**ON) == []

    @pytest.mark.parametrize(
        "approved, rejected, limit",
        [
            ([*range(10, 65, 5), 80], (80, 80, 85), 60),  # cases of one value stay together
            ([*range(10, 65, 5), 80], (75, 86, 90), 80),  # of two as good, fewer questions
        ],
    )
    def test_a_blurred_limit(self, desk: Desk, approved: Any, rejected: Any, limit: int) -> None:
        _checks(desk, (), rejected)
        _checks(desk, approved, ())
        assert _conditions(desk.suggested(**ON)) == [f"workflow_input.amount > {limit}"]

    def test_random_decisions_rarely_pass_for_a_limit(self) -> None:
        """Half of them approved, whatever the value."""
        draw = random.Random(27)
        found = 0
        for _ in range(100):
            desk = Desk()
            for amount in draw.sample(range(1, 100), 14):
                desk.decide([amount], draw.choice(["approve", "reject"]), control=True)
            found += len(desk.suggested(**ON))
        assert found <= 5

    def test_only_checks_count(self, desk: Desk) -> None:
        """Not decisions of when the limit was a stricter one."""
        desk.decide(range(10, 69))
        desk.decide(range(75, 100), "reject")
        assert desk.suggested(**ON) == []

    def test_many_other_decisions_do_not_hide_the_checks(self, desk: Desk) -> None:
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        desk.decide(range(101, 160), "reject")
        assert len(desk.suggested(last=20, **ON)) == 1

    def test_timeouts_do_not_count(self, desk: Desk) -> None:
        desk.decide(range(10, 69, 5), control=True)
        for amount in range(75, 100, 5):
            asked = desk.escalations.create(
                "human_task",
                "Approve it",
                ACTIONS,
                run_id=f"timeout-{amount}",
                workflow_id="expenses",
                node_id="ask",
                path="check/ask",
                context={"amount": amount},
                timeout_seconds=0.0001,
                on_timeout="reject",
                control=True,
            )
            desk.escalations.wait(asked.escalation_id)
        assert desk.suggested(**ON) == []

    @pytest.mark.parametrize(
        "options, count",
        [({"limit_cases": 17}, 1), ({"limit_cases": 18}, 0), ({"limit_share": 0.7}, 0)],
    )
    def test_thresholds(self, desk: Desk, options: Any, count: int) -> None:
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        assert len(desk.suggested(**options, **ON)) == count

    def test_never_a_stricter_and_a_looser_limit_at_once(self, desk: Desk) -> None:
        desk.decide(range(110, 148))
        assert [r["id"] for r in desk.suggested(**ON)] == ["limit:check:100"]
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        assert [r["id"] for r in desk.suggested(**ON)] == ["limit:check:stricter:100"]

    def test_dismissed_it_makes_room_for_a_looser_one(self, desk: Desk) -> None:
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        desk.decide(range(110, 148))
        options = {"definition": _workflow(), **ON}
        refresh_recommendations(desk.status, "expenses", **options)
        dismiss_recommendation(desk.status, "expenses", "limit:check:stricter:100", "ada")
        item = refresh_recommendations(desk.status, "expenses", **options)
        assert item is not None
        assert [r.id for r in item.recommendations] == ["limit:check:100"]

    def test_accepted_it_does_not(self, desk: Desk) -> None:
        """Until the changed workflow runs, a looser one would be the opposite."""
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        desk.decide(range(110, 148))
        options = {"definition": _workflow(), **ON}
        refresh_recommendations(desk.status, "expenses", **options)
        accept_recommendation(desk.status, "expenses", "limit:check:stricter:100", "ada")
        item = refresh_recommendations(desk.status, "expenses", **options)
        assert item is not None and item.recommendations == []

    def test_no_back_and_forth(self, desk: Desk) -> None:
        """People became milder: what they decided since then outweighs the old checks."""
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        definition, titles = _workflow(), []
        for _ in range(8):
            for found in desk.suggested(definition, **ON):
                titles.append(found["title"])
                definition = _applied(definition, found)
            limit = float(definition["nodes"][0]["conditional_config"]["condition"].split()[-1])
            desk.decide([limit + 1 + i % 60 for i in range(210)])
        assert titles[0] == "Lower the limit of check from 100 to 70"
        assert len(titles) > 3 and all(title.startswith("Raise") for title in titles[1:])

    def test_newer_approvals_outweigh_more_old_rejections(self, desk: Desk) -> None:
        _checks(desk, range(10, 69, 5), range(71, 101))
        [found] = desk.suggested(**ON)
        desk.decide([99] * 4)
        [still] = desk.suggested(**ON)  # not yet, but only the checks are the evidence
        assert still["evidence"] == found["evidence"]
        desk.decide([98] * 2)
        assert desk.suggested(**ON) == []

    def test_newer_rejections_outweigh_more_old_approvals(self, desk: Desk) -> None:
        """Such as those of a time with a stricter limit."""
        desk.decide(range(51, 101))
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        assert _conditions(desk.suggested(**ON)) == ["workflow_input.amount > 70"]

    def test_older_checks_make_it_more_precise(self, desk: Desk) -> None:
        _checks(desk, (68, 69), (72, 73, 74))
        _checks(desk, range(10, 60, 5), range(80, 100, 4))
        [found] = desk.suggested(**ON)
        assert _conditions([found]) == ["workflow_input.amount > 70"]
        assert found["evidence"]["cases"] == 20

    def test_the_place_is_where_people_stop_now(self, desk: Desk) -> None:
        """Not where they did before, even if more decisions say so."""
        _checks(desk, range(10, 82, 2), range(85, 100, 2))
        desk.decide(range(52, 81))
        assert _conditions(desk.suggested(**ON)) == ["workflow_input.amount > 80"]
        _checks(desk, (10, 20, 30, 40, 45, 50), (60, 70, 90, 95))
        assert _conditions(desk.suggested(**ON)) == ["workflow_input.amount > 50"]

    def test_a_change_of_mind_has_to_outweigh_older_checks(self, desk: Desk) -> None:
        """A few checks look like a limit by chance too often."""
        _checks(desk, range(10, 90, 5), (95, 96, 97))
        _checks(desk, range(10, 50, 5), range(55, 100, 5))
        assert desk.suggested(**ON) == []
        _checks(desk, range(10, 50, 5), range(55, 100, 5))
        assert _conditions(desk.suggested(**ON)) == ["workflow_input.amount > 50"]

    def test_newer_rejections_of_a_value_that_most_approved(self, desk: Desk) -> None:
        desk.decide([50] * 20, control=True)
        desk.decide([99] * 12)
        desk.decide([99] * 10, "reject", control=True)
        assert desk.suggested(**ON) == []

    def test_the_new_limit_is_not_raised_past_its_evidence(self, desk: Desk) -> None:
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        [found] = desk.suggested(**ON)
        desk.decide(range(101, 160))
        assert desk.suggested(_applied(_workflow(), found), **ON) == []

    def test_a_node_that_rejects_cases_itself(self, desk: Desk) -> None:
        """It gets no looser limit, but may get a stricter one."""
        entry = {"if_empty": "amount", "action": "reject", "check_share": 0.2}
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        assert len(desk.suggested(_workflow(human={"auto_reject": [entry]}), **ON)) == 1

    def test_a_question_that_names_the_limit(self, desk: Desk) -> None:
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        [found] = desk.suggested(_workflow(human={"title": "Over 100: approve it?"}), **ON)
        assert found["detail"].endswith("names the limit 100: change it too.")

    @pytest.mark.parametrize("decide", [accept_recommendation, dismiss_recommendation])
    def test_accept_and_dismiss(self, desk: Desk, decide: Any) -> None:
        _checks(desk, range(10, 69, 5), range(75, 100, 5))
        refresh_recommendations(desk.status, "expenses", definition=_workflow(), **ON)
        decide(desk.status, "expenses", "limit:check:stricter:100", "ada")
        item = refresh_recommendations(desk.status, "expenses", definition=_workflow(), **ON)
        assert item is not None and item.recommendations == []


class TestInBetween:
    """After a limit was raised from 100 to 150."""

    RAISED = _workflow("workflow_input.amount > 150", control=CONTROL)

    def test_a_value_between_the_two(self, desk: Desk) -> None:
        _checks(desk, range(101, 130, 3), range(134, 150, 4))
        [found] = desk.suggested(self.RAISED, **ON)
        assert found["title"] == "Lower the limit of check from 150 to 130"
        config = _applied(self.RAISED, found)["nodes"][0]["conditional_config"]
        assert config == {
            "condition": "workflow_input.amount > 130",
            "if_true": "ask",
            "control": CONTROL,
        }

    @pytest.mark.parametrize("times", [10, 38, 100, 200])
    def test_after_the_approvals_that_raised_it(self, desk: Desk, times: int) -> None:
        """They are the usual reason for a raised limit, and older than its checks."""
        desk.decide([101 + i * 50 // times for i in range(times)])
        [found] = desk.suggested(**ON)
        raised = _applied(_workflow(), found)
        _checks(desk, range(105, 131, 5), (134, 136, 138, 139))
        assert _conditions(desk.suggested(raised, **ON)) == ["workflow_input.amount > 130"]

    def test_the_old_one_without_the_setting(self, desk: Desk) -> None:
        _checks(desk, range(101, 130, 3), range(134, 150, 4))
        [found] = desk.suggested(self.RAISED)
        assert found["title"] == "Set the limit of check back from 150 to 100"

    @pytest.mark.parametrize(
        "approved, rejected", [((), (110, 140)), (range(101, 150, 3), range(102, 150, 9))]
    )
    def test_the_old_one_without_a_clear_value(
        self, desk: Desk, approved: Any, rejected: Any
    ) -> None:
        _checks(desk, approved, rejected)
        [found] = desk.suggested(self.RAISED, **ON)
        assert found["title"] == "Set the limit of check back from 150 to 100"

    def test_many_extra_checks_below_do_not_outweigh_them(self, desk: Desk) -> None:
        _checks(desk, [*range(101, 130, 3), *range(1, 100)], range(134, 150, 4))
        [found] = desk.suggested(self.RAISED, **ON)
        assert found["title"] == "Lower the limit of check from 150 to 130"

    def test_below_the_old_one(self, desk: Desk) -> None:
        _checks(desk, range(10, 69, 5), range(75, 150, 5))
        [found] = desk.suggested(self.RAISED, **ON)
        assert found["title"] == "Lower the limit of check from 150 to 70"


@pytest.mark.parametrize("operator", [">", ">=", "<", "<="])
@pytest.mark.parametrize("asks_if", [True, False])
def test_the_limit_is_always_between_the_two_cases(operator: str, asks_if: bool) -> None:
    draw = random.Random(27)
    for _ in range(500):
        limit = _Limit.of(f"a.b {operator} 0", asks_if)
        assert limit is not None
        digits = draw.randint(-3, 4)
        low, high = sorted(Decimal(str(round(draw.uniform(-1000, 1000), digits))) for _ in range(2))
        if low == high:
            continue
        within, beyond = (low, high) if limit.above else (high, low)
        new = _between(limit, within, beyond)
        assert new.asks(beyond) and not new.asks(within)
        assert _Limit.of(new.condition, asks_if) == new


class TestExtraChecks:
    """The engine's part."""

    @staticmethod
    def _runs(extra: Optional[ExtraChecks]) -> Runs:
        runs = Runs()
        options: Any = True
        if extra:
            options = {
                "extra_check_share": extra.share,
                "extra_checks_per_week": extra.per_week,
            }
        runs.engine = WorkflowEngine(
            status_logger=runs.status, escalations=runs.escalations, recommendations=options
        )
        return runs

    @staticmethod
    def _flaky(runs: Runs) -> Tuple[Dict[str, Any], List[int]]:
        """A group that is retried once, after the person answered; and its calls."""
        calls: List[int] = []

        def flaky(_: Any, __: Any) -> Dict[str, Any]:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("the first time")
            return {}

        definition = _workflow()
        definition["nodes"] += [
            {
                "node_id": "flaky",
                "node_type": "function",
                "name": "Flaky",
                "dependencies": [],
                "input_mapping": {},
                "function_config": {"function": "flaky"},
                "error_handling": {"strategy": "fail"},
            },
            {
                "node_id": "both",
                "node_type": "group",
                "name": "Both",
                "dependencies": [],
                "group_nodes": ["check", "flaky"],
                "error_handling": {"strategy": "retry", "max_retries": 1},
            },
        ]
        runs.engine.register_function("flaky", flaky)
        return definition, calls

    def test_off_by_default(self) -> None:
        with self._runs(None) as runs:
            assert runs.asked(_workflow(), [50] * 5 + [120]) == [(120, False)]

    def test_they_are_marked_as_checks(self) -> None:
        with self._runs(ExtraChecks(1)) as runs:
            assert runs.asked(_workflow(), [50, 120]) == [(50, True), (120, False)]

    def test_the_share(self) -> None:
        with self._runs(ExtraChecks(0.2, 1000)) as runs:
            assert 3 <= len(runs.asked(_workflow(), [50] * 100)) <= 40

    def test_from_the_checks_to_the_limit(self) -> None:
        with self._runs(ExtraChecks(1, 1000)) as runs:
            for rejected, amounts in ((False, range(10, 69, 5)), (True, range(75, 100, 5))):
                runs.answer = "reject" if rejected else "approve"
                for amount in amounts:
                    result = runs.engine.execute(_workflow(), {"amount": amount})
                    assert result.success is not rejected
            item = recommendation_item(runs.status, "expenses")
            assert item is not None
            assert [r.title for r in item.recommendations if r.kind == "limit"] == [
                "Lower the limit of check from 100 to 70"
            ]

    def test_no_more_a_week_than_allowed(self) -> None:
        with self._runs(ExtraChecks(1, 3)) as runs:
            assert len(runs.asked(_workflow(), [50] * 6)) == 3
            assert runs.asked(_workflow(), [120]) == [(120, False)]  # its own don't count
            earlier = datetime.now().astimezone() - timedelta(days=8)
            checks = runs.escalations.checks_collection
            [first, *_] = runs.status.store.find(checks)
            runs.status.store.update(checks, {"at": first["at"]}, {"at": earlier.isoformat()})
            assert len(runs.asked(_workflow(), [50] * 6)) == 1

    @pytest.mark.parametrize("engine", [TinyDBEngine, SQLiteEngine])
    def test_not_even_side_by_side(self, engine: Any, tmp_path: Any) -> None:
        store = EscalationStore(engine(str(tmp_path / "store")))
        with ThreadPoolExecutor(8) as pool:
            reserved = list(pool.map(lambda i: store.reserve_check(5, str(i)), range(40)))
        assert sum(reserved) == 5

    def test_cases_of_a_control_keep_its_share(self) -> None:
        """Between the limits its share counts, below the old one the extra one does."""
        raised = _workflow("workflow_input.amount > 150", control={**CONTROL, "share": 0})
        with self._runs(ExtraChecks(1)) as runs:
            assert runs.asked(raised, [50, 120, 160]) == [(50, True), (160, False)]

    def test_a_retry_around_it_keeps_the_answer(self) -> None:
        """The group around fails after the answer."""
        with self._runs(ExtraChecks(1, 1)) as runs:
            definition, calls = self._flaky(runs)
            assert runs.asked(definition, [50]) == [(50, True)]
            assert len(calls) == 2

    def test_not_in_a_dry_run(self) -> None:
        status = WorkflowStatusLogger()
        engine = WorkflowEngine(
            DryRunClient(),
            status_logger=status,
            escalations=EscalationStore(status.store),
            recommendations={"extra_check_share": 1},
        )
        definition = _workflow()
        definition["nodes"][0]["output_mapping"] = {"is_workflow_output": True}
        result = engine.execute(definition, {"amount": 50})
        assert result.success and "ask" not in str(result.output)
        assert EscalationStore(status.store).query() == []

    @pytest.mark.parametrize("method", ["reserve_check", "was_asked"])
    def test_a_store_that_fails_costs_a_check_not_the_run(
        self, monkeypatch: Any, method: str
    ) -> None:
        def fail(*_: Any) -> bool:
            raise OSError("disk full")

        monkeypatch.setattr(EscalationStore, method, fail)
        with self._runs(ExtraChecks(1)) as runs:
            assert runs.asked(_workflow(), [50]) == []

    def test_a_case_that_the_person_can_not_be_shown_passes(self) -> None:
        """The node's input names a field that only the large cases have."""
        mapping = {
            "amount": {"from": "workflow_input.amount"},
            "receipt": {"from": "workflow_input.receipt"},
        }
        with self._runs(ExtraChecks(1)) as runs:
            result = runs.engine.execute(_workflow(mapping=mapping), {"amount": 50})
            assert result.success, result.error
            assert runs.status.store.count(runs.escalations.checks_collection) == 0

    def test_a_retry_of_the_step_reserves_no_more(self, monkeypatch: Any) -> None:
        """If the person's node fails before it asks."""
        create, calls = EscalationStore.create, []

        def flaky(self: Any, *args: Any, **more: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise OSError("the first time")
            return create(self, *args, **more)

        monkeypatch.setattr(EscalationStore, "create", flaky)
        definition = _workflow()
        definition["nodes"][1]["error_handling"] = {"strategy": "fail"}
        definition["nodes"][0]["error_handling"] = {"strategy": "retry", "max_retries": 1}
        with self._runs(ExtraChecks(1, 1)) as runs:
            assert runs.asked(definition, [50]) == [(50, True)] and len(calls) == 2

    def test_a_branch_runner_of_before_still_works(self) -> None:
        """It calls ``decide`` and takes the decision."""
        with self._runs(None) as runs:
            seen = []
            before = Run._run_branch

            async def run_branch(self: Any, decide: Any) -> Any:
                seen.append(decide()["branch"])
                return await before(self, decide)

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(Run, "_run_branch", run_branch)
                assert runs.asked(_workflow(), [120]) == [(120, False)]
            assert seen == ["ask"]

    def test_a_retry_around_it_draws_no_more(self, monkeypatch: Any) -> None:
        """If the person's node failed before it asked."""
        create, calls, draws = EscalationStore.create, [], iter([True])

        def flaky(self: Any, *args: Any, **more: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise OSError("the first time")
            return create(self, *args, **more)

        monkeypatch.setattr(EscalationStore, "create", flaky)
        monkeypatch.setattr(
            "tyrocraft.core.nodes.conditional.in_control_group", lambda *_: next(draws, False)
        )
        definition = _workflow()
        definition["nodes"][0]["error_handling"] = {"strategy": "fail"}
        group = {"node_id": "group", "node_type": "group", "name": "Group", "dependencies": []}
        retried = {"error_handling": {"strategy": "retry", "max_retries": 1}}
        definition["nodes"].append({**group, "group_nodes": ["check"], **retried})
        with self._runs(ExtraChecks(0.5)) as runs:
            assert runs.asked(definition, [50]) == [(50, True)] and len(calls) == 2

    def test_a_case_is_reserved_once(self) -> None:
        store = EscalationStore(TinyDBEngine(":memory:"))
        assert [store.reserve_check(2, case) for case in "aabbca"] == [True] * 4 + [False, True]

    def test_a_resumed_run_keeps_the_decision(self) -> None:
        """And needs no other reservation."""
        with self._runs(ExtraChecks(1)) as runs:
            store = CheckpointStore(runs.status.store)
            kept = {"branch": "ask", "condition_result": True, "control": True}
            store.save_choice("run", "check", kept)
            engine = WorkflowEngine(
                status_logger=runs.status,
                escalations=runs.escalations,
                checkpoints=store,
                recommendations={"extra_check_share": 1},
            )
            assert engine.execute(_workflow(), {"amount": 50}, run_id="run").success
            assert [e.control for e in runs.escalations.query()] == [True]
            assert runs.status.store.count(runs.escalations.checks_collection) == 0

    @pytest.mark.parametrize(
        "share, per_week",
        [(5, 10), (-0.1, 10), (True, 10), ("5%", 10), (0.1, 0), (0.1, 2.5), (0.1, None)],
    )
    def test_impossible_numbers_are_refused(self, share: Any, per_week: Any) -> None:
        options = {"extra_check_share": share, "extra_checks_per_week": per_week}
        with pytest.raises(ValueError, match="extra_check"):
            WorkflowEngine(recommendations=options)


def _config(**changes: Any) -> Dict[str, Any]:
    definition = copy.deepcopy(_workflow())
    definition["nodes"][0]["conditional_config"].update(changes)
    return definition


def test_not_if_another_person_decides_the_other_cases() -> None:
    definition = _config(if_false="team")
    [check, ask] = definition["nodes"]
    boss = {**ask, "node_id": "boss"}
    team = {"node_id": "team", "node_type": "group", "group_nodes": ["boss"]}
    nodes = {n["node_id"]: n for n in (check, ask, boss, team)}
    assert extra_check_at(check, nodes) is None
    nodes["team"] = {**team, "group_nodes": []}
    assert extra_check_at(check, nodes) == "ask"


@pytest.mark.parametrize(
    "definition, person",
    [
        (_workflow(), "ask"),
        (_workflow("workflow_input.amount <= 100", branch="if_false"), "ask"),
        (_workflow(human={"suggest_changes": False}), None),
        (_workflow(human={"actions": [{**ACTIONS[0], "approves": ["pay"]}, ACTIONS[2]]}), None),
        (_workflow(human={"actions": [ACTIONS[2], ACTIONS[0]]}), None),  # rejecting is first
        (_workflow(mapping={"who": {"from": "workflow_input.who"}}), None),  # not shown
        (_workflow("workflow_input.kind == 'gift'"), None),
        (_config(if_true=None), None),
    ],
)
def test_where_answers_teach_something(definition: Any, person: Optional[str]) -> None:
    nodes: List[Dict[str, Any]] = definition["nodes"]
    assert extra_check_at(nodes[0], {n["node_id"]: n for n in nodes}) == person


class TestEstimate:
    """How many questions the Studio's settings announce."""

    @staticmethod
    def _context(tmp_path: Path, **files: Any) -> AppContext:
        folder = tmp_path / "workflows"
        folder.mkdir()
        for name, definition in files.items():
            (folder / f"{name}.json").write_text(json.dumps(definition), encoding="utf-8")
        return AppContext.from_settings(tmp_path / "status.sqlite", workflows_dir=folder)

    def test_the_cases_that_nobody_was_asked_about(self, tmp_path: Path) -> None:
        other = {**_workflow(human={"suggest_changes": False}), "workflow_id": "left_out"}
        never = {**_workflow(), "workflow_id": "never_ran"}
        context = self._context(tmp_path, a=_workflow(), b=_workflow(), c=other, d=never)
        store = context.run_store()
        status, escalations = WorkflowStatusLogger(store=store), EscalationStore(store)
        more: Dict[str, Any] = {"status_logger": status, "escalations": escalations}
        with Runs(WorkflowEngine(recommendations={"extra_check_share": 1}, **more)) as runs:
            runs.escalations = escalations
            assert len(runs.asked(_workflow(), [20, 30, 120])) == 3
            runs.engine = WorkflowEngine(**more)
            assert len(runs.asked(_workflow(), [*range(10, 90), 120, 130])) == 2
            runs.engine.execute(other, {"amount": 10})
            dry = {**_workflow(), "tags": ["dry-run"]}
            WorkflowEngine(DryRunClient(), **more).execute(dry, {"amount": 10})
        estimate = extra_checks(context)
        assert estimate.days == 7 and estimate.cases_per_week == 82
        assert [(s.workflow_id, s.node_id, s.cases_per_week) for s in estimate.steps] == [
            ("expenses", "check", 82)
        ]

    def test_only_the_last_30_days(self, tmp_path: Path) -> None:
        context = self._context(tmp_path, a=_workflow())
        store = context.run_store()
        status = WorkflowStatusLogger(store=store)
        engine = WorkflowEngine(status_logger=status, escalations=EscalationStore(store))
        for age, times in ((40, 5), (13, 4), (0, 2)):
            started = (datetime.now(UTC) - timedelta(days=age)).isoformat()
            for _ in range(times):
                run_id = engine.execute(_workflow(), {"amount": 10}).metadata["run_id"]
                for collection in (status.runs_collection, status.nodes_collection):
                    store.update(collection, {"run_id": run_id}, {"started_at": started})
        estimate = extra_checks(context)
        assert (estimate.days, estimate.cases_per_week) == (14, 3)

    @pytest.mark.parametrize(
        "nodes",
        [None, "x", ["x"], [{}], [{"node_id": ["x"]}], [{"node_id": "x", "node_type": "human"}]],
    )
    def test_a_broken_workflow_does_not_hide_the_rest(
        self, tmp_path: Path, monkeypatch: Any, nodes: Any
    ) -> None:
        broken = {**_workflow(), "workflow_id": "broken"}
        context = self._context(tmp_path, a=broken, b=_workflow())
        (tmp_path / "workflows" / "c.json").write_text("{", encoding="utf-8")
        listed = context.workflow_files()
        [entry] = [e for f, e in listed.items() if f.endswith("a.json")]
        if nodes == ["x"]:
            entry["definition"]["nodes"][0]["conditional_config"]["if_true"] = ["ask"]
        else:
            entry["definition"]["nodes"] = nodes
        [other] = [e for f, e in listed.items() if f.endswith("b.json")]
        other["definition"]["workflow_name"] = 5
        store = context.run_store()
        WorkflowEngine(
            status_logger=WorkflowStatusLogger(store=store), escalations=EscalationStore(store)
        ).execute(_workflow(), {"amount": 10})
        monkeypatch.setattr(AppContext, "workflow_files", lambda _: listed)
        assert "expenses" in [s.workflow_id for s in extra_checks(context).steps]

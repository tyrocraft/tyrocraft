"""Recommendations from people's decisions on categories, and their random checks."""

import copy
import json
from typing import Any, Dict, Iterator, List, Optional

import pytest

from tyrocraft.core.decisions import decisions
from tyrocraft.core.dependency_graph import get_child_node_ids
from tyrocraft.core.mapping_fields import field_problems
from tyrocraft.core.recommendations import (
    accept_recommendation,
    dismiss_recommendation,
    recommendation_item,
    recommendations,
    refresh_recommendations,
)
from tyrocraft.core.workflow_engine import WorkflowEngine
from tyrocraft.core.workflow_validator import WorkflowValidator
from tyrocraft.dry_run import DryRunClient
from tyrocraft.tests.test_decision_limits import ACTIONS, ANY, Desk, Runs
from tyrocraft.visualization import _branches


def _group(node_id: str, members: Any = ()) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "group",
        "name": node_id.title(),
        "dependencies": [],
        "group_nodes": list(members),
    }


def _workflow(
    cases: Any = None, default: Optional[str] = "pay", human: Any = None, **config: Any
) -> Dict[str, Any]:
    """A switch that asks a person about some types of expenses."""
    person = {
        "node_id": "ask",
        "node_type": "human",
        "name": "Ask",
        "dependencies": [],
        "input_mapping": {"type": {"from": "workflow_input.type"}},
        "human_config": {"title": "Approve it", "actions": ACTIONS, **(human or {})},
    }
    schema = {"type": "object", "properties": {"type": {}, "region": {"enum": ["north", 7]}}}
    return {
        "workflow_id": "expenses",
        "workflow_name": "Expenses",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {**ANY, "inline": schema}},
        "workflow_output": {"schema": ANY},
        "nodes": [
            {
                "node_id": "check",
                "node_type": "switch",
                "name": "Check",
                "dependencies": [],
                "switch_config": {
                    "switch_field": "workflow_input.type",
                    "cases": {"travel": "ask", "gift": "ask"} if cases is None else cases,
                    **({"default": default} if default else {}),
                    **config,
                },
            },
            person,
            _group("pay"),
            _group("book"),
        ],
    }


class Categories(Desk):
    def on(self, category: Any, count: int, action: str = "approve", **ask: Any) -> None:
        self.decide([category] * count, action, **{"context": {"type": category}, **ask})

    def found(self, definition: Any = None, **options: Any) -> List[Dict[str, Any]]:
        definition = definition or _workflow()
        found = recommendations(self.status, "expenses", definition=definition, **options)
        return [r for r in found if r["kind"] == "category"]


@pytest.fixture
def desk() -> Categories:
    return Categories()


def _applied(definition: Dict[str, Any], changes: Any) -> Dict[str, Any]:
    """The definition with the changes, as the Studio makes them."""
    changed = copy.deepcopy(definition)
    for change in changes:
        target = next(n for n in changed["nodes"] if n["node_id"] == change["node_id"])
        *keys, last = change["path"].split(".")
        for key in keys:
            target = target.setdefault(key, {})
        if "merge" in change:
            merged = {**target.get(last, {}), **change["merge"]}
            target[last] = {key: value for key, value in merged.items() if value is not None}
        else:
            target[last] = change["value"]
    assert WorkflowValidator().validate(changed) == (True, [])
    return changed


class TestSuggestion:
    def test_the_evidence_and_the_change(self, desk: Categories) -> None:
        desk.on("travel", 19)
        desk.on("travel", 1, "reject")
        desk.on("gift", 12, "reject")  # another category at the same human node
        [found] = desk.found()
        assert found["id"] == "category:check:stop:travel"
        assert found["title"] == "Stop asking about “travel” at ask"
        assert "in 19 of 20 cases (decided by 3 people on" in found["detail"]
        assert "check can send such cases to pay. Then nobody at ask is asked" in found["detail"]
        assert "but for 20%, picked at random" in found["detail"]
        evidence = found["evidence"]
        assert (evidence["category"], evidence["cases"], evidence["approved"]) == ("travel", 20, 19)
        assert evidence["needs"] == "10 decisions on the category, 90% of them approvals"
        [exception] = evidence["exceptions"]
        assert set(exception) == {"run_id", "escalation_id"}
        changed = _applied(_workflow(), found["action"]["changes"])
        assert changed["nodes"][0]["switch_config"] == {
            "switch_field": "workflow_input.type",
            "cases": {"travel": "pay", "gift": "ask"},
            "default": "pay",
            "control": {"cases": {"travel": "ask"}, "share": 0.2},
        }

    def test_too_few_or_mixed_decisions(self, desk: Categories) -> None:
        desk.on("travel", 9)
        assert desk.found() == []
        desk.on("travel", 2, "reject")
        desk.on("travel", 7)
        assert desk.found() == []
        assert len(desk.found(limit_share=0.8)) == 1
        assert desk.found(limit_share=0.8, limit_cases=19) == []

    def test_timeouts_do_not_count(self, desk: Categories) -> None:
        for _ in range(12):
            asked = desk.escalations.create(
                "human_task",
                "Approve it",
                [{k: v for k, v in a.items() if k != "response_schema"} for a in ACTIONS],
                workflow_id="expenses",
                node_id="ask",
                run_id="run",
                path="check/ask",
                context={"type": "travel"},
                timeout_seconds=0.001,
                on_timeout="approve",
            )
            desk.escalations.wait(asked.escalation_id)
        assert desk.found() == []

    @pytest.mark.parametrize("path", ["other/ask", "ask", None])
    def test_only_the_decisions_that_the_switch_asked_for(
        self, desk: Categories, path: Optional[str]
    ) -> None:
        desk.on("travel", 12, path=path)
        assert desk.found() == []

    def test_a_default_that_the_switch_does_not_know(self, desk: Categories) -> None:
        desk.on("travel", 12)
        definition = _workflow()
        definition["nodes"][1]["input_mapping"]["type"]["default"] = "travel"
        assert desk.found(definition) == []
        definition["nodes"][1]["input_mapping"]["type"]["default"] = "-"
        assert len(desk.found(definition)) == 1

    def test_a_run_approves_a_category_once(self, desk: Categories) -> None:
        desk.on("travel", 12, run_id="run")
        assert desk.found() == []

    @pytest.mark.parametrize(
        "definition",
        [
            _workflow(human={"suggest_changes": False}),
            _workflow(human={"auto_reject": [{"if_empty": "type"}]}),
            _workflow(human={"actions": [ACTIONS[1], ACTIONS[0]]}),
            _workflow({"travel": "pay"}, default="ask"),
        ],
    )
    def test_no_candidate(self, desk: Categories, definition: Any) -> None:
        desk.on("travel", 12)
        assert desk.found(definition) == []

    def test_a_person_who_is_not_shown_the_category(self, desk: Categories) -> None:
        desk.on("travel", 12)
        definition = _workflow()
        definition["nodes"][1]["input_mapping"] = {"note": {"from": "workflow_input.note"}}
        assert desk.found(definition) == []

    def test_a_broken_switch_does_not_hide_the_rest(self, desk: Categories) -> None:
        desk.on("travel", 12)
        definition = _workflow()
        definition["nodes"].insert(0, {"node_id": "broken", "node_type": "switch"})
        assert len(desk.found(definition)) == 1


class TestRoutes:
    def _options(self, desk: Categories, definition: Any) -> Any:
        desk.on("travel", 12)
        [found] = desk.found(definition)
        return found, (found["action"] or {}).get("options")

    def test_a_person_chooses_one_of_several(self, desk: Categories) -> None:
        definition = _workflow({"travel": "ask", "train": "book"})
        found, options = self._options(desk, definition)
        assert "changes" not in found["action"] and "which you choose" in found["detail"]
        assert [option["label"] for option in options] == ["book", "pay"]
        for option in options:
            changed = _applied(definition, option["changes"])["nodes"][0]["switch_config"]
            assert changed["cases"]["travel"] == option["label"]

    def test_without_a_default_no_step_is_a_route(self, desk: Categories) -> None:
        definition = _workflow({"travel": "ask"}, default=None)
        found, options = self._options(desk, definition)
        assert options is None and "on without a step" in found["detail"]
        changed = _applied(definition, found["action"]["changes"])["nodes"][0]["switch_config"]
        assert changed["cases"] == {} and changed["control"]["cases"] == {"travel": "ask"}

    def test_none_if_every_route_asks(self, desk: Categories) -> None:
        """Also inside a group."""
        definition = _workflow({"travel": "ask"}, default="team")
        definition["nodes"] += [_group("team", ["inner"]), {**definition["nodes"][1]}]
        definition["nodes"][-1]["node_id"] = "inner"
        found, _ = self._options(desk, definition)
        assert found["action"] is None and "no route without a person" in found["detail"]

    def test_another_category_keeps_the_first_ones_checks(self, desk: Categories) -> None:
        control = {"cases": {"travel": "ask"}, "share": 0.05}
        definition = _workflow({"travel": "pay", "gift": "ask"}, control=control)
        desk.on("gift", 12)
        [found] = desk.found(definition)
        assert "but for 5%," in found["detail"]
        changed = _applied(definition, found["action"]["changes"])["nodes"][0]["switch_config"]
        assert changed["control"] == {"cases": {"travel": "ask", "gift": "ask"}, "share": 0.05}


class TestNames:
    """A value that only the data has may be a person's name."""

    def test_a_hint_without_the_name(self, desk: Categories) -> None:
        desk.on("Miller", 12)
        desk.on("Smith", 14)
        desk.on("Smith", 1, "reject")
        desk.on("Jones", 3)
        [found] = desk.found(_workflow({"travel": "pay"}, default="ask"))
        assert found["id"] == "category:check:unlisted:ask" and found["action"] is None
        assert "2 categories" in found["title"] and "26 of 27 cases" in found["detail"]
        assert found["evidence"]["categories"] == found["value"] == 2
        assert not any(name in json.dumps(found) for name in ("Miller", "Smith", "Jones"))
        asked = [desk.escalations.get(e["escalation_id"]) for e in found["evidence"]["examples"]]
        assert [e.context["type"] for e in asked if e] == ["Smith", "Miller"]  # type: ignore[index]

    def test_every_limit_says_so(self, desk: Categories) -> None:
        for number in range(12):
            desk.on(f"customer {number}", 2)
        [found] = desk.found(_workflow({}, default="ask"), limit_cases=2)
        assert (len(found["evidence"]["examples"]), found["evidence"]["categories"]) == (10, 12)

    @pytest.mark.parametrize("value, name", [("north", "north"), (7, "7")])
    def test_a_value_that_a_schema_allows_is_named(
        self, desk: Categories, value: Any, name: str
    ) -> None:
        desk.on(value, 12)
        definition = _workflow({"travel": "pay"}, default="ask")
        [found] = desk.found(definition)
        assert found["evidence"]["category"] == name
        cases = _applied(definition, found["action"]["changes"])["nodes"][0]["switch_config"]
        assert cases["cases"] == {"travel": "pay", name: "pay"}

    @pytest.mark.parametrize("value", [None, "[redacted]", ["a"], {"a": 1}])
    def test_other_values_are_skipped(self, desk: Categories, value: Any) -> None:
        desk.on(value, 12)
        assert desk.found(_workflow({}, default="ask")) == []


class TestInbox:
    def test_accept_dismiss_and_the_decision_log(self, desk: Categories) -> None:
        def shown() -> List[str]:
            definition = _workflow({"travel": "ask", "train": "book"}, default="ask")
            item = refresh_recommendations(desk.status, "expenses", definition=definition)
            return [r.id.split(":", 2)[2] for r in item.recommendations] if item else []

        desk.on("travel", 12)
        desk.on("Miller", 12)
        assert shown() == ["stop:travel", "unlisted:ask"]
        accept_recommendation(desk.status, "expenses", "category:check:stop:travel", "ada")
        dismiss_recommendation(desk.status, "expenses", "category:check:unlisted:ask", "bo")
        assert shown() == []
        desk.on("travel", 12)  # it wasn't changed after all
        desk.on("Smith", 12)  # another category that isn't listed
        assert shown() == ["stop:travel", "unlisted:ask"]
        log = decisions(desk.status.store, "expenses")
        assert [(d.kind, d.accepted, d.by) for d in log] == [
            ("category", False, "bo"),
            ("category", True, "ada"),
        ]
        assert "Miller" not in str(log)


CONTROL = {"cases": {"travel": "ask"}, "share": 0.2}


class TestChecks:
    def test_wrong_checks_lead_back(self, desk: Categories) -> None:
        changed = _workflow({"travel": "pay", "gift": "ask"}, control=CONTROL)
        desk.on("travel", 30)
        desk.on("travel", 8, control=True)
        desk.on("travel", 1, "reject", control=True)
        assert desk.found(changed) == []
        desk.on("travel", 1, "reject", control=True)
        [found] = desk.found(changed)
        assert found["id"] == "category:check:ask:travel"
        assert (found["evidence"]["cases"], found["evidence"]["approved"]) == (10, 8)
        back = _applied(changed, found["action"]["changes"])
        assert back["nodes"][0]["switch_config"]["cases"]["travel"] == "ask"
        assert desk.found(back) == []  # not suggested again while these are known

    def test_a_repeated_answer_is_one_case(self, desk: Categories) -> None:
        """The nodes around were retried; a loop's items are cases of their own."""
        changed = _workflow({"travel": "pay"}, control=CONTROL)
        desk.on("travel", 3, "decline", control=True, run_id="run")
        assert desk.found(changed) == []
        for i in range(2):
            path = f"loop/{i}/check/ask"
            desk.on("travel", 1, "decline", control=True, run_id="other", path=path)
        [found] = desk.found(changed)
        assert found["evidence"]["cases"] == 3

    def test_no_button_that_sets_the_old_route_free(self, desk: Categories) -> None:
        """Without the case, it would be a step of its own, which every run runs."""
        desk.on("travel", 2, "reject", control=True)
        definition = _workflow({"travel": "book"}, control=CONTROL)
        [found] = desk.found(definition)
        assert found["action"] is None and "nothing else leads to book" in found["detail"]
        for cases, default in (({"travel": "book", "train": "book"}, "pay"), ({}, "pay")):
            [found] = desk.found(_workflow(cases, default, control=CONTROL))
            assert found["action"]

    @pytest.mark.parametrize(
        "control, error",
        [
            (CONTROL, None),
            ({**CONTROL, "cases": {"travel": "pay"}}, "must be a human node"),
            ({**CONTROL, "cases": {"travel": "gone"}}, "must be a human node"),
            ({**CONTROL, "share": 1.1}, "maximum"),
            ({**CONTROL, "shares": 1}, "shares"),
            ({"cases": {}}, "share"),
        ],
    )
    def test_validation(self, control: Any, error: Optional[str]) -> None:
        valid, errors = WorkflowValidator().validate(_workflow(control=control))
        assert valid is (error is None)
        assert error is None or error in " ".join(errors)

    def test_a_switch_needs_a_case(self) -> None:
        assert not WorkflowValidator().validate(_workflow({}, default=None))[0]

    def test_a_person_only_the_checks_ask_belongs_to_the_switch(self) -> None:
        [switch, *_] = _workflow({"travel": "pay"}, control=CONTROL)["nodes"]
        assert "ask" in get_child_node_ids(switch)
        assert ("travel (random check)", "ask") in _branches(switch)


class CategoryRuns(Runs):
    def on(self, definition: Any, *types: Any) -> List[Any]:
        """The types a person was asked about, and whether as a check."""
        before = {e.escalation_id for e in self.escalations.query()}
        for value in types:
            result = self.engine.execute(definition, {"type": value})
            assert result.success, result.error
        new = [e for e in self.escalations.query() if e.escalation_id not in before]
        return sorted((e.context["type"], e.control) for e in new)  # type: ignore[index]


@pytest.fixture
def runs() -> Iterator[CategoryRuns]:
    with CategoryRuns() as found:
        yield found


class TestEngine:
    def test_from_the_decisions_to_the_checks(self, runs: CategoryRuns) -> None:
        """On an engine without an ``llm_client``."""
        definition = _workflow()
        assert len(runs.on(definition, *["travel"] * 10, "gift", "other")) == 11
        item = recommendation_item(runs.status, "expenses")
        assert item is not None
        [found] = item.recommendations
        assert found.id == "category:check:stop:travel" and found.action
        changed = _applied(definition, found.action["changes"])
        assert field_problems(changed, {}) == ([], [])
        changed["nodes"][0]["switch_config"]["control"]["share"] = 1
        assert runs.on(changed, "travel", "gift", "other") == [("gift", False), ("travel", True)]

    @pytest.mark.parametrize("default", ["pay", None])
    def test_the_chosen_share_is_asked(self, runs: CategoryRuns, default: Optional[str]) -> None:
        """Also if only the checks ask the person, and if the category has no route."""
        control = {**CONTROL}
        changed = _workflow({}, default=default, control=control)
        assert 3 <= len(runs.on(changed, *["travel"] * 100)) <= 40  # chance fails 1 in 10^5
        control["share"] = 0
        assert runs.on(changed, *["travel"] * 10) == []

    def test_a_control_never_spares_a_person(self, runs: CategoryRuns) -> None:
        control = {"cases": {"travel": "ask"}, "share": 1}
        assert runs.on(_workflow(control=control), "travel") == [("travel", False)]

    def test_nor_one_inside_a_group(self, runs: CategoryRuns) -> None:
        definition = _workflow({"travel": "team"}, control={**CONTROL, "share": 1})
        definition["nodes"] += [
            _group("team", ["boss"]),
            {**definition["nodes"][1], "node_id": "boss"},
        ]
        assert runs.on(definition, "travel") == [("travel", False)]

    @pytest.mark.parametrize("around", ["group", "loop"])
    @pytest.mark.parametrize("kind", ["switch", "conditional"])
    def test_a_retry_around_it_does_not_drop_an_answer(
        self, runs: CategoryRuns, monkeypatch: Any, kind: str, around: str
    ) -> None:
        """First picked at random, then a member after it fails: a group keeps the answer, an
        ``until_success`` loop starts over and asks again instead of drawing again."""
        draws = iter([True, False])
        monkeypatch.setattr(
            "tyrocraft.core.nodes.conditions.in_control_group", lambda *_: next(draws, False)
        )
        calls: List[int] = []

        def flaky(_: Any, __: Any) -> Any:
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("try again")
            return {}

        runs.engine.register_function("flaky", flaky)
        definition = _workflow({"travel": "pay"}, control=CONTROL)
        if kind == "conditional":
            [switch] = [n for n in definition["nodes"] if n["node_id"] == "check"]
            del switch["switch_config"]
            switch["node_type"] = kind
            switch["conditional_config"] = {
                "condition": "workflow_input.type == 'gift'",
                "if_true": "ask",
                "if_false": "pay",
                "control": {"condition": "workflow_input.type == 'travel'", "share": 0.2},
            }
        both: Dict[str, Any] = {
            **_group("both", ["check", "flaky"]),
            "group_execution": "sequential",
            "error_handling": {"strategy": "retry", "max_retries": 1},
        }
        if around == "loop":
            for key in ("group_nodes", "group_execution"):
                del both[key]
            both["node_type"] = "loop"
            both["loop_config"] = {
                "condition_type": "until_success",
                "loop_body": ["check", "flaky"],
                "max_iterations": 1,
            }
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
            both,
        ]
        asked = 1 if around == "group" else 2
        assert runs.on(definition, "travel") == [("travel", True)] * asked and len(calls) == 2

    def test_the_output_says_so(self, runs: CategoryRuns) -> None:
        changed = _workflow({"travel": "pay"}, control={**CONTROL, "share": 1})
        changed["nodes"][0]["output_mapping"] = {"is_workflow_output": True}
        output = json.dumps(runs.engine.execute(changed, {"type": "travel"}).output)
        assert '"branch_executed": "ask"' in output and '"control": true' in output
        assert '"control"' not in json.dumps(runs.engine.execute(changed, {"type": "gift"}).output)

    def test_not_in_a_dry_run(self) -> None:
        changed = _workflow({"travel": "pay"}, control={**CONTROL, "share": 1})
        changed["nodes"][0]["output_mapping"] = {"is_workflow_output": True}
        result = WorkflowEngine(DryRunClient()).execute(changed, {"type": "travel"})
        assert result.success and '"branch_executed": "pay"' in json.dumps(result.output)

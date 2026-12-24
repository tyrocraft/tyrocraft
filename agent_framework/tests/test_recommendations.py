"""Tests for recommendations: the rules, their thresholds, and the per-workflow Inbox item."""

from typing import Any, List

import pytest

from agent_framework.core import WorkflowStatusLogger
from agent_framework.core.recommendations import (
    RecommendationConflict,
    accept_recommendation,
    acknowledge_recommendations,
    dismiss_recommendation,
    propose_recommendation,
    recommendation_items,
    recommendations,
    refresh_recommendations,
)
from agent_framework.tests.records import plain
from agent_framework.tests.test_analytics import Recorder, _task


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


def _runs(rec: Recorder, count: int, version: str = "1.0.0", **node: Any) -> None:
    failed = node.get("status") == "failed"
    for _ in range(count):
        rec.run([_task(**node)], status="failed" if failed else "succeeded", version=version)


def _kinds(rec: Recorder, **options: Any) -> List[str]:
    return [r["id"] for r in recommendations(rec.status, "flow", **options)]


MISSING = "At 'root': 'answer' is a required property (schema path: required)"
BAD = {"llm_attempts": 2}  # succeeded, but not first time


class TestRules:
    def test_recurring_validation_error(self, rec: Recorder) -> None:
        _runs(rec, 10, status="failed", validation_errors=[MISSING])
        _runs(rec, 30)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "error:a:response:answer:required"
        assert (found["kind"], found["node_id"]) == ("error", "a")
        assert found["value"] == pytest.approx(0.25)
        assert found["evidence"]["example"] == MISSING
        assert found["action"] is None

    def test_rare_or_few_errors_are_not_recommended(self, rec: Recorder) -> None:
        _runs(rec, 9, status="failed", validation_errors=[MISSING])  # under 10 executions
        assert _kinds(rec) == []
        _runs(rec, 1, status="failed", validation_errors=[MISSING])
        _runs(rec, 60)  # 10 of 70: under 20%
        assert _kinds(rec) == []

    def test_switch_to_a_better_model(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 10, **BAD)  # m1, now in use
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "model:a:m1->m2"
        assert found["evidence"]["metric"] == "first_pass_rate"
        assert (found["evidence"]["current"], found["evidence"]["better"]) == (0.0, 1.0)
        assert found["action"]["changes"] == [
            {
                "node_id": "a",
                "path": "agent_component.model_requirements.selected_model",
                "value": "m2",
            }
        ]

    def test_no_switch_when_the_better_model_is_in_use(self, rec: Recorder) -> None:
        _runs(rec, 10, **BAD)
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        assert _kinds(rec) == []

    def test_capping_hurts(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, max_tokens_configured=500, **BAD)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "capping:a"
        assert found["action"]["changes"] == [
            {"path": "inherited_constraints.token_budget", "scale": 1.5}
        ]

    def test_lessons_hurt(self, rec: Recorder) -> None:
        _runs(rec, 10, memory={"used": 0, "learned": 0, "group": "control"})
        _runs(rec, 10, memory={"used": 4, "learned": 0, "group": "lessons"}, **BAD)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "lessons:a"
        assert found["action"]["changes"] == [
            {"node_id": "a", "path": "agent_component.memory", "value": False}
        ]

    def test_lessons_rule_ignores_chance_and_executions_before_the_first_lesson(
        self, rec: Recorder
    ) -> None:
        _runs(rec, 20, memory={"used": 0, "learned": 0})  # no lessons yet, all fine
        _runs(rec, 10, memory={"used": 0, "learned": 0, "group": "control"})
        _runs(rec, 8, memory={"used": 1, "learned": 0, "group": "lessons"})
        _runs(rec, 2, memory={"used": 1, "learned": 0, "group": "lessons"}, **BAD)
        assert _kinds(rec) == []  # 80% against 100%, of 10 each

    def test_error_that_lessons_do_not_prevent(self, rec: Recorder) -> None:
        error = "At 'root': 'answer' is a required property (schema path: required)"
        memory = {"used": 1, "learned": 1, "group": "lessons"}
        _runs(rec, 10, memory=memory, correction_errors=[error])
        [found] = recommendations(rec.status, "flow")
        assert found["evidence"]["with_lessons"] == 10
        assert "10 of them had lessons in the prompt" in found["detail"]

    def test_system_prompt_change_made_it_worse(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, system_prompt_hash="p2" * 32, **BAD)
        [found] = recommendations(rec.status, "flow")
        assert found["id"] == "change:a:system_prompt:" + "p2" * 32
        assert found["evidence"]["before"]["first_pass_rate"] == 1.0

    def test_an_improving_change_is_not_recommended(self, rec: Recorder) -> None:
        _runs(rec, 10, **BAD)
        _runs(rec, 10, system_prompt_hash="p2" * 32)
        assert _kinds(rec) == []

    def test_version_and_tool_changes(self, rec: Recorder) -> None:
        _runs(rec, 10)
        _runs(rec, 10, version="2.0.0", **BAD)
        assert _kinds(rec) == ["change:a:version:2.0.0"]

        tools = Recorder()
        _runs(tools, 10, tools=[{"server": "s", "tool": "t", "hash": "h1" * 32}])
        _runs(tools, 10, tools=[{"server": "s", "tool": "t", "hash": "h2" * 32}], **BAD)
        assert [r["kind"] for r in recommendations(tools.status, "flow")] == ["change"]

    def test_thresholds(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 19)
        _runs(rec, 1, **BAD)  # m1 95% vs m2 100%: under 10 pp
        assert _kinds(rec) == []
        assert _kinds(rec, delta=0.05) == ["model:a:m1->m2"]
        assert _kinds(rec, delta=0.05, min_executions=11) == []


class TestInboxItem:
    def _model_case(self, rec: Recorder) -> None:
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2})
        _runs(rec, 10, **BAD)

    def test_no_item_without_recommendations(self, rec: Recorder) -> None:
        _runs(rec, 10)
        assert plain(refresh_recommendations(rec.status, "flow")) is None
        assert plain(recommendation_items(rec.status)) == []

    def test_open_acknowledge_and_reopen(self, rec: Recorder) -> None:
        self._model_case(rec)
        item = plain(refresh_recommendations(rec.status, "flow"))
        assert item is not None
        assert item["status"] == "open"
        assert [r["id"] for r in item["recommendations"]] == ["model:a:m1->m2"]

        acknowledged = plain(acknowledge_recommendations(rec.status, "flow", "ada"))
        assert (acknowledged["status"], acknowledged["acknowledged_by"]) == ("acknowledged", "ada")
        again = plain(refresh_recommendations(rec.status, "flow"))
        assert again is not None and again["status"] == "acknowledged"  # nothing new

        _runs(rec, 10, status="failed", validation_errors=[MISSING])  # a new one
        reopened = plain(refresh_recommendations(rec.status, "flow"))
        assert reopened is not None and reopened["status"] == "open"
        assert plain(recommendation_items(rec.status, status="open"))[0]["workflow_id"] == "flow"

    def test_dismissed_until_the_evidence_moves(self, rec: Recorder) -> None:
        self._model_case(rec)
        plain(refresh_recommendations(rec.status, "flow"))
        item = plain(dismiss_recommendation(rec.status, "flow", "model:a:m1->m2", "ada"))
        assert item["recommendations"] == []
        assert item["status"] == "closed"
        assert item["dismissed"]["model:a:m1->m2"]["by"] == "ada"

        _runs(rec, 1, **BAD)  # m1 still 0% first pass: the same evidence
        assert plain(refresh_recommendations(rec.status, "flow"))["recommendations"] == []  # type: ignore[index]

        # The gap grows past the threshold again? It can't (100 pp); m2 falling back
        # narrows it by more than 10 pp: a different picture, shown again
        _runs(rec, 10, llm_parameters={"model": "m2", "temperature": 0.2}, **BAD)
        _runs(rec, 1, **BAD)
        item = plain(refresh_recommendations(rec.status, "flow", delta=0.05))
        assert item is not None
        assert [r["id"] for r in item["recommendations"]] == ["model:a:m1->m2"]
        assert "model:a:m1->m2" not in item["dismissed"]

    def test_dismissing_one_computed_over_another_range(self, rec: Recorder) -> None:
        self._model_case(rec)
        with pytest.raises(KeyError):
            plain(
                dismiss_recommendation(rec.status, "flow", "model:a:m1->m2", "ada")
            )  # no item, no value
        item = plain(dismiss_recommendation(rec.status, "flow", "model:a:m1->m2", "ada", value=1.0))
        assert item["dismissed"]["model:a:m1->m2"]["value"] == 1.0
        assert plain(refresh_recommendations(rec.status, "flow"))["recommendations"] == []  # type: ignore[index]

    def test_closes_when_nothing_is_left(self, rec: Recorder) -> None:
        self._model_case(rec)
        plain(refresh_recommendations(rec.status, "flow"))
        _runs(rec, 30, llm_parameters={"model": "m2", "temperature": 0.2})  # m2 now in use
        item = plain(refresh_recommendations(rec.status, "flow"))
        assert item is not None and item["status"] == "closed"
        assert plain(recommendation_items(rec.status, status="open")) == []


class TestEngineRefresh:
    """An engine that is asked to refreshes a workflow's item after each run."""

    def _engine(self, **options: Any) -> Any:
        from agent_framework.core import WorkflowEngine
        from agent_framework.core.escalations import EscalationStore
        from agent_framework.tests.test_status_logger import _client

        store = WorkflowStatusLogger().store
        return WorkflowEngine(
            default_model="gpt-4",
            llm_client=options.pop("llm_client", None) or _client(),
            status_logger=WorkflowStatusLogger(store=store),
            escalations=EscalationStore(store),
            **options,
        )

    def _calls(self, monkeypatch: pytest.MonkeyPatch) -> List[Any]:
        import agent_framework.core.recommendations as module

        calls: List[Any] = []
        monkeypatch.setattr(
            module,
            "refresh_recommendations",
            lambda status, workflow_id, **options: calls.append((workflow_id, options)),
        )
        return calls

    @pytest.mark.parametrize(
        "given, options", [(True, {}), ({}, {}), ({"delta": 0.2}, {"delta": 0.2})]
    )
    def test_after_each_run(
        self, monkeypatch: pytest.MonkeyPatch, given: Any, options: Any
    ) -> None:
        from agent_framework.tests.test_status_logger import _two_step_workflow

        calls = self._calls(monkeypatch)
        engine = self._engine(recommendations=given)
        engine.execute(_two_step_workflow(), {})
        assert calls == [("two_steps", options)]

    def test_not_by_default_nor_for_dry_runs_and_without_escalations(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from agent_framework.core import WorkflowEngine
        from agent_framework.dry_run import DryRunClient
        from agent_framework.tests.test_status_logger import _client, _two_step_workflow

        calls = self._calls(monkeypatch)
        self._engine().execute(_two_step_workflow(), {})
        self._engine(recommendations=False).execute(_two_step_workflow(), {})
        self._engine(recommendations=True, llm_client=DryRunClient()).execute(
            _two_step_workflow(), {}
        )
        WorkflowEngine(
            default_model="gpt-4",
            llm_client=_client(),
            status_logger=WorkflowStatusLogger(),
            recommendations=True,
        ).execute(_two_step_workflow(), {})
        assert calls == []

    def test_a_failing_refresh_never_fails_the_run(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import agent_framework.core.recommendations as module
        from agent_framework.tests.test_status_logger import _two_step_workflow

        calls: List[Any] = []

        def broken(*args: Any, **kwargs: Any) -> None:
            calls.append(args)
            raise RuntimeError("store down")

        monkeypatch.setattr(module, "refresh_recommendations", broken)
        assert self._engine(recommendations=True).execute(_two_step_workflow(), {}).success
        assert calls


class TestProposed:
    CHANGE = ("prompt", "Say that `answer` is required", "Missing in 8 of 20 runs")

    def test_stays_until_a_person_decides_and_is_not_made_again(self, rec: Recorder) -> None:
        _runs(rec, 20)
        item = propose_recommendation(rec.status, "flow", "a", *self.CHANGE, "mcp", "Answer.")
        [proposed] = item.recommendations
        assert proposed.action is not None and proposed.action["changes"] == [
            {
                "node_id": "a",
                "path": "agent_component.system_prompt",
                "value": {"source_type": "inline", "inline": "Answer."},
            }
        ]
        again = propose_recommendation(rec.status, "flow", "a", *self.CHANGE, "mcp", "Answer.")
        assert len(again.recommendations) == 1
        acknowledge_recommendations(rec.status, "flow", "ana")
        refreshed = refresh_recommendations(rec.status, "flow")
        assert refreshed is not None and refreshed.status == "acknowledged"
        assert [r.id for r in refreshed.recommendations] == [proposed.id]

        done = accept_recommendation(rec.status, "flow", proposed.id, "ana")
        assert (done.status, done.recommendations, done.proposed) == ("closed", [], [])
        again = propose_recommendation(rec.status, "flow", "a", *self.CHANGE, "mcp", "Answer.")
        assert again.recommendations == []
        refreshed = refresh_recommendations(rec.status, "flow")
        assert refreshed is not None and refreshed.recommendations == []

    def test_one_of_each_kind_waits_per_node(self, rec: Recorder) -> None:
        rec.run([_task(), _task(node_id="b")])
        for node_id, kind in (("a", "prompt"), ("a", "schema"), ("b", "prompt")):
            propose_recommendation(rec.status, "flow", node_id, kind, "X", "Y")
        with pytest.raises(RecommendationConflict, match="system prompt of 'a' waits"):
            propose_recommendation(rec.status, "flow", "a", "prompt", "Z", "Y")
        [item] = recommendation_items(rec.status, "open")
        assert len(item.recommendations) == 3

    @pytest.mark.parametrize(
        "kind, change, prompt, message",
        [
            ("model", "X", None, "kind must be"),
            ("prompt", " ", None, "A change has"),
            ("prompt", "X", " ", "A system_prompt has"),
            ("schema", "X", "Answer.", "goes with the kind prompt"),
        ],
    )
    def test_refused(
        self, rec: Recorder, kind: str, change: str, prompt: Any, message: str
    ) -> None:
        _runs(rec, 1)
        with pytest.raises(ValueError, match=message):
            propose_recommendation(rec.status, "flow", "a", kind, change, "Y", None, prompt)

    def test_only_for_a_task_node_that_ran(self, rec: Recorder) -> None:
        rec.run([_task(node_type="human")])
        with pytest.raises(KeyError):
            propose_recommendation(rec.status, "flow", "a", "prompt", "X", "Y")

"""Tests for recommendations: the rules, their thresholds, and the per-workflow Inbox item."""

import json
from typing import Any, Dict, List

import pytest

from agent_framework.core import PREBUILT_WORKFLOWS_DIR, WorkflowStatusLogger
from agent_framework.core.decisions import decisions
from agent_framework.core.recommendations import (
    RecommendationConflict,
    accept_recommendation,
    acknowledge_recommendations,
    applied_effect,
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


def _node(node_id: str, *dependencies: str, **config: Any) -> Dict[str, Any]:
    return {"node_id": node_id, "node_type": "task", "dependencies": [*dependencies], **config}


def _reads(source: str) -> Dict[str, Any]:
    return {"input_mapping": {"text": {"from": source}}}


class TestSpeed:
    """What would shorten a run, by the recorded durations and the workflow's definition."""

    def _speed(
        self,
        strategy: str,
        nodes: List[Dict[str, Any]],
        seconds: Dict[str, float],
        iterations: int = 0,
        runs: int = 10,
        **options: Any,
    ) -> List[Dict[str, Any]]:
        """The recommendations after ``runs`` runs in which each node took ``seconds``
        (and each loop had ``iterations``)."""
        rec = Recorder()
        inside = [
            _task(node_id=child, parent_node_id=node["node_id"], loop_iteration=i)
            for node in nodes
            if node["node_type"] == "loop"
            for child in node["loop_config"]["loop_body"]
            for i in range(iterations)
        ]
        for _ in range(runs):
            rec.run([_task(node_id=n, duration_ms=s * 1000) for n, s in seconds.items()] + inside)
        definition = {"workflow_id": "flow", "execution_strategy": strategy, "nodes": nodes}
        found = recommendations(rec.status, "flow", **{"definition": definition, **options})
        assert all(r["kind"] == "speed" for r in found)
        return found

    def test_independent_nodes_of_a_sequential_workflow(self) -> None:
        nodes = [_node("a"), _node("b"), _node("c"), _node("end", "a", "b", "c")]
        nodes[3].update(input_mapping={n: {"from": f"{n}.output"} for n in "abc"})
        seconds = {"a": 3, "b": 3, "c": 3, "end": 3}
        [found] = self._speed("sequential", nodes, seconds)
        assert (found["id"], found["node_id"]) == ("speed::dag", None)
        assert found["value"] == pytest.approx(0.5)
        assert found["evidence"]["run_ms"] == 12_000
        assert found["evidence"]["estimated_ms"] == 6000
        assert [n["share"] for n in found["evidence"]["critical_path"]] == [0.25] * 4
        assert found["action"]["changes"] == [{"path": "execution_strategy", "value": "dag"}]
        assert "side effects" in found["detail"]
        assert "6.0 s instead of 12.0 s" in found["detail"]

        assert self._speed("dag", nodes, seconds) == []
        assert self._speed("sequential", nodes, seconds, definition=None) == []

    def test_nothing_to_gain(self) -> None:
        chain = [_node("a"), _node("b", "a", **_reads("a.output.x")), _node("c")]
        assert self._speed("sequential", chain[:2], {"a": 3, "b": 3}) == []
        # c could run beside them: under 10% of the run, then under half a second
        assert self._speed("sequential", chain, {"a": 9, "b": 9, "c": 1.9}) == []
        assert self._speed("sequential", chain, {"a": 0.2, "b": 0.2, "c": 0.4}) == []
        assert self._speed("sequential", chain, {"a": 3, "b": 3, "c": 3}) != []

    def test_not_enough_runs_of_every_node(self) -> None:
        nodes = [_node("a"), _node("b")]
        assert self._speed("sequential", nodes, {"a": 3, "b": 3}, runs=9) == []
        assert self._speed("sequential", [*nodes, _node("new")], {"a": 3, "b": 3}) == []

    def test_no_dag_for_a_node_that_relies_on_the_order(self) -> None:
        nodes = [_node("a"), _node("b", **_reads("a.x"))]  # reads a without depending on it
        assert self._speed("sequential", nodes, {"a": 3, "b": 3}) == []

    def test_dependency_that_is_never_read(self) -> None:
        nodes = [
            _node("load"),
            _node("slow", "load", **_reads("load.output")),
            _node("last", "slow", **_reads("load.output")),
        ]
        [found] = self._speed("dag", nodes, {"load": 1, "slow": 5, "last": 4})
        assert (found["id"], found["node_id"]) == ("speed:last:waits:slow", "last")
        # it still waits for what it reads further up
        assert found["evidence"]["estimated_ms"] == 6000
        assert found["title"] == "Check whether last has to wait for slow"
        assert found["action"] is None

    @pytest.mark.parametrize(
        "config, inside",
        [
            (_reads("slow"), []),
            (_reads("${slow.output.x}"), []),
            (
                {
                    "node_type": "aggregator",
                    "aggregation_config": {"strategy": "merge", "source_nodes": ["slow"]},
                },
                [],
            ),
            (
                {
                    "node_type": "conditional",
                    "conditional_config": {"condition": "$.slow['output'].x == 1", "if_true": "in"},
                },
                [_node("in")],
            ),
            ({"node_type": "group", "group_nodes": ["in"]}, [_node("in", **_reads("slow.output"))]),
        ],
        ids=["mapping", "template", "aggregator", "condition", "inside a group"],
    )
    def test_dependency_that_is_read(self, config: Any, inside: Any) -> None:
        seconds = {"slow": 5, "last": 5}
        nodes = [_node("slow"), _node("last", "slow", **config), *inside]
        assert self._speed("dag", nodes, seconds) == []
        assert self._speed("dag", [_node("slow"), _node("last", "slow")], seconds) != []

    def test_a_task_takes_over_the_choice_of_a_model_recommender(self) -> None:
        schema = {"source_type": "file", "file_path": "model_recommender_output_schema.json"}
        nodes = [_node("pick", agent_component={"output_schema": schema}), _node("work", "pick")]
        assert self._speed("dag", nodes, {"pick": 5, "work": 5}) == []

    def _loop(self, *body: Dict[str, Any], **config: Any) -> List[Dict[str, Any]]:
        loop = {"condition_type": "for_each", "iterate_over": "workflow_input.items", **config}
        loop["loop_body"] = [n["node_id"] for n in body]
        return [_node("each", node_type="loop", loop_config=loop), *body]

    def test_loop_with_independent_iterations(self) -> None:
        nodes = self._loop(_node("draft"), _node("check", **_reads("draft.output")))
        [found] = self._speed("dag", nodes, {"each": 10}, iterations=5)
        assert (found["id"], found["node_id"]) == ("speed:each:iterations", "each")
        assert found["evidence"]["iterations"] == 5
        assert found["evidence"]["estimated_ms"] == 4000  # two rounds instead of five
        assert found["action"]["changes"] == [
            {"node_id": "each", "path": "loop_config.max_parallel_iterations", "value": 3}
        ]
        assert self._speed("dag", nodes, {"each": 10}, iterations=1) == []

    def test_loop_whose_nodes_may_have_side_effects_gets_a_question(self) -> None:
        nodes = self._loop(_node("send", node_type="tool"), _node("draft"))
        [found] = self._speed("dag", nodes, {"each": 10}, iterations=5)
        assert found["title"].startswith("Check whether each ")
        assert "side effects of send" in found["detail"]
        assert found["action"] is None

    @pytest.mark.parametrize(
        "config, body",
        [
            ({"max_parallel_iterations": 2}, [_node("draft")]),
            ({"condition_type": "count"}, [_node("draft")]),
            ({}, [_node("draft", **_reads("draft.output"))]),
            ({}, [_node("draft", **_reads("check.output")), _node("check")]),
        ],
        ids=["already parallel", "not for_each", "reads itself", "reads a later node"],
    )
    def test_loop_that_is_no_candidate(self, config: Any, body: Any) -> None:
        assert self._speed("dag", self._loop(*body, **config), {"each": 10}, iterations=5) == []

    def test_deliberate_order_of_improve_target_gets_at_most_a_question(self) -> None:
        path = PREBUILT_WORKFLOWS_DIR / "improve_target.json"
        definition = json.loads(path.read_text(encoding="utf-8"))
        loops = ["change_lessons", "add_lessons", "recommend"]
        seconds = {"load_evidence": 1, "analyse": 5, "record_review": 5}
        found = self._speed(
            "dag",
            definition["nodes"],
            {**seconds, **dict.fromkeys(loops, 9), "recommend": 20},
            iterations=5,
            definition=definition,
        )
        assert [r["id"] for r in found] == [
            "speed:record_review:waits:recommend",
            "speed:recommend:iterations",
        ]
        assert [r["action"] for r in found] == [None, None]

    def test_dismissed_and_applied(self) -> None:
        rec = Recorder()
        definition = {"workflow_id": "flow", "nodes": [_node("a"), _node("b")]}
        for _ in range(10):
            rec.run([_task(node_id=n, duration_ms=3000) for n in "ab"])
        item = refresh_recommendations(rec.status, "flow", definition=definition)
        assert item is not None and [r.id for r in item.recommendations] == ["speed::dag"]
        accept_recommendation(rec.status, "flow", "speed::dag", "ada")
        item = refresh_recommendations(rec.status, "flow", definition=definition)
        assert item is not None and item.recommendations == []
        [decision] = decisions(rec.status.store, "flow")
        assert (decision.kind, decision.node_id) == ("speed", None)
        assert applied_effect(rec.status, decision)["before"]["executions"] == 20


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
        assert calls == [("two_steps", {"definition": _two_step_workflow(), **options})]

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

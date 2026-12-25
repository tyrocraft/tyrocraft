"""Tests for workflow analytics: KPIs per workflow and node, trends and marks of a run."""

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest

from agent_framework.core import WorkflowStatusLogger, nosql_engine
from agent_framework.core.analytics import (
    analytics_overview,
    error_group,
    node_analysis,
    node_durations,
    workflow_analytics,
    workflow_history,
)
from agent_framework.core.nosql_engine import SQLiteEngine
from agent_framework.core.recommendations import applied_effect, recommendations
from agent_framework.core.records import Decision

START = datetime(2026, 1, 1, tzinfo=UTC)


class Recorder:
    """Writes run and node execution records as the status logger would."""

    def __init__(self, store: Any = None) -> None:
        self.status = WorkflowStatusLogger(store=store)
        self.runs = 0

    def run(
        self,
        nodes: List[Dict[str, Any]],
        status: str = "succeeded",
        version: str = "1.0.0",
        tags: Optional[List[str]] = None,
        workflow_id: str = "flow",
        duration_ms: float = 1000,
        tool_calls: Optional[List[str]] = None,
    ) -> str:
        """Record one run (started one minute after the previous) and its node executions."""
        run_id = f"run{self.runs}"
        started = (START + timedelta(minutes=self.runs)).isoformat()
        self.runs += 1
        self.status.store.insert(
            self.status.runs_collection,
            {
                "run_id": run_id,
                "workflow_id": workflow_id,
                "version": version,
                "tags": tags or [],
                **({"dry_run": True} if "dry-run" in (tags or []) else {}),
                "status": status,
                "started_at": started,
                "duration_ms": duration_ms,
            },
        )
        for index, node in enumerate(nodes):
            record = {
                "node_run_id": f"{run_id}-{index}",
                "run_id": run_id,
                "workflow_id": workflow_id,
                "node_id": "a",
                "node_type": "task",
                "status": "succeeded",
                "started_at": started,
                "attempts": 1,
                "llm_attempts": 1,
                "duration_ms": 100,
                "total_tokens": 10,
                "confidence": 1.0,
                "requires_human_review": False,
                **node,
            }
            self.status.store.insert(self.status.nodes_collection, record)
        for index, outcome in enumerate(tool_calls or []):
            self.status.store.insert(
                self.status.tool_calls_collection,
                {
                    "tool_call_id": f"{run_id}-t{index}",
                    "run_id": run_id,
                    "node_run_id": f"{run_id}-0",
                    "node_id": "a",
                    "status": outcome,
                },
            )
        return run_id

    def analytics(self, **options: Any) -> Dict[str, Any]:
        return workflow_analytics(self.status, "flow", **options)


@pytest.fixture
def rec() -> Recorder:
    return Recorder()


class TestRunsLoaded:
    """However long the history is, only the runs needed are loaded."""

    @pytest.fixture
    def long(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[Tuple[Recorder, List[str]]]:
        with SQLiteEngine() as store:
            rec = Recorder(store)
            for _ in range(30):
                rec.run([{}])
                rec.run([{}], tags=["dry-run"])
                rec.run([{}], status="running")
                rec.run([{}], status="abandoned")
            loaded: List[str] = []

            def loads(text: str) -> Any:
                document = json.JSONDecoder().decode(text)
                if "node_run_id" not in document and "run_id" in document:
                    loaded.append(document["run_id"])
                return document

            monkeypatch.setattr(nosql_engine.json, "loads", loads)
            yield rec, loaded

    LAST_THREE = ["run116", "run112", "run108"]  # past the dry, running and abandoned ones

    def test_analytics(self, long: Tuple[Recorder, List[str]]) -> None:
        rec, loaded = long
        result = rec.analytics(last=3)
        assert (result["runs"], result["abandoned"]) == (3, 3)
        assert loaded == self.LAST_THREE

    def test_a_run_compared(self, long: Tuple[Recorder, List[str]]) -> None:
        rec, loaded = long
        result = rec.analytics(last=2, run_id="run116")
        assert result["run"]["run_id"] == "run116"
        assert loaded == ["run112", "run108", "run116"]

    def test_overview(self, long: Tuple[Recorder, List[str]]) -> None:
        rec, loaded = long
        assert [row["runs"] for row in analytics_overview(rec.status, last=3)] == [3]
        assert loaded == self.LAST_THREE

    def test_history_node_and_recommendations(self, long: Tuple[Recorder, List[str]]) -> None:
        rec, loaded = long
        workflow_history(rec.status, "flow", last=3)
        node_analysis(rec.status, "flow", "a", last=3)
        recommendations(rec.status, "flow", last=3)
        assert loaded == self.LAST_THREE * 3

    def test_effect_of_a_decision(
        self, long: Tuple[Recorder, List[str]], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        rec, loaded = long
        monkeypatch.setattr("agent_framework.core.recommendations.EFFECT_RUNS", 2)
        at = (START + timedelta(minutes=40)).isoformat()  # as run40 started
        decision = Decision(
            decision_id="d",
            at=at,
            about="recommendation",
            kind="error",
            source="rules",
            accepted=True,
            workflow_id="flow",
            item_id="i",
        )
        effect = applied_effect(rec.status, decision)
        assert effect["before"]["executions"] == effect["after"]["executions"] == 2
        assert loaded == ["run36", "run32", "run44", "run40"]


class TestRunsCounted:
    def test_only_finished_real_runs_of_the_workflow(self, rec: Recorder) -> None:
        rec.run([{}])
        rec.run([{"status": "failed"}], status="failed")
        rec.run([{}], tags=["dry-run"])
        rec.run([{}], status="cancelled")
        rec.run([{}], status="running")
        rec.run([{}], status="suspended")
        rec.run([{}], status="abandoned")
        rec.run([{}], workflow_id="other")

        result = rec.analytics()
        assert result["runs"] == 2
        assert result["abandoned"] == 1
        assert result["nodes"]["a"]["executions"] == 2

    def test_last_n_runs(self, rec: Recorder) -> None:
        for _ in range(4):
            rec.run([{"status": "failed"}], status="failed")
        for _ in range(6):
            rec.run([{}])
        result = rec.analytics(last=6)
        assert result["runs"] == 6
        assert result["workflow"]["success_rate"] == 1.0

    def test_the_run_viewed_is_not_part_of_its_baseline(self, rec: Recorder) -> None:
        for _ in range(5):
            rec.run([{}])
        viewed = rec.run([{"status": "failed"}], status="failed")
        result = rec.analytics(run_id=viewed)
        assert result["runs"] == 5
        assert result["workflow"]["success_rate"] == 1.0

    def test_abandoned_runs_are_counted_within_the_baseline_span(self, rec: Recorder) -> None:
        rec.run([], status="abandoned")  # older than the last 2 runs
        rec.run([{}])
        rec.run([], status="abandoned")
        rec.run([{}])
        assert rec.analytics(last=2)["abandoned"] == 1

    def test_versions_are_marked(self, rec: Recorder) -> None:
        for _ in range(3):
            rec.run([{}], version="1.0.0")
        for _ in range(2):
            rec.run([{}], version="1.1.0")
        versions = rec.analytics()["versions"]
        assert [(v["version"], v["runs"]) for v in versions] == [("1.1.0", 2), ("1.0.0", 3)]
        assert versions[0]["since"] == (START + timedelta(minutes=3)).isoformat()

    def test_no_runs(self, rec: Recorder) -> None:
        result = rec.analytics()
        assert result["runs"] == 0
        assert result["nodes"] == {}
        assert result["workflow"]["success_rate"] is None


class TestKpis:
    def test_node_kpis(self, rec: Recorder) -> None:
        rec.run([{}], tool_calls=["succeeded", "failed"])
        rec.run([{"llm_attempts": 2, "confidence": 0.8}], tool_calls=["succeeded"])
        rec.run(
            [{"llm_attempts": 4, "confidence": 0.4, "requires_human_review": True}],
            tool_calls=["succeeded"],
        )
        rec.run([{"attempts": 2, "max_tokens_configured": 500}])
        rec.run([{"status": "failed", "llm_attempts": 3, "escalation_id": "e1"}], status="failed")
        rec.run([{"status": "skipped"}])

        node = rec.analytics()["nodes"]["a"]
        assert node["executions"] == 6
        assert node["failure_rate"] == pytest.approx(1 / 6)
        assert node["skip_rate"] == pytest.approx(1 / 6)
        assert node["escalation_rate"] == pytest.approx(1 / 6)
        # Succeeded with one LLM attempt in one node attempt: run 0 only (5 was skipped)
        assert node["first_pass_rate"] == pytest.approx(1 / 6)
        assert node["mean_llm_attempts"] == pytest.approx(12 / 6)
        assert node["correction_rate"] == pytest.approx(1 / 6)
        assert node["cap_rate"] == pytest.approx(1 / 6)
        assert node["human_review_rate"] == pytest.approx(1 / 6)
        assert node["mean_confidence"] == pytest.approx((1 + 0.8 + 0.4 + 1 + 1 + 1) / 6)
        assert node["tool_calls"] == 4
        assert node["tool_error_rate"] is None  # fewer than 5 calls

    def test_rates_need_a_minimum_sample(self, rec: Recorder) -> None:
        for _ in range(4):
            rec.run([{"status": "failed"}], status="failed")
        result = rec.analytics()
        node = result["nodes"]["a"]
        assert node["executions"] == 4
        assert node["failure_rate"] is None
        assert node["duration_ms"] == {"p50": None, "p95": None}
        assert result["workflow"]["success_rate"] is None

        assert rec.analytics(min_sample=4)["nodes"]["a"]["failure_rate"] == 1.0

    def test_each_loop_iteration_counts(self, rec: Recorder) -> None:
        for _ in range(3):
            rec.run([{"loop_iteration": i} for i in range(2)])
        assert rec.analytics()["nodes"]["a"]["executions"] == 6

    def test_running_and_waiting_node_executions_are_not_counted(self, rec: Recorder) -> None:
        rec.run([{}, {"status": "running"}, {"status": "waiting"}])
        assert rec.analytics()["nodes"]["a"]["executions"] == 1

    def test_percentiles_and_workflow_kpis(self, rec: Recorder) -> None:
        for i in range(1, 21):
            rec.run(
                [{"duration_ms": i * 10, "total_tokens": i}, {"node_id": "b", "total_tokens": 1}],
                duration_ms=i * 100,
            )
        result = rec.analytics()
        node = result["nodes"]["a"]
        assert node["duration_ms"] == {"p50": 100, "p95": 190}
        assert node["tokens"] == {"p50": 10, "p95": 19}
        workflow = result["workflow"]
        assert workflow["success_rate"] == 1.0
        assert workflow["duration_ms"] == {"p50": 1000, "p95": 1900}
        assert workflow["tokens"] == {"p50": 11, "p95": 20}  # summed over the run's nodes

    def test_records_without_llm_attempts_have_no_llm_kpis(self, rec: Recorder) -> None:
        """Records from before llm_attempts was recorded, and non-task nodes."""
        for _ in range(5):
            rec.run([{"llm_attempts": None, "node_type": "group"}])
        node = rec.analytics()["nodes"]["a"]
        assert node["executions"] == 5
        assert node["failure_rate"] == 0.0
        assert node["first_pass_rate"] is None
        assert node["mean_llm_attempts"] is None


class TestTrends:
    def _runs(self, rec: Recorder, count: int, **node: Any) -> None:
        for _ in range(count):
            failed = node.get("status") == "failed"
            rec.run([node], status="failed" if failed else "succeeded")

    def test_a_degrading_node_is_flagged(self, rec: Recorder) -> None:
        self._runs(rec, 30)  # earlier: all first pass
        self._runs(rec, 8)
        self._runs(rec, 2, llm_attempts=2)  # newest 10: 80% first pass

        node = rec.analytics()["nodes"]["a"]
        assert node["trend"] == [
            {"metric": "first_pass_rate", "recent": 0.8, "earlier": 1.0, "direction": "worse"}
        ]

    def test_failures_degrade_node_and_workflow(self, rec: Recorder) -> None:
        self._runs(rec, 10, status="failed")
        self._runs(rec, 10)
        result = rec.analytics()
        assert {(t["metric"], t["direction"]) for t in result["nodes"]["a"]["trend"]} == {
            ("failure_rate", "better"),
            ("first_pass_rate", "better"),
        }
        assert result["workflow"]["trend"] == [
            {"metric": metric, "recent": 1.0, "earlier": 0.0, "direction": "better"}
            for metric in ("success_rate", "first_pass_rate")
        ]

    def test_corrected_runs_degrade_the_workflows_first_pass_rate(self, rec: Recorder) -> None:
        self._runs(rec, 10)
        self._runs(rec, 10, llm_attempts=2)  # they succeed, but not the first time
        assert rec.analytics()["workflow"]["trend"] == [
            {"metric": "first_pass_rate", "recent": 0.0, "earlier": 1.0, "direction": "worse"}
        ]

    def test_small_changes_are_not_flagged(self, rec: Recorder) -> None:
        self._runs(rec, 30)
        self._runs(rec, 9)
        self._runs(rec, 1, llm_attempts=2)  # 90% vs 100%: below 10 pp
        assert rec.analytics(delta=0.15)["nodes"]["a"]["trend"] == []

    def test_too_few_earlier_executions_are_not_flagged(self, rec: Recorder) -> None:
        self._runs(rec, 9)
        self._runs(rec, 10, status="failed")
        result = rec.analytics()
        assert result["nodes"]["a"]["trend"] == []
        assert result["workflow"]["trend"] == []
        assert rec.analytics(min_executions=9)["workflow"]["trend"][0]["direction"] == "worse"


class TestRunMarks:
    def test_executions_beyond_p95_are_marked(self, rec: Recorder) -> None:
        for _ in range(10):
            rec.run([{}], duration_ms=1000)
        viewed = rec.run(
            [{"duration_ms": 500, "llm_attempts": 2}, {"node_id": "b", "total_tokens": 0}],
            duration_ms=5000,
        )
        result = rec.analytics(run_id=viewed)
        assert result["run"] == {
            "run_id": viewed,
            "marks": ["duration_ms"],
            "nodes": {f"{viewed}-0": ["duration_ms", "llm_attempts"]},
        }

    def test_no_marks_without_enough_baseline(self, rec: Recorder) -> None:
        rec.run([{}])
        viewed = rec.run([{"duration_ms": 900}], duration_ms=9000)
        assert rec.analytics(run_id=viewed)["run"] == {
            "run_id": viewed,
            "marks": [],
            "nodes": {},
        }

    def test_unknown_run(self, rec: Recorder) -> None:
        rec.run([{}])
        assert rec.analytics(run_id="nope")["run"] is None


# ---------------------------------------------------------------- phase 2


def _task(**fields: Any) -> Dict[str, Any]:
    """A task node execution with the last-request fields (#213)."""
    return {
        "llm_parameters": {"model": "m1", "temperature": 0.2},
        "system_prompt_hash": "p1" * 32,
        "tools": [],
        "validation_errors": [],
        "correction_errors": [],
        **fields,
    }


class TestErrorGroup:
    @pytest.mark.parametrize(
        ("message", "group"),
        [
            (
                "At 'root': 'answer' is a required property (schema path: required)",
                ("answer", "required"),
            ),
            (
                "At 'items.3': 'id' is a required property (schema path: properties.items.items.required)",
                ("items.*.id", "required"),
            ),
            (
                "At 'items.12.score': 'high' is not of type 'number' "
                "(schema path: properties.items.items.properties.score.type)",
                ("items.*.score", "type"),
            ),
            (
                "At 'label': 'x' is not one of ['a', 'b'] (schema path: properties.label.enum)",
                ("label", "enum"),
            ),
            ("Derived field 'summary' has empty value", ("summary", "empty")),
            ("Failed to parse LLM response as JSON: Expecting value: line 1", ("", "json")),
            (
                "LLM response cut off by the token limit (finish_reason: length, max_tokens: 9)",
                ("", "cut off"),
            ),
            ("Something 'odd' happened 3 times", ("", "Something … happened … times")),
        ],
    )
    def test_groups_by_field_and_rule(self, message: str, group: Any) -> None:
        assert error_group(message) == group


class TestOverview:
    def test_one_row_per_workflow_degrading_first(self, rec: Recorder) -> None:
        for _ in range(20):
            rec.run([{}], workflow_id="steady")
        for _ in range(10):
            rec.run([{}], workflow_id="drifting")
        for _ in range(10):
            rec.run([{"llm_attempts": 2}], workflow_id="drifting")
        rec.run([{}], workflow_id="dry", tags=["dry-run"])

        rows = analytics_overview(rec.status)
        assert [r["workflow_id"] for r in rows] == ["drifting", "steady"]
        drifting = rows[0]
        assert drifting["runs"] == 20
        assert drifting["degrading_nodes"] == ["a"]
        assert drifting["success_rate"] == 1.0
        assert (
            drifting["last_run_at"] == (START + timedelta(minutes=39)).isoformat()
        )  # not the dry run
        assert rows[1]["degrading_nodes"] == []
        assert set(drifting) >= {"workflow_name", "trend", "duration_ms", "tokens"}

    def test_steady_workflows_by_last_run(self, rec: Recorder) -> None:
        rec.run([{}], workflow_id="older")
        rec.run([{}], workflow_id="newer")
        assert [r["workflow_id"] for r in analytics_overview(rec.status)] == ["newer", "older"]


class TestHistory:
    def test_rolling_points_over_runs(self, rec: Recorder) -> None:
        for _ in range(10):
            rec.run([{}])
        for _ in range(5):
            rec.run([{"status": "failed", "llm_attempts": 3}], status="failed", version="2.0.0")

        history = workflow_history(rec.status, "flow", window=10)
        assert history["runs"] == 15
        points = history["workflow"]
        assert len(points) == 6  # one per run from the 10th on
        assert [p["success_rate"] for p in points] == [1.0, 0.9, 0.8, 0.7, 0.6, 0.5]
        assert [p["first_pass_rate"] for p in points] == [1.0, 0.9, 0.8, 0.7, 0.6, 0.5]
        assert points[0]["run_id"] == "run9"
        assert history["versions"] == [
            {"version": "1.0.0", "index": 0, "since": START.isoformat()},
            {"version": "2.0.0", "index": 10, "since": (START + timedelta(minutes=10)).isoformat()},
        ]
        [node] = history["nodes"]
        assert node["node_id"] == "a"
        last = node["points"][-1]
        assert (last["failure_rate"], last["first_pass_rate"]) == (0.5, 0.5)
        assert last["mean_llm_attempts"] == 2.0
        assert last["mean_lessons_used"] is None  # no memory recorded

    def test_lessons_used_and_last(self, rec: Recorder) -> None:
        for i in range(12):
            rec.run([{"memory": {"used": i % 3, "learned": 0}}])
        history = workflow_history(rec.status, "flow", last=10, window=10)
        assert history["runs"] == 10
        [point] = history["nodes"][0]["points"]
        assert point["mean_lessons_used"] == pytest.approx(1.1)  # runs 2..11: 11 lessons

    def test_a_run_is_first_pass_when_all_its_task_nodes_are(self, rec: Recorder) -> None:
        for _ in range(5):
            rec.run([{}, {"node_id": "b"}])
        for _ in range(4):
            rec.run([{}, {"node_id": "b", "llm_attempts": 2}])  # succeeded, but retried
        rec.run([{"llm_attempts": None, "node_type": "group"}])  # no task node: not counted
        [point] = workflow_history(rec.status, "flow", window=10)["workflow"]
        assert point["first_pass_rate"] == pytest.approx(5 / 9)

    def test_too_few_runs_for_a_point(self, rec: Recorder) -> None:
        for _ in range(3):
            rec.run([{}])
        history = workflow_history(rec.status, "flow", window=10)
        assert history["workflow"] == [] and history["nodes"][0]["points"] == []


class TestNodeAnalysis:
    def test_model_comparison_holds_the_other_settings_equal(self, rec: Recorder) -> None:
        for _ in range(5):
            rec.run([_task()])
        for _ in range(5):
            rec.run([_task(llm_parameters={"model": "m2", "temperature": 0.2}, llm_attempts=2)])
        # Another prompt: m3 only ran with it, so it has nothing to be compared with
        rec.run(
            [_task(llm_parameters={"model": "m3", "temperature": 0.2}, system_prompt_hash="p2")]
        )

        analysis = node_analysis(rec.status, "flow", "a")
        assert analysis["executions"] == 11
        model = analysis["segments"]["model"]
        [comparison] = model["comparisons"]
        assert comparison["held"]["system_prompt"] == "p1p1p1p1"
        assert comparison["held"]["parameters"] == {"temperature": 0.2}
        assert [(s["value"], s["executions"]) for s in comparison["segments"]] == [
            ("m1", 5),
            ("m2", 5),
        ]
        assert [s["first_pass_rate"] for s in comparison["segments"]] == [1.0, 0.0]
        assert model["not_comparable"] == 1

    def test_prompt_capped_and_lessons_segments(self, rec: Recorder) -> None:
        control, taught = {"group": "control"}, {"group": "lessons"}
        groups = [{}, control, taught, taught, control, taught]  # the first had no lessons yet
        for i in range(6):
            capped = {"max_tokens_configured": 500} if i % 2 else {}  # absent when not capped
            rec.run([_task(memory={"used": i, **groups[i]}, **capped)])
        rec.run([_task(system_prompt_hash="p2")], version="1.1.0")

        segments = node_analysis(rec.status, "flow", "a")["segments"]
        [prompts] = segments["system_prompt"]["comparisons"]
        labels = [s["label"] for s in prompts["segments"]]
        assert labels[0].startswith("p1p1p1p1 · since ") and labels[0].endswith("· 1.0.0")
        assert labels[1].endswith("· 1.1.0")
        [capped] = segments["capped"]["comparisons"]
        assert [(s["value"], s["executions"]) for s in capped["segments"]] == [
            ("capped", 3),
            ("not capped", 3),  # the p2 execution has no other execution with its settings
        ]
        [lessons] = segments["lessons"]["comparisons"]
        assert [(s["value"], s["executions"]) for s in lessons["segments"]] == [
            ("control", 2),
            ("lessons", 3),
        ]
        assert segments["lessons"]["not_comparable"] == 0  # only executions with lessons count

    def test_top_errors(self, rec: Recorder) -> None:
        missing = "At 'root': 'answer' is a required property (schema path: required)"
        for _ in range(3):
            rec.run(
                [
                    _task(
                        status="failed",
                        validation_errors=[missing],
                        error_type="NodeExecutionError",
                        error_cause="OutputValidationError",
                    )
                ],
                status="failed",
            )
        rec.run([_task(correction_errors=[missing], llm_attempts=4)])
        rec.run([_task()])

        errors = node_analysis(rec.status, "flow", "a")["errors"]
        assert [(e["source"], e["field"], e["rule"], e["executions"]) for e in errors] == [
            ("response", "answer", "required", 3),
            ("failure", "", "OutputValidationError", 3),
            ("correction", "answer", "required", 1),
        ]
        assert errors[0]["share"] == pytest.approx(3 / 5)
        assert errors[0]["example"] == missing
        assert errors[0]["last_seen"] == (START + timedelta(minutes=2)).isoformat()

    def test_records_without_last_request_fields(self, rec: Recorder) -> None:
        rec.run([{}])
        analysis = node_analysis(rec.status, "flow", "a")
        assert analysis["executions"] == 1
        assert all(not s["comparisons"] for s in analysis["segments"].values())


class TestCli:
    """``agent-framework analytics``: JSON on stdout, exit code 1 on degradation or recommendations."""

    def _store(self, tmp_path: Any, degrade: bool) -> str:
        from agent_framework.core import TinyDBEngine

        path = str(tmp_path / "status.json")
        with TinyDBEngine(path) as store:
            rec = Recorder(store)
            for _ in range(20):
                rec.run([_task()])
            for _ in range(10):
                rec.run([_task(llm_attempts=2 if degrade else 1)])
        return path

    def _run(self, capsys: Any, *args: str) -> Any:
        import json

        from agent_framework import cli

        with pytest.raises(SystemExit) as exit_:
            cli.main(["analytics", *args])
        return exit_.value.code, json.loads(capsys.readouterr().out)

    def test_overview_workflow_and_node(self, tmp_path: Any, capsys: Any) -> None:
        store = self._store(tmp_path, degrade=False)
        code, overview = self._run(capsys, "--store", store)
        assert code == 0
        assert [w["workflow_id"] for w in overview["workflows"]] == ["flow"]
        assert overview["workflows"][0]["recommendations"] == 0

        code, workflow = self._run(capsys, "flow", "--store", store, "--last", "all")
        assert code == 0
        assert set(workflow) == {"workflow_id", "kpis", "history", "recommendations"}
        assert workflow["history"]["last"] is None
        assert workflow["kpis"]["runs"] == 30

        code, node = self._run(capsys, "flow", "--node", "a", "--store", store, "--last", "20")
        assert code == 0
        assert (node["node_id"], node["runs"]) == ("a", 20)

    def test_exit_code_1_when_degrading(self, tmp_path: Any, capsys: Any) -> None:
        store = self._store(tmp_path, degrade=True)
        assert self._run(capsys, "--store", store)[0] == 1
        code, workflow = self._run(capsys, "flow", "--store", store)
        assert code == 1
        assert workflow["kpis"]["nodes"]["a"]["trend"][0]["direction"] == "worse"
        assert self._run(capsys, "flow", "--node", "a", "--store", store)[0] == 1

    def test_bad_arguments(self, tmp_path: Any, capsys: Any) -> None:
        from agent_framework import cli

        for args in (
            ["analytics", "--store", str(tmp_path / "nope" / "status.json")],
            ["analytics", "--store", self._store(tmp_path, False), "--last", "0"],
            ["analytics", "--node", "a", "--store", self._store(tmp_path, False)],
        ):
            with pytest.raises(SystemExit) as exit_:
                cli.main(args)
            assert exit_.value.code == 2


class TestNodeDurations:
    """How long the top-level nodes take: the framework's time, of whole executions."""

    WORKFLOW = {
        "nodes": [
            {"node_id": "a", "node_type": "task"},
            {"node_id": "g", "node_type": "group", "group_nodes": ["inside"]},
            {"node_id": "inside", "node_type": "task"},
        ]
    }

    def _durations(self, rec: Recorder, min_executions: int = 3) -> Dict[str, float]:
        store, status = rec.status.store, rec.status
        runs = store.find(status.runs_collection, {"workflow_id": "flow"})
        records = store.find(status.nodes_collection, {"workflow_id": "flow"})
        return node_durations(status, self.WORKFLOW, runs, records, min_executions)

    def test_medians_of_top_level_nodes(self, rec: Recorder) -> None:
        for ms in (100, 9000, 200):
            rec.run([_task(duration_ms=ms), _task(node_id="inside")])
        assert self._durations(rec) == {"a": 200}
        assert self._durations(rec, min_executions=4) == {}

    def test_without_the_time_of_people(self, rec: Recorder) -> None:
        for _ in range(3):
            rec.run([_task(duration_ms=100), _task(node_id="g", duration_ms=300)])
        for _ in range(9):  # inside the group a person was asked
            rec.run(
                [
                    _task(duration_ms=90_000, escalation_id="e"),
                    _task(node_id="g", duration_ms=90_000),
                    _task(node_id="inside", duration_ms=90_000, escalation_id="e"),
                ]
            )
        assert self._durations(rec) == {"a": 100, "g": 300}
        assert self._durations(rec, min_executions=4) == {"a": 0, "g": 0}

    def test_without_the_time_of_people_in_a_child_run(self, rec: Recorder) -> None:
        for _ in range(3):
            child = rec.run([_task(escalation_id="e")], workflow_id="child")
            parent = rec.run([_task(child_run_id=child)], workflow_id="parent")
            rec.run([_task(duration_ms=90_000, child_run_id=parent)])
        assert self._durations(rec) == {"a": 0}

    def test_without_what_a_resumed_run_restored(self, rec: Recorder) -> None:
        for _ in range(3):
            rec.run([_task(node_id="g", duration_ms=300)])
        for _ in range(5):  # the same run went on after its worker stopped
            rec.run(
                [
                    _task(node_id="g", status="running", duration_ms=None),
                    _task(node_id="g", duration_ms=1),
                ]
            )
        for _ in range(5):  # a new run resumed a failed one
            run_id = rec.run([_task(node_id="g", duration_ms=1)])
            rec.status.store.update(
                rec.status.runs_collection, {"run_id": run_id}, {"resumed_from": "failed"}
            )
        assert self._durations(rec) == {"g": 300}

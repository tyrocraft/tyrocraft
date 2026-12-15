"""Tests for workflow analytics: KPIs per workflow and node, trends and marks of a run."""

from datetime import UTC, datetime, timedelta
from typing import Any, Dict, List, Optional

import pytest

from agent_framework.core import WorkflowStatusLogger
from agent_framework.core.analytics import workflow_analytics

START = datetime(2026, 1, 1, tzinfo=UTC)


class Recorder:
    """Writes run and node execution records as the status logger would."""

    def __init__(self) -> None:
        self.status = WorkflowStatusLogger()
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
            {"metric": "success_rate", "recent": 1.0, "earlier": 0.0, "direction": "better"}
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

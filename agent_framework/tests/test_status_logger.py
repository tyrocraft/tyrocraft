"""Tests for workflow status logging (WorkflowStatusLogger and its engine integration)."""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import TinyDBEngine, WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.node_executor import NodeExecutionResult
from agent_framework.tests.test_example_workflows import EXAMPLES_DIR, schema_driven_llm

TRIAGE = EXAMPLES_DIR / "support_ticket_triage.json"


def _load(path: Path) -> Dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _task(node_id: str, dependencies: List[str], **extra: Any) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": dependencies,
        "agent_component": {
            "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "output_schema": {
                "source_type": "inline",
                "inline": {
                    "type": "object",
                    "required": ["answer"],
                    "properties": {"answer": {"type": "string"}},
                },
            },
            "system_prompt": {
                "source_type": "inline",
                "inline": f"You are the {node_id} step. Answer with a JSON object.",
            },
            "model_requirements": {
                "required_capabilities": ["json_output"],
                "reasoning_depth": "basic",
                "selected_model": "test-model",
            },
        },
        "input_mapping": {},
        "output_mapping": {"is_workflow_output": not dependencies == [], "consumed_by": []},
        **extra,
    }


def _two_step_workflow(**second: Any) -> Dict[str, Any]:
    return {
        "workflow_id": "two_steps",
        "workflow_name": "Two Steps",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "nodes": [_task("first", []), _task("second", ["first"], **second)],
        "tags": ["test"],
    }


def _client(fail_on: Optional[str] = None) -> Mock:
    def create(**kwargs: Any) -> Mock:
        if fail_on and f"the {fail_on} step" in str(kwargs["messages"]):
            raise RuntimeError("LLM unavailable")
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"answer": "ok"})
        response.usage = Mock(total_tokens=7)
        return response

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client


@pytest.fixture
def status() -> WorkflowStatusLogger:
    return WorkflowStatusLogger()


class TestRunRecords:
    def test_successful_run(self, status: WorkflowStatusLogger) -> None:
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(), status_logger=status
        ).execute(_two_step_workflow(), {})
        assert result.success, result.error

        run = status.get_run(result.metadata["run_id"])
        assert run is not None
        assert run["workflow_id"] == "two_steps"
        assert run["workflow_name"] == "Two Steps"
        assert run["version"] == "1.0.0"
        assert run["tags"] == ["test"]
        assert run["status"] == "succeeded"
        assert run["nodes_executed"] == 2
        assert run["nodes_failed"] == 0
        assert run["error"] is None
        assert run["duration_ms"] >= 0
        assert run["finished_at"] >= run["started_at"]
        assert not any(key.startswith("_") for key in run)

        nodes = run["nodes"]
        assert [n["node_id"] for n in nodes] == ["first", "second"]
        for node in nodes:
            assert node["status"] == "succeeded"
            assert node["run_id"] == run["run_id"]
            assert node["parent_node_id"] is None
            assert node["loop_iteration"] is None
            assert node["model"] == "test-model"
            assert node["total_tokens"] == 7
            assert node["attempts"] == 1
            assert node["duration_ms"] >= 0

    def test_records_hold_metadata_only(self, status: WorkflowStatusLogger) -> None:
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(), status_logger=status
        ).execute(_two_step_workflow(), {"secret": "do-not-log"})
        run = status.get_run(result.metadata["run_id"])
        assert "do-not-log" not in json.dumps(run)
        assert '"ok"' not in json.dumps(run)  # node output

    def test_failed_node_fails_the_run(self, status: WorkflowStatusLogger) -> None:
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(fail_on="second"), status_logger=status
        )
        workflow = _two_step_workflow(error_handling={"strategy": "retry", "max_retries": 1})
        result = engine.execute(workflow, {})
        assert not result.success

        run = status.get_run(result.metadata["run_id"])
        assert run is not None
        assert run["status"] == "failed"
        assert run["error"] == result.error
        first, second = run["nodes"]
        assert first["status"] == "succeeded"
        assert second["status"] == "failed"
        assert "LLM unavailable" in second["error"]
        assert second["error_type"] == "NodeExecutionError"

    def test_skipped_node(self, status: WorkflowStatusLogger) -> None:
        """The executor's skip strategy returns a successful result marking the error."""
        node_run_id = status.node_started("run", "wf", {"node_id": "n", "node_type": "task"})
        skipped = NodeExecutionResult(
            "n",
            "task",
            success=True,
            metadata={"skipped_due_to_error": "LLM unavailable", "error_type": "RuntimeError"},
        )
        status.node_finished(node_run_id, result=skipped)

        node = status.get_node_runs("run")[0]
        assert (node["status"], node["error"], node["error_type"]) == (
            "skipped",
            "LLM unavailable",
            "RuntimeError",
        )

    def test_invalid_workflow_is_recorded(self, status: WorkflowStatusLogger) -> None:
        workflow = _two_step_workflow()
        del workflow["nodes"]
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(), status_logger=status
        ).execute(workflow, {})
        assert not result.success

        run = status.get_run(result.metadata["run_id"])
        assert run is not None
        assert run["status"] == "failed"
        assert run["nodes"] == []

    def test_run_id_without_status_logger(self) -> None:
        result = WorkflowEngine(default_model="gpt-4", llm_client=_client()).execute(
            _two_step_workflow(), {}
        )
        assert len(result.metadata["run_id"]) == 32

    def test_engine_rejects_other_status_logger_types(self) -> None:
        with pytest.raises(AssertionError, match="status_logger"):
            WorkflowEngine(default_model="gpt-4", llm_client=_client(), status_logger=object())  # type: ignore[arg-type]


class TestNestedNodes:
    """Nodes run by containers are recorded with their parent and loop iteration."""

    @pytest.fixture
    def run(self, status: WorkflowStatusLogger) -> Dict[str, Any]:
        workflow = _load(TRIAGE)
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=schema_driven_llm(workflow), status_logger=status
        )
        result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])
        assert result.success, result.error
        run = status.get_run(result.metadata["run_id"])
        assert run is not None
        return run

    @staticmethod
    def _by_id(run: Dict[str, Any]) -> Dict[str, List[Dict[str, Any]]]:
        nodes: Dict[str, List[Dict[str, Any]]] = {}
        for node in run["nodes"]:
            nodes.setdefault(node["node_id"], []).append(node)
        return nodes

    def test_parallel_group_children_have_their_parent(self, run: Dict[str, Any]) -> None:
        nodes = self._by_id(run)
        assert nodes["gather_context"][0]["parent_node_id"] is None
        for child in ("find_articles", "account_hints"):
            assert nodes[child][0]["parent_node_id"] == "gather_context"

    def test_loop_iterations(self, run: Dict[str, Any]) -> None:
        summaries = self._by_id(run)["summarize_message"]
        assert [n["loop_iteration"] for n in summaries] == [0, 1]
        assert {n["parent_node_id"] for n in summaries} == {"summarize_history"}
        assert self._by_id(run)["summarize_history"][0]["loop_iteration"] is None

    def test_only_taken_branches_are_recorded(self, run: Dict[str, Any]) -> None:
        nodes = self._by_id(run)
        branches = [
            n for n in ("handle_billing", "handle_technical", "handle_general") if n in nodes
        ]
        assert len(branches) == 1
        assert nodes[branches[0]][0]["parent_node_id"] == "route_by_category"
        assert len([n for n in ("escalate", "standard_sla") if n in nodes]) == 1

    def test_every_record_is_finished(self, run: Dict[str, Any]) -> None:
        assert run["status"] == "succeeded"
        assert {n["status"] for n in run["nodes"]} == {"succeeded"}
        assert all("finished_at" in n for n in run["nodes"])


class TestPythonLogging:
    def test_events_are_logged_with_the_record(
        self, status: WorkflowStatusLogger, caplog: pytest.LogCaptureFixture
    ) -> None:
        with caplog.at_level(logging.DEBUG, logger="agent_framework.status"):
            result = WorkflowEngine(
                default_model="gpt-4", llm_client=_client(), status_logger=status
            ).execute(_two_step_workflow(), {})
        records = [r for r in caplog.records if r.name == "agent_framework.status"]
        messages = [r.getMessage() for r in records]
        run_id = result.metadata["run_id"]
        assert messages == [
            f"Workflow two_steps run {run_id} started",
            f"Node first (run {run_id}) started",
            f"Node first (run {run_id}) succeeded",
            f"Node second (run {run_id}) started",
            f"Node second (run {run_id}) succeeded",
            f"Workflow two_steps run {run_id} succeeded",
        ]
        assert records[2].status_event["model"] == "test-model"  # type: ignore[attr-defined]
        assert records[-1].status_event["status"] == "succeeded"  # type: ignore[attr-defined]
        assert not any(k.startswith("_") for k in records[-1].status_event)  # type: ignore[attr-defined]

    def test_levels(self, status: WorkflowStatusLogger, caplog: pytest.LogCaptureFixture) -> None:
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(fail_on="second"), status_logger=status
        )
        workflow = _two_step_workflow(error_handling={"strategy": "retry", "max_retries": 1})
        with caplog.at_level(logging.INFO, logger="agent_framework.status"):
            engine.execute(workflow, {})
        levels = {
            r.getMessage().split(" (run")[0].split(" run ")[0]
            + " "
            + r.getMessage().rsplit(" ", 1)[1]: r.levelname
            for r in caplog.records
            if r.name == "agent_framework.status"
        }
        assert levels == {
            "Workflow two_steps started": "INFO",
            "Node first succeeded": "INFO",
            "Node second failed": "ERROR",
            "Workflow two_steps failed": "ERROR",
        }

    def test_custom_logger(self) -> None:
        logger = Mock(spec=logging.Logger)
        logger.isEnabledFor.return_value = True
        status = WorkflowStatusLogger(logger=logger)
        WorkflowEngine(default_model="gpt-4", llm_client=_client(), status_logger=status).execute(
            _two_step_workflow(), {}
        )
        assert logger.log.call_count == 6


class TestQuery:
    @pytest.fixture
    def runs(self, status: WorkflowStatusLogger) -> List[str]:
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(fail_on="second"), status_logger=status
        )
        failing = _two_step_workflow(error_handling={"strategy": "retry", "max_retries": 1})
        ids = [engine.execute(failing, {}).metadata["run_id"]]
        engine = WorkflowEngine(default_model="gpt-4", llm_client=_client(), status_logger=status)
        ids.append(engine.execute(_two_step_workflow(), {}).metadata["run_id"])
        other = _two_step_workflow()
        other["workflow_id"] = "other"
        ids.append(engine.execute(other, {}).metadata["run_id"])
        return ids

    def test_filters(self, status: WorkflowStatusLogger, runs: List[str]) -> None:
        assert [r["run_id"] for r in status.query()] == runs[::-1]
        assert [r["run_id"] for r in status.query(workflow_id="two_steps")] == runs[1::-1]
        assert [r["run_id"] for r in status.query(status="failed")] == [runs[0]]
        assert [r["run_id"] for r in status.query(limit=1)] == [runs[2]]
        assert all("nodes" not in r for r in status.query())

    def test_time_range(self, status: WorkflowStatusLogger, runs: List[str]) -> None:
        now = datetime.now(UTC)
        assert len(status.query(since=now - timedelta(minutes=1))) == 3
        assert status.query(since=now + timedelta(minutes=1)) == []
        assert status.query(until=(now - timedelta(minutes=1)).isoformat()) == []
        # naive datetimes are taken as UTC
        assert (
            len(status.query(until=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1)))
            == 3
        )

    def test_unknown_run(self, status: WorkflowStatusLogger) -> None:
        assert status.get_run("nope") is None
        assert status.get_node_runs("nope") == []

    def test_file_store_keeps_history(self, tmp_path: Path) -> None:
        path = str(tmp_path / "status.json")
        with TinyDBEngine(path) as store:
            status = WorkflowStatusLogger(store=store)
            result = WorkflowEngine(
                default_model="gpt-4", llm_client=_client(), status_logger=status
            ).execute(_two_step_workflow(), {})
        with TinyDBEngine(path) as store:
            run = WorkflowStatusLogger(store=store).get_run(result.metadata["run_id"])
        assert run is not None
        assert run["status"] == "succeeded"
        assert len(run["nodes"]) == 2


class TestRobustness:
    def test_store_failure_never_breaks_the_workflow(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        store = Mock(spec=TinyDBEngine)
        store.insert.side_effect = OSError("disk full")
        store.find_one.side_effect = OSError("disk full")
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(), status_logger=WorkflowStatusLogger(store)
        )
        with caplog.at_level(logging.WARNING):
            result = engine.execute(_two_step_workflow(), {})
        assert result.success, result.error
        assert "Workflow status logging failed" in caplog.text

    def test_node_finished_from_exception(self, status: WorkflowStatusLogger) -> None:
        node_run_id = status.node_started("run", "wf", {"node_id": "n", "node_type": "task"})
        status.node_finished(node_run_id, error=ValueError("boom"))
        node = status.get_node_runs("run")[0]
        assert (node["status"], node["error"], node["error_type"]) == (
            "failed",
            "boom",
            "ValueError",
        )

    def test_failed_result_without_exception(self, status: WorkflowStatusLogger) -> None:
        node_run_id = status.node_started("run", "wf", {"node_id": "n"})
        status.node_finished(
            node_run_id, result=NodeExecutionResult("n", "task", success=False, error="bad")
        )
        node = status.get_node_runs("run")[0]
        assert (node["status"], node["error"], node["node_type"]) == ("failed", "bad", "task")

"""Tests for workflow status logging (WorkflowStatusLogger and its engine integration)."""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import RunLimits, TinyDBEngine, WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.assets import content_hash
from agent_framework.core.node_executor import NodeExecutionResult
from agent_framework.core.workflow_exceptions import NodeExecutionError
from agent_framework.tests.records import plain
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

        run = plain(status.get_run(result.metadata["run_id"]))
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
        run = plain(status.get_run(result.metadata["run_id"]))
        assert "do-not-log" not in json.dumps(run)
        assert '"ok"' not in json.dumps(run)  # node output

    def test_failed_node_fails_the_run(self, status: WorkflowStatusLogger) -> None:
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(fail_on="second"), status_logger=status
        )
        workflow = _two_step_workflow(error_handling={"strategy": "retry", "max_retries": 1})
        result = engine.execute(workflow, {})
        assert not result.success

        run = plain(status.get_run(result.metadata["run_id"]))
        assert run is not None
        assert run["status"] == "failed"
        assert run["error"] == result.error
        first, second = run["nodes"]
        assert first["status"] == "succeeded"
        assert second["status"] == "failed"
        assert "LLM unavailable" in second["error"]
        assert second["error_type"] == "NodeExecutionError"
        assert second["error_cause"] not in (None, "NodeExecutionError")  # the unwrapped error
        assert first["error_cause"] is None

    @pytest.mark.parametrize("strategy", ["fail", "skip"])
    def test_rejected_input_is_recorded_as_the_cause(
        self, status: WorkflowStatusLogger, strategy: str
    ) -> None:
        """A node whose input fails validation or can't be routed records why (error_cause)."""
        workflow = _load(EXAMPLES_DIR / "simple_sequential_workflow.json")
        llm = schema_driven_llm(workflow)
        schema = workflow["nodes"][1]["agent_component"]["input_schema"]["inline"]
        schema["required"].append("never_provided")
        schema["properties"]["never_provided"] = {"type": "string"}
        workflow["nodes"][1]["error_handling"] = {"strategy": strategy}
        engine = WorkflowEngine(default_model="gpt-4", llm_client=llm, status_logger=status)
        result = engine.execute(workflow, workflow["workflow_input"]["examples"][0])

        nodes = {n["node_id"]: n for n in plain(status.get_node_runs(result.metadata["run_id"]))}
        rejected = nodes["analyze_patterns"]
        assert rejected["status"] == ("failed" if strategy == "fail" else "skipped")
        assert (rejected["error_type"], rejected["error_cause"]) == (
            "NodeExecutionError",
            "InputValidationError",
        )
        if strategy == "skip":  # the next node finds no output to map from
            assert nodes["generate_report"]["error_cause"] == "DataRoutingError"

    def test_skipped_node(self, status: WorkflowStatusLogger) -> None:
        """The executor's skip strategy returns a successful result marking the error."""
        node_run_id = status.node_started("run", "wf", {"node_id": "n", "node_type": "task"})
        skipped = NodeExecutionResult(
            "n",
            "task",
            success=True,
            metadata={
                "skipped_due_to_error": "LLM unavailable",
                "error_type": "RuntimeError",
                "error_cause": "RuntimeError",
            },
        )
        status.node_finished(node_run_id, result=skipped)

        node = plain(status.get_node_runs("run"))[0]
        assert (node["status"], node["error"], node["error_type"], node["error_cause"]) == (
            "skipped",
            "LLM unavailable",
            "RuntimeError",
            "RuntimeError",
        )

    def test_invalid_workflow_is_recorded(self, status: WorkflowStatusLogger) -> None:
        workflow = _two_step_workflow()
        del workflow["nodes"]
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(), status_logger=status
        ).execute(workflow, {})
        assert not result.success

        run = plain(status.get_run(result.metadata["run_id"]))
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
        run = plain(status.get_run(result.metadata["run_id"]))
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
        assert sorted(n["loop_iteration"] for n in summaries) == [0, 1]  # side by side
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
        assert [r["run_id"] for r in plain(status.query())] == runs[::-1]
        assert [r["run_id"] for r in plain(status.query(workflow_id="two_steps"))] == runs[1::-1]
        assert [r["run_id"] for r in plain(status.query(status="failed"))] == [runs[0]]
        assert [r["run_id"] for r in plain(status.query(limit=1))] == [runs[2]]
        assert all("nodes" not in r for r in plain(status.query()))

    def test_finished_after(self, status: WorkflowStatusLogger, runs: List[str]) -> None:
        first = status.query()[-1].finished_at
        assert [r["run_id"] for r in plain(status.query(finished_after=first))] == runs[:0:-1]
        status.workflow_started("going", {"workflow_id": "two_steps"})
        assert "going" not in [r.run_id for r in status.query(finished_after=first)]

    def test_time_range(self, status: WorkflowStatusLogger, runs: List[str]) -> None:
        now = datetime.now(UTC)
        assert len(plain(status.query(since=now - timedelta(minutes=1)))) == 3
        assert plain(status.query(since=now + timedelta(minutes=1))) == []
        assert plain(status.query(until=(now - timedelta(minutes=1)).isoformat())) == []
        # naive datetimes are taken as UTC
        assert (
            len(
                plain(
                    status.query(
                        until=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=1)
                    )
                )
            )
            == 3
        )

    def test_unknown_run(self, status: WorkflowStatusLogger) -> None:
        assert plain(status.get_run("nope")) is None
        assert plain(status.get_node_runs("nope")) == []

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
        assert run.status == "succeeded"
        assert len(run.nodes) == 2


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
        wrapped = NodeExecutionError("n", "task", ValueError("boom"))
        status.node_finished(node_run_id, error=wrapped)
        node = plain(status.get_node_runs("run"))[0]
        assert (node["status"], node["error_type"], node["error_cause"]) == (
            "failed",
            "NodeExecutionError",
            "ValueError",
        )
        assert node["error"].endswith("boom")

    def test_failed_result_without_exception(self, status: WorkflowStatusLogger) -> None:
        node_run_id = status.node_started("run", "wf", {"node_id": "n"})
        status.node_finished(
            node_run_id, result=NodeExecutionResult("n", "task", success=False, error="bad")
        )
        node = plain(status.get_node_runs("run"))[0]
        assert (node["status"], node["error"], node["node_type"]) == ("failed", "bad", "task")


class TestPayloadCapture:
    """Opt-in capture of node and workflow inputs and outputs (#156)."""

    @staticmethod
    def _workflow() -> Dict[str, Any]:
        workflow = _two_step_workflow(
            input_mapping={
                "previous": {"from": "first.output.answer"},
                "ticket": {"from": "workflow_input.ticket"},
            }
        )
        workflow["nodes"][0]["input_mapping"] = {"ticket": {"from": "workflow_input.ticket"}}
        return workflow

    @staticmethod
    def _run(status: WorkflowStatusLogger, workflow_input: Dict[str, Any]) -> str:
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(), status_logger=status
        ).execute(TestPayloadCapture._workflow(), workflow_input)
        assert result.success, result.error
        return str(result.metadata["run_id"])

    def test_off_by_default_stores_no_payloads(self) -> None:
        status = WorkflowStatusLogger()
        run_id = self._run(status, {"ticket": "T-1"})

        assert status.capture_payloads is False
        assert plain(status.get_payloads(run_id)) == []
        assert status.store.count(status.payloads_collection) == 0

    def test_records_workflow_and_node_inputs_and_outputs(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True)
        run_id = self._run(status, {"ticket": "T-1"})

        nodes = {n["node_id"]: n["node_run_id"] for n in plain(status.get_node_runs(run_id))}
        payloads = {(p["node_id"], p["kind"]): p for p in plain(status.get_payloads(run_id))}
        assert set(payloads) == {
            (None, "input"),
            (None, "output"),
            ("first", "input"),
            ("first", "output"),
            ("second", "input"),
            ("second", "output"),
        }
        assert payloads[(None, "input")]["data"] == {"ticket": "T-1"}
        assert payloads[(None, "input")]["node_run_id"] is None
        assert payloads[("first", "input")]["data"] == {"ticket": "T-1"}
        assert payloads[("second", "input")]["data"] == {"previous": "ok", "ticket": "T-1"}
        assert payloads[("second", "output")]["data"] == {"answer": "ok"}
        assert payloads[(None, "output")]["data"] == {"answer": "ok"}
        assert payloads[("second", "input")]["node_run_id"] == nodes["second"]
        assert plain(status.get_payloads(run_id, node_run_id=nodes["first"])) == [
            payloads[("first", "input")],
            payloads[("first", "output")],
        ]
        for payload in payloads.values():
            assert payload["truncated"] is False
            assert payload["size_bytes"] == len(json.dumps(payload["data"]).encode())

    def test_per_loop_iteration_and_inside_containers(self) -> None:
        with open(EXAMPLES_DIR / "support_ticket_triage.json", encoding="utf-8") as f:
            workflow = json.load(f)
        status = WorkflowStatusLogger(capture_payloads=True)
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=schema_driven_llm(workflow), status_logger=status
        ).execute(workflow, workflow["workflow_input"]["examples"][0])
        assert result.success, result.error
        run_id = result.metadata["run_id"]

        runs = plain(status.get_node_runs(run_id))
        iterations = [n for n in runs if n["node_id"] == "summarize_message"]
        assert len(iterations) == 2
        inputs = [
            plain(status.get_payloads(run_id, node_run_id=n["node_run_id"])) for n in iterations
        ]
        assert all({p["kind"] for p in node} == {"input", "output"} for node in inputs)
        assert inputs[0][0]["data"] != inputs[1][0]["data"]  # each iteration's own message
        group_child = next(n for n in runs if n["node_id"] == "find_articles")
        assert {
            p["kind"] for p in plain(status.get_payloads(run_id, group_child["node_run_id"]))
        } == {
            "input",
            "output",
        }

    def test_redacts_configured_keys_at_any_depth(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True)
        data = {
            "user": "ada",
            "Password": "hunter2",
            "nested": {"API_KEY": "k", "items": [{"token": "t", "keep": 1}], "secretive": "x"},
        }

        status.record_payload("run", "input", data)

        [payload] = plain(status.get_payloads("run"))
        assert payload["data"] == {
            "user": "ada",
            "Password": "[redacted]",
            "nested": {
                "API_KEY": "[redacted]",
                "items": [{"token": "[redacted]", "keep": 1}],
                "secretive": "x",
            },
        }
        assert data["Password"] == "hunter2"  # the caller's data is untouched

    def test_redact_keys_are_configurable(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True, redact_keys=["email"])

        status.record_payload("run", "input", {"Email": "a@b.c", "password": "p"})

        assert plain(status.get_payloads("run"))[0]["data"] == {
            "Email": "[redacted]",
            "password": "p",
        }

    def test_truncates_large_payloads(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True, max_payload_bytes=100)
        data = {"text": "é" * 200}

        status.record_payload("run", "output", data)

        [payload] = plain(status.get_payloads("run"))
        assert payload["truncated"] is True
        assert payload["data"] is None
        assert payload["size_bytes"] == len(json.dumps(data, ensure_ascii=False).encode())
        assert len(payload["preview"].encode()) <= 100
        assert payload["preview"].startswith('{"text": "éé')

    def test_default_limit_is_one_megabyte(self) -> None:
        assert WorkflowStatusLogger().max_payload_bytes == 1_000_000

    def test_retries_keep_the_last_input(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True)

        status.record_payload("run", "input", {"attempt": 1}, node_run_id="n1", node_id="a")
        status.record_payload("run", "input", {"attempt": 2}, node_run_id="n1", node_id="a")

        assert [p["data"] for p in plain(status.get_payloads("run"))] == [{"attempt": 2}]

    def test_purge_by_run_and_by_date(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True)
        old_run, new_run = self._run(status, {"ticket": "a"}), self._run(status, {"ticket": "b"})
        for payload in status.store.find(status.payloads_collection, {"run_id": old_run}):
            status.store.update(
                status.payloads_collection,
                {"run_id": old_run, "kind": payload["kind"], "node_run_id": payload["node_run_id"]},
                {"recorded_at": "2020-01-01T00:00:00+00:00"},
            )

        assert status.purge_payloads(before=datetime(2021, 1, 1, tzinfo=UTC)) == 6
        assert plain(status.get_payloads(old_run)) == []
        assert len(plain(status.get_payloads(new_run))) == 6
        assert plain(status.get_run(old_run)) is not None  # the run's metadata stays
        assert status.purge_payloads(run_id=new_run) == 6
        assert plain(status.get_payloads(new_run)) == []
        with pytest.raises(ValueError, match="before or run_id"):
            status.purge_payloads()

    def test_capture_failures_never_break_the_workflow(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True)
        status.record_payload = Mock(side_effect=RuntimeError("store down"))  # type: ignore[method-assign]

        self._run(status, {"ticket": "T-1"})

        assert status.record_payload.called


BUDGET_CONSTRAINTS = {"domain": None, "tone": None, "audience": None, "other_constraints": []}
REQUIRED_ANSWER = "At 'root': 'answer' is a required property (schema path: required)"


def _invalid_first(invalid: int) -> Mock:
    """Fake LLM: the "first" step's first ``invalid`` attempts miss "answer"."""
    calls = {"first": 0}

    def create(**kwargs: Any) -> Mock:
        answer: Dict[str, Any] = {"answer": "ok"}
        if "the first step" in str(kwargs["messages"]):
            calls["first"] += 1
            if calls["first"] <= invalid:
                answer = {}
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(answer)
        response.usage = Mock(total_tokens=7)
        return response

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client


def _first_node(status: WorkflowStatusLogger, run_id: str) -> Dict[str, Any]:
    return next(n for n in plain(status.get_node_runs(run_id)) if n["node_id"] == "first")


class TestLastRequest:
    """A task node execution records what its last LLM request was built from."""

    def _run(
        self,
        status: WorkflowStatusLogger,
        client: Mock,
        workflow: Optional[Dict[str, Any]] = None,
    ) -> Any:
        engine = WorkflowEngine(default_model="gpt-4", llm_client=client, status_logger=status)
        return engine.execute(workflow or _two_step_workflow(), {})

    def test_first_attempt(self, status: WorkflowStatusLogger) -> None:
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["execution_config"] = {"temperature": 0.2}
        result = self._run(status, _client(), workflow)
        assert result.success, result.error

        node = _first_node(status, result.metadata["run_id"])
        assert node["llm_parameters"] == {"temperature": 0.2, "model": "test-model"}
        assert "max_tokens_configured" not in node
        assert node["llm_attempts"] == 1
        assert node["correction_errors"] == []
        assert node["validation_errors"] == []
        assert node["tools"] == []
        assert (node["confidence"], node["requires_human_review"]) == (1.0, False)
        prompt = "You are the first step. Answer with a JSON object."
        assert node["system_prompt_hash"] == content_hash(prompt)
        # The resolved prompt can hold upstream data: content only with capture_payloads
        assert status.snapshot(node["system_prompt_hash"]) is None

    def test_system_prompt_content_with_capture_payloads(self) -> None:
        status = WorkflowStatusLogger(capture_payloads=True)
        result = self._run(status, _client())
        node = _first_node(status, result.metadata["run_id"])
        assert status.snapshot(node["system_prompt_hash"]) == (
            "You are the first step. Answer with a JSON object."
        )

    def test_correction_request_keeps_the_errors_it_was_given(
        self, status: WorkflowStatusLogger
    ) -> None:
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["max_retries"] = 4
        result = self._run(status, _invalid_first(3), workflow)
        assert result.success, result.error

        node = _first_node(status, result.metadata["run_id"])
        assert node["llm_attempts"] == 4
        assert node["correction_errors"] == [REQUIRED_ANSWER]  # those of attempt 3
        assert node["validation_errors"] == []
        assert node["confidence"] == pytest.approx(0.4)
        assert node["requires_human_review"] is True

    def test_failed_node_keeps_the_errors_of_its_last_response(
        self, status: WorkflowStatusLogger
    ) -> None:
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["max_retries"] = 2
        result = self._run(status, _invalid_first(100), workflow)
        assert not result.success

        node = _first_node(status, result.metadata["run_id"])
        assert node["status"] == "failed"
        assert node["llm_attempts"] == 2
        assert node["correction_errors"] == [REQUIRED_ANSWER]  # those of attempt 1
        assert node["validation_errors"] == [REQUIRED_ANSWER]
        assert node["llm_parameters"] == {"model": "test-model"}

    def test_failed_request_is_recorded(self, status: WorkflowStatusLogger) -> None:
        result = self._run(status, _client(fail_on="first"))
        assert not result.success
        node = _first_node(status, result.metadata["run_id"])
        assert node["status"] == "failed"
        assert node["llm_attempts"] == 1
        assert node["llm_parameters"] == {"model": "test-model"}

    @pytest.mark.parametrize("configured", [5000, None], ids=["capped", "set_by_budget"])
    def test_max_tokens_capped_by_the_token_budget(
        self, status: WorkflowStatusLogger, configured: Optional[int]
    ) -> None:
        workflow = _two_step_workflow()
        workflow["inherited_constraints"] = {**BUDGET_CONSTRAINTS, "token_budget": 1000}
        if configured is not None:
            workflow["nodes"][0]["agent_component"]["execution_config"] = {"max_tokens": configured}
        result = self._run(status, _client(), workflow)
        assert result.success, result.error

        node = _first_node(status, result.metadata["run_id"])
        assert node["llm_parameters"]["max_tokens"] == 1000
        assert node["max_tokens_configured"] == configured

    @pytest.mark.parametrize(("budget", "capped"), [(None, False), (1000, True)])
    def test_an_overridden_max_tokens_counts_as_capped_only_by_the_budget(
        self, status: WorkflowStatusLogger, budget: Optional[int], capped: bool
    ) -> None:
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["execution_config"] = {"max_tokens": 5000}
        engine = WorkflowEngine(
            llm_client=_client(),
            default_model="test-model",
            status_logger=status,
            limits=RunLimits(max_tokens_override=3000, token_budget_override=budget),
        )
        result = engine.execute(workflow, {"text": "hi"})
        node = _first_node(status, result.metadata["run_id"])
        assert node["llm_parameters"]["max_tokens"] == (budget or 3000)
        assert node.get("max_tokens_configured") == (3000 if capped else None)

    def test_max_tokens_below_the_budget_is_not_capped(self, status: WorkflowStatusLogger) -> None:
        workflow = _two_step_workflow()
        workflow["inherited_constraints"] = {**BUDGET_CONSTRAINTS, "token_budget": 1000}
        workflow["nodes"][0]["agent_component"]["execution_config"] = {"max_tokens": 200}
        result = self._run(status, _client(), workflow)

        node = _first_node(status, result.metadata["run_id"])
        assert node["llm_parameters"]["max_tokens"] == 200
        assert "max_tokens_configured" not in node


def test_dry_runs_are_flagged_also_queued_and_nested_ones() -> None:
    status = WorkflowStatusLogger()
    dry = {"workflow_id": "w", "tags": ["dry-run"]}
    status.workflow_queued("queued", dry)
    status.workflow_started("dry", dry)
    status.workflow_started("nested", {"workflow_id": "n"}, parent=("dry", "a"))
    status.workflow_started("real", {"workflow_id": "w", "tags": ["x"]})
    flags = {r["run_id"]: r.get("dry_run") for r in status.store.find(status.runs_collection)}
    assert flags == {"queued": True, "dry": True, "nested": True, "real": None}

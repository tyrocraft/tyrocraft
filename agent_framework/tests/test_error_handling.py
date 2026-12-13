"""Tests for node error handling: retry, then skip / fallback / escalate / fail.

``max_retries`` counts retries after the first attempt (default 2, so three
attempts). Every strategy except ``fail`` retries before it acts; ``fail``
never retries.
"""

import json
import logging
from collections import Counter
from typing import Any, Dict, List, Optional
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import WorkflowEngine, node_executor
from agent_framework.core.workflow_validator import WorkflowValidator

ESCALATIONS: List[Dict[str, Any]] = []


def record_escalation(context: Dict[str, Any]) -> None:
    """Escalation handler used by the tests (registered, or referenced by module path)."""
    ESCALATIONS.append(context)


def _task(node_id: str, dependencies: List[str], **extra: Any) -> Dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": "task",
        "dependencies": dependencies,
        "agent_component": {
            "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
            "output_schema": {
                "source_type": "inline",
                "inline": {"type": "object", "properties": {"answer": {"type": "string"}}},
            },
            "system_prompt": {
                "source_type": "inline",
                "inline": (
                    f"You are the {node_id} step of an error-handling test workflow. "
                    "Answer with a JSON object."
                ),
            },
            "model_requirements": {
                "required_capabilities": ["json_output"],
                "reasoning_depth": "basic",
                "selected_model": "test-model",
            },
        },
        "input_mapping": {},
        **extra,
    }


def _workflow(*nodes: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
    return {
        "workflow_id": "error_handling",
        "workflow_name": "Error Handling",
        "version": "1.0.0",
        "execution_strategy": "sequential",
        "workflow_input": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "workflow_output": {"schema": {"source_type": "inline", "inline": {"type": "object"}}},
        "nodes": list(nodes),
        **extra,
    }


class ScriptedClient:
    """Mock LLM client: counts calls per node and fails a node's first N calls."""

    def __init__(self, failures: Optional[Dict[str, int]] = None) -> None:
        self.failures = dict(failures or {})
        self.calls: Counter = Counter()
        self.client = Mock(spec=OpenAI)
        self.client.chat.completions.create.side_effect = self._create

    def _create(self, **kwargs: Any) -> Mock:
        node_id = str(kwargs["messages"]).split("You are the ")[1].split(" step")[0]
        self.calls[node_id] += 1
        if self.calls[node_id] <= self.failures.get(node_id, 0):
            raise RuntimeError(f"{node_id} unavailable")
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps({"answer": f"from {node_id}"})
        response.usage = Mock(total_tokens=1)
        return response


ALWAYS = 99


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(node_executor, "RETRY_BACKOFF_SECONDS", 0)
    ESCALATIONS.clear()


def _run(workflow: Dict[str, Any], llm: ScriptedClient, **engine_kwargs: Any) -> Any:
    engine = WorkflowEngine(llm_client=llm.client, **engine_kwargs)
    engine.register_escalation_handler("record_escalation", record_escalation)
    return engine.execute(workflow, {})


class TestRetryCounting:
    def test_default_is_three_attempts(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        result = _run(_workflow(_task("step", [])), llm)
        assert not result.success
        assert llm.calls["step"] == 3

    def test_max_retries_counts_retries_after_the_first_attempt(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        node = _task("step", [], error_handling={"strategy": "retry", "max_retries": 3})
        _run(_workflow(node), llm)
        assert llm.calls["step"] == 4

    def test_zero_retries_is_a_single_attempt(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        node = _task("step", [], error_handling={"strategy": "retry", "max_retries": 0})
        _run(_workflow(node), llm)
        assert llm.calls["step"] == 1

    def test_retry_recovers_and_records_attempts(self) -> None:
        llm = ScriptedClient({"step": 2})
        result = _run(_workflow(_task("step", [])), llm)
        assert result.success
        node_result = result.node_results["step"]
        assert node_result.attempts == 3
        assert node_result.metadata["error_handling_strategy"] == "retry"
        assert node_result.metadata["max_retries"] == 2

    def test_global_default_applies_to_nodes_without_their_own(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        workflow = _workflow(
            _task("step", []),
            global_config={"default_error_handling": {"strategy": "retry", "max_retries": 1}},
        )
        _run(workflow, llm)
        assert llm.calls["step"] == 2


class TestFail:
    def test_fail_never_retries(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        node = _task("step", [], error_handling={"strategy": "fail", "max_retries": 3})
        result = _run(_workflow(node), llm)
        assert not result.success
        assert llm.calls["step"] == 1
        assert "step unavailable" in result.error


class TestSkip:
    def test_skip_retries_then_continues_with_empty_output(self) -> None:
        llm = ScriptedClient({"first": ALWAYS})
        first = _task("first", [], error_handling={"strategy": "skip", "max_retries": 1})
        result = _run(_workflow(first, _task("second", ["first"])), llm)
        assert result.success
        assert llm.calls["first"] == 2
        skipped = result.node_results["first"]
        assert skipped.success and skipped.output == {}
        assert "first unavailable" in skipped.metadata["skipped_due_to_error"]
        assert skipped.metadata["error_type"] == "NodeExecutionError"
        assert result.node_results["second"].success

    def test_skip_is_not_needed_when_a_retry_succeeds(self) -> None:
        llm = ScriptedClient({"first": 1})
        first = _task("first", [], error_handling={"strategy": "skip"})
        result = _run(_workflow(first), llm)
        assert result.node_results["first"].output == {"answer": "from first"}
        assert "skipped_due_to_error" not in result.node_results["first"].metadata


class TestFallback:
    def _workflow(self, **error_handling: Any) -> Dict[str, Any]:
        primary = _task(
            "primary",
            [],
            error_handling={"strategy": "fallback", "fallback_node": "backup", **error_handling},
        )
        return _workflow(primary, _task("backup", []))

    def test_fallback_runs_after_retries(self) -> None:
        llm = ScriptedClient({"primary": ALWAYS})
        result = _run(self._workflow(max_retries=1), llm)
        assert result.success
        assert llm.calls == Counter({"primary": 2, "backup": 1})
        node_result = result.node_results["primary"]
        assert node_result.output == {"answer": "from backup"}
        assert node_result.metadata["fallback_used"] is True
        assert node_result.metadata["fallback_node"] == "backup"
        assert "primary unavailable" in node_result.metadata["primary_error"]

    def test_fallback_node_only_runs_in_place_of_its_primary(self) -> None:
        llm = ScriptedClient()
        result = _run(self._workflow(), llm)
        assert result.success
        assert llm.calls == Counter({"primary": 1})
        assert "backup" not in result.node_results
        assert result.node_results["primary"].metadata["fallback_used"] is False

    def test_failing_fallback_reports_both_errors(self) -> None:
        llm = ScriptedClient({"primary": ALWAYS, "backup": ALWAYS})
        result = _run(self._workflow(max_retries=0), llm)
        assert not result.success
        assert "Primary execution failed" in result.error
        assert "primary unavailable" in result.error
        assert "Fallback execution also failed" in result.error
        assert "backup unavailable" in result.error


class TestEscalate:
    HANDLER = "record_escalation"
    IMPORT_PATH = f"{__name__}.record_escalation"

    def test_escalate_retries_then_calls_handler_and_fails(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        node = _task(
            "step",
            [],
            error_handling={
                "strategy": "escalate",
                "max_retries": 1,
                "escalation_handler": self.HANDLER,
            },
        )
        result = _run(_workflow(node), llm)
        assert not result.success
        assert llm.calls["step"] == 2
        assert len(ESCALATIONS) == 1
        assert ESCALATIONS[0]["node_id"] == "step"
        assert "step unavailable" in ESCALATIONS[0]["error"]
        assert ESCALATIONS[0]["error_type"] == "NodeExecutionError"

    def test_no_escalation_when_a_retry_succeeds(self) -> None:
        llm = ScriptedClient({"step": 1})
        node = _task(
            "step",
            [],
            error_handling={"strategy": "escalate", "escalation_handler": self.HANDLER},
        )
        assert _run(_workflow(node), llm).success
        assert ESCALATIONS == []

    def _escalating(self, handler: str) -> Dict[str, Any]:
        node = _task(
            "step",
            [],
            error_handling={
                "strategy": "escalate",
                "max_retries": 0,
                "escalation_handler": handler,
            },
        )
        return _workflow(node)

    def test_import_path_rejected_without_opt_in(self, caplog: pytest.LogCaptureFixture) -> None:
        with caplog.at_level(logging.WARNING):
            result = _run(self._escalating(self.IMPORT_PATH), ScriptedClient({"step": ALWAYS}))
        assert not result.success
        assert ESCALATIONS == []
        assert any(
            r.getMessage().startswith(f"Escalation handler '{self.IMPORT_PATH}' failed")
            and "not a registered function" in r.getMessage()
            for r in caplog.records
        )

    def test_import_path_with_opt_in(self) -> None:
        llm = ScriptedClient({"step": ALWAYS})
        result = _run(self._escalating(self.IMPORT_PATH), llm, allow_import_hooks=True)
        assert not result.success
        assert len(ESCALATIONS) == 1

    def test_unknown_handler_fails_the_node_like_a_failing_handler(self) -> None:
        result = _run(self._escalating("unknown"), ScriptedClient({"step": ALWAYS}))
        assert not result.success
        assert "step unavailable" in result.error
        assert ESCALATIONS == []


class TestDefinitionValidation:
    @pytest.fixture
    def validator(self) -> WorkflowValidator:
        return WorkflowEngine(llm_client=Mock(spec=OpenAI))._validator

    def _errors(self, validator: WorkflowValidator, workflow: Dict[str, Any]) -> List[str]:
        return validator.validate(workflow)[1]

    @pytest.mark.parametrize("strategy", ["retry", "skip", "escalate", "fail"])
    def test_strategies_are_accepted(self, validator: WorkflowValidator, strategy: str) -> None:
        node = _task("step", [], error_handling={"strategy": strategy})
        assert self._errors(validator, _workflow(node)) == []

    def test_unknown_strategy_is_rejected(self, validator: WorkflowValidator) -> None:
        node = _task("step", [], error_handling={"strategy": "ignore"})
        assert self._errors(validator, _workflow(node))

    def test_unknown_key_is_rejected(self, validator: WorkflowValidator) -> None:
        node = _task("step", [], error_handling={"strategy": "retry", "retry_delay": 5})
        assert self._errors(validator, _workflow(node))

    def test_max_retries_is_bounded(self, validator: WorkflowValidator) -> None:
        node = _task("step", [], error_handling={"strategy": "retry", "max_retries": 6})
        assert self._errors(validator, _workflow(node))

    def test_fallback_requires_fallback_node(self, validator: WorkflowValidator) -> None:
        node = _task("step", [], error_handling={"strategy": "fallback"})
        assert self._errors(validator, _workflow(node))

    def test_escalation_handler_must_be_a_name(self, validator: WorkflowValidator) -> None:
        node = _task(
            "step", [], error_handling={"strategy": "escalate", "escalation_handler": "no-tify"}
        )
        assert self._errors(validator, _workflow(node))

    def test_engine_reports_unknown_escalation_handlers(self) -> None:
        workflow = _workflow(
            _task("one", [], error_handling={"strategy": "escalate", "escalation_handler": "page"}),
            _task(
                "two", ["one"], error_handling={"strategy": "escalate", "escalation_handler": "x.y"}
            ),
            global_config={
                "default_error_handling": {"strategy": "escalate", "escalation_handler": "alert"}
            },
        )
        engine = WorkflowEngine(llm_client=Mock(spec=OpenAI), default_model="gpt-4")
        engine.register_escalation_handler("page", record_escalation)
        assert engine.validate(workflow) == (
            False,
            [
                "global_config.default_error_handling references unknown escalation_handler "
                "'alert' (register it with register_escalation_handler)",
                "Node 'two' error_handling references unknown escalation_handler 'x.y' "
                "(register it with register_escalation_handler)",
            ],
        )
        engine.register_escalation_handler("alert", record_escalation)
        opted_in = WorkflowEngine(
            llm_client=Mock(spec=OpenAI), default_model="gpt-4", allow_import_hooks=True
        )
        opted_in.register_escalation_handler("page", record_escalation)
        opted_in.register_escalation_handler("alert", record_escalation)
        assert opted_in.validate(workflow) == (True, [])

    def test_missing_fallback_node(self, validator: WorkflowValidator) -> None:
        node = _task("step", [], error_handling={"strategy": "fallback", "fallback_node": "nope"})
        errors = self._errors(validator, _workflow(node))
        assert any("non-existent node 'nope'" in e for e in errors)

    def test_self_fallback(self, validator: WorkflowValidator) -> None:
        node = _task("step", [], error_handling={"strategy": "fallback", "fallback_node": "step"})
        errors = self._errors(validator, _workflow(node))
        assert any("uses itself as fallback_node" in e for e in errors)

    def test_missing_global_fallback_node(self, validator: WorkflowValidator) -> None:
        workflow = _workflow(
            _task("step", []),
            global_config={
                "default_error_handling": {"strategy": "fallback", "fallback_node": "nope"}
            },
        )
        errors = self._errors(validator, workflow)
        assert any("'nope'" in e for e in errors)

    @pytest.mark.parametrize(
        "extra",
        [
            {"default_error_handling": {"strategy": "retry"}},  # belongs in global_config
            {"global_config": {"error_handling": {"strategy": "retry"}}},
            {"bogus": 1},
        ],
        ids=["default_error_handling_at_top_level", "misnamed_global_key", "unknown_key"],
    )
    def test_misplaced_or_unknown_keys_are_rejected(
        self, validator: WorkflowValidator, extra: Dict[str, Any]
    ) -> None:
        errors = self._errors(validator, _workflow(_task("step", []), **extra))
        assert any("Additional properties are not allowed" in e for e in errors)

    def test_misplaced_default_error_handling_never_runs(self) -> None:
        llm = ScriptedClient()
        workflow = _workflow(_task("step", []), default_error_handling={"strategy": "retry"})
        result = _run(workflow, llm)
        assert not result.success
        assert "default_error_handling" in result.error
        assert llm.calls == Counter()

"""Tests for agent memory in workflow runs: recording, injection, scopes and opt-outs."""

import json
from typing import Any, Dict, List
from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import WorkflowEngine, WorkflowStatusLogger
from agent_framework.core.agent_memory import NodeMemory
from agent_framework.tests.test_status_logger import _two_step_workflow

LESSON = (
    "Output was rejected by validation: At 'root': 'answer' is a required property "
    "(schema path: required)"
)
HEADER = "## Lessons from previous runs"


class FlakyClient:
    """Fake LLM: the "first" step's first attempt in each run misses "answer".

    ``always_invalid`` makes every attempt of the "first" step invalid.
    """

    def __init__(self, always_invalid: bool = False) -> None:
        self.always_invalid = always_invalid
        self.prompts: List[str] = []  # the messages of every call
        self._first_calls = 0
        self.client = Mock(spec=OpenAI)
        self.client.chat.completions.create.side_effect = self._create

    def new_run(self) -> None:
        self._first_calls = 0

    def _create(self, **kwargs: Any) -> Mock:
        content = "\n".join(m["content"] for m in kwargs["messages"])
        self.prompts.append(content)
        answer: Dict[str, Any] = {"answer": "ok"}
        if "the first step" in content:
            self._first_calls += 1
            if self.always_invalid or self._first_calls == 1:
                answer = {}
        response = Mock()
        response.choices = [Mock()]
        response.choices[0].message.content = json.dumps(answer)
        response.usage = Mock(total_tokens=1)
        return response

    def prompts_of(self, step: str) -> List[str]:
        return [p for p in self.prompts if f"the {step} step" in p]


def _run(llm: FlakyClient, memory: NodeMemory, workflow: Dict[str, Any], **engine: Any) -> Any:
    llm.new_run()
    result = WorkflowEngine(
        default_model="gpt-4", llm_client=llm.client, memory=memory, **engine
    ).execute(workflow, {})
    assert result.success, result.error
    return result


class TestAgentMemoryInRuns:
    def test_lessons_are_recorded_and_injected_into_next_run(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        first = _run(llm, memory, _two_step_workflow())
        assert not any(HEADER in p for p in llm.prompts)

        lessons = memory.recall("two_steps", "1.0.0", "first")
        assert LESSON in [m["lesson"] for m in lessons]
        assert all(m["last_run_id"] == first.metadata["run_id"] for m in lessons)

        llm.prompts.clear()
        _run(llm, memory, _two_step_workflow())
        assert all(HEADER in p and LESSON in p for p in llm.prompts_of("first"))
        # Not leaked into the other node
        assert not any(HEADER in p for p in llm.prompts_of("second"))
        assert all(m["count"] == 2 for m in memory.recall("two_steps", "1.0.0", "first"))
        assert memory.recall("two_steps", "1.0.0", "second") == []

    def test_new_version_starts_without_lessons(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        _run(llm, memory, _two_step_workflow())
        llm.prompts.clear()
        workflow = _two_step_workflow()
        workflow["version"] = "2.0.0"
        _run(llm, memory, workflow)
        assert not any(HEADER in p for p in llm.prompts)

    def test_workflow_scope_shares_lessons_within_the_workflow(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        workflow = _two_step_workflow()
        workflow["global_config"] = {"memory": {"workflow_scope": True}}
        _run(llm, memory, workflow)
        llm.prompts.clear()
        _run(llm, memory, workflow)
        assert all(f"- [first] {LESSON}" in p for p in llm.prompts_of("second"))

    def test_max_injected(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        workflow = _two_step_workflow()
        workflow["global_config"] = {"memory": {"max_injected": 0}}
        _run(llm, memory, workflow)
        _run(llm, memory, workflow)
        assert not any(HEADER in p for p in llm.prompts)

    def test_disabled_in_global_config(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        workflow = _two_step_workflow()
        workflow["global_config"] = {"memory": {"enabled": False}}
        _run(llm, memory, workflow)
        assert memory.recall("two_steps", "1.0.0", "first") == []

    def test_node_opt_out(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["memory"] = False
        _run(llm, memory, workflow)
        assert memory.recall("two_steps", "1.0.0", "first") == []

    def test_lessons_of_a_failed_node_are_recorded(self) -> None:
        llm, memory = FlakyClient(always_invalid=True), NodeMemory()
        llm.new_run()
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, memory=memory
        ).execute(_two_step_workflow(), {})
        assert not result.success
        assert LESSON in [m["lesson"] for m in memory.recall("two_steps", "1.0.0", "first")]

    def test_node_run_id_with_status_logger(self) -> None:
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        result = _run(llm, memory, _two_step_workflow(), status_logger=status)
        run = status.get_run(result.metadata["run_id"])
        assert run is not None
        first_node_run = next(n for n in run["nodes"] if n["node_id"] == "first")
        lesson = memory.recall("two_steps", "1.0.0", "first")[0]
        assert lesson["node_run_id"] == first_node_run["node_run_id"]

    def test_memory_failure_does_not_fail_the_run(self) -> None:
        memory = NodeMemory()
        memory.store = Mock(wraps=memory.store)
        memory.store.find.side_effect = RuntimeError("store down")
        memory.store.find_one.side_effect = RuntimeError("store down")
        _run(FlakyClient(), memory, _two_step_workflow())

    def test_invalid_memory(self) -> None:
        with pytest.raises(AssertionError, match="Invalid memory"):
            WorkflowEngine(llm_client=FlakyClient().client, memory="memory")  # type: ignore[arg-type]

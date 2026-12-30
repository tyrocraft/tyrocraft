"""Tests for agent memory in workflow runs: recording, injection, scopes and opt-outs."""

import json
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import Mock

import pytest
from openai import OpenAI

from tyrocraft.core import WorkflowEngine, WorkflowStatusLogger
from tyrocraft.core.agent_memory import NodeMemory
from tyrocraft.core.nodes import task as task_nodes
from tyrocraft.tests.records import plain
from tyrocraft.tests.test_status_logger import _client, _two_step_workflow

LESSON = "`answer` is required but was missing."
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


def without_control_group(workflow: Dict[str, Any]) -> Dict[str, Any]:
    """The workflow, whose executions all get their lessons unless it says otherwise."""
    memory = workflow.setdefault("global_config", {}).setdefault("memory", {})
    memory.setdefault("control_share", 0)
    return workflow


def _run(llm: FlakyClient, memory: NodeMemory, workflow: Dict[str, Any], **engine: Any) -> Any:
    llm.new_run()
    without_control_group(workflow)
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

        (lesson,) = memory.recall("two_steps", "first")
        assert lesson["lesson"] == LESSON
        assert lesson["last_run_id"] == first.metadata["run_id"]

        llm.prompts.clear()
        _run(llm, memory, _two_step_workflow())
        assert all(HEADER in p and LESSON in p for p in llm.prompts_of("first"))
        # Not leaked into the other node
        assert not any(HEADER in p for p in llm.prompts_of("second"))
        assert memory.recall("two_steps", "first")[0]["count"] == 2
        assert memory.recall("two_steps", "second") == []

    def test_a_new_version_keeps_the_lessons_a_new_prompt_does_not(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        _run(llm, memory, _two_step_workflow())
        llm.prompts.clear()
        workflow = _two_step_workflow()
        workflow["version"] = "2.0.0"
        _run(llm, memory, workflow)
        assert all(LESSON in p for p in llm.prompts_of("first"))
        llm.prompts.clear()
        workflow["nodes"][0]["agent_component"]["system_prompt"]["inline"] += " Be brief."
        _run(llm, memory, workflow)
        assert not any(HEADER in p for p in llm.prompts)

    def test_effect_and_retirement(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        workflow = _two_step_workflow()
        workflow["global_config"] = {"memory": {"retire_after": 1}}
        _run(llm, memory, workflow)
        _run(llm, memory, workflow)  # got the lesson, made the mistake again
        (lesson,) = memory.recall("two_steps", "first")
        assert (lesson["count"], lesson["injected"], lesson["recurred"]) == (2, 1, 1)
        llm._first_calls = 1  # answers right away
        WorkflowEngine(default_model="gpt-4", llm_client=llm.client, memory=memory).execute(
            workflow, {}
        )
        llm.prompts.clear()
        _run(llm, memory, workflow)
        assert HEADER not in llm.prompts_of("first")[0]

    def test_invalid_input_teaches_the_node_it_comes_from(self) -> None:
        memory, status = NodeMemory(), WorkflowStatusLogger()
        workflow = without_control_group(_two_step_workflow())
        second = workflow["nodes"][1]
        second["input_mapping"] = {"text": {"from": "first.output.answer"}}
        second["agent_component"]["input_schema"]["inline"] = {
            "type": "object",
            "properties": {"text": {"type": "string", "minLength": 10}},
        }
        llm = FlakyClient()
        for _ in range(2):
            llm._first_calls = 1  # a valid answer right away
            result = WorkflowEngine(
                default_model="gpt-4", llm_client=llm.client, memory=memory, status_logger=status
            ).execute(workflow, {})
            assert not result.success
        taught = "`answer` must meet the rule minLength: 10 (node `second` takes it as input)."
        (lesson,) = memory.recall("two_steps", "first")
        assert (lesson["lesson"], lesson["count"]) == (taught, 2)
        assert (lesson["injected"], lesson["recurred"]) == (1, 1)
        assert f"- {taught}" in llm.prompts_of("first")[-1]
        assert memory.recall("two_steps", "second") == []
        _, recorded = _node_memory(status, result.metadata["run_id"], "second")
        assert recorded is not None and recorded["learned"] == [f"[first] {taught}"]

    def test_a_failed_request_is_no_clean_run(self) -> None:
        memory = NodeMemory()
        _run(FlakyClient(), memory, _two_step_workflow())
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=_client(fail_on="first"), memory=memory
        ).execute(_two_step_workflow(), {})
        assert not result.success
        (state,) = memory.store.find("agent_memories_nodes", {"node_id": "first"})
        assert state["runs"] == 1
        assert memory.recall("two_steps", "first")[0]["injected"] == 0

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
        assert memory.recall("two_steps", "first") == []

    def test_node_opt_out(self) -> None:
        llm, memory = FlakyClient(), NodeMemory()
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["memory"] = False
        _run(llm, memory, workflow)
        assert memory.recall("two_steps", "first") == []

    def test_lessons_of_a_failed_node_are_recorded(self) -> None:
        llm, memory = FlakyClient(always_invalid=True), NodeMemory()
        llm.new_run()
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, memory=memory
        ).execute(_two_step_workflow(), {})
        assert not result.success
        assert LESSON in [m["lesson"] for m in memory.recall("two_steps", "first")]

    def test_node_run_id_with_status_logger(self) -> None:
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        result = _run(llm, memory, _two_step_workflow(), status_logger=status)
        run = plain(status.get_run(result.metadata["run_id"]))
        assert run is not None
        first_node_run = next(n for n in run["nodes"] if n["node_id"] == "first")
        lesson = memory.recall("two_steps", "first")[0]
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


def _node_memory(
    status: WorkflowStatusLogger, run_id: str, node_id: str
) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """A node's execution record in a run and its recorded memory."""
    run = plain(status.get_run(run_id))
    assert run is not None
    node = next(n for n in run["nodes"] if n["node_id"] == node_id)
    return node, plain(status.get_node_memory(run_id, node["node_run_id"]))


class TestNodeExecutionMemory:
    """Each node execution keeps the lessons its prompt got and the lessons it learned."""

    def test_used_and_learned_lessons_are_recorded(self) -> None:
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        first = _run(llm, memory, _two_step_workflow(), status_logger=status)
        llm.prompts.clear()
        second = _run(llm, memory, _two_step_workflow(), status_logger=status)

        node, recorded = _node_memory(status, first.metadata["run_id"], "first")
        assert node["memory"] == {"used": 0, "learned": 1}
        assert recorded is not None
        assert (recorded["used"], recorded["learned"]) == ([], [LESSON])

        node, recorded = _node_memory(status, second.metadata["run_id"], "first")
        assert recorded is not None
        drawn = {"group": "lessons", "share": 0, "fingerprint": recorded["fingerprint"]}
        assert node["memory"] == {"used": 1, "learned": 1, **drawn}
        assert recorded is not None
        assert recorded["used"] == [
            {"lesson": LESSON, "node_id": "first", "count": 1, "attempt": 1}
        ]
        # What is recorded is what the prompt got
        assert all(f"- {LESSON}" in p for p in llm.prompts_of("first"))
        # Kept as it was: the lesson's count went on to 2 in the memory store
        assert memory.recall("two_steps", "first")[0]["count"] == 2

        node, recorded = _node_memory(status, second.metadata["run_id"], "second")
        assert node["memory"] == {"used": 0, "learned": 0}  # on, but nothing to use or learn

    def test_a_failed_node_keeps_the_lessons_it_used(self) -> None:
        memory, status = NodeMemory(), WorkflowStatusLogger()
        _run(FlakyClient(), memory, _two_step_workflow(), status_logger=status)
        llm = FlakyClient(always_invalid=True)
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, memory=memory, status_logger=status
        ).execute(without_control_group(_two_step_workflow()), {})
        assert not result.success

        node, recorded = _node_memory(status, result.metadata["run_id"], "first")
        assert node["status"] == "failed"
        assert recorded is not None
        assert [m["lesson"] for m in recorded["used"]] == [LESSON]
        assert node["memory"]["used"] == 1

    def test_a_node_retry_gets_the_lesson_of_its_first_attempt(self) -> None:
        """A retried node builds its prompt anew: the lessons of every attempt are kept."""
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["max_retries"] = 1  # one LLM call per attempt
        result = _run(llm, memory, workflow, status_logger=status)

        node, recorded = _node_memory(status, result.metadata["run_id"], "first")
        assert node["attempts"] == 2
        prompts = llm.prompts_of("first")
        assert HEADER not in prompts[0] and HEADER in prompts[1]
        assert recorded is not None
        assert recorded["attempts"] == 2
        assert recorded["used"] == [
            {"lesson": LESSON, "node_id": "first", "count": 1, "attempt": 2}
        ]
        assert recorded["learned"] == [LESSON]
        assert node["memory"] == {"used": 1, "learned": 1}

    def test_control_group_runs_without_its_lessons_but_with_pinned_ones(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        workflow = _two_step_workflow()
        workflow["global_config"] = {"memory": {"control_share": 0.5}}
        _run(llm, memory, workflow, status_logger=status)
        monkeypatch.setattr(task_nodes, "in_control_group", lambda _, share: share == 0.5)
        llm.prompts.clear()
        result = _run(llm, memory, workflow, status_logger=status)
        node, recorded = _node_memory(status, result.metadata["run_id"], "first")
        assert recorded is not None and recorded["group"] == "control"
        drawn = {"group": "control", "share": 0.5, "fingerprint": recorded["fingerprint"]}
        assert node["memory"] == {"used": 0, "learned": 1, **drawn}
        assert not any(HEADER in p for p in llm.prompts)
        (lesson,) = memory.recall("two_steps", "first")
        assert (lesson["count"], lesson["injected"]) == (2, 0)

        proposed = memory.propose("two_steps", "first", "Be brief", run_id="r")
        memory.review(proposed["lesson_id"], True)
        result = _run(llm, memory, workflow, status_logger=status)
        node, _ = _node_memory(status, result.metadata["run_id"], "first")
        assert node["memory"]["group"] == "control"  # approved ones are measured too
        assert not any("Be brief" in p for p in llm.prompts)
        memory.delete(proposed["lesson_id"])

        memory.store.update(memory.collection, {}, {"pinned": True})
        result = _run(llm, memory, workflow, status_logger=status)
        node, _ = _node_memory(status, result.metadata["run_id"], "first")
        assert node["memory"] == {"used": 1, "learned": 1}  # nothing to compare

    def _share(self, memory: NodeMemory, settings: Dict[str, Any]) -> Any:
        """The share that the next execution of the first node is drawn with."""
        workflow, status = _two_step_workflow(), WorkflowStatusLogger()
        workflow["global_config"] = {"memory": settings}
        llm = FlakyClient().client
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=llm, memory=memory, status_logger=status
        )
        result = engine.execute(workflow, {})
        _, recorded = _node_memory(status, result.metadata["run_id"], "first")
        assert recorded is not None
        return recorded["share"]

    def test_share_of_the_control_group(self) -> None:
        memory = NodeMemory()
        assert self._share(memory, {}) == 0.5
        assert [self._share(memory, {"control_share": s}) for s in (0, 0.1, 0.3)] == [0, 0.1, 0.3]
        # The first execution had no lessons to compare, and only those with 0.5 count
        [first] = [s for s in memory.nodes() if s["node_id"] == "first"]
        assert "trial" not in first
        self._share(memory, {})
        [first] = [s for s in memory.nodes() if s["node_id"] == "first"]
        assert sorted(first["trial"]) == [0, 0, 0, 1]  # FlakyClient's first answer is invalid
        memory.store.update(memory.nodes_collection, {}, {"trial": [200, 250, 200, 250]})
        assert self._share(memory, {}) == 0.1

    def test_a_retry_stays_in_its_group_when_the_share_changes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        shares: List[float] = []
        monkeypatch.setattr(
            task_nodes, "in_control_group", lambda _, share: shares.append(share) or share == 0.5
        )
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        workflow = _two_step_workflow()
        workflow["nodes"][0]["agent_component"]["max_retries"] = 1  # one LLM call per attempt
        engine = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, memory=memory, status_logger=status
        )
        engine.execute(workflow, {})
        shares.clear()
        llm.new_run()
        llm.prompts.clear()
        # The trial ends while the first attempt runs
        drawn = iter([0.5])
        monkeypatch.setattr(memory, "control_share", lambda *_: next(drawn, 0.1))
        engine.execute(workflow, {})
        assert shares == [0.5, 0.5]
        assert not any(HEADER in p for p in llm.prompts)

    def test_workflow_scope_names_the_node_a_lesson_came_from(self) -> None:
        llm, memory, status = FlakyClient(), NodeMemory(), WorkflowStatusLogger()
        workflow = _two_step_workflow()
        workflow["global_config"] = {"memory": {"workflow_scope": True}}
        _run(llm, memory, workflow, status_logger=status)
        second = _run(llm, memory, workflow, status_logger=status)

        _, recorded = _node_memory(status, second.metadata["run_id"], "second")
        assert recorded is not None
        # "first" of this run had seen it again before "second" started
        assert recorded["used"] == [
            {"lesson": LESSON, "node_id": "first", "count": 2, "attempt": 1}
        ]

    @pytest.mark.parametrize(
        "change",
        [
            lambda w: w.update(global_config={"memory": {"enabled": False}}),
            lambda w: w["nodes"][0]["agent_component"].update(memory=False),
        ],
        ids=["workflow_off", "node_off"],
    )
    def test_nothing_is_recorded_without_memory(self, change: Any) -> None:
        memory, status = NodeMemory(), WorkflowStatusLogger()
        workflow = _two_step_workflow()
        change(workflow)
        result = _run(FlakyClient(), memory, workflow, status_logger=status)

        node, recorded = _node_memory(status, result.metadata["run_id"], "first")
        assert "memory" not in node
        assert recorded is None

    def test_no_engine_memory_records_nothing(self) -> None:
        status = WorkflowStatusLogger()
        llm = FlakyClient()
        result = WorkflowEngine(
            default_model="gpt-4", llm_client=llm.client, status_logger=status
        ).execute(_two_step_workflow(), {})
        node, recorded = _node_memory(status, result.metadata["run_id"], "first")
        assert "memory" not in node and recorded is None

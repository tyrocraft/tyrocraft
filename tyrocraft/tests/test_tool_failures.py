"""Recommendations from tool nodes whose calls often fail."""

import asyncio
import copy
from typing import Any, Dict, List, Optional

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.types import ToolAnnotations  # noqa: E402

from tyrocraft.core import WorkflowEngine, WorkflowStatusLogger  # noqa: E402
from tyrocraft.core.decisions import decisions  # noqa: E402
from tyrocraft.core.escalations import EscalationStore  # noqa: E402
from tyrocraft.core.recommendations import (  # noqa: E402
    accept_recommendation,
    recommendations,
    refresh_recommendations,
)
from tyrocraft.core.workflow_validator import WorkflowValidator  # noqa: E402
from tyrocraft.tests.records import plain  # noqa: E402
from tyrocraft.tests.test_analytics import Recorder  # noqa: E402
from tyrocraft.tests.test_mcp_tools import ScriptedLLM, _workflow  # noqa: E402
from tyrocraft.tests.test_tool_node import _tool_node  # noqa: E402

NUMBER = {"type": "object", "properties": {"result": {"type": "number"}}}
TIMEOUT = {"status": "failed", "error_type": "timeout", "timeout_seconds": 60.0}
ERROR = {"status": "failed", "error_type": "tool_error", "side_effects": False}
LOST = {"status": "failed", "error_type": "ToolConnectionError"}
CANT_CONNECT = "Cannot connect to MCP server 'calc': OSError"
DONE = {"status": "succeeded", "duration_ms": 40_000.0}
#: Calls of a tool with side effects that nobody approves one by one
ALONE = {"side_effects": True, "unattended": True}
ASKED = {"side_effects": True, "escalation_id": "e", "approved_by": "ada"}


def _definition(*others: Dict[str, Any], schema: Any = None, **node: Any) -> Dict[str, Any]:
    """A workflow with the tool node and another one, which has its output."""
    tool = {**_tool_node("book", schema), "output_mapping": {"consumed_by": []}, **node}
    end = _group([], node_id="end", output_mapping={"is_workflow_output": True, "consumed_by": []})
    workflow: Dict[str, Any] = _workflow(tool)
    workflow["workflow_id"] = "flow"
    workflow["nodes"] += [*others, end]
    return workflow


def _group(members: List[str], **node: Any) -> Dict[str, Any]:
    group = {"node_id": "all", "node_type": "group", "dependencies": [], "group_nodes": members}
    return {**group, **node}


class Tools(Recorder):
    def add(self, count: int, *calls: Dict[str, Any], **node: Any) -> None:
        """Runs whose tool node made these calls; without ``status``, the last one decides."""
        failed = bool(calls) and calls[-1]["status"] != "succeeded"
        node = {"status": "failed", "error_cause": "ValueError", **node} if failed else node
        for _ in range(count):
            record = {"node_id": "call", "node_type": "tool", "llm_attempts": None, **node}
            run_id = self.run(
                [record], status="failed" if record.get("status") == "failed" else "succeeded"
            )
            for number, call in enumerate(calls):
                self.status.store.insert(
                    self.status.tool_calls_collection,
                    {
                        "run_id": run_id,
                        "node_run_id": f"{run_id}-0",
                        "node_id": "call",
                        "server": "calc",
                        "tool": "book",
                        "called_at": f"2026-01-01T00:00:{number:02}+00:00",
                        **call,
                    },
                )

    def found(self, definition: Any = None, **options: Any) -> List[Dict[str, Any]]:
        definition = definition or _definition()
        found = recommendations(self.status, "flow", definition=definition, **options)
        return [r for r in found if r["kind"] == "tool"]


@pytest.fixture
def tools() -> Tools:
    return Tools()


def _choices(found: Dict[str, Any]) -> List[str]:
    action = found["action"]
    return [] if action is None else [o["label"] for o in action.get("options", [action])]


def _applied(definition: Dict[str, Any], found: Dict[str, Any], label: str) -> Dict[str, Any]:
    """The tool node with the option of this name, in a workflow that is still valid."""
    changed = copy.deepcopy(definition)
    action = found["action"]
    [option] = [o for o in action.get("options", [action]) if o["label"] == label]
    [change] = option["changes"]
    [node] = [n for n in changed["nodes"] if n["node_id"] == change["node_id"]]
    node[change["path"]] = change["value"]
    assert WorkflowValidator().validate(changed) == (True, [])
    return node  # type: ignore[no-any-return]


ASK, SKIP = "Ask a person when it fails", "Go on without the result"
RETRY, STOP = "Retry up to 2 times", "Don't retry, ask a person instead"


class TestFailures:
    def test_the_evidence_and_the_choice(self, tools: Tools) -> None:
        tools.add(12, ERROR, ERROR, ERROR)
        tools.add(3, ERROR, DONE)  # saved by a retry
        tools.add(25, DONE)
        [found] = tools.found()
        assert found["id"] == "tool:call:calc/book:tool_error"
        assert found["title"] == "calc/book often returns an error"
        assert found["detail"] == (
            "15 of 40 executions (37.5%) got an error from the tool. "
            "12 of them failed in the end, 3 went on, for example after a retry or with a fallback."
        )
        evidence = found["evidence"]
        assert (evidence["executions"], evidence["failed"]) == (15, 12)
        assert found["value"] == evidence["share"] == 0.375
        assert evidence["needs"] == "10 executions with the error and 20% of all"
        assert _choices(found) == [ASK, SKIP]  # it retries already
        node = _applied(_definition(), found, ASK)
        assert node["error_handling"] == {"strategy": "escalate", "wait_for_human": True}
        node = _applied(_definition(), found, SKIP)
        assert node["error_handling"] == {"strategy": "skip"}

    @pytest.mark.parametrize("errors, others, shown", [(9, 0, 0), (10, 40, 1), (10, 41, 0)])
    def test_the_thresholds_of_other_errors(
        self, tools: Tools, errors: int, others: int, shown: int
    ) -> None:
        tools.add(errors, ERROR)
        tools.add(others, DONE)
        assert len(tools.found()) == shown

    def test_the_thresholds_can_be_set(self, tools: Tools) -> None:
        tools.add(3, ERROR)
        tools.add(27, DONE)
        assert not tools.found()
        [found] = tools.found(min_executions=3, error_share=0.1)
        assert found["evidence"]["needs"] == "3 executions with the error and 10% of all"

    def test_errors_that_a_retry_deals_with_are_none(self, tools: Tools) -> None:
        tools.add(9, ERROR, ERROR, ERROR)
        tools.add(20, ERROR, DONE)
        assert not tools.found()

    def test_a_person_who_rejects_a_call_is_no_error(self, tools: Tools) -> None:
        denied = {"status": "denied", "error_type": "not_approved", **ASKED}
        tools.add(20, denied, rejected=True, error_cause="ToolNotApprovedError")
        assert not tools.found()

    def test_a_server_that_is_down(self, tools: Tools) -> None:
        down = {"error_cause": "ToolConnectionError", "error": CANT_CONNECT}
        tools.add(12, status="failed", **down)  # no call was made
        [found] = tools.found()
        assert found["title"] == "calc/book often can't be reached"
        assert _choices(found) == [ASK, SKIP]
        [found] = tools.found(_definition(error_handling={"strategy": "fail"}))
        assert _choices(found) == [ASK, SKIP]  # no retry: it isn't known what the tool does

    def test_a_server_that_a_retry_reached(self, tools: Tools) -> None:
        tools.add(12, {**DONE, "side_effects": True}, attempts=2)
        tools.add(11, status="failed", error_cause="ToolConnectionError", error=CANT_CONNECT)
        [found] = tools.found()
        assert (found["evidence"]["executions"], found["evidence"]["failed"]) == (23, 11)

    def test_the_attempts_of_a_fallback_node_are_its_own(self, tools: Tools) -> None:
        tools.add(12, {**DONE, **ALONE}, attempts=2)
        tools.add(1, {**LOST, **ALONE})
        assert len(tools.found()) == 1
        uses = {"strategy": "fallback", "fallback_node": "other"}
        assert not tools.found(_definition(_group([], node_id="other"), error_handling=uses))

    def test_another_tool_of_an_earlier_version_does_not_count(self, tools: Tools) -> None:
        tools.add(20, {**ERROR, "tool": "old"})
        other = "Cannot connect to MCP server 'gone': OSError"
        tools.add(20, status="failed", error_cause="ToolConnectionError", error=other)
        assert not tools.found()
        tools.add(12, ERROR)
        [found] = tools.found(error_share=0.3)
        assert "12 of 32 executions" in found["detail"]  # without the calls of the other tool

    def test_a_result_that_does_not_match(self, tools: Tools) -> None:
        tools.add(12, DONE, DONE, DONE, status="failed", error_cause="ValueError")
        tools.add(5, DONE)
        assert not tools.found()  # without a schema it's another error
        [found] = tools.found(_definition(schema=NUMBER))
        assert found["evidence"]["error"] == "invalid_output"
        assert found["evidence"]["executions"] == 12


class TestWhatHappensNow:
    """The suggestion depends on what the workflow does about a failure already."""

    @pytest.mark.parametrize(
        "handling",
        [
            {"strategy": "skip"},
            {"strategy": "fallback", "fallback_node": "other"},
            {"strategy": "escalate", "wait_for_human": True},
        ],
    )
    def test_nothing_if_the_failure_is_dealt_with(self, tools: Tools, handling: Any) -> None:
        tools.add(20, ERROR)
        other = _group([], node_id="other")
        assert not tools.found(_definition(other, error_handling=handling))
        by_default = {**_definition(other), "global_config": {"default_error_handling": handling}}
        assert not tools.found(by_default)

    @pytest.mark.parametrize(
        "handling, retried",
        [
            ({"strategy": "fail", "max_retries": 4}, {"strategy": "retry", "max_retries": 2}),
            (
                {"strategy": "escalate", "max_retries": 0, "escalation_handler": "tell"},
                {"strategy": "escalate", "max_retries": 2, "escalation_handler": "tell"},
            ),
        ],
    )
    def test_a_retry_if_there_is_none(self, tools: Tools, handling: Any, retried: Any) -> None:
        tools.add(20, ERROR)
        definition = _definition(error_handling=handling)
        [found] = tools.found(definition)
        assert _choices(found) == [RETRY, ASK, SKIP]
        assert _applied(definition, found, RETRY)["error_handling"] == retried
        # The others don't add retries, and keep who is told
        kept = {k: v for k, v in handling.items() if k == "escalation_handler"}
        asked = {"strategy": "escalate", "wait_for_human": True, "max_retries": 0, **kept}
        assert _applied(definition, found, ASK)["error_handling"] == asked
        skipped = {**kept, "strategy": "skip", "max_retries": 0}
        assert _applied(definition, found, SKIP)["error_handling"] == skipped

    def test_a_node_around_it_retries_too(self, tools: Tools) -> None:
        tools.add(20, ERROR)
        definition = _definition(_group(["call"]), error_handling={"strategy": "fail"})
        assert _choices(tools.found(definition)[0]) == [ASK, SKIP]

    @pytest.mark.parametrize(
        "source, needed",
        [
            ({}, True),
            ({"default": None}, True),
            ({"default": 0}, False),
            ({"optional": True}, False),
        ],
    )
    def test_not_without_a_result_that_others_need(
        self, tools: Tools, source: Any, needed: bool
    ) -> None:
        tools.add(20, ERROR)
        reader = _tool_node("add")
        mapping = {"a": {"from": "call.output.result", **source}, "b": {"value": 1}}
        reader.update(node_id="sum", dependencies=["call"], input_mapping=mapping)
        [found] = tools.found(_definition(reader))
        assert _choices(found) == ([ASK] if needed else [ASK, SKIP])
        assert ("can't go on without the result: sum reads it" in found["detail"]) is needed

    def test_nor_without_one_that_a_node_around_it_returns(self, tools: Tools) -> None:
        tools.add(20, ERROR)
        reader = _tool_node("add")
        mapping = {"a": {"from": "all.output.results"}, "b": {"value": 1}}
        reader.update(node_id="sum", dependencies=["all"], input_mapping=mapping)
        inner = _group(["call"], node_id="inner")
        for groups in ([_group(["call"])], [_group(["inner"]), inner]):
            [found] = tools.found(_definition(*groups, reader))
            assert _choices(found) == [ASK]

    def test_nor_without_the_output_of_the_workflow(self, tools: Tools) -> None:
        tools.add(20, ERROR)
        definition = _definition(output_mapping={"is_workflow_output": True, "consumed_by": []})
        [found] = tools.found(definition)
        assert _choices(found) == [ASK] and "it is the workflow's output" in found["detail"]
        for node in definition["nodes"]:  # now it is only the last step
            node["output_mapping"] = {"consumed_by": []}
        [found] = tools.found(definition)
        assert (
            _choices(found) == [ASK, SKIP] and "the workflow's output lacks it" in found["detail"]
        )

    def test_a_node_around_it_deals_with_the_failure(self, tools: Tools) -> None:
        tools.add(20, ERROR)
        group = _group(["call"], error_handling={"strategy": "skip"})
        assert not tools.found(_definition(group))
        assert not tools.found(_definition(orchestration_hints={"can_fail_gracefully": True}))

    def test_a_retry_of_a_node_around_it_can_succeed(self, tools: Tools) -> None:
        tools.add(9, ERROR)
        tools.add(11, ERROR)
        store = tools.status.store
        for record in store.find(tools.status.nodes_collection, {})[-11:]:
            again = {k: v for k, v in record.items() if k not in ("doc_id", "_id")}
            again |= {"node_run_id": record["node_run_id"] + "x", "status": "succeeded"}
            again["started_at"] = record["started_at"] + "x"
            store.insert(tools.status.nodes_collection, again)
        definition = _definition(_group(["call"]), error_handling={"strategy": "fail"})
        assert not tools.found(definition)  # 20 errors, but only 9 in the end

    def test_a_fallback_runs_once(self, tools: Tools) -> None:
        """The retries of the node that it stands in for aren't its own."""
        tools.add(12, {**LOST, **ALONE})
        main = _tool_node("add")
        main.update(
            node_id="main", error_handling={"strategy": "fallback", "fallback_node": "call"}
        )
        definition = _definition(main, error_handling={"strategy": "fail"})
        assert _choices(tools.found(definition)[0]) == [ASK]
        inside = _definition(main, _group(["main"]), error_handling={"strategy": "fail"})
        assert _choices(tools.found(inside)[0]) == [STOP]  # but the group's retries run both


class TestSideEffects:
    """A call that changes something may have gone through although it failed."""

    @pytest.mark.parametrize("error", [TIMEOUT, LOST])
    def test_no_blind_retry(self, tools: Tools, error: Any) -> None:
        tools.add(4, {**error, **ALONE}, {**error, **ALONE})
        tools.add(8, {**error, **ALONE}, {**DONE, **ALONE})  # maybe done twice
        [found] = tools.found()
        assert _choices(found) == [STOP]
        assert "a retry can then do it twice" in found["detail"]
        node = _applied(_definition(), found, STOP)
        assert node["error_handling"] == {
            "strategy": "escalate",
            "wait_for_human": True,
            "max_retries": 0,
        }
        for around in ([], [_group(["call"])]):  # a person decided: a node around it won't retry
            after = tools.found(_definition(*around, error_handling=node["error_handling"]))
            assert len(after) == (error is TIMEOUT)  # the limit is still a hint
            assert not any(r["action"] for r in after)

    def test_also_if_a_failure_is_dealt_with_after_the_retries(self, tools: Tools) -> None:
        tools.add(12, {**LOST, **ALONE})
        asks = {"strategy": "escalate", "wait_for_human": True, "escalation": {"title": "Look"}}
        [found] = tools.found(_definition(error_handling=asks))
        node = _applied(_definition(), found, STOP)
        assert node["error_handling"] == {**asks, "max_retries": 0}

    def test_a_fallback_node_stays_one(self, tools: Tools) -> None:
        """Without a reference to it, it would run in every run."""
        tools.add(12, {**LOST, **ALONE})
        other = _group([], node_id="other")
        uses = {"strategy": "fallback", "fallback_node": "other"}
        definition = _definition(other, error_handling=uses)
        [found] = tools.found(definition)
        assert _choices(found) == ["Don't retry"]  # the author has decided what follows
        node = _applied(definition, found, "Don't retry")
        assert node["error_handling"] == {**uses, "max_retries": 0}
        unused = {"strategy": "fail", "fallback_node": "other"}
        definition = _definition(other, error_handling=unused)
        [found] = tools.found(definition)
        assert _applied(definition, found, ASK)["error_handling"]["fallback_node"] == "other"
        # That of the workflow's default is not made one of this node's own
        definition = _definition({**other, "error_handling": {"strategy": "fail"}})
        definition["global_config"] = {"default_error_handling": uses}
        [found] = tools.found(definition)
        assert _applied(definition, found, "Don't retry")["error_handling"] == {"max_retries": 0}

    @pytest.mark.parametrize(
        "actions, left",
        [(None, {"timeout_seconds": 9, "on_timeout": "fail"}), (["retry", "skip"], {})],
    )
    def test_no_retry_because_nobody_answered(self, tools: Tools, actions: Any, left: Any) -> None:
        tools.add(12, {**LOST, **ALONE})
        escalation = {"title": "Look", **({"actions": actions} if actions else {})}
        waits = {**escalation, "timeout_seconds": 9, "on_timeout": "retry"}
        asks = {"strategy": "escalate", "wait_for_human": True, "max_retries": 0}
        definition = _definition(error_handling={**asks, "escalation": waits})
        [found] = tools.found(definition)
        node = _applied(definition, found, STOP)
        assert node["error_handling"] == {**asks, "escalation": {**escalation, **left}}
        assert not tools.found({**definition, "nodes": [node]})

    def test_the_default_of_the_workflow_does_not_ask_here(self, tools: Tools) -> None:
        tools.add(12, {**LOST, **ALONE})
        definition = _definition(error_handling={"strategy": "skip"})
        escalation = {"timeout_seconds": 9, "on_timeout": "retry"}
        default = {"strategy": "escalate", "wait_for_human": True, "escalation": escalation}
        definition["global_config"] = {"default_error_handling": default}
        [found] = tools.found(definition)
        node = _applied(definition, found, "Don't retry")
        assert node["error_handling"] == {"strategy": "skip", "max_retries": 0}

    def test_a_branch_does_not_let_a_failure_pass(self, tools: Tools) -> None:
        """Unlike a group: the retries of the conditional call the tool again."""
        tools.add(12, {**LOST, **ALONE})
        alone = {"strategy": "fail"}
        hints = {"can_fail_gracefully": True}
        config = {"condition": "workflow_input.x > 1", "if_true": "call"}
        branch = {"node_id": "all", "node_type": "conditional", "dependencies": []}
        branch["conditional_config"] = config
        definition = _definition(branch, error_handling=alone, orchestration_hints=hints)
        assert _choices(tools.found(definition)[0]) == [STOP]
        group = _definition(_group(["call"]), error_handling=alone, orchestration_hints=hints)
        assert not tools.found(group)

    @pytest.mark.parametrize("order", [1, -1])
    def test_all_nodes_that_run_it_count(self, tools: Tools, order: int) -> None:
        tools.add(12, {**LOST, **ALONE})
        skips = _group(["call"], node_id="skips", error_handling={"strategy": "skip"})
        groups = [skips, _group(["call"])][::order]
        [found] = tools.found(_definition(*groups, error_handling={"strategy": "fail"}))
        assert _choices(found) == [STOP]
        groups[groups.index(skips) - 1]["error_handling"] = {"strategy": "fail"}
        skips["error_handling"]["max_retries"] = 0
        [found] = tools.found(_definition(*groups, error_handling={"strategy": "fail"}))
        assert _choices(found) == [ASK]  # one of them doesn't deal with it

    def test_unknown_side_effects_are_no_reason_to_retry(self, tools: Tools) -> None:
        unknown = {k: v for k, v in ERROR.items() if k != "side_effects"}
        tools.add(12, unknown)
        never = _definition(error_handling={"strategy": "fail"})
        assert _choices(tools.found(never)[0]) == [ASK, SKIP]
        tools.add(12, LOST)
        assert "It isn't known whether the tool changes something" in tools.found()[0]["detail"]

    def test_also_if_a_node_around_it_retries(self, tools: Tools) -> None:
        tools.add(12, {**LOST, **ALONE})
        alone = _definition(error_handling={"strategy": "fail"})
        assert _choices(tools.found(alone)[0]) == [ASK]
        around = _definition(_group(["call"]), error_handling={"strategy": "fail"})
        assert _choices(tools.found(around)[0]) == [STOP]
        never = _group(["call"], error_handling={"strategy": "fail"})
        assert _choices(tools.found(_definition(never, **alone["nodes"][0]))[0]) == [ASK]

    def test_a_handler_in_code_approves_without_a_person(self, tools: Tools) -> None:
        tools.add(12, {**LOST, "side_effects": True})
        assert _choices(tools.found()[0]) == [STOP]

    def test_a_person_who_approves_each_call_is_asked_before_a_retry(self, tools: Tools) -> None:
        tools.add(12, {**LOST, **ASKED}, {**LOST, **ASKED})
        [found] = tools.found()
        assert _choices(found) == [ASK]  # not without the result: it may be done

    def test_an_error_of_the_tool_is_an_answer(self, tools: Tools) -> None:
        tools.add(12, {**ERROR, **ALONE})
        assert _choices(tools.found()[0]) == [ASK, SKIP]
        never = _definition(error_handling={"strategy": "fail"})
        assert _choices(tools.found(never)[0]) == [ASK, SKIP]  # but no retry

    @pytest.mark.parametrize(
        "ended",
        [
            {},
            {"status": "skipped"},
            {"status": "failed", "rejected": True, "error_cause": "TimeoutError"},
        ],
    )
    def test_a_late_result_that_a_person_replaced(self, tools: Tools, ended: Any) -> None:
        """After the change, more time is still suggested."""
        tools.add(12, {**DONE, **ALONE}, escalation_id="e", **ended)
        asks = {"strategy": "escalate", "wait_for_human": True, "max_retries": 0}
        [found] = tools.found(_definition(timeout={"value": 30}, error_handling=asks))
        assert _choices(found) == ["Allow 60 seconds for the step"]

    def test_a_late_result_before_a_retry_that_a_person_rejected(self, tools: Tools) -> None:
        """The person didn't know that the first call went through."""
        denied = {**ALONE, "status": "denied", "error_type": "not_approved"}
        tools.add(12, {**DONE, **ALONE}, denied, rejected=True, error_cause="ToolNotApprovedError")
        [found] = tools.found(_definition(timeout={"value": 30}))
        assert found["evidence"]["error"] == "step_timeout"


class TestTimeLimits:
    def test_the_limit_of_the_server_is_a_hint(self, tools: Tools) -> None:
        tools.add(12, TIMEOUT, DONE)
        [found] = tools.found()
        assert found["action"] is None
        assert found["title"] == "calc/book often times out"
        assert "The limit of 60 seconds is set for all calls to calc" in found["detail"]
        assert "95% took at most 40 seconds: a longer one may help" in found["detail"]
        assert found["evidence"]["limit_seconds"] == 60
        assert found["evidence"]["p95_seconds"] == 40

    def test_a_longer_limit_does_not_always_help(self, tools: Tools) -> None:
        tools.add(12, TIMEOUT)
        [found] = tools.found()
        assert "No call succeeded" in found["detail"] and _choices(found) == [ASK, SKIP]
        tools.add(12, {**DONE, "duration_ms": 1500.0})
        assert (
            "at most 1.5 seconds, so a longer one would hardly help" in tools.found()[0]["detail"]
        )

    @pytest.mark.parametrize(
        "limit, most, raised",
        [
            ({"value": 30}, None, 60),
            ({"value": 0.5, "unit": "minutes"}, None, 60),
            ({"value": 30}, 45, 45),  # the workflow's limit for each step applies too
            ({"value": 30}, 30, None),
        ],
    )
    def test_the_limit_of_the_step_can_be_raised(
        self, tools: Tools, limit: Any, most: Optional[int], raised: Optional[int]
    ) -> None:
        tools.add(12, DONE, DONE, status="failed", error_cause="TimeoutError")
        tools.add(5, {**DONE, "duration_ms": 1000.0})
        definition = _definition(timeout=limit)
        if most:
            words = {"domain": "any", "tone": "any", "audience": "any", "token_budget": 1000}
            constraints = {"max_node_execution_time_seconds": most, "other_constraints": []}
            definition["inherited_constraints"] = {**words, **constraints}
        [found] = tools.found(definition)
        assert found["evidence"]["error"] == "step_timeout"
        label = f"Allow {raised} seconds for the step"
        assert _choices(found) == ([label] if raised else []) + [ASK, SKIP]
        assert ("allows each step 30 seconds" in found["detail"]) is not bool(raised)
        if raised:
            node = _applied(definition, found, label)
            assert node["timeout"] == {"value": raised, "unit": "seconds"}
            assert not tools.found({**definition, "nodes": [node]})  # these calls fit now

    def test_the_limit_of_the_workflow_alone(self, tools: Tools) -> None:
        late = {**DONE, "side_effects": False}
        tools.add(12, late, late, status="failed", error_cause="TimeoutError")
        definition = _definition(schema=NUMBER)
        definition["inherited_constraints"] = {"max_node_execution_time_seconds": 30}
        [found] = tools.found(definition)
        assert found["evidence"]["error"] == "step_timeout"
        assert _choices(found) == [ASK, SKIP]

    def test_a_limit_that_is_not_known_to_be_too_short(self, tools: Tools) -> None:
        tools.add(12, {**DONE, **ASKED}, status="failed", error_cause="TimeoutError")
        [found] = tools.found(_definition(timeout={"value": 30}))
        assert "The step's own limit is 30 seconds" in found["detail"]  # not the workflow's
        assert _choices(found) == [ASK]

    def test_a_step_that_was_slow_before_its_calls(self, tools: Tools) -> None:
        quick = {**DONE, "duration_ms": 500.0}
        tools.add(12, quick, quick, status="failed", error_cause="TimeoutError")
        assert not tools.found(_definition(schema=NUMBER, timeout={"value": 1}))

    def test_a_late_result_with_side_effects(self, tools: Tools) -> None:
        """The call went through, and the retry does it again."""
        tools.add(
            12, {**DONE, **ALONE}, {**DONE, **ALONE}, status="failed", error_cause="TimeoutError"
        )
        [found] = tools.found(_definition(timeout={"value": 30}))
        assert _choices(found) == ["Allow 60 seconds for the step", STOP]


class TestOthers:
    def test_a_broken_node_does_not_hide_the_others(self, tools: Tools) -> None:
        tools.add(12, ERROR)
        tools.add(12, node_id="broken")
        broken = {**_tool_node("x"), "node_id": "broken", "timeout": {"value": 1, "unit": "moons"}}
        definition = _definition()
        definition["nodes"].insert(0, broken)
        assert [r["node_id"] for r in tools.found(definition)] == ["call"]

    def test_applied_it_is_hidden_until_new_runs_speak_for_it(self, tools: Tools) -> None:
        tools.add(12, ERROR)
        options = {"definition": _definition()}
        item = refresh_recommendations(tools.status, "flow", **options)
        assert item is not None and [r.kind for r in item.recommendations] == ["tool"]
        accept_recommendation(tools.status, "flow", item.recommendations[0].id, "ada")
        [decision] = decisions(tools.status.store, "flow")
        assert (decision.kind, decision.source, decision.accepted) == ("tool", "rules", True)
        item = refresh_recommendations(tools.status, "flow", **options)
        assert item is None or not item.recommendations


# ------------------------------------------------------------------ real calls


def _server(calls: List[str], **hints: bool) -> MCPServer:
    server = MCPServer("slow")

    @server.tool(annotations=ToolAnnotations(**hints) if hints else None)  # type: ignore[arg-type]
    async def book(seconds: float) -> str:
        """Answer after some seconds."""
        calls.append("book")
        await asyncio.sleep(seconds)
        return "booked"

    return server


def test_a_suggested_change_runs_nothing_more() -> None:
    """In real runs: neither the fallback node nor the tool again, also if nobody answers."""
    calls: List[str] = []
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        default_model="gpt-4",
        llm_client=ScriptedLLM().client,
        mcp_servers={
            "calc": {"server": _server(calls), "side_effects": True, "timeout_seconds": 0.05}
        },
        unattended_tools=["calc/book"],
        status_logger=status,
        escalations=EscalationStore(status.store),
    )
    asks = {"strategy": "escalate", "wait_for_human": True, "max_retries": 0}
    again = {**asks, "escalation": {"timeout_seconds": 0.01, "on_timeout": "retry"}}
    fallback = {"strategy": "fallback", "fallback_node": "other"}
    tools = Tools()
    tools.add(12, {**TIMEOUT, **ALONE})
    for handling, seconds, called, ran in [
        (fallback, 5, 1, ["call", "other", "end"]),
        (fallback, 0, 1, ["call", "end"]),
        (again, 5, 1, ["call"]),
    ]:
        definition = _definition(
            _group([], node_id="other"),
            input_mapping={"seconds": {"from": "workflow_input.seconds"}},
            error_handling=handling,
        )
        if handling is again:
            definition["nodes"].pop(1)
        [found] = tools.found(definition)
        action = found["action"]
        definition["nodes"][0] = _applied(definition, found, action["label"])
        calls.clear()
        result = engine.execute(definition, {"seconds": seconds})
        assert len(calls) == called
        records = plain(status.get_node_runs(result.metadata["run_id"]))
        assert sorted(r["node_id"] for r in records) == sorted(ran)


@pytest.mark.parametrize(
    "declared, hints, recorded",
    [
        (True, {"readOnlyHint": True}, True),
        (False, {}, False),
        (None, {"readOnlyHint": True}, False),
        (None, {"destructiveHint": False}, None),  # it may still create something
        (None, {}, None),
    ],
)
def test_a_call_says_whether_it_changes_something(declared: Any, hints: Any, recorded: Any) -> None:
    says = {} if declared is None else {"side_effects": declared}
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        default_model="gpt-4",
        llm_client=ScriptedLLM().client,
        mcp_servers={"calc": {"server": _server([], **hints), **says}},
        unattended_tools=["calc/book"],
        status_logger=status,
    )
    definition = _definition(input_mapping={"seconds": {"value": 0}})
    result = engine.execute(definition, {})
    [call] = plain(status.get_tool_calls(result.metadata["run_id"]))
    assert call["status"] == "succeeded" and call.get("side_effects") is recorded


def test_timeouts_of_real_runs_are_told_from_other_errors() -> None:
    """Also the suggestion's change works: a person decides after one call, not three."""
    calls: List[str] = []
    status = WorkflowStatusLogger()
    engine = WorkflowEngine(
        default_model="gpt-4",
        llm_client=ScriptedLLM().client,
        mcp_servers={
            "calc": {"server": _server(calls), "side_effects": True, "timeout_seconds": 0.05}
        },
        unattended_tools=["calc/book"],
        status_logger=status,
        escalations=EscalationStore(status.store),
    )
    definition = _definition(input_mapping={"seconds": {"from": "workflow_input.seconds"}})
    results = [engine.execute(definition, {"seconds": s}) for s in (5, 5, 0)]
    assert [r.success for r in results] == [False, False, True]
    assert len(calls) == 7
    [first, *_] = plain(status.get_tool_calls(results[0].metadata["run_id"]))
    assert (first["error_type"], first["timeout_seconds"]) == ("timeout", 0.05)
    assert first["side_effects"] and first["unattended"]
    found = [
        r
        for r in recommendations(status, "flow", definition=definition, min_executions=2)
        if r["kind"] == "tool"
    ]
    assert [_choices(r) for r in found] == [[STOP]]
    changed = {**definition, "nodes": [_applied(definition, found[0], STOP)]}
    changed["nodes"][0]["error_handling"]["escalation"] = {
        "timeout_seconds": 0.01,
        "on_timeout": "skip",
    }
    assert engine.execute(changed, {"seconds": 5}).success
    assert len(calls) == 8

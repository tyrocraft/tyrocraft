"""Tests for the improvement workflows: targets, evidence, and a review over the Studio's MCP server."""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator, List, Optional

import pytest

from agent_framework.application import analytics as analytics_uc
from agent_framework.application import improvement as uc
from agent_framework.application import lessons as lessons_uc
from agent_framework.application.context import AppContext
from agent_framework.application.errors import BadRequest, Invalid, NotFound
from agent_framework.core import NodeMemory, WorkflowValidator, nosql_engine, open_store
from agent_framework.tests.test_analytics import Recorder, _task
from agent_framework.tests.test_mcp_tools import ScriptedLLM, _answer, _workflow
from agent_framework.tests.test_mcp_tools import _task as _node

MISSING = "At 'root': 'answer' is a required property (schema path: required)"
SECRET = "At 'answer': 'SECRET' is not one of ['yes', 'no'] (schema path: properties.answer.enum)"
BROKEN = {"llm_attempts": 2, "correction_errors": [MISSING]}


class Project:
    """A store and a workflows folder with recorded runs."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.store_path = root / "store.sqlite"
        self.runs = 0
        with open_store(str(self.store_path)):
            pass

    def workflow(
        self,
        workflow_id: str,
        version: str = "1.0.0",
        component: Optional[Dict[str, Any]] = None,
        **memory: Any,
    ) -> None:
        node = _node("a", [], **(component or {}))
        definition = {**_workflow(node), "workflow_id": workflow_id, "version": version}
        definition["global_config"] = {"memory": memory}
        (self.root / f"{workflow_id}_{version}.json").write_text(json.dumps(definition))

    def ran(self, workflow_id: str, count: int, fingerprint: str = "", **node: Any) -> str:
        """Record ``count`` runs with memory, each started after everything so far; the node
        is the workflow's own unless another has its ``fingerprint``."""
        with open_store(str(self.store_path)) as store:
            recorder = Recorder(store)
            for _ in range(count):
                recorder.runs = self.runs = self.runs + 1
                run_id = recorder.run([_task(**node)], workflow_id=workflow_id)
                memory = NodeMemory(store=store)
                memory.record(workflow_id, "a", fingerprint or workflow_id, [], run_id=run_id)
        return run_id


@pytest.fixture
def project(tmp_path: Path) -> Project:
    return Project(tmp_path)


@pytest.fixture
def ctx(project: Project) -> Iterator[AppContext]:
    ctx = AppContext.from_settings(project.store_path, project.root)
    yield ctx
    ctx.close()


def _targets(ctx: AppContext, scope: str = "workflows") -> List[str]:
    return [t.target_id for t in uc.list_improvement_targets(ctx, scope).targets]


class TestTargets:
    def test_the_weakest_first_and_nothing_without_a_reason(
        self, project: Project, ctx: AppContext
    ) -> None:
        for workflow_id, good, bad in (("fine", 9, 2), ("weak", 5, 5), ("weaker", 1, 9)):
            project.workflow(workflow_id)
            project.ran(workflow_id, good)
            project.ran(workflow_id, bad, **BROKEN)
        listed = uc.list_improvement_targets(ctx, limit=1)
        assert (listed.total, listed.targets[0].target_id) == (2, "workflow:weaker")
        assert listed.targets[0].first_pass_rate == 0.1
        assert _targets(ctx) == ["workflow:weaker", "workflow:weak"]

    @pytest.mark.parametrize("memory", [{"improve": False}, {"enabled": False}])
    def test_opting_out(self, project: Project, ctx: AppContext, memory: Dict[str, Any]) -> None:
        project.workflow("flow", **memory)
        project.ran("flow", 5, **BROKEN)
        assert _targets(ctx) == []
        with pytest.raises(NotFound):
            uc.improvement_evidence(ctx, "workflow:flow")

    def test_the_version_that_ran_last_decides(self, project: Project, ctx: AppContext) -> None:
        project.workflow("flow", "0.9.0", improve=False)
        project.ran("flow", 5, **BROKEN)  # as version 1.0.0, which no file has
        assert _targets(ctx) == []
        project.workflow("flow")
        assert _targets(ctx) == ["workflow:flow"]

    def test_errors_of_an_earlier_prompt_do_not_count(
        self, project: Project, ctx: AppContext
    ) -> None:
        project.workflow("flow")
        project.ran("flow", 5, system_prompt_hash="old", **BROKEN)
        project.ran("flow", 1, system_prompt_hash="new")
        assert _targets(ctx) == []

    def test_due_again_only_with_something_new(self, project: Project, ctx: AppContext) -> None:
        project.workflow("flow")
        run_id = project.ran("flow", 1)
        assert _targets(ctx) == []
        lesson = lessons_uc.propose_lesson(ctx, run_id, "a", "Be brief", "ana")
        assert _targets(ctx) == ["workflow:flow"]
        review = uc.record_improvement_review(ctx, "workflow:flow", " Nothing  to do ")
        assert review.summary == "Nothing to do"
        assert _targets(ctx) == []
        lessons_uc.review_lesson(ctx, lesson.lesson_id, "approve", "ana")
        assert _targets(ctx) == []  # one lesson in use has nothing to be merged with
        with ctx.run_store().transaction():
            NodeMemory(store=ctx.run_store()).record("flow", "a", "flow", ["Shorter"], run_id="r")
        assert _targets(ctx) == ["workflow:flow"]

    def test_a_lesson_with_an_open_suggestion_waits(
        self, project: Project, ctx: AppContext
    ) -> None:
        project.workflow("flow")
        run_id = project.ran("flow", 1)
        lesson = lessons_uc.propose_lesson(ctx, run_id, "a", "Be brief", "ana")
        lessons_uc.suggest_lesson_change(ctx, lesson.lesson_id, "approve", "Good", "mcp")
        assert _targets(ctx) == []

    def test_reviews_of_unknown_targets_or_without_words(self, ctx: AppContext) -> None:
        with pytest.raises(NotFound, match="No improvement target 'workflow:x'"):
            uc.record_improvement_review(ctx, "workflow:x", "Done")
        with pytest.raises(Invalid, match="A summary has"):
            uc.record_improvement_review(ctx, "workflow:x", " ")


class TestLoaded:
    """However long the history is, only what can matter is loaded."""

    @pytest.fixture
    def loaded(self, monkeypatch: pytest.MonkeyPatch) -> Dict[str, List[str]]:
        """The workflow IDs of the runs and node executions loaded from now on."""
        found: Dict[str, List[str]] = {"runs": [], "nodes": []}

        def loads(text: str) -> Any:
            document = json.JSONDecoder().decode(text)
            if isinstance(document, dict) and "started_at" in document:
                kind = "nodes" if "node_run_id" in document else "runs"
                found[kind].append(document["workflow_id"])
            return document

        monkeypatch.setattr(nosql_engine, "json", SimpleNamespace(loads=loads, dumps=json.dumps))
        return found

    def test_the_latest_run_and_no_executions_without_news(
        self, project: Project, ctx: AppContext, loaded: Dict[str, List[str]]
    ) -> None:
        for workflow_id in ("reviewed", "broken"):
            project.workflow(workflow_id)
            project.ran(workflow_id, 5, **BROKEN)
        project.workflow("out", improve=False)
        project.ran("out", 5, **BROKEN)
        project.ran("unlisted", 5, **BROKEN)
        with ctx.run_store().transaction():
            ctx.run_store().insert(
                "improvement_reviews",
                {"target_id": "workflow:reviewed", "reviewed_at": "2026-01-01T00:05:30+00:00"},
            )
        for found in loaded.values():
            found.clear()

        assert _targets(ctx) == ["workflow:broken"]

        # Its latest run for the version of each, then the runs of the one with errors
        assert sorted(loaded["runs"]) == ["broken"] * 6 + ["reviewed"]
        assert loaded["nodes"] == ["broken"] * 5

    def test_a_dry_run_is_not_the_latest_run(self, project: Project, ctx: AppContext) -> None:
        project.workflow("flow")
        project.ran("flow", 5, **BROKEN)
        with open_store(str(project.store_path)) as store:
            recorder = Recorder(store)
            recorder.runs = 99
            recorder.run([], workflow_id="flow", version="2.0.0", tags=["dry-run"])
        assert _targets(ctx) == ["workflow:flow"]

    def test_errors_the_memory_did_not_count(self, project: Project, ctx: AppContext) -> None:
        """An invalid answer, then a failed request: ``last_run_at`` stays as it was."""
        project.workflow("flow")
        project.ran("flow", 1)
        with open_store(str(project.store_path)) as store:
            recorder = Recorder(store)
            recorder.runs = 10
            for _ in range(3):
                recorder.run([_task(status="failed", **BROKEN)], "failed", workflow_id="flow")
        assert _targets(ctx) == ["workflow:flow"]


class TestSharedNodes:
    def test_are_reviewed_once_and_not_with_their_workflows(
        self, project: Project, ctx: AppContext
    ) -> None:
        for workflow_id, fingerprint in (("one", "f"), ("two", "f"), ("own", "g")):
            project.workflow(workflow_id)
            project.ran(workflow_id, 5, fingerprint, **BROKEN)
        assert _targets(ctx) == ["workflow:own"]
        [target] = uc.list_improvement_targets(ctx, "nodes").targets
        assert target.target_id == "node:f"
        assert [n.workflow_id for n in target.nodes] == ["one", "two"]
        uc.record_improvement_review(ctx, "node:f", "Done")
        assert _targets(ctx, "nodes") == []
        with pytest.raises(BadRequest, match="workflows or nodes"):
            uc.list_improvement_targets(ctx, "prompts")

    def test_the_evidence_has_one_prompt_and_every_use(
        self, project: Project, ctx: AppContext
    ) -> None:
        for workflow_id, node in (("fine", {}), ("weak", BROKEN)):
            project.workflow(workflow_id)
            project.ran(workflow_id, 5, "f", **node)
        [asked] = uc.improvement_evidence(ctx, "node:f").nodes
        assert "You are the a step." in asked["system_prompt"]
        assert [use["workflow_id"] for use in asked["uses"]] == ["weak", "fine"]

    def test_are_no_longer_shared_once_only_one_takes_part_or_a_prompt_changes(
        self, project: Project, ctx: AppContext
    ) -> None:
        for workflow_id in ("one", "two"):
            project.workflow(workflow_id)
            project.ran(workflow_id, 5, "f", **BROKEN)
        assert _targets(ctx) == []
        project.ran("two", 5, "changed", **BROKEN)
        assert _targets(ctx) == ["workflow:one", "workflow:two"]
        assert _targets(ctx, "nodes") == []
        project.ran("two", 5, "f", **BROKEN)
        project.workflow("two", improve=False)
        assert _targets(ctx) == ["workflow:one"]


class TestSamePrompt:
    EXTRA = {"type": "object", "properties": {"note": {"type": "string"}}}

    @classmethod
    def _component(cls, file_path: str = "") -> Dict[str, Any]:
        component: Dict[str, Any] = {
            "output_schema": {"source_type": "inline", "inline": cls.EXTRA}
        }
        if file_path:
            component["system_prompt"] = {"source_type": "file", "file_path": file_path}
        return component

    def test_with_another_schema_is_related(self, project: Project, ctx: AppContext) -> None:
        project.workflow("flow")
        run_id = project.ran("flow", 5, **BROKEN)
        project.workflow("extra", component=self._component())
        extra_run = project.ran("extra", 1)
        other = {"system_prompt": {"source_type": "inline", "inline": "Another"}}
        project.workflow("other", component=other)
        project.ran("other", 1)
        lessons_uc.propose_lesson(ctx, extra_run, "a", "Be brief", "ana")

        [asked] = uc.improvement_evidence(ctx, "workflow:flow").nodes
        assert [use["run_id"] for use in asked["uses"]] == [run_id]
        [related] = asked["related"]
        assert related["output_schema"] == self.EXTRA
        [use] = related["uses"]
        assert (use["workflow_id"], use["run_id"]) == ("extra", extra_run)
        assert [m["text"] for m in use["lessons"]] == ["Be brief"]
        # Still reviewed on their own
        assert set(_targets(ctx)) == {"workflow:flow", "workflow:extra"}

    def test_a_broken_reference_matters_only_in_the_target(
        self, project: Project, ctx: AppContext
    ) -> None:
        project.workflow("flow")
        project.ran("flow", 5, **BROKEN)
        project.workflow("broken", component=self._component("missing/system.md"))
        project.ran("broken", 5, **BROKEN)
        [asked] = uc.improvement_evidence(ctx, "workflow:flow").nodes
        assert asked["related"] == []
        with pytest.raises(Invalid):
            uc.improvement_evidence(ctx, "workflow:broken")


def test_evidence_has_what_is_known_but_no_data_of_runs(project: Project, ctx: AppContext) -> None:
    project.workflow("flow")
    project.ran("flow", 4, memory={"group": "lessons"}, **BROKEN)
    project.ran("flow", 1, memory={"group": "control"})
    run_id = project.ran("flow", 1, status="failed", validation_errors=[SECRET])
    kept = lessons_uc.propose_lesson(ctx, run_id, "a", "Be brief", "mcp:improvement")
    declined = lessons_uc.propose_lesson(ctx, run_id, "a", "Shout", "ana")
    lessons_uc.review_lesson(ctx, declined.lesson_id, "reject", "ben")
    analytics_uc.propose_recommendation(ctx, "flow", "a", "schema", "Allow null", "Why", "mcp")

    [asked] = uc.improvement_evidence(ctx, "workflow:flow").nodes
    assert "You are the a step." in asked["system_prompt"]
    assert asked["output_schema"]["required"] == ["answer"]
    [use] = asked["uses"]
    assert (use["workflow_id"], use["node_id"], use["run_id"]) == ("flow", "a", run_id)
    assert (use["executions"], use["with_lessons"]["executions"]) == (6, 4)
    assert use["without_lessons"] == {
        "executions": 1,
        "first_pass_rate": 1.0,
        "failure_rate": 0.0,
    }
    assert {(e["field"], e["rule"]) for e in use["errors"] if e["source"] != "failure"} == {
        ("answer", "required"),
        ("answer", "enum"),
    }
    [lesson] = use["lessons"]
    assert (lesson["lesson_id"], lesson["proposed_by"]) == (kept.lesson_id, "mcp:improvement")
    assert use["recommendations"] == [
        {"kind": "schema", "title": "Change the output schema of a", "waits": True}
    ]
    [decision] = use["decisions"]
    assert (decision["suggested"], decision["accepted"]) == ("Shout", False)
    assert "SECRET" not in json.dumps(asked)


@pytest.mark.parametrize(
    "file", ["improve_target.json", "improve_workflows.json", "improve_nodes.json"]
)
def test_the_prebuilt_workflows_are_valid_and_never_improve_themselves(file: str) -> None:
    path = Path(uc.__file__).parent.parent / "workflows" / file
    definition = json.loads(path.read_text())
    assert WorkflowValidator().validate(definition) == (True, [])
    assert definition["global_config"]["memory"]["improve"] is False


def _suggestions(lesson_id: str, run_id: str) -> Dict[str, Any]:
    """An analyst's answer: five suggestions, one of them refused and one too many."""
    return {
        "summary": "The answer is often missing.",
        "lesson_changes": [
            {"lesson_id": "unknown", "action": "delete", "reason": "Useless", "priority": 1},
            {
                "lesson_id": lesson_id,
                "action": "approve",
                "reason": "Holds for any input",
                "text": "Answer briefly.",
                "priority": 2,
            },
        ],
        "new_lessons": [
            {"run_id": run_id, "node_id": "a", "lesson": "Always give `answer`.", "priority": 3},
            {"run_id": run_id, "node_id": "a", "lesson": "One too many", "priority": 5},
        ],
        "recommendations": [
            {
                "workflow_id": "flow",
                "node_id": "a",
                "kind": "prompt",
                "change": "Say that `answer` is required",
                "reason": "Missing in 5 of 5 executions",
                "system_prompt": "You are the a step. Always give `answer`.",
                "priority": 4,
            }
        ],
    }


class TestReviewOverMcp:
    @staticmethod
    def _run(
        project: Project,
        monkeypatch: Any,
        llm: ScriptedLLM,
        file: str = "improve_workflows.json",
        **run_input: Any,
    ) -> Any:
        pytest.importorskip("mcp")
        httpx = pytest.importorskip("httpx")
        from agent_framework.studio import create_app
        from agent_framework.tests.test_studio_mcp import _finished, serving

        app = create_app(project.store_path, project.root, llm_client=llm.client, default_model="m")
        with serving(app, monkeypatch) as url:
            body = {"file": f"prebuilt:{file}", "input": run_input}
            started = httpx.post(f"{url}/api/runs", json=body)
            assert started.status_code == 202, started.text
            return _finished(url, started.json()["run_id"])

    def test_suggests_and_leaves_the_decision_to_people(
        self, project: Project, ctx: AppContext, monkeypatch: Any
    ) -> None:
        project.workflow("flow")
        run_id = project.ran("flow", 5, **BROKEN)
        lesson = lessons_uc.propose_lesson(ctx, run_id, "a", "Be brief", "ana")
        llm = ScriptedLLM(_answer(**_suggestions(lesson.lesson_id, run_id)))
        run = self._run(project, monkeypatch, llm, max_suggestions=4)
        assert run["status"] == "succeeded", run["error"]
        [found] = next(p for p in run["payloads"] if p["kind"] == "output")["data"]["results"]
        assert found["review"]["summary"] == "The answer is often missing."

        waiting = lessons_uc.list_lessons(ctx, "flow", "waiting").lessons
        assert {(m.lesson, m.status, m.proposed_by) for m in waiting} == {
            ("Be brief", "proposed", "ana"),
            ("Always give `answer`.", "proposed", "mcp:improvement"),
        }
        suggestion = next(m.suggestion for m in waiting if m.lesson == "Be brief")
        assert suggestion is not None
        assert (suggestion.action, suggestion.text) == ("approve", "Answer briefly.")
        [item] = analytics_uc.list_recommendations(ctx, "open").items
        proposed: Optional[Any] = item.proposed and item.proposed[0]
        assert proposed and (proposed.kind, proposed.source) == ("prompt", "mcp:improvement")
        assert _targets(ctx) == []

        # Nothing new since: the next run asks no model
        assert self._run(project, monkeypatch, ScriptedLLM())["status"] == "succeeded"

    def test_a_review_that_fails_does_not_stop_the_others(
        self, project: Project, ctx: AppContext, monkeypatch: Any
    ) -> None:
        for workflow_id in ("one", "two"):
            project.workflow(workflow_id)
            project.ran(workflow_id, 5, **BROKEN)
        nothing: Dict[str, Any] = {"lesson_changes": [], "new_lessons": [], "recommendations": []}

        def reply(request: Dict[str, Any]) -> Any:
            if "workflow:one" in str(request["messages"]):
                raise RuntimeError("no answer")
            return _answer(summary="Nothing helps.", **nothing)

        llm = ScriptedLLM(*[reply] * 20)
        run = self._run(project, monkeypatch, llm)
        assert run["status"] == "failed" and "1 of 2 items failed" in run["error"]
        assert _targets(ctx) == ["workflow:one"]  # tried again next time
        assert sorted(c["status"] for c in run["children"]) == ["failed", "succeeded"]

    def test_a_shared_node_is_reviewed_with_all_its_uses(
        self, project: Project, ctx: AppContext, monkeypatch: Any
    ) -> None:
        for workflow_id in ("one", "two"):
            project.workflow(workflow_id)
            run_id = project.ran(workflow_id, 5, "f", **BROKEN)
        lesson = {"run_id": run_id, "node_id": "a", "lesson": "Always give `answer`."}
        answer: Dict[str, Any] = {
            "summary": "The answer is often missing.",
            "lesson_changes": [],
            "new_lessons": [{**lesson, "priority": 1}],
            "recommendations": [],
        }
        llm = ScriptedLLM(_answer(**answer))
        run = self._run(project, monkeypatch, llm, "improve_nodes.json")
        assert run["status"] == "succeeded", run["error"]
        assert len(llm.requests) == 1
        prompt = str(llm.requests[0]["messages"])
        assert "'one'" in prompt or '"one"' in prompt.replace("\\", "")
        [proposed] = lessons_uc.list_lessons(ctx, status="proposed").lessons
        assert (proposed.workflow_id, proposed.lesson) == ("two", "Always give `answer`.")
        assert _targets(ctx, "nodes") == []

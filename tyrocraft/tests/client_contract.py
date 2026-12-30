"""The contract every :class:`~tyrocraft.interfaces.client.Client` passes.

Subclass :class:`ClientContract` in a ``test_*.py`` module and provide the
``client`` fixture: a client on the project that the ``project`` fixture sets
up (``Project.options`` are the keyword arguments of
``AppContext.from_settings`` and ``studio.create_app``). For example::

    class TestLocalClient(ClientContract):
        @pytest.fixture
        def client(self, project: Project) -> Iterator[Client]:
            with LocalClient(AppContext.from_settings(**project.options)) as client:
                yield client

An :class:`~tyrocraft.interfaces.client.AsyncClient` runs the suite
through :func:`synced`, which calls it on an event loop in another thread::

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        with synced(lambda: AsyncLocalClient(AppContext.from_settings(**project.options))) as c:
            yield c

A client that can't tell two error types apart (an HTTP client sees 409 for
both ``Conflict`` and ``Unavailable``) maps them in ``equivalent_errors``,
e.g. ``{Unavailable: Conflict}``.
"""

import json
import shutil
import time
import typing
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, Type, cast

import pytest
from anyio.from_thread import BlockingPortal, start_blocking_portal

from tyrocraft.application import AppContext
from tyrocraft.application import schedules as schedules_uc
from tyrocraft.application.errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unavailable,
)
from tyrocraft.application.models import Run, ScheduleList, dump
from tyrocraft.application.project_settings import (
    OWN_MCP_SERVER,
    StudioSettings,
    save_settings,
)
from tyrocraft.core import PREBUILT_WORKFLOWS_DIR, NodeMemory, WorkflowStatusLogger
from tyrocraft.core.checkpoints import CheckpointStore
from tyrocraft.core.nosql_engine import open_store
from tyrocraft.core.recommendations import refresh_recommendations
from tyrocraft.interfaces.client import AsyncClient, Client
from tyrocraft.interfaces.client.protocol import Call, Operations, operation
from tyrocraft.tests.records import plain
from tyrocraft.tests.test_analytics import Recorder, _task
from tyrocraft.tests.test_bpmn import INVOICE
from tyrocraft.tests.test_escalations import ACTIONS
from tyrocraft.tests.test_mcp_tools import _task as _node
from tyrocraft.tests.test_mcp_tools import _workflow

EXAMPLES = Path(__file__).resolve().parent.parent / "workflows" / "templates"
FILE = "single_task_summary.json"
RECOMMENDATION = "model:a:m1->m2"  # the one recommendation of the recorded ``flow`` runs
RUNNING = "going"  # the ID of a run of workflow ``other`` that is still running
#: A clarified task (``start_build``)
TASK = json.loads((PREBUILT_WORKFLOWS_DIR / "workflow_builder.json").read_text())["workflow_input"][
    "examples"
][0]["task_clarifier_output"]


@dataclass
class Project:
    """A project on disk: a settings file, a SQLite store and a workflows folder.

    The store holds 20 recorded runs of workflow ``flow`` (node ``a``) with one
    open recommendation, a running run ``RUNNING`` and one open escalation
    (``escalation_id``).
    """

    root: Path
    settings_path: Path
    escalation_id: str = ""
    options: Dict[str, Any] = field(default_factory=dict)


def _seed(project: Project) -> None:
    with open_store(str(project.root / "status.sqlite")) as store:
        recorder = Recorder(store)
        for _ in range(10):
            recorder.run([_task(llm_parameters={"model": "m2", "temperature": 0.2})])
        for _ in range(10):
            recorder.run([_task(llm_attempts=2)])
        plain(refresh_recommendations(recorder.status, "flow"))
        recorder.status.workflow_started(RUNNING, {"workflow_id": "other"})
    ctx = AppContext.from_settings(settings_path=project.settings_path)
    try:
        with ctx.escalations() as escalations:
            created = plain(
                escalations.create("human_task", "Approve the reply", ACTIONS, run_id="r1")
            )
        project.escalation_id = str(created["escalation_id"])
    finally:
        ctx.close()


#: Every operation of the protocol
OPERATIONS = [name for name in vars(Operations) if not name.startswith("_")]


def _checked(operation: Callable[..., Any], model: type, name: str) -> Callable[..., Any]:
    def call(*args: Any, **kwargs: Any) -> Any:
        result = operation(*args, **kwargs)
        assert type(result) is model, f"{name} returned {type(result).__name__}, not {model}"
        return result

    return call


class Synced:
    """An :class:`AsyncClient` as a :class:`Client`: each call awaited on ``portal``'s loop."""

    def __init__(self, client: AsyncClient, portal: BlockingPortal) -> None:
        self.wrapped = client
        self.portal = portal

    def __getattr__(self, name: str) -> Callable[..., Any]:
        operation = getattr(self.wrapped, name)
        return lambda *args, **kwargs: self.portal.call(partial(operation, *args, **kwargs))


@contextmanager
def synced(make_client: Callable[[], AsyncClient]) -> Iterator[Client]:
    """The client ``make_client`` returns, called synchronously; closed on exit."""
    with start_blocking_portal() as portal:
        client = Synced(portal.call(_create, make_client), portal)
        try:
            yield cast(Client, client)
        finally:
            client.close()


async def _create(make_client: Callable[[], AsyncClient]) -> AsyncClient:
    return make_client()  # on the portal's loop, where the client is used


class ClientContract:
    """Success and every error type, per area, of a ``Client``."""

    equivalent_errors: Dict[Type[ApplicationError], Type[ApplicationError]] = {}

    @pytest.fixture
    def project(self, tmp_path: Path) -> Project:
        for folder in ("workflows", "schemas", "prompts"):
            (tmp_path / folder).mkdir()
        shutil.copy(EXAMPLES / FILE, tmp_path / "workflows" / FILE)
        settings_path = tmp_path / "studio.json"
        save_settings(settings_path, StudioSettings(store="status.sqlite", workflows="workflows"))
        project = Project(tmp_path, settings_path, options={"settings_path": settings_path})
        _seed(project)
        return project

    @pytest.fixture
    def client(self, project: Project) -> Iterator[Client]:
        raise NotImplementedError("Provide a client on project.options")

    @pytest.fixture(autouse=True)
    def _returns_models(self, client: Client, monkeypatch: Any) -> None:
        """Every operation returns the model its protocol method declares."""
        for name in OPERATIONS:
            hint = typing.get_type_hints(getattr(Operations, name))["return"]
            model = typing.get_args(hint)[0]  # Call[model]
            monkeypatch.setattr(client, name, _checked(getattr(client, name), model, name))

    def raises(self, error: Type[ApplicationError], match: str = "") -> Any:
        """``pytest.raises`` for ``error`` (or its equivalent for this client)."""
        return pytest.raises(self.equivalent_errors.get(error, error), match=match or None)

    @staticmethod
    def _finished(client: Client, run_id: str, timeout: float = 60) -> Run:
        deadline = time.monotonic() + timeout
        while (run := client.get_run(run_id)).status in ("queued", "running", "suspended"):
            assert time.monotonic() < deadline, "the run did not finish"
            time.sleep(0.01)
        return run

    @staticmethod
    def _input(client: Client) -> Dict[str, Any]:
        example = client.get_workflow(FILE).run.input
        assert example is not None
        return example

    def test_is_a_client(self, client: Client) -> None:
        if isinstance(client, Synced):
            assert isinstance(client.wrapped, AsyncClient)
        else:
            assert isinstance(client, Client)

    def test_a_new_operation_is_declared_once(self, client: Client, monkeypatch: Any) -> None:
        """#305: one ``@operation`` (with its use case and route) reaches all four clients."""

        def schedules_again() -> Call[ScheduleList]:
            """``GET /api/schedules`` under a second name."""
            return Call(schedules_uc.list_schedules, ScheduleList, "GET", "/api/schedules")

        monkeypatch.setattr(
            Operations, "schedules_again", operation(schedules_again), raising=False
        )
        again = client.schedules_again()  # type: ignore[attr-defined]
        assert type(again) is ScheduleList
        assert again == client.list_schedules()

    # Workflows and schemas

    def test_workflows(self, client: Client) -> None:
        assert FILE in [w.file for w in client.list_workflows().workflows]
        definition = client.get_workflow(FILE).definition
        assert client.validate_workflow(definition).valid is True
        text = json.dumps(definition, indent=1)
        assert client.save_workflow("copy.json", text).file == "copy.json"
        with self.raises(NotFound):
            client.get_workflow("missing.json")
        with self.raises(Conflict):
            client.save_workflow("copy.json", definition)
        with self.raises(Invalid) as invalid:
            client.save_workflow("bad.json", {"nodes": []})
        assert invalid.value.errors
        with self.raises(BadRequest):
            client.save_workflow("../outside.json", definition)

    def test_export_workflow(self, client: Client, project: Project) -> None:
        stored = client.export_workflow(FILE)
        assert stored.name == FILE
        assert stored.content == (project.root / "workflows" / FILE).read_text(encoding="utf-8")
        exported = client.export_workflow("prebuilt:clarify_task.json", "self_contained")
        assert exported.name == "clarify_task_self_contained.json"
        diagram = client.export_workflow("prebuilt:clarify_task.json", "bpmn")
        assert diagram.name == "clarify_task.bpmn"
        workflow = client.read_bpmn(diagram.content).workflow
        contained = json.loads(exported.content)
        for definition in (workflow, contained):
            definition["metadata"].pop("exported")
        assert workflow == contained
        diagram = client.export_workflow("prebuilt:clarify_task.json", "bpmn_diagram")
        assert diagram.name == "clarify_task_diagram.bpmn"
        assert client.read_bpmn(diagram.content).workflow is None
        assert json.loads(exported.content)["metadata"]["exported"]["inlined"]
        with self.raises(NotFound):
            client.export_workflow("missing.json")
        with self.raises(BadRequest):
            client.export_workflow(FILE, "zip")
        missing = {**json.loads(stored.content), "workflow_id": "missing_schema"}
        component = missing["nodes"][0]["agent_component"]
        component["output_schema"] = {"source_type": "file", "file_path": "nowhere.json"}
        (project.root / "workflows" / "missing.json").write_text(json.dumps(missing))
        with self.raises(Invalid) as invalid:
            client.export_workflow("missing.json", "self_contained")
        [error] = invalid.value.errors or []
        assert error.startswith("summarize.agent_component.output_schema: nowhere.json")

    def test_schemas_and_asset_history(self, client: Client) -> None:
        name = client.list_schemas().schemas[0].name
        assert client.get_schema(name).name == name
        with self.raises(NotFound):
            client.get_schema("no_such_schema.json")
        with self.raises(NotFound):  # assets are kept as files
            client.asset_history("workflow", FILE)
        client.copy_assets("import")
        client.save_settings({**client.get_settings().settings.to_dict(), "assets": "store"})
        history = client.asset_history("workflow", FILE)
        assert [(v.revision, v.content) for v in history.versions] == [
            (1, (EXAMPLES / FILE).read_text())
        ]

    # Runs and builds

    def test_dry_run(self, client: Client) -> None:
        run_id = client.start_run(FILE, self._input(client), dry_run=True).run_id
        run = self._finished(client, run_id)
        assert run.status == "succeeded" and "dry-run" in run.tags
        node_run_id = run.nodes[0].node_run_id
        assert client.get_node_run(run_id, node_run_id).node_run_id == node_run_id
        listed = client.list_runs(workflow_id=run.workflow_id, limit=5)
        assert [r.run_id for r in listed.runs] == [run_id]
        assert client.list_runs(finished_after=run.started_at).runs == listed.runs
        assert client.list_runs(finished_after=run.finished_at).runs == []
        with self.raises(Conflict):
            client.cancel_run(run_id, "alex")

    def test_draft_dry_run(self, client: Client) -> None:
        definition = client.get_workflow(FILE).definition
        assert definition is not None
        run_id = client.start_draft_run(definition, self._input(client)).run_id
        run = self._finished(client, run_id)
        assert run.status == "succeeded" and {"dry-run", "draft"} <= set(run.tags)
        with self.raises(Invalid):
            client.start_draft_run(definition, {})

    def test_build_and_cancel(self, client: Client) -> None:
        run = self._finished(client, client.start_build(TASK, dry_run=True).run_id, timeout=30)
        assert run.workflow_id == "workflow_builder" and run.build is not None
        cancelled = client.cancel_run(RUNNING, "alex")
        assert (cancelled.run_id, cancelled.escalations_cancelled) == (RUNNING, 0)

    def test_bpmn(self, client: Client) -> None:
        content = client.read_bpmn(INVOICE)
        assert [(s.id, s.type) for s in content.steps][-1] == ("approve_invoice", "input")
        assert content.unsupported == []
        run = self._finished(client, client.build_bpmn(INVOICE, dry_run=True).run_id, timeout=30)
        assert run.workflow_id == "workflow_builder"
        assert "decompose_task" not in {node.node_id for node in run.nodes}
        repeated = INVOICE.replace(
            'sourceRef="book" targetRef="e"', 'sourceRef="book" targetRef="read"'
        )
        with self.raises(Invalid, match="elements that a workflow can't have"):
            client.build_bpmn(repeated, dry_run=True)
        assert client.build_bpmn(repeated, leave_out=True, dry_run=True).run_id
        with self.raises(Invalid):
            client.read_bpmn("no xml")
        call = '<bpmn:callActivity id="call" name="Check credit" calledElement="credit" />'
        calling = INVOICE.replace("<bpmn:endEvent", f"{call}<bpmn:endEvent")
        (found,) = client.read_bpmn(calling, {"call": None}).calls
        assert (found.name, found.called, found.workflow) == ("Check credit", "credit", None)
        assert "No workflow has the ID" in str(client.read_bpmn(calling).calls[0].problem)
        with self.raises(Invalid, match="is not one of the workflows offered"):
            client.build_bpmn(calling, calls={"call": "gone.json"})

    def test_resume(self, client: Client, project: Project) -> None:
        definition = json.loads((EXAMPLES / FILE).read_text())
        with open_store(str(project.root / "status.sqlite")) as store:
            status = WorkflowStatusLogger(store=store)
            status.workflow_started("failed", {**definition, "tags": ["dry-run"]})
            status.workflow_finished("failed", False, error="down")
            checkpoints = CheckpointStore(store)
            checkpoints.mark_started("failed", definition, self._input(client))
            checkpoints.finish("failed")
        assert client.get_run("failed").resumable
        plan = client.resume_plan("failed", FILE)
        assert (plan.file, plan.version) == (FILE, definition["version"])
        assert FILE in [file.file for file in plan.files]
        assert {node.action for node in plan.nodes} == {"run"}  # none had finished
        with self.raises(Invalid):
            client.resume_run("failed", "prebuilt:workflow_builder.json")
        with self.raises(NotFound):
            client.resume_plan("failed", "missing.json")
        assert plan.from_nodes == []
        for resume in (client.resume_plan, client.resume_run):
            with self.raises(Invalid):
                resume("failed", None, "nowhere")
        resumed = client.resume_run("failed", FILE)
        assert (resumed.resumed_from, resumed.warnings) == ("failed", [])
        run = self._finished(client, resumed.run_id)
        assert (run.status, run.resumed_from) == ("succeeded", "failed")
        client.cancel_run(RUNNING, "alex")
        with self.raises(Conflict):  # still running: the request waits for its worker
            client.resume_run(RUNNING)
        with self.raises(Conflict):  # recorded without checkpoints
            client.resume_run("run0")
        with self.raises(NotFound):
            client.resume_run("nope")

    def test_run_errors(self, client: Client) -> None:
        with self.raises(NotFound):
            client.get_run("nope")
        with self.raises(NotFound):
            client.get_node_run("run0", "nope")
        with self.raises(NotFound):
            client.start_run("missing.json", {}, dry_run=True)
        with self.raises(Invalid) as invalid:
            client.start_run(FILE, {}, dry_run=True)
        assert invalid.value.errors
        with self.raises(Unavailable):
            client.start_run(FILE, self._input(client))
        with self.raises(Invalid):
            client.start_build({}, dry_run=True)
        with self.raises(Invalid):
            client.cancel_run("run0", " ")
        with self.raises(NotFound):
            client.cancel_run("nope", "alex")

    # Event log

    def test_event_log(self, client: Client) -> None:
        run_id = client.start_run(FILE, self._input(client), dry_run=True).run_id
        self._finished(client, run_id)
        page = client.run_events(run_id)
        assert page.run_id == run_id and page.finished is True
        events = page.events
        assert {e.run_id for e in events} == {run_id}
        runs = [e.status for e in events if e.kind == "run"]
        assert runs[0] == "queued" and runs[-1] == "succeeded"
        seqs = [e.seq for e in events]
        assert seqs == sorted(seqs) and page.next_after == seqs[-1]
        newer = client.run_events(run_id, after=seqs[-2])
        assert newer.events == events[-1:] and newer.finished is True
        assert client.run_events(run_id, seqs[-1]).events == []
        assert client.run_events(run_id, seqs[-1]).next_after == seqs[-1]
        with self.raises(NotFound):
            client.run_events("nope")

        first = client.events(limit=2)
        assert len(first.events) == 2 and first.next_after == first.events[1].seq
        rest = client.events(after=first.next_after, limit=1000).events
        assert [e.seq for e in first.events + rest] == list(range(1, seqs[-1] + 1))
        assert dump(client.events(after=seqs[-1])) == {"events": [], "next_after": seqs[-1]}

    # Stored log

    def test_logs(self, client: Client) -> None:
        run_id = client.start_run(FILE, self._input(client), dry_run=True).run_id
        self._finished(client, run_id)
        page = client.logs(workflow_id="single_task_summary", source="runs", level="info")
        assert page.stored_level == "INFO" and page.next_before is None
        assert {r.run_id for r in page.records} == {run_id}
        assert "summarize" in {r.node_id for r in page.records}
        assert client.logs(after=page.next_after, workflow_id="nope").records == []
        assert len(client.logs(before=page.records[1].seq, q=run_id, limit=1).records) == 1
        with self.raises(BadRequest):
            client.logs(before=1, after=1)
        with self.raises(BadRequest):
            client.logs(level="loud")

    # Analytics and recommendations

    def test_analytics(self, client: Client) -> None:
        [row] = client.analytics_overview().workflows
        assert (row.workflow_id, row.recommendations) == ("flow", 1)
        assert client.workflow_analytics("flow", last=5).runs == 5
        assert client.workflow_history("flow", None).last is None
        assert client.node_analysis("flow", "a", 5).runs == 5
        found = client.workflow_recommendations("flow")
        assert [r.id for r in found.recommendations] == [RECOMMENDATION]
        assert len(client.list_recommendations("open").items) == 1

    def test_recommendation_actions(self, client: Client) -> None:
        assert client.acknowledge("flow", "ann").status == "acknowledged"
        assert RECOMMENDATION in client.dismiss("flow", RECOMMENDATION, "ann").dismissed
        with self.raises(Invalid):
            client.acknowledge("flow", " ")
        with self.raises(NotFound):
            client.acknowledge("other", "ann")
        with self.raises(NotFound):
            client.dismiss("other", RECOMMENDATION, "ann")

    def test_decisions(self, client: Client) -> None:
        assert client.list_decisions().decisions == []
        applied = client.mark_applied("flow", RECOMMENDATION, "ann")
        assert applied.recommendations == [] and applied.dismissed[RECOMMENDATION]["accepted"]
        found = client.workflow_recommendations("flow")
        assert (found.recommendations, found.dismissed) == ([], 1)
        run_id = client.list_runs().runs[-1].run_id
        for lesson, verb in (("Be brief", "approve"), ("Shout", "reject")):
            proposed = client.propose_lesson(run_id, "a", lesson, "mcp")
            client.review_lesson(proposed.lesson_id, verb, "ben")
        listed = client.list_decisions("flow", limit=2)
        assert [(d.about, d.lesson, d.accepted, d.by) for d in listed.decisions] == [
            ("lesson", "Shout", False, "ben"),
            ("lesson", "Be brief", True, "ben"),
        ]
        assert listed.total == 3
        assert [(r.kind, r.source, r.accepted, r.decisions) for r in listed.rates] == [
            ("lesson", "mcp", 1, 2),
            ("model", "rules", 1, 1),
        ]
        effect = client.list_decisions("flow").decisions[-1].effect
        assert effect is not None
        assert (effect.before.executions, effect.before.first_pass_rate) == (20, 0.5)
        assert (effect.after.executions, effect.after.first_pass_rate) == (0, None)
        assert client.list_decisions("other").total == 0
        with self.raises(Invalid):
            client.mark_applied("flow", RECOMMENDATION, "")
        with self.raises(NotFound):
            client.mark_applied("other", RECOMMENDATION, "ann")

    def test_learning_report(self, client: Client) -> None:
        report = client.learning_report()
        assert (report.usage.executions, report.workflows) == (0, None)
        assert "No step has run with agent memory yet" in report.markdown
        assert client.learning_report(names=True).workflows == []

    def test_evaluations(self, client: Client) -> None:
        listed = client.list_evaluations()
        assert listed.evaluations == [] and {c.name for c in listed.cases} >= {"support_ticket"}
        with self.raises(ApplicationError):  # not confirmed, or no model
            client.start_evaluation(1, ["support_ticket"], "m", 1)
        for call in (
            client.get_evaluation,
            lambda one: client.continue_evaluation(one, 1),
            client.cancel_evaluation,
            client.delete_evaluation,
        ):
            with self.raises(NotFound):
                call("other")

    def test_proposed_recommendations(self, client: Client) -> None:
        what = ("Say that `answer` is required", "Missing in 8 of 20 runs", "mcp")
        item = client.propose_recommendation("flow", "a", "prompt", *what, "Answer yes or no.")
        assert item.status == "open" and len(item.recommendations) == 2
        proposed = item.recommendations[-1]
        assert (proposed.source, proposed.system_prompt) == ("mcp", "Answer yes or no.")
        shown = client.workflow_recommendations("flow").recommendations
        assert [r.id for r in shown] == [RECOMMENDATION, proposed.id]
        with self.raises(Conflict):
            client.propose_recommendation("flow", "a", "prompt", "Other", "Why", "mcp")
        client.dismiss("flow", proposed.id, "ann")
        assert len(client.workflow_recommendations("flow").recommendations) == 1
        [decision] = client.list_decisions("flow").decisions
        assert (decision.kind, decision.source, decision.accepted) == ("prompt", "mcp", False)
        assert (decision.text, decision.reason) == what[:2]
        for wrong in (("model", "Other", "Why"), ("prompt", " ", "Why")):
            with self.raises(Invalid):
                client.propose_recommendation("flow", "a", *wrong, "mcp")
        with self.raises(NotFound):
            client.propose_recommendation("flow", "nope", "prompt", "Other", "Why", "mcp")

    def test_apply_prompt(self, client: Client, project: Project) -> None:
        with open_store(str(project.root / "status.sqlite")) as store:
            Recorder(store).run([_task(node_id="answer")], workflow_id="ask")
        client.save_settings({**client.get_settings().settings.to_dict(), "assets": "store"})
        old = {"source_type": "inline", "inline": "You answer the question. " * 5}
        definition = {**_workflow(_node("answer", [], system_prompt=old)), "workflow_id": "ask"}
        client.save_workflow("ask.json", definition)
        item = client.propose_recommendation(
            "ask", "answer", "prompt", "Say how", "Why", "mcp", "Answer yes or no."
        )
        [new] = [r.id for r in item.recommendations]
        with self.raises(BadRequest):
            client.apply_prompt("ask", new, "answer.md", "ann")
        with self.raises(NotFound):
            client.apply_prompt("flow", RECOMMENDATION, "answer/system.md", "ann")
        nodes = [{"workflow_id": "ask", "node_id": "answer"}]
        done = client.apply_prompt("ask", new, "answer/system.md", "ann", nodes)
        assert (done.revision, done.workflows, done.applied) == (1, ["ask.json"], True)

    def test_held_back_suggestions(self, client: Client, project: Project) -> None:
        settings = client.get_settings().settings.to_dict()
        client.save_settings({**settings, "hold_back_decisions": 2, "hold_back_below": 50})
        mcp_prompts = ("flow", "recommendation", "prompt", "mcp")
        with self.raises(Conflict):
            client.show_again(*mcp_prompts, "ann")  # not held back

        def propose(change: str) -> str:
            item = client.propose_recommendation("flow", "a", "prompt", change, "Why", "mcp")
            return item.recommendations[-1].id

        for change in ("One", "Two"):
            client.dismiss("flow", propose(change), "ann")
        client.acknowledge("flow", "ann")
        kept = propose("Three")

        [item] = client.list_recommendations().items
        assert (item.status, [r.id for r in item.recommendations]) == (
            "acknowledged",
            [RECOMMENDATION],
        )
        assert client.list_recommendations("open").open_count == 0
        assert client.analytics_overview().workflows[0].recommendations == 1
        page = client.workflow_recommendations("flow")
        assert kept in [r.id for r in page.recommendations]  # still there
        assert page.item and page.item.status == "acknowledged"
        client.acknowledge("flow", "ann")  # doesn't count as seen
        assert [(r.kind, r.held_back) for r in client.list_decisions("flow").rates] == [
            ("prompt", True)
        ]
        assert not client.list_decisions().rates[0].held_back  # of every workflow
        with self.raises(Invalid):
            client.show_again(*mcp_prompts, " ")
        assert not client.show_again(*mcp_prompts, "ann").rates[0].held_back
        [item] = client.list_recommendations("open").items
        assert kept in [r.id for r in item.recommendations]

    def test_held_back_lessons(self, client: Client) -> None:
        settings = client.get_settings().settings.to_dict()
        client.save_settings({**settings, "hold_back_decisions": 1})
        run_id = client.list_runs().runs[-1].run_id

        def propose(text: str, by: str) -> str:
            return client.propose_lesson(run_id, "a", text, by).lesson_id

        def waiting() -> Any:
            found = client.list_lessons(status="waiting")
            assert found.waiting_count == len(found.lessons)
            return {
                m.lesson: bool(m.proposed_change and m.proposed_change.status == "open")
                for m in found.lessons
            }

        client.review_lesson(propose("One", "mcp"), "reject", "ann")
        propose("Two", "mcp")
        mine = propose("Mine", "ann")
        assert waiting() == {"Mine": False}  # people are never held back
        assert len(client.list_lessons().lessons) == 3
        change = client.propose_lesson_change(mine, "reject", "Vague", "mcp").proposed_change
        assert change and waiting() == {"Mine": True}
        client.review_lesson_change(mine, change.change_id, "decline", "ann")
        client.propose_lesson_change(mine, "reject", "Useless", "mcp")
        other = propose("Other", "ann")
        client.propose_lesson_change(other, "reject", "Vague", "mcp")
        assert waiting() == {"Mine": False, "Other": False}
        client.show_again("flow", "lesson", "lesson", "mcp", "ann")
        assert waiting() == {"Two": False, "Mine": False, "Other": False}

    def test_improvement(self, client: Client, project: Project) -> None:
        assert client.list_improvement_targets().total == 0  # no listed file of the workflow
        definition = json.loads((project.root / "workflows" / FILE).read_text())
        definition["workflow_id"] = "flow"
        definition["nodes"][0]["node_id"] = "a"
        definition["version"] = "1.0.0"
        (project.root / "workflows" / "flow.json").write_text(json.dumps(definition))
        run_id = client.list_runs("flow").runs[0].run_id
        with open_store(str(project.root / "status.sqlite")) as store:
            NodeMemory(store=store).record("flow", "a", "f", ["L", "M"], run_id=run_id)
        listed = client.list_improvement_targets()
        assert [t.target_id for t in listed.targets] == ["workflow:flow"]
        found = client.improvement_evidence("workflow:flow")
        assert [use["node_id"] for use in found.nodes[0]["uses"]] == ["a"]
        assert client.record_improvement_review("workflow:flow", "Fine").summary == "Fine"
        assert client.list_improvement_targets().total == 0
        assert client.list_improvement_targets("nodes").total == 0
        with self.raises(BadRequest):
            client.list_improvement_targets("prompts")
        with self.raises(NotFound):
            client.improvement_evidence("workflow:other")
        with self.raises(NotFound):
            client.record_improvement_review("workflow:other", "Fine")
        with self.raises(Invalid):
            client.record_improvement_review("workflow:flow", " ")

    # Lessons of the agent memory

    def test_lessons(self, client: Client, project: Project) -> None:
        with open_store(str(project.root / "status.sqlite")) as store:
            memory = NodeMemory(store=store)
            memory.record("flow", "a", "f", ["L"], run_id="r1")
            memory.propose("flow", "a", "Be brief", run_id="r1", proposed_by="ann")
            memory.propose("flow", "a", "Shout", run_id="r1")
            memory.record("other", "a", "f", ["O"], run_id="r2")
            for workflow_id in ("flow", "other"):
                store.insert(memory.collection, {"workflow_id": workflow_id, "lesson": "SECRET"})
        listed = client.list_lessons("flow")
        assert (len(listed.lessons), listed.proposed_count, listed.old_count) == (3, 2, 1)
        assert len(client.list_lessons().lessons) == 4
        ids = {m.lesson: m.lesson_id for m in listed.lessons}
        (learned,) = client.list_lessons("flow", "active").lessons
        assert (learned.lesson, learned.current, learned.clean_runs) == ("L", True, 0)

        approved = client.review_lesson(ids["Be brief"], "approve", "ben", "Answer briefly.")
        assert (approved.status, approved.text) == ("active", "Answer briefly.")
        assert (approved.approved, approved.pinned) == (True, False)
        assert client.review_lesson(ids["Shout"], "reject", "ben").status == "rejected"
        assert client.change_lesson(ids["L"], pinned=True).pinned
        assert client.change_lesson(ids["L"], text="Better").text == "Better"
        with self.raises(Conflict):
            client.review_lesson(ids["Shout"], "approve", "ben")
        with self.raises(Conflict):
            client.change_lesson(ids["Shout"], pinned=True)
        with self.raises(Invalid):
            client.change_lesson(ids["L"], text=" ")
        with self.raises(Invalid):
            client.review_lesson(ids["L"], "approve", "")
        with self.raises(NotFound):
            client.review_lesson(ids["L"], "forget", "ben")
        with self.raises(BadRequest):
            client.list_lessons(status="nope")

        run_id = client.list_runs().runs[-1].run_id
        proposed = client.propose_lesson(run_id, "a", "New", "ann")
        assert (proposed.status, proposed.workflow_id) == ("proposed", "flow")
        assert (proposed.last_run_id, proposed.proposed_by) == (run_id, "ann")
        client.review_lesson(proposed.lesson_id, "reject", "ben")
        assert client.propose_lesson(run_id, "a", "New", "ann").status == "rejected"
        with self.raises(Invalid):
            client.propose_lesson(run_id, "a", "New", " ")
        with self.raises(NotFound):
            client.propose_lesson("nope", "a", "New", "ann")

        lesson = client.propose_lesson_change(ids["L"], "reword", "Unclear", "bot", "Best")
        change = lesson.proposed_change
        assert change is not None and (change.status, change.text) == ("open", "Best")
        waiting = client.list_lessons("flow", "waiting")
        assert [m.lesson_id for m in waiting.lessons] == [ids["L"]] and waiting.waiting_count == 1
        with self.raises(Conflict):
            client.propose_lesson_change(ids["L"], "delete", "Useless", "bot")
        with self.raises(Invalid):
            client.propose_lesson_change(ids["L"], "praise", "Good", "bot")
        with self.raises(NotFound):
            client.propose_lesson_change("nope", "delete", "Useless", "bot")
        with self.raises(NotFound):
            client.review_lesson_change(ids["L"], change.change_id, "ignore", "ben")
        with self.raises(Conflict):
            client.review_lesson_change(ids["L"], "another", "accept", "ben")
        accepted = client.review_lesson_change(ids["L"], change.change_id, "accept", "ben")
        assert accepted.text == "Best" and accepted.proposed_change.reviewed_by == "ben"

        assert client.delete_lesson(ids["L"]).deleted == 1
        with self.raises(NotFound):
            client.delete_lesson(ids["L"])
        assert client.delete_old_lessons("flow").deleted == 1
        assert client.delete_old_lessons().deleted == 1

    # Escalations

    def test_escalations(self, client: Client, project: Project) -> None:
        escalation_id = project.escalation_id
        listed = client.list_escalations(status=["open"], unclaimed=True, limit=10)
        assert listed.open_count == 1
        assert [e.escalation_id for e in listed.escalations] == [escalation_id]
        assert client.get_escalation(escalation_id).escalation_id == escalation_id
        assert client.act_on_escalation(escalation_id, "claim", "alex").claimed_by == "alex"
        with self.raises(Conflict):
            client.act_on_escalation(escalation_id, "release", "kim")
        with self.raises(Invalid) as invalid:
            client.act_on_escalation(escalation_id, "resolve", "alex", "edit", {"reply": ""})
        assert invalid.value.errors
        resolved = client.act_on_escalation(
            escalation_id, "resolve", "alex", "edit", {"reply": "ok"}, "key-1"
        )
        assert resolved.status == "resolved"
        with self.raises(NotFound):
            client.get_escalation("nope")
        with self.raises(NotFound):
            client.act_on_escalation("nope", "claim", "alex")

    # Schedules

    def test_schedules(self, client: Client) -> None:
        body = {"workflow_file": FILE, "cron": "0 9 * * *", "input": self._input(client)}
        created = client.create_schedule(body)
        schedule_id = created.schedule_id
        assert client.get_schedule(schedule_id).cron == "0 9 * * *"
        assert [s.schedule_id for s in client.list_schedules().schedules] == [schedule_id]
        assert client.update_schedule(schedule_id, {"enabled": False}).enabled is False
        assert client.check_schedule(FILE, "*/5 * * * *").interval_seconds == 300
        client.delete_schedule(schedule_id)
        with self.raises(NotFound):
            client.get_schedule(schedule_id)
        with self.raises(NotFound):
            client.update_schedule(schedule_id, {"enabled": True})
        with self.raises(NotFound):
            client.delete_schedule(schedule_id)
        with self.raises(BadRequest):
            client.create_schedule([])
        with self.raises(Invalid):
            client.create_schedule({**body, "cron": "every day"})

    # Settings and browse

    def test_settings(self, client: Client, project: Project) -> None:
        view = client.get_settings()
        assert view.editable is True and view.settings.store == "status.sqlite"
        (project.root / "flows").mkdir()
        saved = client.save_settings({**view.settings.to_dict(), "workflows": "flows"})
        assert saved.settings.workflows == "flows"
        with self.raises(Invalid) as invalid:
            client.save_settings({"store": "status.sqlite", "workflows": "missing"})
        assert isinstance(invalid.value.errors, dict) and "workflows" in invalid.value.errors

    def test_list_models(self, client: Client) -> None:
        listed = client.list_models(refresh=True)
        # The contract's project has no model registry and no OpenAI client to ask
        assert listed.models == [] and listed.discovered_from is None

    def test_list_tools(self, client: Client) -> None:
        # The contract's project has no MCP servers of its own
        assert {tool.server for tool in client.list_tools().tools} == {"basic-tools"}

    def test_list_mcp_servers(self, client: Client) -> None:
        servers = {s.server: s for s in client.list_mcp_servers().servers}
        assert set(servers) == {OWN_MCP_SERVER, "basic-tools"}
        assert servers[OWN_MCP_SERVER].error  # no Studio serves it, which hides no other
        assert "calculate" in {tool.tool for tool in servers["basic-tools"].tools}

    def test_list_builder_workflows(self, client: Client) -> None:
        workflows = {w.file: w for w in client.list_builder_workflows().workflows}
        assert not any(w.offered for w in workflows.values())
        assert workflows["prebuilt:clarify_task.json"].problem is None

    def test_extra_checks(self, client: Client) -> None:
        estimate = client.extra_checks()
        assert estimate.days in (7, 30) and estimate.cases_per_week == 0

    def test_browse(self, client: Client, project: Project, monkeypatch: Any) -> None:
        listed = client.browse(str(project.root), files=True)
        assert "workflows" in listed.folders and "studio.json" in listed.files
        with self.raises(NotFound):
            client.browse(str(project.root / "missing"))

        def refuse(self: Path) -> Any:
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(Path, "iterdir", refuse)  # works for in-process clients
        with self.raises(Forbidden):
            client.browse(str(project.root))

    # Copy assets and stores

    def test_copy_assets(self, client: Client, project: Project) -> None:
        imported = client.copy_assets("import", author="ann")
        assert imported.direction == "import"
        dry = client.copy_assets("export", workflows="out", dry_run=True)
        assert dry.dry_run and not (project.root / "out").exists()
        with self.raises(BadRequest):
            client.copy_assets("sideways")
        with self.raises(Invalid):
            client.copy_assets("import", schemas=["nope"])
        only = client.copy_assets("import", schemas=["nope"], kinds=["workflow"], dry_run=True)
        assert list(only.copied) == ["workflow"]
        with self.raises(BadRequest):
            client.copy_assets("import", kinds=["table"])

    def test_copy_store(self, client: Client, project: Project) -> None:
        dry = client.copy_store("new.json", dry_run=True)
        assert dry.dry_run and not (project.root / "new.json").exists()
        assert client.copy_store("new.json").target == str(project.root / "new.json")
        with self.raises(Invalid):
            client.copy_store("new.json")
        with self.raises(BadRequest):
            client.copy_store(" ")

    # Users and tokens

    def test_users_and_tokens(self, client: Client) -> None:
        added = client.add_user("alex", "runner")
        assert added.token.token and added.user.groups == {"default": "runner"}
        with self.raises(Conflict):
            client.add_user("alex")
        with self.raises(BadRequest):
            client.set_role("alex", "runer")
        client.set_role("alex", "creator")
        assert client.list_members().members[0].role == "creator"
        assert client.disable_user("alex").disabled and not client.enable_user("alex").disabled
        token = client.create_token("laptop", "alex", "never", "default", "viewer")
        assert (token.only_group, token.max_role, token.expires_at) == ("default", "viewer", None)
        assert len(client.list_tokens("alex").tokens) == 2
        assert client.revoke_token(token.token_id).deleted
        with self.raises(NotFound):
            client.revoke_token(token.token_id)
        with self.raises(NotFound):
            client.token_runs("nope")
        for wrong in (["10.0.0.300"], [], "10.0.0.1"):
            with self.raises(BadRequest):
                client.create_token("kept", "alex", only_from=wrong)
        kept = client.create_token("kept", "alex", only_from=["10.0.0.0/8"])
        assert kept.only_from == ["10.0.0.0/8"]
        for wrong in ("maybe", 7):  # nothing ends if it isn't clear what is asked
            with self.raises(BadRequest):
                client.revoke_token(kept.token_id, wrong)
        assert client.token_runs(kept.token_id).problem is None
        assert client.revoke_token(kept.token_id).runs_stopped == 0
        assert client.token_runs(token.token_id).runs == []  # one that was revoked can have some
        runs = client.token_runs(added.token.token_id)
        assert (runs.runs, runs.others, runs.problem) == ([], 0, None)
        activity = client.login_activity("alex")
        assert (activity.places, activity.logins, activity.warnings) == ([], [], [])
        with self.raises(ApplicationError):  # nobody is logged in
            client.activity_seen(activity.until)
        with self.raises(NotFound):
            client.end_login("nope")
        own = client.token_changes("alex", limit=2)
        assert own.total == 8 and own.changes[0].change.startswith("revoked the token")
        assert client.login_link("alex").path.startswith("#/login/")
        assert client.remove_user("alex").deleted and client.list_users().users == []
        changes = client.access_changes(limit=1)
        assert len(changes.changes) == 1 and changes.total == 10

    # Moving settings

    def test_settings_move_and_two_people_save(self, client: Client) -> None:
        exported = client.export_settings().settings
        assert "store" not in exported and "max_jobs" in exported
        view = client.import_settings({"settings": {"max_jobs": 7}})
        assert view.settings.max_jobs == 7 and view.settings.workflows  # the rest stays
        with self.raises(Invalid):
            client.import_settings({"store": "x.sqlite"})
        document = client.export_settings().settings | {"max_jobs": 8}
        whole = {**view.model_dump()["settings"], **document}
        client.save_settings(whole, replaces=view.version)
        with self.raises(Conflict):
            client.save_settings(whole, replaces=view.version)

    # Groups

    def test_groups(self, client: Client) -> None:
        with self.raises(Conflict):
            client.create_group("sales")  # a project with files is for one person
        assert [(g.name, g.role) for g in client.list_groups().groups] == [
            ("default", "super_admin")
        ]
        for call in (
            lambda: client.rename_group("sales", "x"),
            lambda: client.delete_group("sales", "sales"),
            lambda: client.copy_workflow("prebuilt:clarify_task.json", "sales"),
        ):
            with self.raises(NotFound):
                call()

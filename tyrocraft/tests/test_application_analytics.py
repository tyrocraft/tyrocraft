"""Tests for the analytics and recommendations use cases, and CLI/API parity."""

import json
from pathlib import Path
from typing import Any, Iterator, List

import pytest

from tyrocraft.application import AppContext, Invalid, NotFound
from tyrocraft.application import analytics as uc
from tyrocraft.core import TinyDBEngine
from tyrocraft.core.recommendations import refresh_recommendations
from tyrocraft.tests.test_analytics import Recorder, _task

MODEL = "model:a:m1->m2"


def _record(path: Path, refresh: bool = True) -> None:
    """20 runs of ``flow`` where m2 did better than m1, in use: one recommendation."""
    with TinyDBEngine(str(path)) as store:
        rec = Recorder(store)
        for _ in range(10):
            rec.run([_task(llm_parameters={"model": "m2", "temperature": 0.2})])
        for _ in range(10):
            rec.run([_task(llm_attempts=2)])
        if refresh:
            refresh_recommendations(rec.status, "flow")


@pytest.fixture
def store(tmp_path: Path) -> Path:
    path = tmp_path / "status.json"
    _record(path)
    return path


@pytest.fixture
def ctx(store: Path) -> Iterator[AppContext]:
    context = AppContext.from_store(store)
    yield context
    context.close()


def _settings(store: Path, **values: Any) -> Path:
    path = store.parent / "studio.json"
    path.write_text(json.dumps(values))
    return path


class TestReads:
    def test_overview_counts_the_inbox_item(self, tmp_path: Path) -> None:
        path = tmp_path / "status.json"
        _record(path, refresh=False)
        context = AppContext.from_store(path)
        [row] = uc.analytics_overview(context).workflows
        assert row.recommendations == 0  # found, but no Inbox item yet
        with TinyDBEngine(str(path)) as store:
            refresh_recommendations(Recorder(store).status, "flow")
        [row] = uc.analytics_overview(context).workflows
        assert (row.workflow_id, row.recommendations) == ("flow", 1)

    def test_workflow_history_and_node(self, ctx: AppContext) -> None:
        assert uc.workflow_analytics(ctx, "flow").runs == 20
        assert uc.workflow_history(ctx, "flow", None).last is None
        assert uc.node_analysis(ctx, "flow", "a", 5).runs == 5

    def test_workflow_recommendations_and_inbox(self, ctx: AppContext) -> None:
        found = uc.workflow_recommendations(ctx, "flow", 200)
        assert [r.id for r in found.recommendations] == [MODEL]
        assert (found.dismissed, found.item.status) == (0, "open")
        listed = uc.list_recommendations(ctx)
        assert (len(listed.items), listed.open_count) == (1, 1)
        assert uc.list_recommendations(ctx, "closed").items == []

    def test_speed_needs_the_version_that_ran_last(self, tmp_path: Path) -> None:
        path = tmp_path / "status.json"
        with TinyDBEngine(str(path)) as store:
            rec = Recorder(store)
            for _ in range(10):
                rec.run([_task(node_id=n, duration_ms=3000) for n in "ab"])
        files = tmp_path / "workflows"
        files.mkdir()
        nodes = [{"node_id": n, "node_type": "task", "dependencies": []} for n in "ab"]
        flow = {"workflow_id": "flow", "execution_strategy": "sequential", "nodes": nodes}

        def found(version: str) -> List[str]:
            (files / "flow.json").write_text(json.dumps({**flow, "version": version}))
            context = AppContext.from_store(path)
            context.workflows_dir = files
            shown = uc.workflow_recommendations(context, "flow", None).recommendations
            context.close()
            return [r.id for r in shown]

        assert found("1.0.0") == ["speed::dag"]
        assert found("2.0.0") == []  # not run yet

    def test_settings_apply(self, store: Path) -> None:
        context = AppContext.from_settings(
            store,
            settings_path=_settings(store, degradation_min_executions=11, analytics_last_runs=5),
        )
        assert uc.workflow_recommendations(context, "flow", 200).recommendations == []
        assert uc.workflow_analytics(context, "flow").runs == 5

    def test_thresholds_of_recommendations(self, store: Path) -> None:
        context = AppContext.from_settings(store, settings_path=_settings(store))
        assert context.recommendation_options() == {}  # the defaults of the rules
        off = AppContext.from_settings(
            store, settings_path=_settings(store, recommendation_extra_check_share=0)
        )
        assert off.recommendation_options() == {"extra_check_share": 0}
        settings = {
            "recommendation_certainty": 99,
            "recommendation_error_share": 30,
            "recommendation_limit_cases": 25,
            "recommendation_limit_share": 95,
            "recommendation_check_share": 50,
            "recommendation_extra_check_share": 5,
            "recommendation_extra_checks_per_week": 3,
            "recommendation_reason_cases": 5,
            "recommendation_reason_share": 10,
        }
        context = AppContext.from_settings(store, settings_path=_settings(store, **settings))
        assert context.recommendation_options() == {
            "certainty": 0.99,
            "error_share": 0.3,
            "limit_cases": 25,
            "limit_share": 0.95,
            "check_share": 0.5,
            "extra_check_share": 0.05,
            "extra_checks_per_week": 3,
            "reason_cases": 5,
            "reason_share": 0.1,
        }
        assert uc.workflow_recommendations(context, "flow", 200).recommendations != []


class TestActions:
    def test_acknowledge(self, ctx: AppContext) -> None:
        assert uc.acknowledge(ctx, "flow", "ann").status == "acknowledged"
        assert uc.list_recommendations(ctx).open_count == 0

    def test_dismiss(self, ctx: AppContext) -> None:
        uc.dismiss(ctx, "flow", MODEL, "ann")
        found = uc.workflow_recommendations(ctx, "flow", 200)
        assert (found.recommendations, found.dismissed) == ([], 1)

    def test_errors(self, ctx: AppContext) -> None:
        with pytest.raises(Invalid, match="responder"):
            uc.acknowledge(ctx, "flow", " ")
        with pytest.raises(NotFound, match="'other'"):
            uc.acknowledge(ctx, "other", "ann")
        with pytest.raises(NotFound):
            uc.dismiss(ctx, "flow", "nope", "ann")


class TestParity:
    """CLI ``analytics`` and ``GET /api/analytics/...`` give the same numbers."""

    def _cli(self, capsys: Any, *args: str) -> Any:
        from tyrocraft import cli

        with pytest.raises(SystemExit):
            cli.main(["analytics", *args])
        return json.loads(capsys.readouterr().out)

    @pytest.mark.parametrize("settings", [{}, {"degradation_min_executions": 11}])
    def test_same_numbers(self, store: Path, capsys: Any, settings: Any) -> None:
        from starlette.testclient import TestClient

        from tyrocraft.studio import create_app

        path = _settings(store, **settings)
        with TestClient(create_app(store, settings_path=path)) as client:
            overview = client.get("/api/analytics/workflows").json()
            kpis = client.get("/api/analytics/workflows/flow").json()
            history = client.get("/api/analytics/workflows/flow/history?last=all").json()
            found = client.get("/api/analytics/workflows/flow/recommendations?last=all").json()
            node = client.get("/api/analytics/workflows/flow/nodes/a?last=all").json()

        assert self._cli(capsys, "--store", str(store)) == overview
        workflow = self._cli(capsys, "flow", "--store", str(store), "--last", "all")
        assert workflow == {
            "workflow_id": "flow",
            "kpis": kpis,
            "history": history,
            "recommendations": found["recommendations"],
        }
        cli_node = self._cli(capsys, "flow", "--node", "a", "--store", str(store), "--last", "all")
        assert {k: v for k, v in cli_node.items() if k not in ("recommendations", "trend")} == node

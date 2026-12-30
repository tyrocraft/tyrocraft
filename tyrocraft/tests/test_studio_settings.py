"""The studio's project settings: studio.json, the Settings API and the --settings flag."""

import json
import re
import shutil
from dataclasses import fields
from inspect import signature
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import Mock

import pytest

pytest.importorskip("starlette")
pytest.importorskip("httpx")

from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application.project_settings import INT_SETTINGS, SWITCHABLE_SETTINGS  # noqa: E402
from tyrocraft.core.recommendations import recommendations  # noqa: E402
from tyrocraft.studio import STATIC_DIR, create_app  # noqa: E402
from tyrocraft.studio.settings import (  # noqa: E402
    SettingsError,
    StudioSettings,
    load_settings,
    save_settings,
)
from tyrocraft.tests.test_example_workflows import EXAMPLES_DIR  # noqa: E402


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project: a status store, two workflow directories and a prompts directory."""
    (tmp_path / "status.json").write_text("{}")
    for name in ("flows", "other"):
        (tmp_path / name).mkdir()
    shutil.copy(EXAMPLES_DIR / "single_task_summary.json", tmp_path / "flows")
    shutil.copy(EXAMPLES_DIR / "reply_approval.json", tmp_path / "other")
    (tmp_path / "prompts").mkdir()
    return tmp_path


@pytest.fixture
def client(project: Path) -> Iterator[TestClient]:
    save_settings(project / "studio.json", StudioSettings(workflows="flows"))
    app = create_app(project / "status.json", settings_path=project / "studio.json")
    with TestClient(app) as client:
        yield client


def _files(client: TestClient) -> set[str]:
    workflows = client.get("/api/workflows").json()["workflows"]
    return {w["file"] for w in workflows if not w["prebuilt"]}


def test_settings_from_json_check_names_and_types() -> None:
    with pytest.raises(SettingsError) as error:
        StudioSettings.from_dict({"workflow": "x", "schemas": "dir", "api_key_env": "a key"})
    assert set(error.value.errors) == {"workflow", "schemas", "api_key_env"}
    # Blank fields (an emptied form field) mean "not set"
    settings = StudioSettings.from_dict({"model": "", "prompts": ["p", " "], "api_key_env": ""})
    assert (settings.model, settings.prompts, settings.api_key_env) == (
        None,
        ["p"],
        "OPENAI_API_KEY",
    )


def test_settings_file_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "studio.json"
    assert load_settings(path) == StudioSettings()  # no file: defaults
    settings = StudioSettings(workflows="flows", prompts=["a", "b"], model="m", base_url="http://x")
    save_settings(path, settings)
    assert load_settings(path) == settings
    path.write_text("{not json")
    with pytest.raises(SettingsError):
        load_settings(path)


def test_problems_resolve_relative_paths_against_the_file(project: Path) -> None:
    ok = StudioSettings(workflows="flows", prompts=["prompts"])
    assert ok.problems(project) == {}
    bad = StudioSettings(workflows="nowhere", prompts=["prompts", "gone"], model="m")
    assert set(bad.problems(project)) == {"workflows", "prompts", "model"}
    assert "gone" in bad.problems(project)["prompts"]
    assert "base_url" in StudioSettings(base_url="llm:8000").problems(project)


def test_get_settings_shows_the_file_in_effect(client: TestClient, project: Path) -> None:
    body = client.get("/api/settings").json()
    assert body["editable"] and body["file"] == str(project / "studio.json")
    assert body["settings"]["workflows"] == "flows"
    assert body["overridden"] == [] and body["problems"] == {}
    assert _files(client) == {"single_task_summary.json"}


def test_saving_settings_applies_them_at_once(client: TestClient, project: Path) -> None:
    saved = client.put("/api/settings", json={"workflows": "other", "prompts": ["prompts"]})
    assert saved.status_code == 200
    assert saved.json()["settings"]["prompts"] == ["prompts"]
    assert json.loads((project / "studio.json").read_text())["workflows"] == "other"
    assert _files(client) == {"reply_approval.json"}  # no restart


def test_invalid_settings_are_not_saved(client: TestClient, project: Path) -> None:
    before = (project / "studio.json").read_text()
    response = client.put("/api/settings", json={"workflows": "nowhere", "model": "m"})
    assert response.status_code == 422
    assert set(response.json()["errors"]) == {"workflows", "model"}
    assert client.put("/api/settings", json={"colour": "red"}).status_code == 422
    assert (project / "studio.json").read_text() == before
    assert _files(client) == {"single_task_summary.json"}


def test_saving_a_base_url_enables_model_runs(client: TestClient) -> None:
    file = "single_task_summary.json"
    assert client.get(f"/api/workflows/{file}").json()["run"]["available"] is False
    client.put("/api/settings", json={"workflows": "flows", "base_url": "http://llm/v1"})
    assert client.get(f"/api/workflows/{file}").json()["run"]["available"] is True
    client.put("/api/settings", json={"workflows": "flows"})
    assert client.get(f"/api/workflows/{file}").json()["run"]["available"] is False


def test_arguments_override_the_file_until_saved(project: Path) -> None:
    save_settings(
        project / "studio.json", StudioSettings(workflows="flows", model="m", base_url="http://llm")
    )
    app = create_app(
        project / "status.json", project / "other", settings_path=project / "studio.json"
    )
    with TestClient(app) as client:
        body = client.get("/api/settings").json()
        assert body["overridden"] == ["workflows"]
        assert body["settings"]["workflows"] == str((project / "other").resolve())
        assert _files(client) == {"reply_approval.json"}
        client.put("/api/settings", json={"workflows": "flows"})
        assert client.get("/api/settings").json()["overridden"] == []


def test_without_a_settings_file_settings_are_read_only(project: Path) -> None:
    with TestClient(create_app(project / "status.json", project / "flows")) as client:
        assert client.get("/api/settings").json()["editable"] is False
        assert client.put("/api/settings", json={}).status_code == 409


def test_cli_reads_the_settings_file(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_serve", serve := Mock())
    settings = project / "custom.json"
    save_settings(settings, StudioSettings(workflows="flows", base_url="http://llm/v1"))
    cli.main(
        [
            "studio",
            "--no-login",
            "--store",
            str(project / "status.json"),
            "--settings",
            str(settings),
        ]
    )
    with TestClient(serve.call_args.args[0]) as client:
        assert _files(client) == {"single_task_summary.json"}
        assert client.get("/api/settings").json()["file"] == str(settings)

    save_settings(settings, StudioSettings(workflows="nowhere"))
    with pytest.raises(SystemExit):
        cli.main(
            [
                "studio",
                "--no-login",
                "--store",
                str(project / "status.json"),
                "--settings",
                str(settings),
            ]
        )


def test_browse_lists_folders_anywhere(client: TestClient, project: Path) -> None:
    (project / ".hidden").mkdir()
    here = client.get("/api/browse").json()  # the settings file's folder
    assert here["path"] == str(project.resolve()) and here["relative"] == "."
    assert here["folders"] == ["flows", "other", "prompts"] and here["files"] == []
    with_files = client.get("/api/browse", params={"path": "flows", "files": "1"}).json()
    assert with_files["relative"] == "flows" and with_files["files"] == ["single_task_summary.json"]
    outside = client.get("/api/browse", params={"path": str(project.parent)}).json()
    assert project.name in outside["folders"] and outside["relative"] is None
    assert client.get("/api/browse", params={"path": "nowhere"}).status_code == 404


def test_store_locations_resolve_against_the_file(project: Path) -> None:
    settings = StudioSettings(store="sqlite:///data/new.sqlite", model_registry="models.db")
    assert settings.resolve_store(project, settings.store) == f"sqlite:///{project}/data/new.sqlite"
    assert settings.resolve_store(project, "sqlite:///:memory:") == "sqlite:///:memory:"
    problems = settings.problems(project)
    assert problems == {
        "store": f"no directory at {project / 'data'}",
        "model_registry": f"no file at {project / 'models.db'}",
    }
    (project / "data").mkdir()
    assert StudioSettings(store="data/new.sqlite").problems(project) == {}  # SQLite: created
    assert StudioSettings(store="data/new.json").problems(project) == {}  # TinyDB: created
    assert StudioSettings(store="data/new.db").problems(project) == {}  # any other name: SQLite
    assert "store" in StudioSettings(store="data").problems(project)  # a directory


def test_the_settings_store_is_used_and_a_new_one_applies_after_restart(project: Path) -> None:
    from tyrocraft.core.nosql_engine import SQLiteEngine, open_store
    from tyrocraft.tests.studio_helpers import _finished, _start

    save_settings(project / "studio.json", StudioSettings(store="runs.sqlite", workflows="flows"))
    example = json.loads((project / "flows" / "single_task_summary.json").read_text())
    with TestClient(create_app(settings_path=project / "studio.json")) as client:
        body = client.get("/api/settings").json()
        assert body["store"] == body["store_after_restart"] == str(project / "runs.sqlite")
        assert body["overridden"] == [] and body["problems"] == {}
        started = _start(
            client,
            "single_task_summary.json",
            input=example["workflow_input"]["examples"][0],
            dry_run=True,
        )
        run_id = started.json()["run_id"]
        assert _finished(client, run_id)["status"] == "succeeded"

        saved = client.put("/api/settings", json={"store": "status.json", "workflows": "flows"})
        assert saved.status_code == 200, saved.text
        assert saved.json()["store"] == str(project / "runs.sqlite")  # still in effect
        assert saved.json()["store_after_restart"] == str(project / "status.json")
        assert client.get(f"/api/runs/{run_id}").status_code == 200
    with open_store(project / "runs.sqlite") as store:
        assert isinstance(store, SQLiteEngine)
        assert store.find_one("workflow_runs", {"run_id": run_id}) is not None


def test_a_store_is_required(tmp_path: Path) -> None:
    with pytest.raises(SettingsError) as error:
        create_app(settings_path=tmp_path / "studio.json")
    assert set(error.value.errors) == {"store"}


def test_cli_takes_the_store_from_the_settings_or_creates_sqlite(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_serve", serve := Mock())
    monkeypatch.chdir(project)
    save_settings(project / "studio.json", StudioSettings(store="status.json"))
    cli.main(["studio", "--no-login"])  # studio.json in the current directory
    with TestClient(serve.call_args.args[0]) as client:
        assert client.get("/api/settings").json()["store"] == str(project / "status.json")

    with pytest.raises(SystemExit):  # its directory must exist
        cli.main(["studio", "--no-login", "--store", "sqlite:///new/s.sqlite"])
    assert not (project / "new").exists()
    (project / "new").mkdir()
    cli.main(["studio", "--no-login", "--store", "sqlite:///new/s.sqlite"])
    with TestClient(serve.call_args.args[0]) as client:
        assert client.get("/api/settings").json()["store"] == f"sqlite:///{project}/new/s.sqlite"
        assert client.get("/api/runs").status_code == 200
    assert (project / "new" / "s.sqlite").is_file()


def test_cli_without_store_or_settings_uses_the_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_serve", serve := Mock())
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)  # no studio.json here
    cli.main(["studio", "--no-login"])
    home = tmp_path / "home" / ".tyrocraft"
    with TestClient(serve.call_args.args[0]) as client:
        body = client.get("/api/settings").json()
        assert body["file"] == str(home / "studio.json")
        assert body["store"] == f"sqlcipher:///{home}/workflow_status.sqlite"
        assert body["settings"]["assets"] == "store"
        assert client.get("/api/runs").status_code == 200
        body_bytes = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()
        headers = {"content-type": "application/json"}
        saved = client.post("/api/workflows/mine.json", content=body_bytes, headers=headers)
        assert saved.status_code == 201 and saved.json()["revision"] == 1  # in the store
        assert "mine.json" in {w["file"] for w in client.get("/api/workflows").json()["workflows"]}
    assert sorted(p.name for p in home.iterdir()) == [
        "studio.json",
        "workflow_status.sqlite",
    ]

    with TestClient(serve.call_args.args[0]) as client:  # switch to files
        switched = client.put("/api/settings", json={"store": body["settings"]["store"]})
        assert switched.status_code == 200
        settings = switched.json()["settings"]
        assert (settings["workflows"], settings["schemas"], settings["prompts"]) == (
            "workflows",
            ["schemas"],
            ["prompts"],
        )
        assert _files(client) == set()  # the stored workflow stays in the store
        mine = client.post("/api/workflows/mine.json", content=body_bytes, headers=headers)
        assert mine.status_code == 201
    assert (home / "workflows" / "mine.json").is_file()
    assert all((home / d).is_dir() for d in ("schemas", "prompts"))
    assert load_settings(home / "studio.json").workflows == "workflows"

    with TestClient(serve.call_args.args[0]) as client:  # a chosen folder is kept
        client.put("/api/settings", json={"store": body["settings"]["store"], "assets": "store"})
        client.put("/api/settings", json={"store": body["settings"]["store"], "workflows": "."})
        assert client.get("/api/settings").json()["settings"]["workflows"] == "."

    save_settings(home / "studio.json", StudioSettings(store="sqlite:///other.sqlite"))
    cli.main(["studio", "--no-login"])  # an existing file is kept
    with TestClient(serve.call_args.args[0]) as client:
        assert client.get("/api/settings").json()["store"] == f"sqlite:///{home}/other.sqlite"


def test_switching_to_a_new_tinydb_store_creates_it(
    client: TestClient, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved = client.put("/api/settings", json={"store": "runs.json"})
    assert saved.status_code == 200
    assert saved.json()["store_after_restart"] == str(project / "runs.json")
    monkeypatch.setattr(cli, "_serve", serve := Mock())
    monkeypatch.chdir(project)
    cli.main(["studio", "--no-login"])  # the restart opens it
    with TestClient(serve.call_args.args[0]) as restarted:
        assert restarted.get("/api/runs").status_code == 200
    assert (project / "runs.json").is_file()
    assert "store" in client.put("/api/settings", json={"store": "nowhere/r.json"}).json()["errors"]


def test_copying_assets_between_the_store_and_folders(tmp_path: Path) -> None:
    settings = tmp_path / "studio.json"
    save_settings(settings, StudioSettings(store="sqlite:///s.sqlite", assets="store"))
    workflow = (EXAMPLES_DIR / "single_task_summary.json").read_bytes()
    headers = {"content-type": "application/json"}
    with TestClient(create_app(settings_path=settings)) as client:
        client.post("/api/workflows/mine.json", content=workflow, headers=headers)

        def copy(direction: str, **body: Any) -> Any:
            return client.post("/api/assets/copy", json={"direction": direction, **body})

        dry = copy("export", dry_run=True).json()
        assert dry["copied"] == {"workflow": 1, "schema": 0, "prompt": 0}
        assert dry["replaced"] == [] and not (tmp_path / "workflows").exists()
        assert dry["folders"]["workflows"] == [str(tmp_path / "workflows")]
        (tmp_path / "workflows").mkdir()
        (tmp_path / "workflows" / "mine.json").write_text("{}")
        assert copy("export", dry_run=True).json()["replaced"] == [
            str(tmp_path / "workflows" / "mine.json")
        ]

        assert copy("export").json()["copied"]["workflow"] == 1
        assert (tmp_path / "workflows" / "mine.json").read_bytes() == workflow
        assert all((tmp_path / d).is_dir() for d in ("schemas", "prompts"))

        (tmp_path / "workflows" / "other.json").write_bytes(workflow)
        imported = copy("import", author="ana").json()
        assert imported["copied"] == {"workflow": 2, "schema": 0, "prompt": 0}
        history = client.get("/api/assets/workflow/history/other.json").json()["versions"]
        assert [(v["revision"], v["created_by"]) for v in history] == [(1, "ana")]
        mine = client.get("/api/assets/workflow/history/mine.json").json()["versions"]
        assert len(mine) == 1  # unchanged content adds no revision

        missing = copy("import", schemas=["nowhere"])
        assert missing.status_code == 422 and "schemas" in missing.json()["errors"]
        assert copy("sideways").status_code == 400
    with TestClient(create_app(tmp_path / "s.sqlite")) as read_only:
        response = read_only.post("/api/assets/copy", json={"direction": "export"})
        assert response.status_code == 409


def test_copying_everything_to_a_new_store(tmp_path: Path) -> None:
    from tyrocraft.application.schedules import BUNDLED
    from tyrocraft.core import WorkflowStatusLogger, open_store
    from tyrocraft.core.nosql_engine import NOT_COPIED

    with open_store(f"sqlite:///{tmp_path / 's.sqlite'}") as old:
        logger = WorkflowStatusLogger(store=old)
        logger.workflow_started("run-1", {"workflow_id": "wf", "version": "1.0", "nodes": []})
        logger.workflow_finished("run-1", success=True)
        expected = {c: old.find(c) for c in old.list_collections() if c not in NOT_COPIED}
    settings = tmp_path / "studio.json"
    save_settings(settings, StudioSettings(store="sqlite:///s.sqlite"))
    with TestClient(create_app(settings_path=settings)) as client:

        def copy(target: Any, **body: Any) -> Any:
            return client.post("/api/store/copy", json={"target": target, **body})

        shipped = {"schedules": len(BUNDLED), "bundled_schedules": len(BUNDLED)}
        everything = {"workflow_runs": 1, **shipped}
        dry = copy("new.json", dry_run=True)
        assert dry.status_code == 200 and dry.json()["copied"] == everything
        assert dry.json()["target"] == str(tmp_path / "new.json")
        assert not (tmp_path / "new.json").exists()  # a dry run creates nothing

        assert copy("new.json").json()["copied"] == everything
        with open_store(str(tmp_path / "new.json")) as new:
            copied = {
                c: new.find(c)
                for c in new.list_collections()
                if c not in {*shipped, "store_format"}
            }
            assert copied == expected

        refused = copy("new.json", dry_run=True)
        assert refused.status_code == 422 and "not empty: " in refused.json()["error"]
        assert copy("new.json").status_code == 422
        assert "in use" in copy("sqlite:///s.sqlite").json()["error"]
        assert copy("nowhere/x.json").status_code == 422
        assert copy(None).status_code == 400
    with TestClient(create_app(tmp_path / "new.json")) as read_only:
        assert read_only.post("/api/store/copy", json={"target": "x.json"}).status_code == 409


def test_assets_setting_is_files_or_store(tmp_path: Path) -> None:
    assert StudioSettings(assets="store").problems(tmp_path) == {}
    assert StudioSettings(assets="files").problems(tmp_path) == {}
    assert "assets" in StudioSettings(assets="database").problems(tmp_path)


ANALYTICS = {"analytics_last_runs": 20, "degradation_delta": 15, "degradation_min_executions": 5}


def test_analytics_settings_are_positive_integers() -> None:
    settings = StudioSettings.from_dict(ANALYTICS)
    assert (settings.analytics_last_runs, settings.degradation_delta) == (20, 15)
    assert settings.degradation_min_executions == 5
    assert StudioSettings.from_dict({"analytics_last_runs": None}).analytics_last_runs is None
    for name, value in [
        ("analytics_last_runs", "20"),
        ("analytics_last_runs", 0),
        ("analytics_last_runs", True),
        ("degradation_min_executions", -1),
        ("degradation_delta", 101),  # percentage points
        ("degradation_delta", 1.5),
        ("hold_back_decisions", 0),
        ("hold_back_below", 101),  # percent
        ("recommendation_limit_cases", 0),
        ("recommendation_limit_share", 101),  # percent
        ("recommendation_check_share", 101),  # percent
        ("recommendation_extra_check_share", 101),  # percent
        ("recommendation_extra_check_share", -1),
        ("recommendation_extra_checks_per_week", 0),
        ("recommendation_reason_cases", 0),
        ("recommendation_reason_share", 101),  # percent
        ("recommendation_error_share", 101),  # percent
        ("recommendation_certainty", 100),  # percent, but never fully certain
        ("recommendation_certainty", 0),
    ]:
        with pytest.raises(SettingsError) as error:
            StudioSettings.from_dict({name: value})
        assert name in error.value.errors


def test_settings_of_recommendations_are_in_sync() -> None:
    """The same defaults and names in the rules, the settings, their help and the page."""
    page = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    shown = re.findall(r'group: "([^"]+)", name: "(\w+)", number: true, placeholder: "(\d+)"', page)
    shown.append(("Recommendations", "recommendation_extra_check_share", "0"))  # has a switch
    help_defaults = {f.name: f.metadata.get("default_text") for f in fields(StudioSettings)}
    assert {name: default for _, name, default in shown} == {
        name: help_defaults[name] for _, name, _ in shown
    }
    together = {name for group, name, _ in shown if group == "Recommendations"}
    prefixes = ("degradation_", "recommendation_", "hold_back_")
    assert together == {name for name in help_defaults if name.startswith(prefixes)}

    options = signature(recommendations).parameters
    for name in help_defaults:
        if name.startswith("recommendation_"):
            default = options[name.removeprefix("recommendation_")].default
            percent = INT_SETTINGS[name] in (99, 100)
            assert help_defaults[name] == f"{default * (100 if percent else 1):.0f}"


def test_the_last_values_of_settings_that_are_off() -> None:
    page = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    assert set(re.findall(r'name: "(\w+)", number: true, off: "', page)) == set(SWITCHABLE_SETTINGS)
    read = StudioSettings.from_dict
    last = {"max_jobs": 4, "recommendation_extra_check_share": 5, "max_token_days": 30}
    off = read({"switched_off": last, "recommendation_extra_check_share": 0})
    assert off.switched_off == last and off.max_jobs is None  # no effect
    assert off.run_limits() == StudioSettings().run_limits()
    on = read({"switched_off": last, "max_jobs": 2})  # as an older client sends it
    assert on.max_jobs == 2 and "max_jobs" not in on.switched_off
    assert read({}).switched_off == read({"switched_off": None}).switched_off == {}
    for wrong in (
        *([], 4, {"max_jobs": 0}, {"max_jobs": "4"}, {"max_jobs": True}, {"max_job": 4}),
        *({"recommendation_extra_check_share": 101}, {"log_retention_days": 30}),
    ):
        with pytest.raises(SettingsError) as error:
            read({"switched_off": wrong})
        assert set(error.value.errors) == {"switched_off"}


def test_analytics_use_the_settings(client: TestClient) -> None:
    assert client.put("/api/settings", json={"workflows": "flows", **ANALYTICS}).status_code == 200
    assert client.get("/api/settings").json()["settings"]["analytics_last_runs"] == 20
    assert client.get("/api/analytics/workflows/any").json()["last"] == 20


TIMEOUTS = {
    "workflow_timeout_seconds": 600,
    "node_timeout_seconds": 120,
    "workflow_timeout_override_seconds": 7200,
    "node_timeout_override_seconds": 900,
}


def test_runs_use_the_timeout_settings(client: TestClient) -> None:
    from tyrocraft.application.runs import engine

    def limits() -> list[Any]:
        e = engine(client.app.state.ctx, True)  # type: ignore[attr-defined]
        return [
            e._default_timeout_seconds,
            e._limits.default_node_timeout_seconds,
            e._limits.timeout_override_seconds,
            e._limits.node_timeout_override_seconds,
        ]

    assert limits() == [1800, None, None, None]
    assert client.put("/api/settings", json={"workflows": "flows", **TIMEOUTS}).status_code == 200
    assert limits() == [600, 120, 7200, 900]
    for name in TIMEOUTS:
        response = client.put("/api/settings", json={"workflows": "flows", name: 0})
        assert response.status_code >= 400 and name in response.json()["errors"]


TOKEN_LIMITS = {
    "default_max_tokens": 2000,
    "max_tokens_override": 16000,
    "default_token_budget": 50000,
    "token_budget_override": 200000,
}


def test_runs_use_the_token_limit_settings(client: TestClient) -> None:
    from tyrocraft.application.runs import engine

    def limits() -> dict[str, Any]:
        e = engine(client.app.state.ctx, True)  # type: ignore[attr-defined]
        return {name: getattr(e._limits, name) for name in TOKEN_LIMITS}

    assert limits() == dict.fromkeys(TOKEN_LIMITS)
    body = {"workflows": "flows", **TOKEN_LIMITS}
    assert client.put("/api/settings", json=body).status_code == 200
    assert limits() == TOKEN_LIMITS
    for name in TOKEN_LIMITS:
        response = client.put("/api/settings", json={"workflows": "flows", name: 0})
        assert response.status_code >= 400 and name in response.json()["errors"]


def test_max_jobs_applies_to_the_studios_worker_at_once(client: TestClient) -> None:
    worker = client.app.state.ctx.worker()  # type: ignore[attr-defined]
    assert worker.max_jobs is None
    for limit in (2, None):
        response = client.put("/api/settings", json={"workflows": "flows", "max_jobs": limit})
        assert response.status_code == 200 and worker.max_jobs == limit
    response = client.put("/api/settings", json={"workflows": "flows", "max_jobs": 0})
    assert response.status_code >= 400 and "max_jobs" in response.json()["errors"]


def test_settings_page_shows_every_project_setting() -> None:
    # Saving replaces the whole object, so a field the page left out would be reset
    page = (STATIC_DIR / "settings.js").read_text(encoding="utf-8")
    for field in fields(StudioSettings):
        shown = "switched_off: {}" if field.name == "switched_off" else f'name: "{field.name}"'
        assert shown in page, field.name


def test_log_level_is_a_logging_level_or_off(tmp_path: Path) -> None:
    for level, stored in ((None, "INFO"), ("DEBUG", "DEBUG"), ("OFF", None)):
        settings = StudioSettings(log_level=level)
        assert settings.problems(tmp_path) == {}
        assert settings.stored_log_level() == stored
    assert "log_level" in StudioSettings(log_level="verbose").problems(tmp_path)


def test_a_runs_page_has_its_log_from_the_log_level_up(client: TestClient, project: Path) -> None:
    import logging

    from tyrocraft.tests.studio_helpers import _finished, _load, _start

    workflow = _load("single_task_summary")
    example = workflow["workflow_input"]["examples"][0]

    def logs(level: Any) -> list[dict[str, Any]]:
        client.put("/api/settings", json={"workflows": "flows", "log_level": level})
        run_id = _start(client, "single_task_summary.json", input=example, dry_run=True)
        logging.getLogger("elsewhere").warning("not in a run")  # stored, but not the run's
        return list(_finished(client, run_id.json()["run_id"])["logs"])

    info = logs(None)  # the default
    debug = logs("DEBUG")
    assert logs("OFF") == []
    assert info and {r["level"] for r in info} <= {"INFO", "WARNING", "ERROR", "CRITICAL"}
    assert "DEBUG" in {r["level"] for r in debug}
    assert "not in a run" not in {r["message"] for r in info + debug}
    assert all(r["run_id"] == info[0]["run_id"] for r in info)

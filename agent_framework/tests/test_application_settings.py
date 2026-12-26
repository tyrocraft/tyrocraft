"""Settings use cases: read, save (applied to the live context) and browse."""

import json
from pathlib import Path

import pytest

from agent_framework.application import AppContext, Conflict, Invalid, NotFound
from agent_framework.application import settings as uc
from agent_framework.application.project_settings import StudioSettings, save_settings


@pytest.fixture
def ctx(tmp_path: Path) -> AppContext:
    (tmp_path / "status.json").write_text("{}")
    (tmp_path / "flows").mkdir()
    path = tmp_path / "studio.json"
    save_settings(path, StudioSettings(store="status.json"))
    return AppContext.from_settings(settings_path=path)


def test_get_settings(ctx, tmp_path):
    view = uc.get_settings(ctx)
    assert view.file == str(tmp_path / "studio.json")
    assert view.editable is True
    assert view.root == str(tmp_path)
    assert view.settings.store == "status.json"
    assert view.problems == {}


def test_save_invalid_settings_raises_invalid(ctx):
    with pytest.raises(Invalid) as e:
        uc.save_settings(ctx, {"store": "status.json", "workflows": "missing"})
    assert "workflows" in e.value.errors
    assert ctx.workflows_dir is None


def test_save_applies_to_live_context(ctx, tmp_path):
    ctx.overridden.append("workflows")
    view = uc.save_settings(ctx, {"store": "status.json", "workflows": "flows"})
    assert ctx.workflows_dir == tmp_path / "flows"
    assert ctx.overridden == []
    assert view.settings.workflows == "flows"
    assert json.loads((tmp_path / "studio.json").read_text())["workflows"] == "flows"


def test_save_without_settings_file_conflicts(tmp_path):
    ctx = AppContext.from_store(str(tmp_path / "status.json"))
    with pytest.raises(Conflict):
        uc.save_settings(ctx, {})


def test_browse(ctx, tmp_path):
    (tmp_path / ".hidden").mkdir()
    listing = uc.browse(ctx, ".", files=True)
    assert listing.folders == ["flows"]
    assert set(listing.files) == {"status.json", "studio.json"}
    assert listing.relative == "."
    assert uc.browse(ctx, "flows").files == []
    with pytest.raises(NotFound):
        uc.browse(ctx, "nowhere")


def test_list_tools(tmp_path):
    from agent_framework.tests.mcp_test_server import build_server

    bundled = uc.list_tools(AppContext.from_settings(tmp_path / "status.json"))
    assert {tool.server for tool in bundled.tools} == {"basic-tools"}
    servers = {"calc": build_server([])}
    ctx = AppContext.from_settings(tmp_path / "status.json", mcp_servers=servers)
    listed = uc.list_tools(ctx)
    assert listed.error is None
    assert {tool.tool_id for tool in listed.tools} >= {"calc/add", "calc/write_note"}


def test_list_tools_reports_unreachable_servers(tmp_path):
    servers = {"bad": {"command": "/no/such/tool"}}
    ctx = AppContext.from_settings(tmp_path / "status.json", mcp_servers=servers)
    listed = uc.list_tools(ctx)
    assert listed.tools == [] and "Cannot discover the MCP tools" in listed.error

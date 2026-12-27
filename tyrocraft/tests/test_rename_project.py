"""``scripts/rename_project.py``: what gets the new name, and what keeps the old one."""

import importlib.util
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "rename_project.py"


@pytest.fixture(scope="module")
def script() -> Any:
    if not SCRIPT.is_file():
        pytest.skip("only in a checkout")
    spec = importlib.util.spec_from_file_location("rename_project", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "old, new",
    [
        ("from agent_framework.core import x", "from flow_smith.core import x"),
        ("$ agent-framework runs list", "$ flow-smith runs list"),
        ("AGENT_FRAMEWORK_MCP_URL", "FLOW_SMITH_MCP_URL"),
        ("# Agent Framework", "# Flow Smith"),
        ("Microsoft Agent Framework", "Microsoft Agent Framework"),
        ("~/.agent-framework/studio.json", "~/.agent-framework/studio.json"),
        (
            "https://github.com/me/agent-framework/issues",
            "https://github.com/me/agent-framework/issues",
        ),
        (
            '{"server": "agent-framework", "tool": "x"}',
            '{"server": "agent-framework", "tool": "x"}',
        ),
        ('"mcpServers": {"agent-framework": {', '"mcpServers": {"agent-framework": {'),
        ("name the server ``agent-framework`` here", "name the server ``agent-framework`` here"),
        ("switch off `agent-framework` there", "switch off `agent-framework` there"),
        ("The `agent-framework` command", "The `flow-smith` command"),
        ('OWN_MCP_SERVER = "agent-framework"', 'OWN_MCP_SERVER = "agent-framework"'),
    ],
)
def test_names_in_code_and_text_change_and_those_in_data_stay(
    script: Any, old: str, new: str
) -> None:
    assert script.renamed(old, script.names("flow-smith", None, None)) == new


def test_wrong_names_are_refused(script: Any) -> None:
    for wrong in ("Flow Smith", "flow_smith", "-x", "x--y", ""):
        with pytest.raises(ValueError):
            script.names(wrong, None, None)
    assert script.names("flow-smith", "smith", "Smith")["agent_framework"] == "smith"


def test_files_move_with_their_directory(script: Any, tmp_path: Path) -> None:
    (tmp_path / "agent_framework").mkdir()
    (tmp_path / "agent_framework" / "a.py").write_text("import agent_framework\n")
    (tmp_path / "agent_framework" / "b.bin").write_bytes(b"\xff\xfe")
    (tmp_path / "other.md").write_text("nothing here\n")
    files = ["agent_framework/a.py", "agent_framework/b.bin", "other.md"]
    found = script.changes(tmp_path, files, script.names("flow-smith", None, None))
    assert found == [
        ("agent_framework/a.py", "flow_smith/a.py", "import flow_smith\n"),
        ("agent_framework/b.bin", "flow_smith/b.bin", ""),
    ]

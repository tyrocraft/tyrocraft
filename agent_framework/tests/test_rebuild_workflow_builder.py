"""Tests for the workflow builder's generator (agent_framework/scripts/rebuild_workflow_builder.py)."""

import json
from pathlib import Path
from typing import Callable

import pytest

from agent_framework.scripts import rebuild_workflow_builder as gen


def test_shipped_workflow_builder_is_current() -> None:
    assert gen.main(["--check"]) == 0, (
        "stale workflow_builder.json: change agent_framework/scripts/rebuild_workflow_builder.py, "
        "then run python -m agent_framework.scripts.rebuild_workflow_builder"
    )


@pytest.fixture
def shipped(tmp_path: Path) -> Path:
    """A copy of the shipped file."""
    path = tmp_path / "workflow_builder.json"
    path.write_bytes(gen.OUTPUT_PATH.read_bytes())
    return path


def test_only_another_timestamp_is_current_and_not_rewritten(shipped: Path) -> None:
    definition = json.loads(shipped.read_text(encoding="utf-8"))
    definition["metadata"]["generated_at"] = "2020-01-01T00:00:00+00:00"
    shipped.write_text(gen.to_json(definition), encoding="utf-8")
    before = shipped.read_bytes()

    assert gen.main(["--check", "--output", str(shipped)]) == 0
    assert gen.main(["--output", str(shipped)]) == 0
    assert shipped.read_bytes() == before


@pytest.mark.parametrize(
    "edit",
    [
        lambda text: text.replace('"max_iterations": 100', '"max_iterations": 99'),
        lambda text: json.dumps(json.loads(text)),
        lambda text: text[:-1],
        lambda text: "[]",
    ],
    ids=["changed value", "other formatting", "not JSON", "no definition"],
)
def test_changed_file_is_stale_and_rewritten(shipped: Path, edit: Callable[[str], str]) -> None:
    edited = edit(shipped.read_text(encoding="utf-8"))
    shipped.write_text(edited, encoding="utf-8")

    assert gen.main(["--check", "--output", str(shipped)]) == 1
    assert shipped.read_text(encoding="utf-8") == edited, "--check must not write"
    assert gen.main(["--output", str(shipped)]) == 0
    assert gen.main(["--check", "--output", str(shipped)]) == 0


def test_missing_file_is_stale(tmp_path: Path) -> None:
    path = tmp_path / "missing.json"
    assert gen.main(["--check", "--output", str(path)]) == 1
    assert not path.exists()


def test_dry_run_prints_the_definition_only(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "missing.json"
    assert gen.main(["--dry-run", "--output", str(path)]) == 0
    assert json.loads(capsys.readouterr().out)["workflow_id"] == "workflow_builder"
    assert not path.exists()


def test_invalid_definition_is_not_written(
    shipped: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(gen.WorkflowBuilder, "build_assemble_node", lambda self: {})
    before = shipped.read_bytes()
    assert gen.main(["--output", str(shipped)]) == 1
    assert shipped.read_bytes() == before
    assert "invalid" in capsys.readouterr().err

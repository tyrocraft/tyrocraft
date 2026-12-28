"""The format version of stores (#637)."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from tyrocraft import cli
from tyrocraft.application import escalations, runs
from tyrocraft.application.context import AppContext
from tyrocraft.application.project_settings import SettingsError
from tyrocraft.core import nosql_engine
from tyrocraft.core.nosql_engine import (
    FORMAT_COLLECTION,
    STORE_FORMAT,
    NoSQLEngine,
    SQLiteEngine,
    StoreFormatError,
    TinyDBEngine,
    check_format,
    copy_store,
    open_engine,
    open_store,
)

FIXTURES = Path(__file__).parent / "fixtures"
FILES = ["s.sqlite", "s.json"]


def _format(store: NoSQLEngine) -> Any:
    [document] = store.find(FORMAT_COLLECTION, {})
    return document["format"]


@pytest.mark.parametrize("file", FILES)
def test_a_new_store_has_the_format_and_keeps_it(tmp_path: Path, file: str) -> None:
    for _ in range(2):
        with open_store(tmp_path / file) as store:
            assert _format(store) == STORE_FORMAT


@pytest.mark.parametrize(
    "file, engine", list(zip(FILES, [SQLiteEngine, TinyDBEngine], strict=True))
)
def test_a_store_without_a_format_is_of_the_first(tmp_path: Path, file: str, engine: Any) -> None:
    with engine(str(tmp_path / file)) as old:
        old.insert("workflow_runs", {"run_id": "r"})
    with open_store(tmp_path / file) as store:
        assert _format(store) == STORE_FORMAT and store.count("workflow_runs") == 1


@pytest.mark.parametrize("file", FILES)
def test_an_upgrade_runs_once(tmp_path: Path, file: str, monkeypatch: pytest.MonkeyPatch) -> None:
    with open_store(tmp_path / file) as store:
        store.insert("workflow_runs", {"run_id": "r", "old": 1})

    def rename(store: NoSQLEngine) -> None:
        for run in store.find("workflow_runs", {}):
            store.update("workflow_runs", {"run_id": run["run_id"]}, {"new": run["old"] + 1})

    monkeypatch.setattr(nosql_engine, "STORE_FORMAT", STORE_FORMAT + 1)
    monkeypatch.setitem(nosql_engine.UPGRADES, STORE_FORMAT, rename)
    for _ in range(2):
        with open_store(tmp_path / file) as store:
            assert _format(store) == STORE_FORMAT + 1
            assert [run["new"] for run in store.find("workflow_runs", {})] == [2]


@pytest.mark.parametrize("file", FILES)
def test_a_newer_store_is_refused(
    tmp_path: Path, file: str, capsys: pytest.CaptureFixture[str]
) -> None:
    location = tmp_path / file
    with open_store(location) as store:
        store.update(FORMAT_COLLECTION, {}, {"format": 99, "version": "9.0.0"})
    with pytest.raises(StoreFormatError, match="has format 99, written by version 9.0.0"):
        open_store(location)
    with pytest.raises(SettingsError, match="format 99"):  # the Studio, workers and the MCP server
        AppContext.from_settings(location)
    with pytest.raises(SystemExit) as ended:
        cli.main(["runs", "list", "--store", str(location)])
    assert ended.value.code == 2 and "format 99" in capsys.readouterr().err


def test_a_copy_has_its_own_format(tmp_path: Path) -> None:
    with open_store(tmp_path / "a.json") as source, open_store(tmp_path / "b.sqlite") as target:
        source.insert("workflow_runs", {"run_id": "r"})
        assert copy_store(source, target) == {"workflow_runs": 1}
        assert _format(target) == STORE_FORMAT


@pytest.mark.parametrize("file", ["store_v1.sqlite", "store_v1.json"])
def test_stores_of_the_first_format_stay_readable(tmp_path: Path, file: str) -> None:
    """Written by version 0.1.0; don't make these files again."""
    shutil.copy(FIXTURES / file, tmp_path / file)
    ctx = AppContext.from_settings(tmp_path / file)
    ctx.run_worker = False
    try:
        listed = {run.workflow_id: run.status for run in runs.list_runs(ctx).runs}
        assert listed == {"single_task_summary": "succeeded", "expense_approval": "suspended"}
        [asked] = escalations.list_escalations(ctx, status=["open"]).escalations
        assert asked.title == "Approve the reimbursement"
        run = runs.get_run(ctx, asked.run_id)
        assert [node.node_id for node in run.nodes][-1] == "approve"
    finally:
        ctx.close()


def test_an_unknown_setting_names_the_version(tmp_path: Path) -> None:
    (tmp_path / "studio.json").write_text(json.dumps({"store": "s.json", "from_later": 1}))
    with pytest.raises(SettingsError, match="unknown setting: a version newer than"):
        AppContext.from_settings(settings_path=tmp_path / "studio.json")


def test_an_old_store_that_can_only_be_read_is_refused(tmp_path: Path) -> None:
    file = tmp_path / "old.sqlite"
    open_engine(file).close()  # as before formats were
    store = open_engine(file)
    store._conn.execute("PRAGMA query_only = ON")  # type: ignore[attr-defined]
    with pytest.raises(StoreFormatError, match="format 1 and can only be read.*open a copy"):
        check_format(store)
    store._conn.execute("PRAGMA query_only = OFF")  # type: ignore[attr-defined]
    check_format(store)
    store._conn.execute("PRAGMA query_only = ON")  # type: ignore[attr-defined]
    check_format(store)  # of this format: nothing to write
    store._conn.execute("PRAGMA query_only = OFF")  # type: ignore[attr-defined]
    store.update(FORMAT_COLLECTION, {}, {"format": 99, "version": "9.0.0"})
    store._conn.execute("PRAGMA query_only = ON")  # type: ignore[attr-defined]
    with pytest.raises(StoreFormatError, match="use a newer version"):  # a copy wouldn't help
        check_format(store)
    store.close()

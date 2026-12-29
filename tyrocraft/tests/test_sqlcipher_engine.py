"""Encrypted stores (core/sqlcipher_engine.py): the suite of SQLiteEngine, the key and the file."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterator

import pytest

pytest.importorskip("sqlcipher3")

from tyrocraft.application import runs  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.project_settings import SettingsError  # noqa: E402
from tyrocraft.core.nosql_engine import (  # noqa: E402
    SQLiteEngine,
    StoreFormatError,
    StoreKeyError,
    TinyDBEngine,
    open_store,
    store_problem,
)
from tyrocraft.core.sqlcipher_engine import KEY_VARIABLE, SQLCipherEngine  # noqa: E402
from tyrocraft.tests import test_nosql_engine as plain  # noqa: E402

KEY, OTHER = "0f" * 32, "1e" * 32
SECRET = "ACME pays 4711 euros"


@pytest.fixture(autouse=True)
def key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY_VARIABLE, KEY)


class TestSQLCipherEngine(plain.TestSQLiteEngine):
    Engine = SQLCipherEngine


class TestParity(plain.TestEngineParity):
    @pytest.fixture
    def any_engine(self) -> Iterator[Any]:  # type: ignore[override]
        with SQLCipherEngine(":memory:") as engine:
            yield engine


def _location(tmp_path: Path) -> str:
    return f"sqlcipher:///{tmp_path / 'enc.sqlite'}"


def test_nothing_readable_is_on_the_disk(tmp_path: Path) -> None:
    with open_store(_location(tmp_path)) as store:
        store.insert("runs", {"input": SECRET})
        assert isinstance(store, SQLiteEngine)
        store.backup(tmp_path / "backup.sqlite")
        files = {f.name: f.read_bytes() for f in tmp_path.iterdir()}  # -wal too
    assert {"enc.sqlite", "enc.sqlite-wal", "backup.sqlite"} <= set(files)
    for name, content in files.items():
        assert SECRET.encode() not in content and b"SQLite format" not in content, name
    with open_store(f"sqlcipher:///{tmp_path / 'backup.sqlite'}") as backup:
        assert backup.find("runs")[0]["input"] == SECRET
    assert os.stat(tmp_path / "backup.sqlite").st_mode & 0o077 == 0


@pytest.mark.parametrize("bad", [None, "", "secret", KEY + "0", "file:/nowhere", "x'--"])
def test_without_a_valid_key_nothing_is_created(tmp_path: Path, monkeypatch: Any, bad: Any) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    if bad is None:
        monkeypatch.delenv(KEY_VARIABLE)
    else:
        monkeypatch.setenv(KEY_VARIABLE, bad)
    with pytest.raises(StoreKeyError) as raised:
        open_store(_location(tmp_path / "new"))
    assert KEY_VARIABLE in str(raised.value) and KEY not in str(raised.value)
    assert list(tmp_path.iterdir()) == []


def test_a_wrong_key_changes_nothing(tmp_path: Path, monkeypatch: Any) -> None:
    open_store(_location(tmp_path)).close()
    before = {f: f.read_bytes() for f in tmp_path.iterdir()}
    (tmp_path / "key").write_text(f"{OTHER}\n")
    monkeypatch.setenv(KEY_VARIABLE, f"file:{tmp_path / 'key'}")
    with pytest.raises(StoreKeyError, match="isn't that of") as raised:
        open_store(_location(tmp_path))
    assert OTHER not in str(raised.value)
    assert {f: f.read_bytes() for f in tmp_path.iterdir() if f.name != "key"} == before
    with pytest.raises(SettingsError):  # what the commands say, instead of a traceback
        AppContext.from_store(_location(tmp_path))
    (tmp_path / "key").write_text(f"{KEY}\n")
    open_store(_location(tmp_path)).close()


def test_the_scheme_has_to_fit_the_file(tmp_path: Path) -> None:
    open_store(_location(tmp_path)).close()
    for location in (tmp_path / "enc.sqlite", f"sqlite:///{tmp_path / 'enc.sqlite'}"):
        with pytest.raises(StoreFormatError, match="sqlcipher:///"):
            open_store(location)
    open_store(tmp_path / "plain.sqlite").close()
    with pytest.raises(StoreKeyError, match="isn't encrypted"):
        open_store(f"sqlcipher:///{tmp_path / 'plain.sqlite'}")


@pytest.mark.parametrize(
    "typo", ["sqlcipher:x.db", "sqlcipher:/x.db", "sqlcipher://d/x.db", "SQLCipher:///x.db"]
)
def test_a_misspelled_scheme_creates_no_readable_store(
    tmp_path: Path, monkeypatch: Any, typo: str
) -> None:
    monkeypatch.chdir(tmp_path)
    for location in (typo, typo.replace("sqlcipher", "sqlite").replace("SQLCipher", "SQLite")):
        with pytest.raises(StoreFormatError, match="three slashes"):
            open_store(location)
        with pytest.raises(StoreFormatError, match="three slashes"):
            AppContext.from_store(location).run_store()
        assert "three slashes" in str(store_problem(str(tmp_path / location), creatable=True))
    assert list(tmp_path.iterdir()) == []


def test_a_failed_second_open_loses_nothing(tmp_path: Path, monkeypatch: Any) -> None:
    file = tmp_path / "enc.sqlite"
    with open_store(f"sqlcipher:///{file}") as store:
        store.insert("c", {"n": 1})
        (tmp_path / "alias").hardlink_to(file)
        with pytest.raises(StoreFormatError):
            open_store(f"sqlite:///{tmp_path / 'alias'}")
        monkeypatch.setenv(KEY_VARIABLE, OTHER)
        with pytest.raises(StoreKeyError, match="open already"):
            open_store(f"sqlcipher:///{file}")
        monkeypatch.setenv(KEY_VARIABLE, KEY)
        store.insert("c", {"n": 2})
        with open_store(f"sqlcipher:///{file}") as other:
            assert other.count("c") == 2


def _cli(cwd: Path, *args: str, **env: str) -> "subprocess.CompletedProcess[str]":
    command = [sys.executable, "-m", "tyrocraft.cli", *args]
    environment = {**os.environ, **env}
    return subprocess.run(
        command, cwd=cwd, capture_output=True, text=True, timeout=60, env=environment
    )


def test_copy_there_and_back_and_back_up(tmp_path: Path) -> None:
    with open_store(tmp_path / "a.sqlite") as store:
        store.insert_many("runs", [{"n": n, "text": SECRET} for n in range(50)])
        documents = store.find("runs")
        # the backup of a store in use
        done = _cli(tmp_path, "store", "backup", "a.sqlite", "saved.sqlite")
        assert done.returncode == 0, done.stderr
    for source, target in (("a.sqlite", "sqlcipher:///b.sqlite"), ("sqlcipher:///b.sqlite", "c.x")):
        done = _cli(tmp_path, "store", "copy", source, target)
        assert done.returncode == 0, done.stderr
    for file in ("c.x", "saved.sqlite", f"sqlcipher:///{tmp_path / 'b.sqlite'}"):
        with open_store(file if ":" in file else tmp_path / file) as copy:
            assert copy.find("runs") == documents
    again = _cli(tmp_path, "store", "backup", "a.sqlite", "saved.sqlite")
    assert again.returncode == 2 and "always a new file" in again.stderr
    wrong = _cli(
        tmp_path, "store", "backup", "sqlcipher:///b.sqlite", "d", TYROCRAFT_STORE_KEY=OTHER
    )
    assert wrong.returncode == 2 and "Traceback" not in wrong.stderr
    wrong = _cli(tmp_path, "store", "copy", "sqlcipher:///b.sqlite", "d", TYROCRAFT_STORE_KEY=OTHER)
    assert wrong.returncode not in (0, 1) and "Traceback" not in wrong.stderr
    assert not (tmp_path / "d").exists()
    bare = _cli(tmp_path, "store", "backup", "b.sqlite", "d")
    assert bare.returncode == 2 and "sqlcipher:///" in bare.stderr
    TinyDBEngine(str(tmp_path / "t.json")).insert("runs", {})
    assert _cli(tmp_path, "store", "backup", "t.json", "e").returncode == 2


def test_a_run_by_a_worker_of_its_own(tmp_path: Path) -> None:
    assert _cli(tmp_path, "init").returncode == 0
    store = ("--store", "sqlcipher:///enc.sqlite")
    ctx = AppContext.from_settings(
        f"sqlcipher:///{tmp_path / 'enc.sqlite'}", settings_path=tmp_path / "studio.json"
    )
    ctx.run_worker = False
    example = json.loads((tmp_path / "input.json").read_text())
    run_id = runs.start_run(ctx, "summary.json", example, dry_run=True)
    worker = subprocess.Popen(
        [sys.executable, "-m", "tyrocraft.cli", "worker", *store], cwd=tmp_path
    )
    try:
        deadline = time.monotonic() + 60
        while runs.get_run(ctx, run_id).status in ("queued", "running"):
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert runs.get_run(ctx, run_id).status == "succeeded"
    finally:
        worker.terminate()
        worker.wait(30)
        ctx.close()


def test_without_the_package_only_encrypted_stores_fail(tmp_path: Path) -> None:
    script = (
        "import sys; sys.modules['sqlcipher3'] = None\n"
        "from tyrocraft.core.nosql_engine import open_store\n"
        "open_store('a.sqlite').close()\n"
        "try: open_store('sqlcipher:///b.sqlite')\n"
        "except ValueError as e: print(e)\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, capture_output=True, text=True, timeout=60
    )
    assert "studio extra" in done.stdout, done.stderr
    assert not (tmp_path / "b.sqlite").exists()

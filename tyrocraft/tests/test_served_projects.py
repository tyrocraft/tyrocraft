"""Served projects: encrypted by default, with a key outside the project."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional
from unittest.mock import Mock

import pytest

pytest.importorskip("sqlcipher3")
pytest.importorskip("starlette")

import keyring  # noqa: E402
from keyring.backend import KeyringBackend  # noqa: E402
from keyring.backends import fail  # noqa: E402
from keyring.backends.chainer import ChainerBackend  # noqa: E402
from keyring.errors import KeyringLocked  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Conflict, Unavailable  # noqa: E402
from tyrocraft.application.project_settings import load_settings  # noqa: E402
from tyrocraft.core import sqlcipher_engine  # noqa: E402
from tyrocraft.core.nosql_engine import open_store  # noqa: E402
from tyrocraft.core.sqlcipher_engine import KEY_VARIABLE, key_file  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402
from tyrocraft.tests.test_studio_ui import _serving  # noqa: E402

SECRET = "ACME pays 4711 euros"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: Any) -> Iterator[Path]:
    """A new computer: nothing in the home folder; the working directory is elsewhere."""
    folder = tmp_path / "home"
    folder.mkdir()
    (tmp_path / "cwd").mkdir()
    monkeypatch.chdir(tmp_path / "cwd")
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.delenv("XDG_CONFIG_HOME")
    monkeypatch.setattr(cli, "_keep_token", Mock())
    yield folder


def _studio(monkeypatch: Any, *flags: str) -> TestClient:
    monkeypatch.setattr(cli, "_serve", served := Mock())
    cli.main(["studio", *flags])
    return TestClient(served.call_args.args[0])


def _ctx(http: TestClient) -> AppContext:
    ctx: AppContext = http.app.state.ctx  # type: ignore[attr-defined]
    return ctx


def test_a_new_computer_gets_an_encrypted_project(
    home: Path, monkeypatch: Any, capsys: Any
) -> None:
    http = _studio(monkeypatch)
    said = capsys.readouterr().err
    key = key_file()
    assert key == home / ".config" / "tyrocraft" / "store.key"
    assert str(key) in said and "nobody can read" in said
    assert key.read_text().strip() not in said
    assert key.stat().st_mode & 0o077 == 0
    ctx = _ctx(http)
    ctx.run_store().insert("runs", {"input": SECRET})
    access.add_user(ctx, "somebody-known", "runner")
    ctx.close()
    project = home / ".tyrocraft"
    names = {f.name for f in project.iterdir()}
    assert {"studio.json", "workflow_status.sqlite", "access.sqlite"} <= names
    for file in project.iterdir():  # a copy of the folder gives nothing away
        content = file.read_bytes()
        for text in (SECRET, key.read_text().strip(), "somebody-known"):
            assert text.encode() not in content, file
    http = _studio(monkeypatch)  # the next start opens it, and says nothing about a key
    assert "key" not in capsys.readouterr().err
    assert _ctx(http).run_store().find("runs")[0]["input"] == SECRET
    _ctx(http).close()


def _browser(http: TestClient, name: str) -> TestClient:
    """A browser in which ``name`` is logged in."""
    browser = TestClient(http.app, headers={"origin": "http://127.0.0.1"})
    code = access.login_link(_ctx(http), name).path.rpartition("/")[2]
    assert browser.post("/api/session", json={"code": code}).status_code == 200
    return browser


def test_a_super_admin_is_told_to_back_up_the_key_until_they_did(
    home: Path, monkeypatch: Any
) -> None:
    http = _studio(monkeypatch)
    ctx = _ctx(http)
    access.add_user(ctx, "boss", "super_admin")
    access.add_user(ctx, "other", "super_admin")
    access.add_user(ctx, "alex", "admin")
    boss, other, alex = (_browser(http, name) for name in ("boss", "other", "alex"))

    def told(browser: TestClient) -> Any:
        return browser.get("/api/session").json()["back_up_key"]

    assert told(boss) == told(other) == str(key_file())
    assert told(alex) is None and told(TestClient(http.app)) is None
    assert boss.put("/api/session", json={"claim_requests": True}).json()["back_up_key"]
    assert boss.put("/api/session", json={}).status_code == 400
    assert alex.put("/api/session", json={"key_backed_up": True}).status_code == 403
    assert boss.put("/api/session", json={"key_backed_up": "x"}).status_code in (400, 422)
    answer = boss.put("/api/session", json={"key_backed_up": True}).json()
    assert answer["back_up_key"] is None and answer["claim_requests"] is True
    assert told(boss) is None and told(other)
    monkeypatch.setenv(KEY_VARIABLE, key_file().read_text().strip())
    assert told(other) is None  # who sets it knows it
    ctx.close()


class _Keychain(KeyringBackend):
    """A keychain in memory; ``broken`` names what fails."""

    priority = 5  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.kept: Dict[Any, str] = {}
        self.broken = ""
        self.asked = 0

    def _check(self, action: str) -> None:
        if self.broken == action:
            raise KeyringLocked("locked")

    def get_password(self, service: str, username: str) -> Optional[str]:
        self._check("get")
        self.asked += 1
        return self.kept.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._check("set")
        self.kept[service, username] = password if self.broken != "forgets" else "x"

    def delete_password(self, service: str, username: str) -> None:
        self._check("delete")
        del self.kept[service, username]


def _another_process() -> None:
    sqlcipher_engine._read.clear()


@pytest.fixture
def keychain(monkeypatch: Any) -> Iterator[_Keychain]:
    backend, before = _Keychain(), keyring.get_keyring()
    _another_process()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(before)
    _another_process()


def test_the_key_moves_to_the_keychain_and_back(
    home: Path, monkeypatch: Any, capsys: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    key = key_file().read_text().strip()
    capsys.readouterr()
    cli.main(["store", "key", "--to-keychain"])
    assert "keychain" in capsys.readouterr().out
    assert key not in key_file().read_text() and list(keychain.kept.values()) == [key]
    assert key_file().stat().st_mode & 0o077 == 0
    asked = keychain.asked
    cli.main(["store", "key", "--to-keychain"])  # again: nothing changes
    cli.main(["runs", "list"])
    _ctx(_studio(monkeypatch)).close()
    assert keychain.asked <= asked + 1 and len(keychain.kept) == 1
    cli.main(["init", "--served", "second"])  # makes no other key
    assert list(keychain.kept.values()) == [key] and "keychain:" in key_file().read_text()
    capsys.readouterr()
    cli.main(["store", "key", "--show"])
    assert capsys.readouterr().out.strip() == key
    cli.main(["store", "key", "--to-file"])
    assert key_file().read_text().strip() == key and not keychain.kept
    assert str(key_file()) in capsys.readouterr().out
    cli.main(["store", "key", "--to-file"])
    cli.main(["runs", "list"])


@pytest.mark.parametrize(
    "broken", ["set", "get", "forgets", "none", "plain", "chain", "not installed"]
)
def test_a_keychain_that_fails_leaves_the_key_in_its_file(
    home: Path, monkeypatch: Any, capsys: Any, keychain: _Keychain, broken: str
) -> None:
    _ctx(_studio(monkeypatch)).close()
    key = key_file().read_text()
    keychain.broken = broken
    if broken == "none":
        keyring.set_keyring(fail.Keyring())
    elif broken == "plain":  # as keyrings.alt, which writes a file
        monkeypatch.setattr(_Keychain, "priority", 0.5)
    elif broken == "chain":  # of several that write files
        monkeypatch.setattr(_Keychain, "priority", 0.5)
        monkeypatch.setattr(ChainerBackend, "backends", [keychain, keychain])
        keyring.set_keyring(ChainerBackend())
    elif broken == "not installed":
        monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(SystemExit):
        cli.main(["store", "key", "--to-keychain"])
    said = capsys.readouterr().err
    assert "keychain" in said and key.strip() not in said
    assert key_file().read_text() == key
    assert not keychain.kept  # no entry is left
    cli.main(["runs", "list"])


@pytest.mark.parametrize("lost", ["entry", "locked", "not installed"])
def test_a_key_that_the_keychain_doesnt_give_is_never_replaced(
    home: Path, monkeypatch: Any, capsys: Any, keychain: _Keychain, lost: str
) -> None:
    _ctx(_studio(monkeypatch)).close()
    key = key_file().read_text()
    cli.main(["store", "key", "--to-keychain"])
    marker = key_file().read_text()
    _another_process()
    if lost == "entry":
        keychain.kept.clear()
    elif lost == "locked":
        keychain.broken = "get"
    else:
        monkeypatch.setitem(sys.modules, "keyring", None)
    for command in (
        ["studio"],
        ["runs", "list"],
        ["init", "--served", "new"],
        ["store", "key", "--to-file"],
    ):
        capsys.readouterr()
        with pytest.raises(SystemExit):
            cli.main(command)
        assert "keychain" in capsys.readouterr().err, command
        assert key_file().read_text() == marker, command
    key_file().write_text(key)  # the copy that somebody kept
    cli.main(["runs", "list"])


def test_a_running_studio_goes_on_when_the_key_is_moved(
    home: Path, monkeypatch: Any, keychain: _Keychain
) -> None:
    http = _studio(monkeypatch, "--no-login")
    assert http.get("/api/runs").status_code == 200
    fingerprint = sqlcipher_engine._fingerprint(key_file().read_text().strip())
    key_file().write_text(f"keychain:{'0' * 16}:{fingerprint}\n")  # as a command that moved it
    keychain.broken = "get"  # it runs where the keychain is locked
    assert http.get("/api/runs").status_code == 200
    _ctx(http).close()


def test_a_process_doesnt_take_an_earlier_key_for_the_one_in_the_keychain(
    home: Path, monkeypatch: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()  # this process has read a key
    other = "ab" * 32
    keychain.kept["tyrocraft", "0" * 16] = other
    fingerprint = sqlcipher_engine._fingerprint(other)
    key_file().write_text(f"keychain:{'0' * 16}:{fingerprint}\n")
    assert sqlcipher_engine.store_key() == other
    assert sqlcipher_engine.move_to_file() and key_file().read_text().strip() == other


def test_a_failed_write_leaves_no_copy_of_the_key(
    home: Path, monkeypatch: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    cli.main(["store", "key", "--to-keychain"])
    with monkeypatch.context() as patched:
        patched.setattr("os.fsync", Mock(side_effect=OSError(28, "full")))
        with pytest.raises(SystemExit):
            cli.main(["store", "key", "--to-file"])
    assert keychain.kept and not list(key_file().parent.glob(".store.key.[0-9]*"))


def test_the_file_behind_a_link_is_changed(
    home: Path, monkeypatch: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    key, kept = key_file().read_text(), home / "kept.key"
    key_file().rename(kept)
    key_file().symlink_to(kept)
    cli.main(["store", "key", "--to-keychain"])
    assert key_file().is_symlink() and "keychain:" in kept.read_text()
    cli.main(["store", "key", "--to-file"])
    assert key_file().is_symlink() and kept.read_text() == key


def test_a_variable_that_names_the_file_follows_it_to_the_keychain(
    home: Path, monkeypatch: Any, capsys: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    key = key_file().read_text()
    cli.main(["store", "key", "--to-keychain"])
    other = key_file().parent / ".." / "tyrocraft" / "store.key"
    monkeypatch.setenv(KEY_VARIABLE, f"file:{other}")
    _another_process()
    capsys.readouterr()
    cli.main(["store", "key", "--show"])
    assert capsys.readouterr().out == key
    cli.main(["store", "key"])
    assert "keychain" in capsys.readouterr().out


def test_a_file_that_cant_be_written_leaves_no_entry(
    home: Path, monkeypatch: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    monkeypatch.setattr(sqlcipher_engine, "write_private", Mock(side_effect=PermissionError("no")))
    with pytest.raises(SystemExit):
        cli.main(["store", "key", "--to-keychain"])
    assert not keychain.kept


def test_the_variable_isnt_moved(
    home: Path, monkeypatch: Any, capsys: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    monkeypatch.setenv(KEY_VARIABLE, "cd" * 32)
    for flag in ("--to-keychain", "--to-file"):
        with pytest.raises(SystemExit):
            cli.main(["store", "key", flag])
        assert KEY_VARIABLE in capsys.readouterr().err
    assert not keychain.kept


def test_an_entry_that_cant_be_deleted_is_named(
    home: Path, monkeypatch: Any, caplog: Any, keychain: _Keychain
) -> None:
    _ctx(_studio(monkeypatch)).close()
    key = key_file().read_text()
    cli.main(["store", "key", "--to-keychain"])
    keychain.broken = "delete"
    cli.main(["store", "key", "--to-file"])
    assert key_file().read_text() == key and "may still be in the system's keychain" in caplog.text


def test_a_store_without_encryption_has_no_key_to_back_up(home: Path, monkeypatch: Any) -> None:
    http = _studio(monkeypatch, "--store", "plain.sqlite")
    access.add_user(_ctx(http), "boss", "super_admin")
    assert _browser(http, "boss").get("/api/session").json()["back_up_key"] is None
    _ctx(http).close()


#: The home folder outside the tests, where Playwright may have its browsers
_HOME = str(Path.home())


@needs_browser
def test_the_notice_about_the_key(home: Path, monkeypatch: Any) -> None:
    http = _studio(monkeypatch)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))  # the key stays there
    monkeypatch.setenv("HOME", _HOME)
    ctx = _ctx(http)
    access.add_user(ctx, "boss", "super_admin")
    link = access.login_link(ctx, "boss").path
    with _serving(http.app) as url:
        found = in_browser(
            url,
            f"""
            await open({json.dumps(link)});
            const notice = page.locator("#key-notice .notice");
            await notice.waitFor();
            const text = await notice.innerText();
            if ({json.dumps(os.environ.get("STUDIO_SHOTS", ""))}) await page.screenshot({{ path: {json.dumps(os.environ.get("STUDIO_SHOTS", "") + "/key.png")} }});
            await open("#/settings");
            await notice.waitFor();
            await notice.getByRole("button", {{ name: "I have a copy" }}).click();
            await notice.waitFor({{ state: "detached" }});
            await page.reload();
            await until(async () => (await page.locator("#me").innerHTML()).includes("boss"));
            return {{ text, left: await notice.count() }};
            """,
        )
    assert str(key_file()) in found["text"] and "store key --show" in found["text"]
    assert key_file().read_text().strip() not in found["text"]
    assert found["left"] == 0


def test_a_missing_key_is_named_and_never_replaced(
    home: Path, monkeypatch: Any, capsys: Any
) -> None:
    _ctx(_studio(monkeypatch)).close()
    kept = key_file().read_text()
    key_file().unlink()
    capsys.readouterr()
    for command in (["studio"], ["runs", "list"], ["users", "list"], ["store", "key"]):
        with pytest.raises(SystemExit):
            cli.main(command)
        said = capsys.readouterr().err
        assert str(key_file()) in said, command
        if command != ["store", "key"]:
            assert "workflow_status.sqlite" in said, command
        assert not key_file().exists(), command
    key_file().write_text("ab" * 32)
    with pytest.raises(SystemExit):
        cli.main(["runs", "list"])
    assert "isn't that of" in capsys.readouterr().err
    key_file().write_text(kept)
    cli.main(["runs", "list"])


def test_the_variable_wins_and_store_key_shows_it(
    home: Path, monkeypatch: Any, capsys: Any
) -> None:
    _ctx(_studio(monkeypatch)).close()
    capsys.readouterr()
    cli.main(["store", "key"])
    assert str(key_file()) in capsys.readouterr().out
    cli.main(["store", "key", "--show"])
    assert capsys.readouterr().out == key_file().read_text()
    monkeypatch.setenv(KEY_VARIABLE, "cd" * 32)
    cli.main(["store", "key"])
    assert KEY_VARIABLE in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["runs", "list"])


def test_a_key_that_others_can_read_is_put_right(home: Path, monkeypatch: Any, caplog: Any) -> None:
    _ctx(_studio(monkeypatch)).close()
    key_file().chmod(0o644)
    cli.main(["runs", "list"])
    assert key_file().stat().st_mode & 0o077 == 0 and "Others could read" in caplog.text


def test_a_second_project_uses_the_same_key(home: Path, monkeypatch: Any, capsys: Any) -> None:
    cli.main(["init", "--served", "a"])
    key = key_file().read_text()
    cli.main(["init", "--served", "b"])
    assert key_file().read_text() == key
    assert load_settings(Path("a/studio.json")).store == "sqlcipher:///studio.sqlite"
    with pytest.raises(SystemExit):
        cli.main(["init", "--served", "a"])
    http = _studio(monkeypatch, "--settings", "b/studio.json")
    assert Path("b/studio.sqlite").is_file()
    _ctx(http).close()


def test_projects_of_earlier_versions_open_unchanged(home: Path, monkeypatch: Any) -> None:
    folder = home / ".tyrocraft"
    folder.mkdir()
    earlier = {"store": "sqlite:///workflow_status.sqlite", "assets": "store"}
    (folder / "studio.json").write_text(json.dumps(earlier))
    http = _studio(monkeypatch)
    _ctx(http).run_store().insert("runs", {"n": 1})
    _ctx(http).close()
    with open_store(folder / "workflow_status.sqlite") as plain:
        assert plain.count("runs") == 1
    assert (folder / "access.sqlite").read_bytes().startswith(b"SQLite format 3")
    assert not key_file().exists()


@pytest.mark.parametrize("with_settings", [False, True])
def test_the_volume_of_an_earlier_container(
    home: Path, monkeypatch: Any, with_settings: bool
) -> None:
    data = Path("data").resolve()
    data.mkdir()
    with open_store(data / "studio.sqlite") as plain:
        plain.insert("runs", {"n": 1})
    if with_settings:  # saved on the Settings page there
        saved = {"store": f"sqlite:///{data}/studio.sqlite", "assets": "store", "max_jobs": 2}
        (data / "studio.json").write_text(json.dumps(saved))
    monkeypatch.setenv(KEY_VARIABLE, "file:/run/secrets/tyrocraft_store_key")  # of the image
    http = _studio(monkeypatch, "--settings", str(data / "studio.json"))
    ctx = _ctx(http)
    assert ctx.run_store().count("runs") == 1 and ctx.settings.assets == "store"
    assert ctx.settings.max_jobs == (2 if with_settings else None)
    ctx.close()


def test_the_container_needs_a_key(home: Path, monkeypatch: Any, capsys: Any) -> None:
    secret = Path("secret").resolve()
    monkeypatch.setenv(KEY_VARIABLE, f"file:{secret}")
    Path("data").mkdir()
    settings = ["--settings", "data/studio.json"]
    with pytest.raises(SystemExit):
        _studio(monkeypatch, *settings)
    said = capsys.readouterr().err
    assert str(secret) in said and "openssl rand -hex 32" in said and "sqlite:///" in said
    assert list(Path("data").iterdir()) == [] and not key_file().exists()
    secret.write_text("ef" * 32)
    _ctx(_studio(monkeypatch, *settings)).close()
    monkeypatch.setenv(KEY_VARIABLE, "file:/nowhere")  # or without encryption
    Path("other").mkdir()
    plain = ["--store", "sqlite:///other/plain.sqlite", "--assets", "store"]
    _ctx(_studio(monkeypatch, *plain)).close()


def test_without_the_package_the_command_line_says_so(home: Path) -> None:
    script = (
        "import sys; sys.modules['sqlcipher3'] = None\n"
        "from tyrocraft.cli import main; main(sys.argv[1:])"
    )
    environment = {**os.environ, "HOME": str(home)}
    for command in (["init", "--served", "x"], ["users", "add", "alex"]):
        done = subprocess.run(
            [sys.executable, "-c", script, *command],
            capture_output=True,
            text=True,
            timeout=60,
            env=environment,
        )
        assert done.returncode == 2 and "studio extra" in done.stderr, done.stderr
    assert not key_file().exists() and not Path("x/studio.json").exists()


def test_a_project_with_files_is_for_one_person(home: Path, monkeypatch: Any) -> None:
    monkeypatch.setattr(access, "FILE_PROJECT_USERS", 1)
    cli.main(["init", "p"])
    ctx = AppContext.from_settings(settings_path=Path("p/studio.json"))
    access.add_user(ctx, "alex", "admin")
    with pytest.raises(Conflict, match="served"):
        access.add_user(ctx, "bo", "runner")
    assert access.local_user(ctx) is not None  # whoever starts the Studio gets in
    ctx.close()


def _plain_users(count: int) -> Path:
    """A served project whose users aren't encrypted yet."""
    cli.main(["init", "--served", "p"])
    ctx = AppContext.from_settings("sqlite:///p/x.sqlite", settings_path=Path("p/studio.json"))
    store = ctx.access.store(create=True)
    assert store is not None
    store.insert_many("users", [{"user_id": str(n), "name": f"user{n}"} for n in range(count)])
    ctx.close()
    return Path("p/access.sqlite").resolve()


def test_processes_that_encrypt_the_users_at_once(home: Path) -> None:
    file = _plain_users(2000)
    script = (
        "import sys; from tyrocraft.application.access import Access\n"
        "print(Access(sys.argv[1]).store().count('users'))"
    )
    command = [sys.executable, "-c", script, f"sqlcipher:///{file}"]
    started = [
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(4)
    ]
    for process in started:
        out, err = process.communicate(timeout=60)
        assert out.strip() == "2000", err
    assert b"user1999" not in file.read_bytes()


def test_users_in_use_are_not_encrypted(home: Path) -> None:
    file = _plain_users(1)
    script = (
        "import sys, time; from tyrocraft.core.nosql_engine import open_store\n"
        "s = open_store(sys.argv[1]); print('open', flush=True); sys.stdin.read()\n"
        "s.insert('users', {'name': 'late'})"
    )
    other = subprocess.Popen(
        [sys.executable, "-c", script, str(file)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert other.stdout is not None
    assert other.stdout.readline() == "open\n"
    users = access.Access(f"sqlcipher:///{file}")
    with pytest.raises(Unavailable, match="another process uses") as refused:
        users.store()
    # Whoever sends a wrong token reads it, too: which file, but not where
    assert file.name in refused.value.message and str(file.parent) not in refused.value.message
    other.communicate("", timeout=30)
    store = users.store()
    assert store is not None and store.count("users") == 2
    users.close()


def test_only_the_studio_creates_a_project_that_is_named(home: Path, capsys: Any) -> None:
    for command in (["worker"], ["users", "add", "alex"]):
        with pytest.raises(SystemExit):
            cli.main([*command, "--settings", "typo/studio.json"])
        assert "store: not set" in capsys.readouterr().err
    assert not Path("typo").exists()


def test_an_empty_file_is_no_earlier_store(home: Path) -> None:
    Path("p").mkdir()
    Path("p/studio.sqlite").touch()
    cli.main(["init", "--served", "p"])
    assert load_settings(Path("p/studio.json")).store == "sqlcipher:///studio.sqlite"


def test_users_stay_encrypted_when_the_store_is_not_any_more(home: Path) -> None:
    cli.main(["init", "--served", "p"])
    ctx = AppContext.from_settings(settings_path=Path("p/studio.json"))
    access.add_user(ctx, "alex", "admin")
    ctx.close()
    back = AppContext.from_settings("sqlite:///p/plain.sqlite", settings_path=Path("p/studio.json"))
    assert [u["name"] for u in back.access.users()] == ["alex"]
    back.close()


def _run(*args: str, cwd: Optional[Path] = None) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "tyrocraft.cli", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout


def test_moving_from_files_to_a_served_project(home: Path) -> None:
    """The steps of docs/guide/stores.md, from start to end."""
    _run("init", "old")
    old = Path("old")
    (old / "prompts" / "tone.md").write_text("Be kind.")
    (old / "mcp.json").write_text('{"mcpServers": {"mine": {"command": "x"}}}')
    settings: Dict[str, Any] = json.loads((old / "studio.json").read_text())
    (old / "studio.json").write_text(json.dumps({**settings, "mcp": "mcp.json", "max_jobs": 2}))
    _run("runs", "start", "summary.json", "--input", "input.json", "--dry-run", cwd=old)
    [run] = json.loads(_run("runs", "list", "--json", cwd=old))["runs"]
    ctx = AppContext.from_settings(settings_path=old / "studio.json")
    from tyrocraft.core import NodeMemory

    NodeMemory(store=ctx.run_store()).propose("single_task_summary", "summarize", "Be brief.", "r")
    access.add_user(ctx, "alex", "admin")
    ctx.close()

    steps: List[List[str]] = [
        ["init", "--served", "../new"],
        ["store", "copy", "sqlcipher:///../new/studio.sqlite"],
    ]
    for step in steps:
        _run(*step, cwd=old)
    Path("new/settings.json").write_text(_run("settings", "export", cwd=old))
    new = Path("new")
    folders = ["--workflows", "../old/workflows", "--prompts", "../old/prompts"]
    _run("assets", "import", *folders, "--schemas", "../old/schemas", cwd=new)
    _run("settings", "import", "settings.json", cwd=new)
    shutil.copy(old / "access.sqlite", new)
    shutil.rmtree(old)

    assert json.loads(_run("runs", "get", run["run_id"], "--json", cwd=new))["nodes"]
    listed = json.loads(_run("workflows", "list", "--json", cwd=new))["workflows"]
    assert "summary.json" in {w["file"] for w in listed}
    assert json.loads(_run("lessons", "list", "--json", cwd=new))["lessons"]
    view = json.loads(_run("settings", "get", "--json", cwd=new))["settings"]
    assert view["max_jobs"] == 2 and "mine" in view["mcp"]
    users = json.loads(_run("users", "list", "--json", cwd=new))["users"]
    assert [u["name"] for u in users] == ["alex"]
    assert b"alex" not in (new / "access.sqlite").read_bytes()  # encrypted on the way
    _run("users", "add", "bo", "--role", "runner", cwd=new)

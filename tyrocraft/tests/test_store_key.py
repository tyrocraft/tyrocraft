"""The key of encrypted stores: entered by a person, never written to a file."""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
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
from tyrocraft.core import sqlcipher_engine as engine  # noqa: E402
from tyrocraft.core.nosql_engine import StoreKeyError, open_store  # noqa: E402
from tyrocraft.core.sqlcipher_engine import KEY_VARIABLE, KeyQuestion  # noqa: E402
from tyrocraft.studio.unlock import Unlock  # noqa: E402
from tyrocraft.tests.helpers import in_browser, needs_browser  # noqa: E402

KEY, OTHER = "12" * 32, "cd" * 32
CODE = "the-code-of-the-link"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: Any) -> Iterator[Path]:
    """A computer that has no key, and nobody to ask for one."""
    folder = tmp_path / "home"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.setenv("HOME", str(folder))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(folder / "config"))
    monkeypatch.delenv(KEY_VARIABLE)
    monkeypatch.setattr(cli, "_keep_token", Mock())
    engine.forget_key()
    yield folder
    engine.forget_key()
    engine.ask_with(None)


@pytest.fixture
def typed(monkeypatch: Any) -> List[str]:
    """A terminal, and what somebody enters there: ``NEW`` is the new key that it shows."""
    answers: List[str] = []
    said: List[str] = []

    def say(text: str) -> None:
        said.append(text)
        print(text, file=sys.stderr)

    def answer(_: str) -> str:
        if not answers:
            raise EOFError
        given = answers.pop(0)
        return re.findall(r"[0-9a-f]{64}", "\n".join(said))[-1] if given == "NEW" else given

    monkeypatch.setattr(cli, "_say", say)
    monkeypatch.setattr(cli, "_at_terminal", lambda: True)
    monkeypatch.setattr("getpass.getpass", answer)
    return answers


def _project(typed: List[str]) -> Path:
    """An encrypted project with ``KEY``, made by another process."""
    typed[:] = [KEY, KEY]
    cli.main(["init", "--served", "."])
    with open_store(f"sqlcipher:///{Path('studio.sqlite').resolve()}") as store:
        store.insert("runs", {"n": 1})
    assert typed == []
    engine.forget_key()
    return Path("studio.sqlite").resolve()


def _files_with(text: str, folder: Path) -> List[Path]:
    return [f for f in folder.rglob("*") if f.is_file() and text.encode() in f.read_bytes()]


def test_a_new_key_is_shown_once_and_entered_again(
    home: Path, typed: List[str], capsys: Any
) -> None:
    typed[:] = ["", "x" * 64, "NEW"]
    cli.main(["init", "--served", "p"])
    said = capsys.readouterr().err
    made = re.findall(r"[0-9a-f]{64}", said)
    assert len(made) == 1 and "password manager" in said and "64 hexadecimal digits" in said
    assert "not kept on this computer" in said
    assert _files_with(made[0], home) == []
    engine.forget_key()
    typed[:] = [OTHER, made[0]]
    cli.main(["runs", "list", "--settings", "p/studio.json"])
    assert "isn't the key of" in capsys.readouterr().err and typed == []


def test_the_key_of_another_project_is_entered_twice(home: Path, typed: List[str]) -> None:
    typed[:] = [KEY, OTHER, KEY, KEY]
    cli.main(["init", "--served", "p"])
    assert typed == [] and engine.store_key() == KEY


def test_whoever_gives_up_creates_nothing(home: Path, typed: List[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["init", "--served", "p"])
    assert not Path("p/studio.json").exists() and not list(home.rglob("*.sqlite"))


def test_without_anybody_to_ask_commands_say_what_to_do(
    home: Path, typed: List[str], monkeypatch: Any, capsys: Any
) -> None:
    store = _project(typed)
    before = store.read_bytes()
    monkeypatch.setattr(cli, "_at_terminal", lambda: False)
    for command in (["runs", "list"], ["users", "list"], ["worker"], ["init", "--served", "x"]):
        capsys.readouterr()
        with pytest.raises(SystemExit):
            cli.main(command)
        said = capsys.readouterr().err
        assert KEY_VARIABLE in said and "There is no key" in said, command
    assert store.read_bytes() == before and not Path("x/studio.json").exists()
    monkeypatch.setenv(KEY_VARIABLE, KEY)
    cli.main(["runs", "list"])
    monkeypatch.setenv(KEY_VARIABLE, OTHER)
    with pytest.raises(SystemExit):
        cli.main(["runs", "list"])
    assert "isn't that of" in capsys.readouterr().err


def test_the_file_of_an_earlier_version_isnt_read(
    home: Path, typed: List[str], monkeypatch: Any, capsys: Any
) -> None:
    _project(typed)
    earlier = home / "config" / "tyrocraft" / "store.key"
    earlier.parent.mkdir(parents=True, exist_ok=True)
    earlier.write_text(KEY)
    typed[:] = [KEY]
    cli.main(["runs", "list"])
    said = capsys.readouterr().err
    assert typed == [] and str(earlier) in said and "delete the file" in said and KEY not in said
    engine.forget_key()
    monkeypatch.setattr(cli, "_at_terminal", lambda: False)
    with pytest.raises(SystemExit):
        cli.main(["runs", "list"])
    assert str(earlier) in capsys.readouterr().err and earlier.read_text() == KEY


def test_store_key_says_where_it_comes_from(home: Path, monkeypatch: Any, capsys: Any) -> None:
    cli.main(["store", "key"])
    assert "isn't kept on this computer" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["store", "key", "--show"])
    monkeypatch.setenv(KEY_VARIABLE, OTHER)
    capsys.readouterr()
    cli.main(["store", "key"])
    said = capsys.readouterr().out
    assert KEY_VARIABLE in said and OTHER not in said
    cli.main(["store", "key", "--show"])
    assert capsys.readouterr().out.strip() == OTHER


def test_a_store_that_isnt_encrypted_asks_for_nothing(home: Path) -> None:
    with open_store("sqlite:///plain.sqlite") as plain:
        plain.insert("runs", {"n": 1})
    engine.ask_with(Mock(side_effect=AssertionError))
    with pytest.raises(StoreKeyError, match="isn't encrypted"):
        open_store("sqlcipher:///plain.sqlite")


# --- The page before the Studio starts ---


def _page(question: KeyQuestion, *hosts: str, login: bool = True, client: str = "127.0.0.1") -> Any:
    unlock = Unlock(question, CODE, login)
    unlock.stop = Mock()
    origin = {"origin": "http://127.0.0.1"}
    http = TestClient(unlock.app(hosts), headers=origin)
    http._transport.client = (client, 50000)  # type: ignore[attr-defined]
    return unlock, http


def test_only_the_right_key_unlocks(home: Path, typed: List[str]) -> None:
    store = _project(typed)
    unlock, http = _page(KeyQuestion(store))
    assert "Enter the key" in http.get("/").text
    for path in ("/api/session", "/api/runs", "/health"):
        assert http.get(path).status_code == 503, path
    assert http.post("/mcp", json={}).status_code == 503
    for key in ("", "x", OTHER, 5, [KEY]):
        answer = http.post("/api/unlock", json={"key": key})
        assert answer.status_code == 422 and str(store) not in answer.text, key
    assert http.post("/api/unlock", json={"key": KEY * 100}).status_code == 413
    for body in (b"", b"[]", b"5", b"{"):
        assert http.post("/api/unlock", content=body).status_code == 400, body
    assert not unlock.key and not unlock.stop.called
    answer = http.post("/api/unlock", json={"key": f" {KEY}\n"})  # a colleague, with the key
    assert answer.status_code == 200 and answer.json() == {"next": ""}
    assert (unlock.key, unlock.with_code) == (KEY, False) and unlock.stop.called
    assert http.post("/api/unlock", json={"key": KEY}).status_code == 409


def test_whoever_starts_the_studio_is_logged_in_with_their_link(
    home: Path, typed: List[str]
) -> None:
    unlock, http = _page(KeyQuestion(_project(typed)))
    answer = http.post("/api/unlock", json={"key": KEY, "code": CODE})
    assert answer.json() == {"next": f"#/login/{CODE}"} and unlock.with_code


def test_only_whoever_starts_the_studio_makes_the_new_key(home: Path) -> None:
    unlock, http = _page(KeyQuestion(home / "new.sqlite"))
    for sent in ({}, {"code": "x"}, {"code": None}):
        told = http.post("/api/unlock", json=sent)
        assert told.json() == {"new": True, "known": False, "path": "", "hint": ""}
        assert http.post("/api/unlock", json={**sent, "key": KEY}).status_code == 403
    assert not unlock.key
    assert http.post("/api/unlock", json={"code": CODE, "key": KEY}).status_code == 200
    assert unlock.key == KEY


def test_other_sites_and_computers_are_refused(home: Path) -> None:
    question = KeyQuestion(home / "new.sqlite")
    sent = {"code": CODE, "key": KEY}
    unlock, http = _page(question)
    for headers in ({"origin": "http://evil.example"}, {"sec-fetch-site": "cross-site"}):
        assert http.post("/api/unlock", json=sent, headers=headers).status_code == 403
    assert http.post("/api/unlock", json=sent, headers={"host": "evil.example"}).status_code == 421
    assert http.get("/").headers["cache-control"] == "no-store"
    assert "frame-ancestors" in http.get("/").headers["content-security-policy"]
    _, away = _page(question, login=False, client="192.0.2.7")
    assert away.get("/").status_code == away.post("/api/unlock", json=sent).status_code == 403
    assert not unlock.key


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Studio:
    """``tyrocraft studio`` as a process of its own, as people start it."""

    def __init__(self, home: Path, *flags: str) -> None:
        self.url = f"http://127.0.0.1:{(port := _free_port())}"
        self.log = home.parent / f"log-{port}"
        command = [sys.executable, "-m", "tyrocraft.cli", "studio", "--port", str(port), *flags]
        with self.log.open("w") as log:
            self.process = subprocess.Popen(command, stdout=log, stderr=log, cwd=home)

    def link(self) -> str:
        """The first link that it prints, once its server answers."""
        for _ in range(300):
            if found := re.search(r"http\S+(#/login/\S+)", self.log.read_text()):
                try:
                    socket.create_connection(
                        ("127.0.0.1", int(self.url.rpartition(":")[2]))
                    ).close()
                    return found[1]
                except OSError:
                    pass
            time.sleep(0.1)
        raise AssertionError(self.log.read_text())

    def stop(self) -> int:
        self.process.send_signal(signal.SIGINT)
        return self.process.wait(20)


#: The home folder outside the tests, where Playwright may have its browsers
_HOME = str(Path.home())


@needs_browser
def test_from_the_new_key_to_the_next_start(home: Path, monkeypatch: Any) -> None:
    studio = _Studio(home, "--no-browser")
    try:
        link = studio.link()
        monkeypatch.setenv("HOME", _HOME)
        made = in_browser(
            studio.url,
            f"""
            await open({json.dumps(link)});
            const made = await page.locator("#made").innerText();
            await page.fill("#key", {json.dumps(OTHER)});
            await page.click("#send");
            await until(async () => (await page.innerText("#error")).includes("isn't the new key"));
            await page.fill("#key", made);
            await page.click("#send");
            await page.locator("#me details").waitFor();
            return made;
            """,
        )
    finally:
        assert studio.stop() == 0
    assert re.fullmatch(r"[0-9a-f]{64}", made)
    assert _files_with(made, home) == [] and made not in studio.log.read_text()
    monkeypatch.setenv("HOME", str(home))
    studio = _Studio(home, "--no-browser")
    try:
        link = studio.link()
        monkeypatch.setenv("HOME", _HOME)
        found = in_browser(
            studio.url,
            f"""
            await open("#/runs");
            await page.fill("#key", {json.dumps(OTHER)});
            await page.click("#send");
            await until(async () => (await page.innerText("#error")).includes("isn't the key"));
            await page.fill("#key", {json.dumps(made)});
            await page.click("#send"); // without the link: then comes the login
            await page.getByLabel("Personal token").waitFor();
            return {{ shown: await page.locator("#made").count() }};
            """,
        )
    finally:
        assert studio.stop() == 0
    assert found["shown"] == 0 and "Log in as" in studio.log.read_text()


def test_ctrl_c_ends_the_studio_that_waits(home: Path) -> None:
    studio = _Studio(home, "--no-browser")
    studio.link()
    assert studio.stop() == 0
    assert "Traceback" not in studio.log.read_text()
    assert not list(home.rglob("*.sqlite")) and not list(home.rglob("studio.json"))


# --- The system's keychain, for whoever wants it ---


class _Keychain(KeyringBackend):
    """A keychain in memory; ``broken`` names what fails."""

    priority = 5  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.kept: Dict[Any, str] = {}
        self.broken = ""

    def _check(self, action: str) -> None:
        if self.broken == action:
            raise KeyringLocked("locked")

    def get_password(self, service: str, username: str) -> Optional[str]:
        self._check("get")
        return self.kept.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._check("set")
        self.kept[service, username] = password if self.broken != "forgets" else "x"

    def delete_password(self, service: str, username: str) -> None:
        self._check("delete")
        del self.kept[service, username]


@pytest.fixture
def keychain(monkeypatch: Any) -> Iterator[_Keychain]:
    backend, before = _Keychain(), keyring.get_keyring()
    keyring.set_keyring(backend)
    yield backend
    keyring.set_keyring(before)


def test_the_key_goes_to_the_keychain_and_back(
    home: Path, typed: List[str], capsys: Any, keychain: _Keychain
) -> None:
    _project(typed)
    typed[:] = [OTHER, KEY]  # the store here tells which one is right
    cli.main(["store", "key", "--to-keychain"])
    assert list(keychain.kept.values()) == [KEY] and typed == []
    assert "keychain" in capsys.readouterr().out and _files_with(KEY, home) == []
    engine.forget_key()
    cli.main(["runs", "list"])  # asks nobody
    capsys.readouterr()
    cli.main(["store", "key", "--show"])
    assert capsys.readouterr().out.strip() == KEY
    cli.main(["store", "key", "--to-keychain"])
    assert len(keychain.kept) == 1
    typed[:] = [OTHER]
    with pytest.raises(SystemExit):  # whoever has no copy would lose the data
        cli.main(["store", "key", "--from-keychain"])
    assert list(keychain.kept.values()) == [KEY]
    typed[:] = [KEY]
    cli.main(["store", "key", "--from-keychain"])
    assert not keychain.kept and not engine.keychain_file().exists()
    engine.forget_key()
    typed[:] = [KEY]
    cli.main(["runs", "list"])
    assert typed == []


@pytest.mark.parametrize(
    "broken", ["set", "get", "forgets", "none", "plain", "chain", "not installed", "disk"]
)
def test_a_keychain_that_doesnt_keep_the_key(
    home: Path, monkeypatch: Any, typed: List[str], capsys: Any, keychain: _Keychain, broken: str
) -> None:
    _project(typed)
    typed[:] = [KEY]
    keychain.broken = broken
    if broken == "none":
        keyring.set_keyring(fail.Keyring())
    elif broken == "plain":  # such as a file without encryption
        monkeypatch.setattr(_Keychain, "priority", 0.5)
    elif broken == "chain":  # of several that write files
        monkeypatch.setattr(_Keychain, "priority", 0.5)
        monkeypatch.setattr(ChainerBackend, "backends", [keychain, keychain])
        keyring.set_keyring(ChainerBackend())
    elif broken == "not installed":
        monkeypatch.setitem(sys.modules, "keyring", None)
    elif broken == "disk":
        monkeypatch.setattr(engine, "write_private", Mock(side_effect=PermissionError("no")))
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["store", "key", "--to-keychain"])
    said = capsys.readouterr().err
    assert ("no" if broken == "disk" else "keychain") in said and KEY not in said
    assert not engine.keychain_file().exists() and not keychain.kept


@pytest.mark.parametrize("lost", ["entry", "locked", "not installed"])
def test_a_key_that_the_keychain_doesnt_give(
    home: Path, monkeypatch: Any, typed: List[str], capsys: Any, keychain: _Keychain, lost: str
) -> None:
    _project(typed)
    typed[:] = [KEY]
    cli.main(["store", "key", "--to-keychain"])
    engine.forget_key()
    if lost == "entry":
        keychain.kept.clear()
    elif lost == "locked":
        keychain.broken = "get"
    else:
        monkeypatch.setitem(sys.modules, "keyring", None)
    for command in (["studio"], ["runs", "list"], ["init", "--served", "new"]):
        capsys.readouterr()
        with pytest.raises(SystemExit):
            cli.main(command)
        assert "keychain" in capsys.readouterr().err, command
    engine.keychain_file().unlink()  # as it says
    typed[:] = [KEY]
    cli.main(["runs", "list"])


def test_the_variable_isnt_moved(
    home: Path, monkeypatch: Any, capsys: Any, keychain: _Keychain
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, OTHER)
    for flag in ("--to-keychain", "--from-keychain"):
        with pytest.raises(SystemExit):
            cli.main(["store", "key", flag])
        assert KEY_VARIABLE in capsys.readouterr().err
    assert not keychain.kept


def test_an_entry_that_cant_be_deleted_is_named(
    home: Path, typed: List[str], caplog: Any, keychain: _Keychain
) -> None:
    engine.move_to_keychain(KEY)
    keychain.broken = "delete"
    assert engine.remove_from_keychain(KEY)
    assert "may still be in the system's keychain" in caplog.text


def test_a_running_process_keeps_its_key(home: Path, typed: List[str], keychain: _Keychain) -> None:
    store = f"sqlcipher:///{_project(typed)}"
    typed[:] = [KEY]
    cli.main(["runs", "list"])
    engine.move_to_keychain(OTHER)  # by another process, for another project
    with open_store(store) as opened:
        assert opened.count("runs") == 1
    assert os.environ.get(KEY_VARIABLE) is None

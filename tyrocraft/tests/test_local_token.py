"""The token that ``tyrocraft studio`` keeps for the commands of whoever started it: what it may do,
how long it lasts, and that it ends with the Studio."""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List
from unittest.mock import Mock

import httpx
import pytest

pytest.importorskip("starlette")

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, groups  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import Forbidden, Unauthorized  # noqa: E402
from tyrocraft.interfaces.client import HttpClient, tokens  # noqa: E402
from tyrocraft.studio import create_app  # noqa: E402
from tyrocraft.tests.test_studio_mcp import serving  # noqa: E402

URL = "http://127.0.0.1:8765"
MAIN = "from tyrocraft.cli import main; main()"


@pytest.fixture(autouse=True)
def config(tmp_path: Path, monkeypatch: Any) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv(tokens.TOKEN_VARIABLE, raising=False)
    return tmp_path / "config" / "tyrocraft"


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Any]:
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "studio.json").write_text('{"store": "sqlite:///s.sqlite"}')
    studio = create_app(settings_path=tmp_path / "p" / "studio.json", login=True)
    yield studio
    studio.state.ctx.close()


@pytest.fixture
def ctx(app: Any) -> AppContext:
    context: AppContext = app.state.ctx
    return context


def _stored(ctx: AppContext) -> List[Dict[str, Any]]:
    store = ctx.access.store()
    return store.find("tokens") if store else []


class Clock:
    """The time for the application, and the wait of the Studio's thread that keeps the token."""

    def __init__(self) -> None:
        self.now, self.steps = access.now(), [lambda: None]

    def later(self, **time: float) -> None:
        self.now += timedelta(**time)

    def wait(self, seconds: float) -> bool:
        """As ``stopped.wait``: the steps one after the other, then the Studio stops."""
        self.later(seconds=seconds)
        if not self.steps:
            return True
        self.steps.pop(0)()
        return False

    def keep_token(self, ctx: AppContext, *steps: Callable[[], Any]) -> None:
        """Keep a token as the Studio does, with ``steps``, a minute each, after the first one."""
        self.steps += steps
        cli._keep_token(ctx, URL, self)  # type: ignore[arg-type]


@pytest.fixture
def clock(monkeypatch: Any) -> Clock:
    found = Clock()
    monkeypatch.setattr(access, "now", lambda: found.now)
    return found


def test_commands_act_as_an_admin_at_most(app: Any, ctx: AppContext, monkeypatch: Any) -> None:
    with serving(app, monkeypatch) as url:
        tokens.keep_token(url, access.renew_local_token(ctx, url))
        kept = tokens.kept_token(url)
        assert kept is not None
        with HttpClient(url) as client:
            assert client.list_runs().runs == []
            assert client.list_members().members == []  # what an admin may
            settings = client.get_settings().settings
            asked: List[Callable[[], Any]] = [
                client.list_users,
                lambda: client.add_user("eve", "super_admin"),
                lambda: client.set_role("eve", "admin"),
                client.list_tokens,
                lambda: client.create_token("mine"),
                lambda: client.create_group("sales"),
                lambda: client.copy_store("sqlite:///copy.sqlite"),
                lambda: client.save_settings(
                    {**settings.to_dict(), "base_url": "http://evil.example"}
                ),
            ]
            for ask in asked:
                with pytest.raises(Forbidden, match="without --server, or set TYROCRAFT_TOKEN"):
                    ask()
        assert [u["name"] for u in ctx.access.users()] == [access.local_user(ctx)["name"]]  # type: ignore[index]
        # With a token of one's own, the hint would be wrong
        user = access.local_user(ctx)["name"]  # type: ignore[index]
        limited = access.create_token(ctx, "own", user, max_role="viewer").token
        with HttpClient(url, token=limited) as client:
            with pytest.raises(Forbidden, match="yours with this token is viewer$"):
                client.list_users()
        monkeypatch.setenv(tokens.TOKEN_VARIABLE, access.create_token(ctx, "all", user).token)
        with HttpClient(url) as client:
            assert client.list_users().users


def test_an_open_client_goes_on_after_a_renewal(
    app: Any, ctx: AppContext, monkeypatch: Any
) -> None:
    with serving(app, monkeypatch) as url:
        first = access.renew_local_token(ctx, url)
        tokens.keep_token(url, first)
        with HttpClient(url) as client:
            assert client.list_runs().runs == []
            tokens.keep_token(url, access.renew_local_token(ctx, url))
            access.revoke_local_tokens(ctx, [first])
            assert client.list_runs().runs == []


def test_a_login_in_the_address_is_sent_as_before() -> None:
    sent: List[Any] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"runs": [], "workflow_ids": []})

    tokens.keep_token("http://studio.example", "tyro_kept")
    for address in (
        "http://ann:pw@studio.example",
        "http://studio.example",
        "http://other.example",
    ):
        with HttpClient(address) as client:
            client.http._transport = httpx.MockTransport(answer)
            client.list_runs()
    assert sent == ["Basic YW5uOnB3", "Bearer tyro_kept", None]


def test_a_login_of_ones_own_goes_first(monkeypatch: Any) -> None:
    sent: List[Any] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"runs": [], "workflow_ids": []})

    def client() -> HttpClient:
        made = HttpClient(URL)
        made.http._transport = httpx.MockTransport(answer)
        return made

    tokens.keep_token(URL, "tyro_kept")
    with client() as mine:
        mine.http.get("/", headers={"Authorization": "Bearer mine"})
        mine.http.headers["Authorization"] = "Bearer mine"
        mine.list_runs()
    monkeypatch.setenv(tokens.TOKEN_VARIABLE, "tyro_ann")
    with client() as ann:
        assert ann.http.headers["Authorization"] == "Bearer tyro_ann"
        monkeypatch.setenv(tokens.TOKEN_VARIABLE, "tyro_bob")
        with client() as bob:
            ann.list_runs()
            bob.list_runs()
        monkeypatch.delenv(tokens.TOKEN_VARIABLE)
        ann.list_runs()
    names = ["mine", "mine", "tyro_ann", "tyro_bob", "tyro_ann"]
    assert sent == [f"Bearer {name}" for name in names]


def test_localhost_is_the_studio_that_keeps_the_token(monkeypatch: Any) -> None:
    """At the other address of that name, somebody else may listen."""
    monkeypatch.setenv("http_proxy", "http://proxy.example:3128")
    tokens.keep_token("http://127.0.0.1:1", "tyro_four")
    tokens.keep_token("http://[::1]:2", "tyro_six")
    tokens.keep_token("http://localhost:4", "tyro_both")
    for given, connected in {
        "http://localhost:1": "http://127.0.0.1:1",
        "http://localhost:2": "http://[::1]:2",
        "http://localhost:3": "http://localhost:3",
        "http://localhost:4": "http://localhost:4",
        "https://localhost:1": "https://localhost:1",
        "http://127.0.0.2:1": "http://127.0.0.2:1",
        "http://studio.example:1": "http://studio.example:1",
    }.items():
        with HttpClient(given) as client:
            url = client.http.base_url
            assert str(url) == connected
            by_proxy = client.http._transport_for_url(url) is not client.http._transport
            assert by_proxy is ("studio.example" in given)
    kept = [tokens.kept_token(f"http://{host}:4") for host in ("localhost", "127.0.0.1", "[::1]")]
    assert kept == ["tyro_both"] * 3
    assert tokens.kept_token("http://[::1]:1") is None


@pytest.mark.parametrize("killed", ["localhost", "127.0.0.1"])
def test_the_token_of_a_killed_studio_doesnt_hide_the_new_one(killed: str) -> None:
    started = {"localhost": "127.0.0.1", "127.0.0.1": "localhost"}[killed]
    tokens.keep_token(f"http://{killed}:1", "tyro_killed")
    tokens.keep_token("http://[::1]:2", "tyro_other")
    tokens.keep_token("http://studio.example:1", "tyro_other")
    tokens.keep_token(f"http://{started}:1", "tyro_new")
    for given in ("http://localhost:1", "http://127.0.0.1:1"):
        with HttpClient(given) as client:
            assert tokens.kept_token(str(client.http.base_url)) == "tyro_new"
    tokens.forget_token(f"http://{started}:1", ["tyro_new"])
    assert set(tokens._kept().values()) == {"tyro_other"}


def test_a_locked_store_doesnt_keep_it_in_the_file(
    ctx: AppContext, clock: Clock, monkeypatch: Any, capsys: Any
) -> None:
    def locked(*_: Any) -> None:
        assert tokens.kept_token(URL) is None
        raise RuntimeError("database is locked")

    monkeypatch.setattr(access, "revoke_local_tokens", locked)
    clock.keep_token(ctx)
    assert "may work for another day: database is locked" in capsys.readouterr().err


def test_a_session_ends_when_its_token_is_shortened(ctx: AppContext, clock: Clock) -> None:
    person = ctx.access.authenticate(access.renew_local_token(ctx, URL))
    [stored] = _stored(ctx)
    session = ctx.access.start_session(person, None, stored["expires_at"])
    access.renew_local_token(ctx, URL)
    assert ctx.access.session(session).max_role == "admin"
    clock.later(hours=2)
    with pytest.raises(Unauthorized, match="ended"):
        ctx.access.session(session)


def test_it_is_renewed_and_ends_with_the_studio(
    ctx: AppContext, clock: Clock, config: Path
) -> None:
    kept: List[Any] = []

    def note() -> None:
        kept.append(tokens.kept_token(URL))
        person = ctx.access.authenticate(kept[-1])
        assert (person.max_role, person.super_admin, person.limited) == ("admin", True, True)

    def an_hour_later() -> None:
        note()
        clock.later(hours=1)

    def after_a_sleep() -> None:
        note()
        assert kept[0] != kept[1]
        ctx.access.authenticate(kept[0])  # a command may be using it
        clock.later(hours=30)
        with pytest.raises(Unauthorized, match="expired"):
            ctx.access.authenticate(kept[1])

    tokens.keep_token("http://127.0.0.1:1", "tyro_other")
    clock.keep_token(ctx, an_hour_later, after_a_sleep, note)
    assert len(set(kept)) == 3
    assert _stored(ctx) == []  # also the one from before the last
    assert json.loads((config / "tokens.json").read_text()) == {"http://127.0.0.1:1": "tyro_other"}
    assert all(file.stat().st_mode & 0o077 == 0 for file in (config, *config.iterdir()))


def test_it_lasts_a_day_if_the_studio_is_killed(ctx: AppContext) -> None:
    token = access.renew_local_token(ctx, URL)
    [stored] = _stored(ctx)
    left = access.datetime.fromisoformat(stored["expires_at"]) - access.now()
    assert timedelta(hours=23) < left <= timedelta(hours=24)
    access.renew_local_token(ctx, "http://127.0.0.1:1")  # another Studio of the project
    assert _stored(ctx)[0]["expires_at"] == stored["expires_at"]
    access.renew_local_token(ctx, URL)
    soon = {t["hash"]: t["expires_at"] for t in _stored(ctx)}[access.digest(token)]
    assert access.datetime.fromisoformat(soon) - access.now() <= access.LOCAL_TOKEN_GRACE
    assert access.LOCAL_TOKEN_GRACE > cli.RENEW_TOKEN_EVERY + timedelta(minutes=1)


def test_the_token_of_another_studio_stays(ctx: AppContext, clock: Clock) -> None:
    def another_starts() -> None:
        tokens.keep_token(URL, "tyro_another")

    clock.keep_token(ctx, another_starts)
    assert tokens.kept_token(URL) == "tyro_another"
    assert _stored(ctx) == []


def test_a_token_that_another_studio_removed_comes_back(
    ctx: AppContext, clock: Clock, config: Path
) -> None:
    found: List[Any] = []

    def removed() -> None:
        (config / "tokens.json").unlink()

    clock.keep_token(ctx, removed, lambda: found.append(tokens.kept_token(URL)))
    assert found[0] and _stored(ctx) == []


def test_it_goes_on_after_a_failure(
    ctx: AppContext, clock: Clock, monkeypatch: Any, capsys: Any
) -> None:
    renew, tries, kept = access.renew_local_token, [], []

    def fails_twice(*given: Any) -> str:
        tries.append(given)
        if len(tries) < 3:
            raise RuntimeError("the database is away")
        return renew(*given)

    monkeypatch.setattr(access, "renew_local_token", fails_twice)

    def in_an_hour() -> None:
        clock.later(hours=1)

    clock.keep_token(
        ctx,
        lambda: None,  # not each minute
        in_an_hour,
        in_an_hour,
        lambda: kept.append(tokens.kept_token(URL)),
    )
    assert len(tries) == 3 and kept[0]
    assert capsys.readouterr().err.count("the database is away") == 1


def test_a_failure_at_the_end_is_said_and_the_rest_done(
    ctx: AppContext, clock: Clock, monkeypatch: Any, capsys: Any
) -> None:
    def broken(*_: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(tokens, "forget_token", broken)
    clock.keep_token(ctx)
    assert "disk full" in capsys.readouterr().err
    assert _stored(ctx) == []


def test_studios_that_keep_tokens_at_once_lose_none() -> None:
    urls = [f"http://127.0.0.1:{port}" for port in range(9000, 9020)]
    threads = [threading.Thread(target=tokens.keep_token, args=(url, url)) for url in urls]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert [tokens.kept_token(url) for url in urls] == urls
    tokens.forget_token(urls[0], ["something else"])
    assert tokens.kept_token(urls[0]) == urls[0]


def _wait_for(found: Callable[[], Any]) -> Any:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if result := found():
            return result
        time.sleep(0.05)
    raise AssertionError("it took too long")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.parametrize(("name", "code"), [("SIGTERM", -15), ("SIGHUP", -1), ("SIGINT", 0)])
def test_a_stopped_studio_leaves_no_token(tmp_path: Path, name: str, code: int) -> None:
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    command = [sys.executable, "-c", MAIN, "studio", "--no-browser", "--no-worker"]
    options = ["--store", str(tmp_path / "s.sqlite"), "--port", str(port)]

    def start() -> "subprocess.Popen[bytes]":
        return subprocess.Popen([*command, *options], env={**os.environ}, preexec_fn=_no_ignored)

    def answers() -> bool:
        try:
            return httpx.get(url, trust_env=False).is_success
        except httpx.TransportError:
            return False

    studio = start()
    try:
        _wait_for(answers)
        token = _wait_for(lambda: tokens.kept_token(url))
        login = {"Authorization": f"Bearer {token}"}
        # A request that never ends: uvicorn waits for it
        with socket.create_connection(("127.0.0.1", port)) as open_connection:
            head = "POST /api/session HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 9\r\n"
            open_connection.sendall(f"{head}Content-Type: application/json\r\n\r\n".encode())
            assert httpx.get(f"{url}/api/runs", headers=login, trust_env=False).is_success
            studio.send_signal(getattr(signal, name))
            _wait_for(lambda: tokens.kept_token(url) is None)
            assert name == "SIGHUP" or studio.poll() is None  # it still waits
        assert studio.wait(30) == code
    finally:
        studio.kill()
    users = access.Access(f"sqlite:///{tmp_path / 'access.sqlite'}")
    try:
        with pytest.raises(Unauthorized, match="revoked"):
            users.authenticate(token)
    finally:
        users.close()


def test_a_studio_whose_port_is_taken_keeps_none(tmp_path: Path, capfd: Any) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        tokens.keep_token(f"http://127.0.0.1:{port}", "tyro_first")
        options = ["--store", str(tmp_path / "s.sqlite"), "--port", str(port)]
        with pytest.raises(SystemExit) as ended:
            cli.main(["studio", "--no-browser", "--no-worker", *options])
    assert ended.value.code and "address already in use" in capfd.readouterr().err
    assert tokens.kept_token(f"http://127.0.0.1:{port}") == "tyro_first"
    users = access.Access(f"sqlite:///{tmp_path / 'access.sqlite'}")
    try:
        assert (store := users.store()) is not None and store.find("tokens") == []
    finally:
        users.close()


@pytest.mark.parametrize("impatient", [False, True])
def test_a_token_that_cant_be_ended_in_time_is_said(
    tmp_path: Path, monkeypatch: Any, capsys: Any, impatient: bool
) -> None:
    go_on = threading.Event()
    if impatient:  # Ctrl-C while the Studio waits for it
        monkeypatch.setattr(threading.Thread, "join", Mock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(cli, "_keep_token", lambda *_: go_on.wait(30))
    monkeypatch.setattr(cli, "_serve", lambda app, started, stop, **_: started())
    monkeypatch.setattr(cli, "END_TOKEN_SECONDS", 0.1)
    try:
        cli.main(["studio", "--no-browser", "--store", str(tmp_path / "s.sqlite")])
    except KeyboardInterrupt:  # it would end the whole test run
        pytest.fail("the Studio ended without a word")
    finally:
        go_on.set()
    assert "may work for another day" in capsys.readouterr().err


def test_a_second_signal_doesnt_disturb_the_end(tmp_path: Path) -> None:
    """A closed terminal can send SIGHUP twice: from the system and from the shell."""
    script = f"""
import signal, sys
from tyrocraft import cli
stopped = cli._Stopped()
def clean_up():
    signal.raise_signal(signal.SIGHUP)
    signal.raise_signal(signal.SIGTERM)
    stopped.set()
    open({str(tmp_path / "ended")!r}, "a").write("once ")
with cli._cleaning_up(clean_up):
    signal.raise_signal(signal.SIGHUP)
    sys.exit("it goes on")
"""
    ended = subprocess.run([sys.executable, "-c", script], preexec_fn=_no_ignored, timeout=60)
    assert ended.returncode == -signal.SIGHUP
    assert (tmp_path / "ended").read_text() == "once "


def test_whether_it_stopped_can_be_said_within_itself() -> None:
    """As by a signal at any moment of the one before."""
    stopped = cli._Stopped()
    assert stopped.wait(0) is False
    before = signal.signal(signal.SIGVTALRM, lambda *_: stopped.set())
    signal.setitimer(signal.ITIMER_VIRTUAL, 0.0001, 0.0001)
    try:
        for _ in range(20_000):
            stopped.set()
    finally:
        signal.setitimer(signal.ITIMER_VIRTUAL, 0)
        signal.signal(signal.SIGVTALRM, before)
    assert stopped.wait(0) is True


def test_a_studio_can_be_started_in_a_thread(tmp_path: Path, monkeypatch: Any) -> None:
    served: List[Any] = []
    monkeypatch.setattr(cli, "_serve", lambda *given, **_: served.append(given))
    command = ["studio", "--no-browser", "--store", str(tmp_path / "s.sqlite")]
    thread = threading.Thread(target=cli.main, args=(command,))
    thread.start()
    thread.join(60)
    assert served


def test_a_terminal_that_is_gone_doesnt_keep_the_token(
    ctx: AppContext, clock: Clock, monkeypatch: Any
) -> None:
    class Gone:
        def write(self, _: str) -> None:
            raise OSError(5, "Input/output error")

    def fails(*_: Any) -> None:
        raise RuntimeError("the database is away")

    def an_hour_later() -> None:
        monkeypatch.setattr(sys, "stderr", Gone())
        monkeypatch.setattr(access, "renew_local_token", fails)
        clock.later(hours=1)

    clock.keep_token(ctx, an_hour_later, lambda: None)
    assert tokens.kept_token(URL) is None and _stored(ctx) == []


def _no_ignored() -> None:
    """As in a terminal, whatever runs the tests."""
    for name in ("SIGTERM", "SIGHUP", "SIGINT"):
        signal.signal(getattr(signal, name), signal.SIG_DFL)


def test_a_signal_that_is_ignored_stays_so(monkeypatch: Any) -> None:
    before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)}
    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # nohup
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        done: List[int] = []
        with cli._cleaning_up(lambda: done.append(1)):
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
            assert signal.getsignal(signal.SIGTERM) != signal.SIG_DFL
        assert done == [1]
        assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
        monkeypatch.setattr(os, "getpid", lambda: 1)  # which they don't end
        with cli._cleaning_up(lambda: None):
            assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def test_a_copied_server_doesnt_know_it(ctx: AppContext, tmp_path: Path) -> None:
    local = access.renew_local_token(ctx, URL)
    user = access.local_user(ctx)["name"]  # type: ignore[index]
    own = access.create_token(ctx, "laptop", user).token
    named = access.create_token(ctx, f"{access.LOCAL_TOKEN} {URL}", user).token
    (tmp_path / "new").mkdir()
    target = f"sqlite:///{tmp_path / 'new' / 's.sqlite'}"
    assert groups.copy_server(ctx, target, dry_run=True).users["tokens"] == 2  # type: ignore[index]
    assert groups.copy_server(ctx, target).users["tokens"] == 2  # type: ignore[index]
    there = access.Access(f"sqlite:///{tmp_path / 'new' / 'access.sqlite'}")
    try:
        for token in (own, named):
            assert there.authenticate(token).super_admin
        with pytest.raises(Unauthorized):
            there.authenticate(local)
    finally:
        there.close()
    assert ctx.access.authenticate(local)  # here it goes on working

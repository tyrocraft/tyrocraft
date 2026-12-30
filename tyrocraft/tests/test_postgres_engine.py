"""The PostgreSQL store: the suites of the other engines, and what only it has."""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Tuple

import pytest

psycopg = pytest.importorskip("psycopg")

from tyrocraft import cli  # noqa: E402
from tyrocraft.application import access, assets, groups, runs, workflows  # noqa: E402
from tyrocraft.application import settings as settings_uc  # noqa: E402
from tyrocraft.application.context import AppContext  # noqa: E402
from tyrocraft.application.errors import BadRequest, Invalid, NotFound, Unavailable  # noqa: E402
from tyrocraft.application.project_settings import SettingsError  # noqa: E402
from tyrocraft.application.roles import ConfirmationNeeded, acting_as  # noqa: E402
from tyrocraft.core import postgres_engine  # noqa: E402
from tyrocraft.core.nosql_engine import (  # noqa: E402
    StoreFormatError,
    copy_store,
    open_store,
    same_store,
    store_exists,
    store_problem,
)
from tyrocraft.core.postgres_engine import PASSWORD_VARIABLE, PostgresEngine  # noqa: E402
from tyrocraft.core.status_logger import WorkflowStatusLogger, report_status  # noqa: E402
from tyrocraft.tests import test_nosql_engine as plain  # noqa: E402
from tyrocraft.tests.postgres_server import PASSWORD, Server, serve  # noqa: E402

pytestmark = pytest.mark.xdist_group("postgres")  # one server for all of them
TEMPLATE = "prebuilt:templates/single_task_summary.json"


@pytest.fixture(scope="module")
def server() -> Iterator[Server]:
    yield from serve()


@pytest.fixture(autouse=True)
def password(server: Server, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PASSWORD_VARIABLE, PASSWORD)


@pytest.fixture
def new(server: Server) -> Callable[..., str]:
    """Locations of new stores."""
    return lambda **options: server.location(f"t{uuid.uuid4().hex[:16]}", **options)


# ------------------------------------------------------------ the suites of the other engines


class TestPostgresEngine(plain.TestTinyDBEngine):
    """The suite of TinyDBEngine; each path in it is a schema."""

    @pytest.fixture(autouse=True)
    def _engine(self, new: Callable[..., str]) -> None:
        places: Dict[str, str] = {}

        def engine(db_path: str = ":memory:", auto_create_dir: bool = True) -> PostgresEngine:
            return PostgresEngine(
                new() if db_path == ":memory:" else places.setdefault(db_path, new())
            )

        self.Engine = engine  # type: ignore[assignment]

    @pytest.mark.skip(reason="about TinyDB's file")
    def test_import_error_handling(self, monkeypatch: Any) -> None: ...

    @pytest.mark.skip(reason="about the folder of a file")
    def test_auto_create_directory(self) -> None: ...


class TestParity(plain.TestEngineParity):
    @pytest.fixture
    def any_engine(self, new: Callable[..., str]) -> Iterator[Any]:  # type: ignore[override]
        with PostgresEngine(new()) as engine:
            yield engine


ODD: List[Any] = [
    "nul \0 in it", "\0", "\ue000", "\ue0000000", "\ue000NaN", "half \ud83d", "\ude00 half",
    "back\\slash \\u0000 \\ue000", 'quote " and \' %s %%', "ü€𝄞", "x" * 5000, "", " ",
    0, -1, 1.0, 0.1, 1e300, 10**40, float("inf"), float("-inf"), [[]], {}, {"\0": "\0", "b": 1, "a": 2},
    [1, "\ud800", None, {"x": float("inf")}],
]  # fmt: skip


def test_everything_comes_back_and_is_found(new: Callable[..., str]) -> None:
    with PostgresEngine(new()) as engine:
        for with_index in (False, True):
            engine.delete("c", {})
            engine.insert_many("c", [{"n": n, "v": value} for n, value in enumerate(ODD)])
            assert [d["v"] for d in engine.find("c")] == ODD, with_index
            for n, value in enumerate(ODD):
                same = [m for m, other in enumerate(ODD) if other == value]
                assert [d["n"] for d in engine.find("c", {"v": {"$eq": value}})] == same, value
                assert [d["n"] for d in engine.find("c", {"v": {"$in": [value]}})] == same, value
                assert n not in [d["n"] for d in engine.find("c", {"v": {"$ne": value}})], value
                engine.update("c", {"n": n}, {"again": value})
            assert [d["again"] for d in engine.find("c")] == ODD
            assert [d["v"] for d in engine.find_without("c", {}, ["again"])] == ODD
        nan = engine.insert("c", {"v": float("nan"), "nan": 1}) and engine.find_one("c", {"nan": 1})
        assert nan is not None and nan["v"] != nan["v"]
        texts = sorted(
            (v for v in ODD if isinstance(v, str)), key=lambda t: t.encode("utf-8", "surrogatepass")
        )
        assert sorted(engine.distinct("c", "v")) == sorted(texts)


def test_comparisons_are_those_of_sqlite(new: Callable[..., str]) -> None:
    values = [
        "a",
        "B",
        "ä",
        "b" * 300,
        "b" * 300 + "c",
        "b" * 199,
        "",
        1,
        2.5,
        -3,
        True,
        None,
        "2026-01-02",
    ]
    with PostgresEngine(new()) as engine, open_store("sqlite:///:memory:") as lite:
        for store in (engine, lite):
            store.insert_many("c", [{"n": n, "v": v} for n, v in enumerate(values)])
        for op in ("$gt", "$gte", "$lt", "$lte"):
            for value in values:
                query = {"v": {op: value}}
                found = [d["n"] for d in engine.find("c", query)]
                assert found == [d["n"] for d in lite.find("c", query)], query


def test_fields_keep_their_order(new: Callable[..., str]) -> None:
    with PostgresEngine(new()) as engine:
        engine.insert("c", {"zebra": 1, "a": {"y": 1, "b": 2}, "mm": 3})
        engine.update("c", {}, {"a": {"z": 1, "c": 2}, "new": 1})
        [found] = engine.find("c")
        assert [k for k in found if k[0] != "_"] == ["zebra", "a", "mm", "new"]
        assert list(found["a"]) == ["z", "c"]


# ------------------------------------------------------------ transactions, processes, failures


def test_a_transaction_is_atomic_for_everybody(new: Callable[..., str]) -> None:
    location = new()
    with open_store(location) as first, open_store(location) as second:
        entered = threading.Event()

        def write_second() -> None:
            with second.transaction():
                entered.set()
                second.insert("c", {"by": "second", "saw": second.count("c")})

        with first.transaction():
            first.insert("c", {"by": "first"})
            thread = threading.Thread(target=write_second)
            thread.start()
            assert not entered.wait(0.3)
            with open_store(location) as reader:  # readers never wait
                assert reader.count("c") == 0
        thread.join(5)
        assert [(d["by"], d.get("saw")) for d in first.find("c")] == [
            ("first", None),
            ("second", 1),
        ]
        with pytest.raises(RuntimeError), first.transaction():
            first.find("c", {"by": "x"})  # wants an index, made and rolled back
            first.insert("c", {"by": "third"})
            raise RuntimeError
        assert first.count("c") == 2
        first.insert("c", {"by": "fourth"})
        other_store = new()
        with first.transaction(), open_store(other_store) as other:
            other.insert("c", {})  # another store's writers don't wait


def test_counting_up_in_several_processes(new: Callable[..., str]) -> None:
    location = new()
    with open_store(location) as store:
        store.insert("n", {"value": 0})
        code = (
            "import sys; from tyrocraft.core.nosql_engine import open_store\n"
            "with open_store(sys.argv[1]) as s:\n"
            "    for _ in range(50):\n"
            "        with s.transaction():\n"
            "            s.update('n', {}, {'value': s.find_one('n', {})['value'] + 1})\n"
        )
        others = [subprocess.Popen([sys.executable, "-c", code, location]) for _ in range(4)]
        assert [other.wait(60) for other in others] == [0] * 4
        found = store.find_one("n", {})
        assert found is not None and found["value"] == 200


def test_several_processes_create_a_store_at_once(new: Callable[..., str]) -> None:
    location = new()
    code = "import sys; from tyrocraft.core.nosql_engine import open_store; open_store(sys.argv[1]).insert('c', {})"
    others = [subprocess.Popen([sys.executable, "-c", code, location]) for _ in range(5)]
    assert [other.wait(60) for other in others] == [0] * 5
    with open_store(location) as store:
        assert store.count("c") == 5 and store.count("store_format") == 1


def test_a_snapshot_stays_as_it_was(new: Callable[..., str]) -> None:
    location = new()
    with open_store(location) as reader, open_store(location) as writer:
        writer.insert("c", {"n": 1})
        block = reader.snapshot()
        assert block is not None
        with block:
            assert reader.count("c") == 1
            writer.insert("c", {"n": 2})  # doesn't wait
            assert reader.count("c") == 1
        assert reader.count("c") == 2


def _cut(store: Any) -> None:
    """End the store's connection, as the server or the network may."""
    with psycopg.connect(**_connection(store), autocommit=True) as other:
        other.execute("SELECT pg_terminate_backend(%s)", [store._conn.info.backend_pid])


def _connection(store: Any) -> Dict[str, Any]:
    where = store._place
    return {
        "host": where.host,
        "port": where.port,
        "user": where.user,
        "dbname": "postgres",
        "password": PASSWORD,
    }


def test_a_lost_connection_comes_back(new: Callable[..., str]) -> None:
    with open_store(new()) as store:
        store.insert("c", {"n": 1})
        _cut(store)
        assert store.count("c") == 1  # read again
        _cut(store)
        store.insert("c", {"n": 2})  # a transaction that hasn't begun
        with pytest.raises(psycopg.Error), store.transaction():
            store.insert("c", {"n": 3})
            _cut(store)
            store.insert("c", {"n": 4})
        assert [d["n"] for d in store.find("c")] == [1, 2]  # all of it or nothing
        block = store.snapshot()
        assert block is not None
        with pytest.raises(psycopg.Error), block:
            store.count("c")
            _cut(store)
            store.count("c")
        assert store.count("c") == 2
    with pytest.raises(psycopg.Error, match="closed"):
        store.count("c")


def test_a_failed_statement_that_was_caught_loses_nothing_silently(new: Callable[..., str]) -> None:
    with PostgresEngine(new()) as store:
        with pytest.raises(psycopg.Error, match="can't be stored"), store.transaction():
            store.insert("c", {"n": 1})
            try:
                store._conn.execute("SELECT 1/0")
            except psycopg.Error:
                pass
        assert store.count("c") == 0
        store.insert("c", {"n": 2})


def test_the_records_of_a_node_are_repeated_whole(
    new: Callable[..., str], monkeypatch: Any
) -> None:
    with open_store(new()) as store:
        status = WorkflowStatusLogger(store=store)
        update, cut = store.update, []

        def once(collection: str, *arguments: Any) -> int:
            if collection == status.nodes_collection and not cut:
                cut.append(1)
                _cut(store)
            return update(collection, *arguments)

        monkeypatch.setattr(store, "update", once)
        report_status(status.node_memory, "r", "n1", "node", used=[])
        [document] = store.find(status.memory_collection)
        assert cut and document["attempts"] == 1


def test_the_server_restarts(server: Server, new: Callable[..., str], monkeypatch: Any) -> None:
    with open_store(new()) as store:
        store.insert("c", {"n": 1})
        server.stop()
        back = threading.Timer(1.0, server.start)
        back.start()
        assert store.count("c") == 1
        back.join()
        server.stop()
        try:
            monkeypatch.setattr(postgres_engine, "WAIT_SECONDS", 0.5)
            with pytest.raises(psycopg.OperationalError):
                store.count("c")
            location = new()
            assert "can't connect" in str(store_problem(location, creatable=True))
            with pytest.raises(StoreFormatError):
                store_exists(location)
        finally:
            server.start()
        assert store.count("c") == 1


def test_indexes(new: Callable[..., str]) -> None:
    with PostgresEngine(new()) as engine:
        engine.find("runs", {"run_id": "r1", "seq": {"$gt": 1}, "k": {"$exists": True}})
        engine.insert_many(
            "runs", [{"run_id": f"r{i}", "seq": i, "x": "y" * 50} for i in range(3000)]
        )
        made = engine._conn.execute(
            "SELECT count(*) FROM pg_indexes WHERE schemaname = %s", [engine._place.schema]
        ).fetchone()[0]
        assert made == 4  # the key, collection, run_id, seq
        engine.optimize()
        for query in ({"run_id": "r7"}, {"seq": {"$gt": 2990}}, {"run_id": {"$in": ["r1", "r2"]}}):
            where, params = engine._where("runs", query)
            plan = engine._conn.execute(
                f"EXPLAIN SELECT id FROM {engine._table} WHERE {where}", params
            ).fetchall()
            assert "Seq Scan" not in str(plan) and "documents_" in str(plan), (query, plan)
        engine.insert("runs", {"run_id": "é" * 100_000, "seq": 10**60})  # too long for an entry
        assert engine.count("runs", {"run_id": "é" * 100_000}) == 1


# ------------------------------------------------------------ locations


@pytest.mark.parametrize(
    "location, said",
    [
        ("postgresql://u:hunter2@h/db", "password"),
        ("postgresql://u@h/db?password=hunter2", "unknown option"),
        ("postgresql://u@h/db?sslmode=disable", "TLS"),
        ("postgresql://u@h/db?sslmode=prefer", "TLS"),
        ("postgresql://u@h/db?host=localhost&sslmode=hunter2", "sslmode"),
        ("postgresql://u@h", "write postgresql://"),
        ("postgresql://u@h:x/db", "write postgresql://"),
        ("postgresql://u@h/db?schema=A", "schema"),
        ('postgresql://u@h/db?schema=a"b', "schema"),
        ("postgresql://u@h/db?schema=pg_x", "schema"),
        ("postgresql://u@h/db?schema=a&schema=b", "write postgresql://"),
        (f"postgresql://u@h/db?schema={'x' * 51}", "50"),
        ("postgres://u:hunter2@h/db", "write postgresql://"),
        ("Postgresql://u:hunter2@h/db", "write postgresql://"),
        ("postgresql:/u:hunter2@h/db", "write postgresql://"),
    ],
)
def test_locations_that_are_refused(location: str, said: str) -> None:
    problem = store_problem(location, creatable=True)
    assert problem is not None and said in problem and "hunter2" not in problem
    assert "hunter2" not in str(store_problem(location))
    with pytest.raises(StoreFormatError) as error:
        open_store(location)
    assert said in str(error.value) and "hunter2" not in str(error.value)


def test_the_same_store() -> None:
    one = "postgresql://a@h/db?schema=x"
    assert same_store(one, "postgresql://b@h:5432/db?schema=x&sslmode=require")
    for other in ("postgresql://a@h/db", "postgresql://a@i/db?schema=x", "sqlite:///db"):
        assert not same_store(one, other)


def test_passwords(
    server: Server, new: Callable[..., str], tmp_path: Path, monkeypatch: Any, caplog: Any
) -> None:
    location = new()
    assert store_problem(location) == f"there is no store in the schema {location.split('=')[1]}"
    (tmp_path / "secret").write_text(PASSWORD + "\n")
    monkeypatch.setenv(PASSWORD_VARIABLE, f"file:{tmp_path / 'secret'}")
    open_store(location).close()
    assert store_problem(location) is None and store_exists(location)
    monkeypatch.setenv(PASSWORD_VARIABLE, f"file:{tmp_path / 'none'}")
    assert "none that TYROCRAFT_STORE_PASSWORD names" in str(store_problem(location))
    monkeypatch.setenv(PASSWORD_VARIABLE, "wrong-one")
    problem = str(store_problem(location))
    assert "password authentication failed" in problem and "wrong-one" not in problem + caplog.text


def test_another_machine_needs_tls(server: Server, new: Callable[..., str], tmp_path: Path) -> None:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("192.0.2.1", 9))
        except OSError:
            pytest.skip("this machine has no other address")
        address = sock.getsockname()[0]
    # Its certificate isn't one that this machine trusts
    assert "certificate" in str(store_problem(new(host=address), creatable=True))
    with PostgresEngine(new(host=address, more="&sslmode=require")) as engine:
        assert engine._conn.pgconn.ssl_in_use
    ca = tmp_path / "ca.crt"
    ca.write_bytes((server.data / "server.crt").read_bytes())
    with PostgresEngine(new(host=address, more=f"&sslmode=verify-ca&sslrootcert={ca}")) as engine:
        assert engine._conn.pgconn.ssl_in_use


def test_without_the_driver(tmp_path: Path) -> None:
    code = (
        "import sys; sys.modules['psycopg'] = None\n"
        "from tyrocraft.core.nosql_engine import store_problem, open_store\n"
        "import tyrocraft.studio, tyrocraft.cli\n"
        "open_store(sys.argv[1]).close()\n"
        "assert 'tyrocraft.core.postgres_engine' not in sys.modules\n"
        "print(store_problem('postgresql://u@localhost/db'))"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "s.sqlite")], capture_output=True, text=True
    )
    assert "postgres extra" in done.stdout, done.stderr


# ------------------------------------------------------------ projects


def test_copying_there_and_back(new: Callable[..., str], tmp_path: Path) -> None:
    location, back = new(), f"sqlite:///{tmp_path / 'back.sqlite'}"
    with open_store(tmp_path / "s.sqlite") as store:
        store.insert_many("workflow_runs", [{"run_id": str(n), "v": v} for n, v in enumerate(ODD)])
        before = store.find("workflow_runs")
        store.insert("events", {"seq": 1})
        with open_store(location) as there, open_store(back) as again:
            assert (
                copy_store(store, there) == copy_store(there, again) == {"workflow_runs": len(ODD)}
            )
            assert there.find("workflow_runs") == again.find("workflow_runs") == before


@pytest.fixture
def project(tmp_path: Path, new: Callable[..., str]) -> Iterator[AppContext]:
    ctx = _machine(tmp_path / "one", new())
    ctx.login = True
    access.add_user(ctx, "boss", "super_admin")
    yield ctx
    ctx.close()


def test_the_longest_name(new: Callable[..., str], server: Server, tmp_path: Path) -> None:
    ctx = _machine(tmp_path / "one", server.location("x" * 50))
    try:
        access.add_user(ctx, "boss", "super_admin")
        sales = groups.create_group(ctx, "sales").group_id
        assert ctx.groups.open(sales).run_store().list_collections()
        ctx.groups.sync()
        assert store_exists(str(ctx.groups.server_log())) is False
    finally:
        ctx.close()


def _machine(folder: Path, location: str) -> AppContext:
    """The project as another machine has it: with a settings file that names the store."""
    folder.mkdir()
    (folder / "studio.json").write_text(json.dumps({"assets": "store", "store": location}))
    return AppContext.from_settings(settings_path=folder / "studio.json")


def _finished(ctx: AppContext, run_id: str, seconds: float = 60) -> str:
    deadline = time.monotonic() + seconds
    while (status := runs.get_run(ctx, run_id).status) in ("queued", "running"):
        assert time.monotonic() < deadline, (
            status,
            ctx.run_store().find("jobs", {"run_id": run_id}),
            ctx.run_store().find("workflow_runs", {"run_id": run_id}),
            [(n.node_id, n.status, n.error) for n in runs.get_run(ctx, run_id).nodes],
        )
        time.sleep(0.05)
    return status


def _given(ctx: AppContext, file: str) -> Any:
    return workflows.get_workflow(ctx, file).model_dump()["run"]["input"]


def _with_file(folder: Path, location: str, **settings: Any) -> AppContext:
    """Another machine's project that keeps its settings in the file."""
    folder.mkdir()
    file = {"store": location, "workflows": str(folder), **settings}
    (folder / "studio.json").write_text(json.dumps(file))
    return AppContext.from_settings(settings_path=folder / "studio.json")


def _never(ctx: AppContext) -> Any:
    return access.create_token(ctx, "x", "boss", expires="never")


@pytest.fixture
def two(tmp_path: Path, new: Callable[..., str]) -> Iterator[Tuple[AppContext, AppContext]]:
    """Two machines with files of their own and the same users."""
    place = new()
    one = _with_file(tmp_path / "one", place)
    access.add_user(one, "boss", "super_admin")
    other = _with_file(tmp_path / "other", place)
    yield one, other
    one.close()
    other.close()


def test_a_limit_in_a_file_counts_for_all_who_share_the_users(
    two: Tuple[AppContext, AppContext],
) -> None:
    one, other = two
    assert _never(other)
    for days in (5, 30):  # raised, too
        settings_uc.import_settings(one, {"max_token_days": days})
        with pytest.raises(BadRequest, match=f"at most {days} days"):
            _never(other)
    settings_uc.import_settings(other, {"max_jobs": 3, "max_token_days": 7})
    with pytest.raises(BadRequest, match="at most 7 days"):
        _never(one)
    document = settings_uc.get_settings(other).settings.to_dict()
    settings_uc.save_settings(other, {**document, "max_token_days": None})
    with pytest.raises(BadRequest, match="at most 30 days"):  # that of the first one stays
        _never(other)
    document = settings_uc.get_settings(one).settings.to_dict()
    settings_uc.save_settings(one, {**document, "max_token_days": None})
    assert _never(other) and _never(one)


def test_a_limit_written_into_a_file_counts_once_it_is_opened(
    two: Tuple[AppContext, AppContext],
) -> None:
    one, other = two
    path = one.settings_path
    assert path is not None
    before = path.read_text()
    token = access.create_token(one, "t", "boss").token
    for text, limited in (
        (json.dumps({**json.loads(before), "max_token_days": 5}), True),
        (before, False),
    ):
        path.write_text(text)
        again = AppContext.from_settings(settings_path=path)
        assert again.access.authenticate(token)  # it makes no tokens itself
        again.close()
        assert access.list_tokens(other, "boss").max_days == (5 if limited else None)


def test_the_limit_of_a_container_that_was_replaced(
    two: Tuple[AppContext, AppContext], monkeypatch: pytest.MonkeyPatch
) -> None:
    one, other = two
    settings_uc.import_settings(one, {"max_token_days": 5})
    monkeypatch.setattr("socket.gethostname", lambda: "new")
    document = settings_uc.get_settings(one).settings.to_dict()
    settings_uc.save_settings(one, {**document, "max_token_days": None})
    assert _never(other)


def test_the_limit_of_a_machine_that_is_gone_can_be_lifted(
    two: Tuple[AppContext, AppContext],
) -> None:
    one, other = two
    settings_uc.import_settings(one, {"max_token_days": 5})
    settings_uc.import_settings(other, {"max_jobs": 3})  # says nothing about it
    document = settings_uc.get_settings(other).settings.to_dict()
    settings_uc.save_settings(other, {**document, "max_jobs": 4})  # nor does the page
    boss = replace(other.access.person(other.access.user("boss")["user_id"]), confirmed=False)
    with acting_as(boss), pytest.raises(ConfirmationNeeded):
        settings_uc.import_settings(other, {"max_token_days": None})
    with pytest.raises(BadRequest, match="at most 5 days"):
        _never(other)
    settings_uc.import_settings(other, {"max_token_days": None})
    assert _never(other)
    with pytest.raises(BadRequest, match="at most 5 days"):  # it wasn't gone
        _never(one)
    with pytest.raises(BadRequest, match="at most 5 days"):
        _never(other)


def test_a_limit_in_the_shared_store_counts_with_a_file_too(
    project: AppContext, tmp_path: Path
) -> None:
    other = _with_file(tmp_path / "other", project.store)
    try:
        settings_uc.import_settings(project, {"max_token_days": 5})
        with pytest.raises(BadRequest, match="at most 5 days"):
            _never(other)
        settings_uc.import_settings(project, {"max_token_days": None})
        assert _never(other)
        settings_uc.import_settings(project, {"max_token_days": 5})
        settings_uc.import_settings(other, {"max_jobs": 3})
        with pytest.raises(BadRequest, match="at most 5 days"):
            _never(other)
        settings_uc.import_settings(other, {"max_token_days": None})
        assert _never(other)
    finally:
        other.close()


def test_a_file_leaves_the_settings_of_another_project_in_the_store(
    project: AppContext, tmp_path: Path
) -> None:
    other = _with_file(tmp_path / "other", project.store)
    try:
        settings_uc.import_settings(project, {"max_jobs": 7, "max_token_days": 5})
        settings_uc.import_settings(other, {"log_level": "DEBUG"})
        again = AppContext.from_settings(settings_path=project.settings_path)
        project.refresh_settings(at_once=True)
        for ctx in (project, again):
            assert (ctx.settings.max_jobs, ctx.settings.max_token_days) == (7, 5)
        again.close()
        settings_uc.import_settings(other, {"max_token_days": None})  # for all: only the limit
        project.refresh_settings(at_once=True)
        assert (project.settings.max_jobs, project.settings.max_token_days) == (7, None)
        assert _never(project) and _never(other)
    finally:
        other.close()


def test_own_settings_move_from_the_store_to_the_file(project: AppContext, tmp_path: Path) -> None:
    second = AppContext.from_settings(settings_path=project.settings_path)
    (folder := tmp_path / "flows").mkdir()
    try:
        settings_uc.import_settings(project, {"max_jobs": 7, "max_token_days": 5})
        document = {**project.settings.to_dict(), "assets": "files", "workflows": str(folder)}
        settings_uc.save_settings(project, document)
        second.refresh_settings(at_once=True)
        assert (second.settings.assets, second.settings.max_jobs) == ("files", 7)
        document = {**project.settings.to_dict(), "max_token_days": 30}
        settings_uc.save_settings(project, document)  # nothing is left in the store
        assert access.list_tokens(project, "boss").max_days == 30
    finally:
        second.close()


def test_a_limit_in_the_store_can_be_changed_there_after_a_save_elsewhere(
    project: AppContext, tmp_path: Path
) -> None:
    other = _with_file(tmp_path / "other", project.store)
    try:
        settings_uc.import_settings(project, {"max_token_days": 5})
        settings_uc.import_settings(other, {"max_jobs": 3})
        assert access.list_tokens(project, "boss").max_days == 5
        document = settings_uc.get_settings(project).settings.to_dict()
        assert document["assets"] == "store"
        settings_uc.save_settings(project, {**document, "max_token_days": 30})
        for ctx in (project, other):
            assert access.create_token(ctx, "x", "boss", expires=30)
            with pytest.raises(BadRequest, match="at most 30 days"):
                _never(ctx)
    finally:
        other.close()


def test_moving_into_the_store_doesnt_lift_the_limit_there(
    project: AppContext, tmp_path: Path
) -> None:
    other = _with_file(tmp_path / "other", project.store)
    try:
        settings_uc.import_settings(project, {"max_token_days": 5})
        document = {**settings_uc.get_settings(other).settings.to_dict(), "assets": "store"}
        document["workflows"] = None
        for days in (None, 6):
            with pytest.raises(Invalid) as refused:
                settings_uc.save_settings(other, {**document, "max_token_days": days})
            assert "have 5" in refused.value.errors["max_token_days"]
        settings_uc.save_settings(other, {**document, "max_token_days": 5})
        with pytest.raises(BadRequest, match="at most 5 days"):
            _never(project)
    finally:
        other.close()


def test_unrelated_saves_with_and_without_a_file_lift_no_limit(
    project: AppContext, tmp_path: Path
) -> None:
    access.add_user(project, "ann", "admin")
    ann = project.access.person(project.access.user("ann")["user_id"])
    other = _with_file(tmp_path / "other", project.store)
    try:
        settings_uc.import_settings(project, {"max_token_days": 5})
        settings_uc.import_settings(other, {"max_jobs": 3})
        with acting_as(ann):
            settings_uc.import_settings(project, {"max_jobs": 4})
        for ctx in (project, other):
            with pytest.raises(BadRequest, match="at most 5 days"):
                _never(ctx)
    finally:
        other.close()


def test_moving_into_the_store_doesnt_lift_a_limit_that_was_there(
    project: AppContext, tmp_path: Path
) -> None:
    others = [_with_file(tmp_path / name, project.store) for name in ("other", "third")]
    try:
        settings_uc.import_settings(project, {"max_token_days": 5})
        settings_uc.import_settings(others[0], {"max_jobs": 3})
        document = settings_uc.get_settings(others[1]).settings.to_dict()
        document = {**document, "assets": "store", "workflows": None, "max_token_days": 90}
        with pytest.raises(Invalid, match="have 5"):
            settings_uc.save_settings(others[1], document)
    finally:
        for one in others:
            one.close()


def test_a_group_may_use_its_own_store_whatever_the_servers_limit(
    project: AppContext, tmp_path: Path
) -> None:
    sales = project.groups.open(groups.create_group(project, "sales").group_id)
    other = _with_file(tmp_path / "other", project.store)
    (folder := tmp_path / "flows").mkdir()
    try:
        settings_uc.import_settings(project, {"max_token_days": 5})
        settings_uc.import_settings(other, {"max_jobs": 3})
        document = {**sales.settings.to_dict(), "assets": "files", "workflows": str(folder)}
        settings_uc.save_settings(sales, document)
        document = {**sales.settings.to_dict(), "assets": "store", "workflows": None}
        assert settings_uc.save_settings(sales, document).settings.assets == "store"
    finally:
        other.close()


def test_another_projects_store_keeps_its_limit(
    project: AppContext, tmp_path: Path, new: Callable[..., str]
) -> None:
    settings_uc.import_settings(project, {"max_token_days": 5})
    mover = _machine(tmp_path / "mover", new())
    try:
        with pytest.raises(Invalid, match="have 5"):
            settings_uc.save_settings(mover, {**mover.settings.to_dict(), "store": project.store})
        with pytest.raises(BadRequest, match="at most 5 days"):
            _never(project)
    finally:
        mover.close()


def test_settings_of_a_newer_version_in_the_store(project: AppContext, tmp_path: Path) -> None:
    settings_uc.import_settings(project, {"max_token_days": 5})
    newer = json.dumps({**project.settings.to_dict(), "of_a_newer_version": 1})
    project.run_store().update("project_settings", {}, {"settings": newer})
    other = _with_file(tmp_path / "other", project.store)
    try:
        with pytest.raises(BadRequest, match="at most 5 days"):
            _never(other)
        project.run_store().update("project_settings", {}, {"settings": "{"})
        with pytest.raises(Unavailable, match="in its store"):
            _never(other)
    finally:
        other.close()


def test_a_refusal_knows_the_limit_of_its_own_file(two: Tuple[AppContext, AppContext]) -> None:
    path = two[0].settings_path
    assert path is not None
    path.write_text(json.dumps({**json.loads(path.read_text()), "max_token_days": 5}))
    with pytest.raises(BadRequest, match="its setting max_token_days"):
        _never(two[0])


def test_a_limit_left_in_a_file_has_no_effect(project: AppContext, tmp_path: Path) -> None:
    settings_uc.import_settings(project, {"max_jobs": 3})  # the store has settings
    other = _with_file(tmp_path / "other", project.store, assets="store", max_token_days=5)
    try:
        assert _never(other) and _never(project)
    finally:
        other.close()


def test_a_limit_counts_for_users_who_come_later(new: Callable[..., str], tmp_path: Path) -> None:
    one = _machine(tmp_path / "one", place := new())
    other = _with_file(tmp_path / "other", place)
    try:
        settings_uc.import_settings(one, {"max_token_days": 5})
        settings_uc.import_settings(other, {"max_jobs": 3})
        with pytest.raises(BadRequest, match="at most 5 days"):
            access.add_user(other, "boss", "super_admin", "never")
    finally:
        one.close()
        other.close()


def test_a_running_server_shares_what_its_file_says(two: Tuple[AppContext, AppContext]) -> None:
    one, other = two
    path = one.settings_path
    assert path is not None
    path.write_text(json.dumps({**json.loads(path.read_text()), "max_token_days": 5}))
    one.groups.sync()
    with pytest.raises(BadRequest, match="another settings file.*settings import"):
        _never(other)


def test_a_copied_server_has_no_limits_of_the_old_files(
    two: Tuple[AppContext, AppContext], tmp_path: Path, new: Callable[..., str]
) -> None:
    settings_uc.import_settings(two[0], {"max_token_days": 5})
    place = new()
    copied = groups.copy_server(two[0], place)
    assert "settings_files" not in copied.users
    there = _with_file(tmp_path / "there", place)
    try:
        assert _never(there)
    finally:
        there.close()


def test_reading_does_not_bring_a_deleted_group_back(project: AppContext) -> None:
    group = groups.create_group(project, "sales").group_id
    sales = project.groups.open(group)
    assert runs.list_runs(sales).runs == [] and store_exists(sales.store)
    groups.delete_group(project, "sales", "sales")
    with pytest.raises(NotFound, match="deleted meanwhile"), groups.acting_in(sales):
        runs.list_runs(sales)
    with pytest.raises(StoreFormatError):  # also past the look at the group
        runs.list_runs(sales)
    assert not store_exists(sales.store)


def test_groups_on_two_machines(project: AppContext, tmp_path: Path) -> None:
    group = groups.create_group(project, "sales").group_id
    sales = project.groups.open(group)
    access.add_user(sales, "sam", "creator")
    settings = json.loads((project.groups.folder() / group / "studio.json").read_text())
    assert settings["store"].endswith(f"_{group}") and PASSWORD not in str(settings)
    other = _machine(tmp_path / "two", project.store)
    try:
        assert other.access.user("sam")["groups"] == {group: "creator"}
        there = other.groups.open(other.groups.find("sales"))
        run_id = runs.start_run(sales, TEMPLATE, _given(sales, TEMPLATE), dry_run=True)
        assert _finished(there, run_id) == "succeeded"
        with pytest.raises(NotFound):
            runs.get_run(project, run_id)
        location = there.store
        groups.delete_group(project, "sales", "sales")
        there.close()  # a request that is still under way there opens it again
        with pytest.raises(NotFound):
            there.run_store()
        assert not store_exists(location)
        with pytest.raises(NotFound):
            other.groups.open(group)
        with pytest.raises(NotFound):
            other.groups.find("sales")
    finally:
        other.close()


def test_the_groups_follow_a_database_that_moves(project: AppContext) -> None:
    group = groups.create_group(project, "sales").group_id
    file = project.groups.folder() / group / "studio.json"
    settings = json.loads(file.read_text())
    right = settings["store"]
    project.close()
    file.write_text(json.dumps({**settings, "store": right.replace("127.0.0.1", "old.example")}))
    assert project.groups.open(group).store == right


def test_another_worker_takes_over_when_one_dies(project: AppContext, tmp_path: Path) -> None:
    """Two workers with folders of their own: one is killed in the middle of a run."""
    marks = tmp_path / "marks"
    marks.mkdir()
    code = tmp_path / "work.py"
    code.write_text(
        "import os, sys, time\n"
        "from pathlib import Path\n"
        "from tyrocraft.application.context import AppContext\n"
        "from tyrocraft.application import runs\n"
        "from tyrocraft.runtime import worker as w\n"
        "ctx = AppContext.from_settings(settings_path=Path(sys.argv[1]))\n"
        "execute = runs.execute_job\n"
        "async def slowly(ctx, job):\n"
        "    (Path(sys.argv[2]) / f\"{os.getpid()} {job['run_id']}\").touch()\n"
        "    if sys.argv[3] == 'hangs': time.sleep(600)\n"
        "    await execute(ctx, job)\n"
        "runs.execute_job = slowly\n"
        "ctx.worker(lease_seconds=2, poll_seconds=0.1).join()\n"
    )
    project.run_worker = False
    workers = []

    def start(name: str, how: str) -> Any:
        _machine(tmp_path / name, project.store).close()
        command = [sys.executable, str(code), str(tmp_path / name / "studio.json"), str(marks), how]
        workers.append(subprocess.Popen(command))
        return workers[-1]

    try:
        first = start("a", "hangs")
        run_id = runs.start_run(project, TEMPLATE, _given(project, TEMPLATE), dry_run=True)
        deadline = time.monotonic() + 40
        while not list(marks.iterdir()):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        second = start("b", "works")
        first.send_signal(signal.SIGKILL)
        assert _finished(project, run_id) == "succeeded"
        assert {m.name for m in marks.iterdir()} == {f"{p.pid} {run_id}" for p in (first, second)}
    finally:
        for process in workers:
            process.kill()
            process.wait()


def test_two_workers_share_the_jobs_and_none_runs_twice(
    project: AppContext, tmp_path: Path
) -> None:
    other = _machine(tmp_path / "two", project.store)
    try:
        given = _given(project, TEMPLATE)
        project.run_worker = False
        ids = [runs.start_run(project, TEMPLATE, given, dry_run=True) for _ in range(12)]
        workers = [c.worker(poll_seconds=0.05, max_jobs=2) for c in (project, other)]
        for _ in range(5):  # their connections are lost again and again meanwhile
            time.sleep(0.15)
            _cut(project.run_store())
            _cut(other.run_store())
        statuses = {run_id: _finished(project, run_id) for run_id in ids}
        failed = [run_id for run_id, status in statuses.items() if status != "succeeded"]
        for run_id in failed:  # with the reason
            error = str(runs.get_run(project, run_id).error).lower()
            assert "connection" in error or "store was unavailable" in error, error
        jobs = project.run_store().find("jobs", {"run_id": {"$in": ids}})
        assert len(jobs) == len(ids)
        for run_id in ids:
            nodes = [
                n.node_id for n in runs.get_run(project, run_id).nodes if n.status == "completed"
            ]
            assert len(nodes) == len(set(nodes)), run_id
        assert all(w.is_alive() for w in workers)
    finally:
        other.close()


def test_the_command_line(project: AppContext, tmp_path: Path, capsys: Any) -> None:
    settings = ["--settings", str(tmp_path / "one" / "studio.json")]
    project.close()
    cli.main(["runs", "list", *settings, "--json"])
    assert json.loads(capsys.readouterr().out)["runs"] == []
    for command in (
        ["runs", "list", "--store", project.store],
        ["store", "backup", *settings, str(tmp_path / "b")],
    ):
        with pytest.raises(SystemExit):
            cli.main(command)
    said = capsys.readouterr().err
    assert "needs --settings" in said and "pg_dump" in said
    target = f"sqlcipher:///{tmp_path / 'copy.sqlite'}"
    os.environ["TYROCRAFT_STORE_KEY"] = "ab" * 32
    try:
        cli.main(["store", "copy", *settings, target])
        with open_store(target) as copied:
            assert copied.count("project_settings") == 1
    finally:
        del os.environ["TYROCRAFT_STORE_KEY"]
    with pytest.raises(Invalid, match="in use"):
        assets.copy_store(project, project.store)


def test_a_whole_server_moves_there_and_back(
    server: Server, new: Callable[..., str], tmp_path: Path, monkeypatch: Any
) -> None:
    pytest.importorskip("sqlcipher3")
    location, runs_of = new(), {}
    cli.main(["init", "--served", str(tmp_path / "files")])
    files = AppContext.from_settings(settings_path=tmp_path / "files" / "studio.json")
    access.add_user(files, "boss", "super_admin")
    sales = files.groups.open(groups.create_group(files, "sales").group_id)
    token = access.add_user(sales, "sam", "creator").token.token
    run_id = runs.start_run(sales, TEMPLATE, _given(sales, TEMPLATE), dry_run=True)
    assert _finished(sales, run_id) == "succeeded"
    with monkeypatch.context() as broken:  # nothing is left of a copy that fails
        broken.setattr(groups, "_copy_users", lambda *_: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            groups.copy_server(files, location)
        assert not store_exists(location) and not store_exists(f"{location}_{sales.group}")
    with psycopg.connect(
        host="127.0.0.1", port=server.port, user="tyro", dbname="postgres", password=PASSWORD
    ) as other:
        schema = f"{location.split('=')[1]}_access"
        other.execute(f"CREATE SCHEMA {schema}")  # somebody else's, although empty
        other.commit()
        with pytest.raises(Invalid, match="exists already"):
            groups.copy_server(files, location)
        assert not store_exists(location)
        other.execute(f"DROP SCHEMA {schema}")  # it is still there
    copied = groups.copy_server(files, location)
    assert copied.users is not None and copied.users["users"] == 2 and copied.groups
    back = f"sqlcipher:///{tmp_path / 'back' / 'studio.sqlite'}"
    there = _machine(tmp_path / "there", location)
    (tmp_path / "back").mkdir()
    groups.copy_server(there, back)
    (tmp_path / "back" / "studio.json").write_text(json.dumps({"assets": "store", "store": back}))
    again = AppContext.from_settings(settings_path=tmp_path / "back" / "studio.json")
    for ctx in (files, there, again):
        person = ctx.access.authenticate(token)
        project = ctx.groups.open(ctx.groups.find("sales"))
        assert person.role_in(project.group) == "creator"
        runs_of[ctx] = runs.get_run(project, run_id).model_dump()
        ctx.close()
    assert runs_of[files] == runs_of[there] == runs_of[again]


def test_settings_say_what_is_wrong(tmp_path: Path) -> None:
    with pytest.raises(SettingsError, match="password"):
        _machine(tmp_path / "x", "postgresql://u:hunter2@localhost/db")

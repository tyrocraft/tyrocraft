"""Stores in PostgreSQL (``postgresql://user@host/database?schema=name``).

Imported only for such a location: the driver ``psycopg`` comes with the ``postgres`` extra. Each
store is a schema with one table of JSON documents, as :class:`~.nosql_engine.SQLiteEngine` has
it. The reasons for all this: ``docs/adr/0002-postgresql.md``.
"""

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
import weakref
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlsplit

from .nosql_engine import (
    POSTGRES_SCHEME,
    NoSQLEngine,
    StoreFormatError,
    _stamped,
    _utc_now_iso,
)

logger = logging.getLogger(__name__)

#: The environment variable with the password, or with ``file:`` and the path of a file that has
#: it. Without it, the driver looks where every program does (``PGPASSWORD``, ``~/.pgpass``)
PASSWORD_VARIABLE = "TYROCRAFT_STORE_PASSWORD"
DEFAULT_SCHEMA = "tyrocraft"
#: How long a transaction waits for that of somebody else, and a lost connection is tried again
WAIT_SECONDS = 30.0
#: The oldest version that is supported
OLDEST_VERSION = 15

#: The names of the stores that belong to another one (:func:`~.nosql_engine.beside`) are longer
_SCHEMA = re.compile(r"[a-z_][a-z0-9_]{0,49}(_access|_server|_[0-9a-f]{12})?")
_OPTIONS = {"schema", "sslmode", "sslrootcert", "host"}
_WITH_TLS = ("require", "verify-ca", "verify-full")
_WITHOUT_TLS = ("disable", "allow", "prefer")
#: How much of a text an index has: a longer one doesn't fit into an entry
_INDEXED = 200


@dataclass(frozen=True)
class Place:
    """What a location names."""

    host: str  # a directory: that of a socket on this machine
    port: Optional[int]
    user: Optional[str]
    database: str
    schema: str
    sslmode: Optional[str]
    sslrootcert: Optional[str]

    @property
    def local(self) -> bool:
        """Whether nothing goes over a network."""
        return self.host.startswith("/") or self.host in ("", "localhost", "127.0.0.1", "::1")

    def location(self, schema: str) -> str:
        """Where ``schema`` in the same database is."""
        host = f"[{self.host}]" if ":" in self.host else self.host
        at = "" if self.host.startswith("/") else host + (f":{self.port}" if self.port else "")
        user = f"{quote(self.user, safe='')}@" if self.user else ""
        options = {"schema": schema, "sslmode": self.sslmode, "sslrootcert": self.sslrootcert}
        if self.host.startswith("/"):
            options["host"] = self.host
        query = "&".join(f"{k}={quote(v, safe='/')}" for k, v in options.items() if v)
        return f"{POSTGRES_SCHEME}{user}{at}/{quote(self.database, safe='')}?{query}"


def place(location: str) -> Place:
    """What ``location`` names. Its text is in no message: somebody may have put a password in it.

    Raises:
        StoreFormatError: It isn't such a location, has a password, or allows a connection
            without TLS to another machine
    """
    try:
        url = urlsplit(location)
        port = url.port
        given = parse_qsl(url.query, keep_blank_values=True, strict_parsing=bool(url.query))
    except ValueError:
        raise StoreFormatError(f"write {_FORM}") from None
    options = dict(given)
    if url.password is not None:
        raise StoreFormatError(
            f"leave the password out of the store's location: set {PASSWORD_VARIABLE} to it, or "
            "to file:PATH"
        )
    if unknown := sorted(options.keys() - _OPTIONS):
        raise StoreFormatError(f"unknown option {unknown[0]!r} in the store's location: {_FORM}")
    if len(given) != len(options) or url.fragment or not url.path.strip("/"):
        raise StoreFormatError(f"write {_FORM}")
    schema = options.get("schema", DEFAULT_SCHEMA)
    if not _SCHEMA.fullmatch(schema) or schema.startswith("pg_"):
        raise StoreFormatError(
            "the schema has up to 50 lower-case letters, digits and _, and doesn't start with a "
            "digit or pg_"
        )
    found = Place(
        host=options.get("host") or url.hostname or "",
        port=port,
        user=unquote(url.username) if url.username else None,
        database=unquote(url.path.lstrip("/")),
        schema=schema,
        sslmode=options.get("sslmode"),
        sslrootcert=options.get("sslrootcert"),
    )
    if found.sslmode not in (None, *_WITH_TLS, *_WITHOUT_TLS):
        raise StoreFormatError(f"sslmode must be one of {', '.join(_WITH_TLS)}")
    if not found.local and found.sslmode in _WITHOUT_TLS:
        raise StoreFormatError(
            "a connection to another machine needs TLS: leave out sslmode, or choose one of "
            f"{', '.join(_WITH_TLS)}"
        )
    return found


_FORM = "postgresql://USER@HOST/DATABASE?schema=NAME"


def _driver() -> Any:
    try:
        import psycopg
    except ImportError as e:
        raise StoreFormatError(
            'A PostgreSQL store needs the postgres extra: pip install -e ".[postgres]" in a '
            "checkout"
        ) from e
    return psycopg


def _password() -> Optional[str]:
    given = os.environ.get(PASSWORD_VARIABLE, "")
    if not given.startswith("file:"):
        return given or None
    path = Path(given.removeprefix("file:"))
    try:
        return path.read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, ValueError) as e:
        reason = e.strerror if isinstance(e, OSError) else "it isn't text"
        raise StoreFormatError(
            f"The file {path} that {PASSWORD_VARIABLE} names can't be read: {reason}"
        ) from None


def _connect(where: Place) -> Any:
    """A connection on which every statement counts at once, but for those in a transaction."""
    secure = where.sslmode or (None if where.local else "verify-full")
    options = {
        "host": where.host or None,
        "port": where.port,
        "user": where.user,
        "dbname": where.database,
        "password": _password(),
        "sslmode": secure,
        # The certificates that this machine trusts, unless the location names one
        "sslrootcert": where.sslrootcert or ("system" if secure == "verify-full" else None),
        "application_name": "tyrocraft",
        "connect_timeout": 10,
        # A server or network that is gone is noticed, also while waiting for an answer
        "keepalives_idle": 10,
        "keepalives_interval": 5,
        "keepalives_count": 3,
        "tcp_user_timeout": 30_000,
    }
    connection = _driver().connect(
        **{name: value for name, value in options.items() if value is not None},
        autocommit=True,
        prepare_threshold=None,  # a pooler between may use another server connection
    )
    try:
        connection.execute(f"SET lock_timeout = {int(WAIT_SECONDS * 1000)}")
        # The locks of a machine that vanished in the middle of a transaction
        connection.execute("SET idle_in_transaction_session_timeout = '5min'")
        connection.execute("SET client_encoding = 'UTF8'")
    except BaseException:
        connection.close()
        raise
    return connection


def _reason(error: BaseException) -> str:
    """The driver's message in one line; it never has the password."""
    return " ".join(str(error).split()) or type(error).__name__


def problem(location: str, creatable: bool = False) -> Optional[str]:
    """Why the store at ``location`` can't be opened, or None; ``creatable``: it may be missing."""
    try:
        where = place(location)
        if not _exists(where) and not creatable:
            return f"there is no store in the schema {where.schema}"
    except StoreFormatError as e:
        return str(e)
    except _driver().Error as e:
        return f"can't connect: {_reason(e)}"
    return None


def exists(location: str) -> bool:
    """Whether there is a store at ``location``. Raises ``StoreFormatError``: it can't be reached."""
    try:
        return _exists(place(location))
    except _driver().Error as e:
        raise StoreFormatError(f"PostgreSQL: can't connect: {_reason(e)}") from e


def _exists(where: Place) -> bool:
    with _connect(where) as connection:
        found = connection.execute("SELECT to_regclass(%s)", [f"{where.schema}.documents"])
        return found.fetchone()[0] is not None


def is_taken(location: str) -> bool:
    """Whether the schema of ``location`` exists. Raises ``StoreFormatError``: can't connect."""
    where = place(location)
    try:
        with _connect(where) as connection:
            found = connection.execute(
                "SELECT count(*) FROM pg_namespace WHERE nspname = %s", [where.schema]
            )
            return bool(found.fetchone()[0])
    except _driver().Error as e:
        raise StoreFormatError(f"PostgreSQL: can't connect: {_reason(e)}") from e


def drop(location: str) -> None:
    """Delete the store at ``location``, if there is one."""
    where = place(location)
    with _connect(where) as connection:
        if _exists(where):  # never a schema that something else uses
            connection.execute(f'DROP TABLE "{where.schema}".documents')
            with suppress(_driver().Error):  # something else is in it, or it isn't ours
                connection.execute(f'DROP SCHEMA "{where.schema}"')


# ---------------------------------------------------------------------- documents as JSON

# PostgreSQL refuses some texts that JSON allows: a null character, half of a surrogate pair. They
# are kept as this character (of the private use area) and their number, as is the character itself
_MARK = "\ue000"
_ESCAPES = re.compile(
    r"\\(?:u(0000|e000|d[89ab][0-9a-f]{2}\\ud[c-f][0-9a-f]{2}|d[89a-f][0-9a-f]{2})|.)"
)
_MARKS = re.compile(
    r'"(?:\\ue000|\ue000)(NaN|-?Infinity)"|(?:\\ue000|\ue000)([0-9a-f]{4})|\\(?:u[0-9a-f]{4}|.)'
)


def _escaped(match: "re.Match[str]") -> str:
    code = match[1]
    return match[0] if code is None or len(code) > 4 else f"\\ue000{code}"


def _without_nan(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return _MARK + json.dumps(value)
    if isinstance(value, dict):
        return {k: _without_nan(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_nan(v) for v in value]
    return value


def _encode(value: Any) -> str:
    """``value`` as JSON that PostgreSQL takes; :func:`_decode` gives it back."""
    text = _ESCAPES.sub(_escaped, json.dumps(value))
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:  # the marks of these go in after the text's own ones
        text = json.dumps(_without_nan(json.loads(text)))
    return text


def _decode(text: str) -> Any:
    if "\\ue000" in text or _MARK in text:
        text = _MARKS.sub(lambda m: m[1] or (f"\\u{m[2]}" if m[2] else m[0]), text)
    return json.loads(text)


def _text(value: str) -> str:
    """A text as it is in a stored document."""
    return str(json.loads(_ESCAPES.sub(_escaped, json.dumps(value))))


# ---------------------------------------------------------------------- queries


def _name(field: str) -> str:
    """The name of a top-level field as an SQL literal (in a statement with parameters)."""
    return "'" + _text(field).replace("'", "''").replace("%", "%%") + "'"


def _type(field: str) -> str:
    """The SQL expression for a field's JSON type (NULL when the field is missing)."""
    return f"json_typeof(doc->{_name(field)})"


def _string(field: str) -> str:
    """The SQL expression for the text of a field, compared as in Python; else NULL."""
    name = _name(field)
    return f"(CASE json_typeof(doc->{name}) WHEN 'string' THEN doc->>{name} END) COLLATE \"C\""


def _number(field: str) -> str:
    """The SQL expression for the number of a field, true and false as 1 and 0; else NULL."""
    return _number_of(f"doc->{_name(field)}", f"doc->>{_name(field)}")


def _number_of(value: str, text: str) -> str:
    return (
        f"(CASE json_typeof({value}) WHEN 'number' THEN ({text})::numeric"
        f" WHEN 'boolean' THEN (CASE {text} WHEN 'true' THEN 1 ELSE 0 END)::numeric"
        # JSON has no numbers for these (:func:`_encode`)
        f" WHEN 'string' THEN (CASE {text} WHEN '{_MARK}Infinity' THEN 'Infinity'"
        f" WHEN '{_MARK}-Infinity' THEN '-Infinity' END)::numeric END)"
    )


def _numeric(value: Any) -> Decimal:
    return Decimal(int(value)) if isinstance(value, int) else Decimal(repr(value))


def _equals(field: str, value: Any) -> Tuple[str, List[Any]]:
    """Python equality of a field with ``value``, as :class:`TinyDBEngine` compares."""
    if value is None:
        return f"{_type(field)} = 'null'", []
    if isinstance(value, (bool, int, float)):  # True == 1 == 1.0, as in Python
        return f"{_number(field)} = %s", [_numeric(value)]
    if isinstance(value, str):
        text = _text(value)
        start = f"left({_string(field)}, {_INDEXED}) = %s"  # what the index has
        return f"({start} AND {_string(field)} = %s)", [text[:_INDEXED], text]
    return (
        f"({_type(field)} IN ('object', 'array') AND (doc->{_name(field)})::jsonb = %s::jsonb)",
        [_encode(value)],
    )


_COMPARISONS = {"$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}


def _condition(field: str, op: str, value: Any) -> Tuple[str, List[Any]]:
    """One query condition as SQL with its parameters."""
    if op == "$eq":
        return _equals(field, value)
    if op == "$ne":  # the field must exist, as in TinyDB
        clause, params = _equals(field, value)
        return f"({_type(field)} IS NOT NULL AND NOT coalesce({clause}, false))", params
    if op in _COMPARISONS:
        if isinstance(value, (bool, int, float)):
            return f"{_number(field)} {_COMPARISONS[op]} %s", [_numeric(value)]
        if not isinstance(value, str):
            return "false", []
        text, string = _text(value), _string(field)
        start = f"left({string}, {_INDEXED}) {_COMPARISONS[op][0]}= %s"
        return f"({start} AND {string} {_COMPARISONS[op]} %s)", [text[:_INDEXED], text]
    if op == "$in":
        texts = [_text(v) for v in value if isinstance(v, str)]
        numbers = [_numeric(v) for v in value if isinstance(v, (bool, int, float))]
        parts = [_equals(field, v) for v in value if not isinstance(v, (str, bool, int, float))]
        if texts:
            string = _string(field)
            clause = (
                f"(left({string}, {_INDEXED}) = ANY(%s::text[]) AND {string} = ANY(%s::text[]))"
            )
            parts.append((clause, [[text[:_INDEXED] for text in texts], texts]))
        if numbers:
            parts.append((f"{_number(field)} = ANY(%s::numeric[])", [numbers]))
        if not parts:
            return "false", []
        return f"({' OR '.join(c for c, _ in parts)})", [p for _, ps in parts for p in ps]
    if op == "$contains":  # an array with an element equal to the value
        clause, params = _element_equals(value)
        array = f"(CASE {_type(field)} WHEN 'array' THEN doc->{_name(field)} ELSE '[]'::json END)"
        return f"EXISTS (SELECT 1 FROM json_array_elements({array}) AS e(v) WHERE {clause})", params
    if op == "$exists":
        return f"doc->{_name(field)} IS {'NOT ' if value else ''}NULL", []
    raise ValueError(f"Unsupported query operator: {op}")


def _element_equals(value: Any) -> Tuple[str, List[Any]]:
    if value is None:
        return "json_typeof(v) = 'null'", []
    if isinstance(value, (bool, int, float)):
        return f"{_number_of('v', ELEMENT)} = %s", [_numeric(value)]
    if isinstance(value, str):
        return f"(json_typeof(v) = 'string' AND {ELEMENT} = %s)", [_text(value)]
    return "(json_typeof(v) IN ('object', 'array') AND v::jsonb = %s::jsonb)", [_encode(value)]


#: The text of an array's element
ELEMENT = "(v#>>'{}')"


class PostgresEngine(NoSQLEngine):
    """:class:`NoSQLEngine` on a schema in PostgreSQL: the same documents, queries and results as
    :class:`~.nosql_engine.SQLiteEngine`, for processes on several machines.

    Readers never wait; writers of one store take turns (a lock of the store's own), so
    :meth:`transaction` is atomic for all of them. A lost connection is made again for up to
    :data:`WAIT_SECONDS`, but not within a transaction: that one fails, and nothing of it counts.

    Args:
        db_path: The location
        auto_create_dir: Not used; the schema and its table are made if they are missing

    Raises:
        StoreFormatError: Without the driver, or if the store can't be opened
    """

    def __init__(self, db_path: str, auto_create_dir: bool = True, create: bool = True) -> None:
        self.driver = _driver()
        self._place = place(db_path)
        self._table = f'"{self._place.schema}".documents'
        key = hashlib.sha256(f"tyrocraft {self._place.schema}".encode()).digest()
        self._key = int.from_bytes(key[:8], "big", signed=True)
        self._lock = threading.RLock()
        self._depth = 0  # nesting of transaction() in this instance
        self._reading = False  # in a snapshot()
        self._closed = False
        self._indexed: Set[Tuple[str, str]] = set()  # kinds and fields with an index
        self._wanted: Set[Tuple[str, str]] = set()  # what the next write indexes
        self._undone: Optional[weakref.ref[BaseException]] = None
        self._conn: Any = None
        try:
            self._conn = _connect(self._place)
            version = self._conn.info.server_version // 10000
            if version < OLDEST_VERSION:
                raise StoreFormatError(
                    f"PostgreSQL {version} is too old: {OLDEST_VERSION} or newer is needed"
                )
            self._prepare(create)
        except self.driver.Error as e:
            self.close()
            raise StoreFormatError(f"The PostgreSQL store can't be opened: {_reason(e)}") from e
        except BaseException:
            self.close()
            raise

    def _prepare(self, create: bool) -> None:
        """Create the schema and its table if they are missing, or without ``create`` raise
        ``StoreFormatError``."""
        found = self._conn.execute("SELECT to_regclass(%s)", [self._table]).fetchone()
        if found[0] is None:
            if not create:
                raise StoreFormatError("There is no such store in the database (any more)")
            with self.transaction():
                self._conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{self._place.schema}"')
                self._conn.execute(
                    f"CREATE TABLE IF NOT EXISTS {self._table}"
                    " (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,"
                    " collection text NOT NULL, doc json NOT NULL)"
                )
                self._conn.execute(
                    f"CREATE INDEX IF NOT EXISTS documents_collection"
                    f" ON {self._table} (collection, id)"
                )

    # ------------------------------------------------------------ the connection

    def _lost(self) -> bool:
        return self._conn is None or bool(self._conn.closed or self._conn.broken)

    def _connect_again(self) -> None:
        """Make the lost connection again, for a while. Raises the driver's ``OperationalError``."""
        if self._closed:
            raise self.driver.InterfaceError("The store is closed")
        deadline, pause = time.monotonic() + WAIT_SECONDS, 0.1
        logger.warning("The connection to PostgreSQL is lost: connecting again")
        while True:
            try:
                self._conn = _connect(self._place)
                logger.warning("Connected to PostgreSQL again")
                return
            except self.driver.OperationalError:
                if time.monotonic() + pause > deadline:
                    raise
            time.sleep(pause)
            pause = min(pause * 2, 2.0)

    def _read(self, sql: str, params: Sequence[Any] = ()) -> List[Tuple[Any, ...]]:
        """The rows of a statement that only reads: outside a block, it is sent again if the
        connection was lost."""
        with self._lock:
            again = not self._depth and not self._reading
            if again and self._lost():
                self._connect_again()
            try:
                return list(self._conn.execute(sql, params or None).fetchall())
            except self.driver.Error:
                if not again or not self._lost():
                    raise
            self._connect_again()
            return list(self._conn.execute(sql, params or None).fetchall())

    def _begin(self) -> None:
        """Start a transaction, once no other one writes to the store."""
        for attempt in (1, 2):
            if self._lost():
                self._connect_again()
            try:
                self._conn.execute("BEGIN")
                self._conn.execute("SELECT pg_advisory_xact_lock(%s)", [self._key])
                return
            except self.driver.Error:  # nothing was done yet
                lost = self._lost()
                self._rollback()
                if not lost or attempt == 2:
                    raise

    def _rollback(self) -> None:
        if not self._lost():
            with suppress(self.driver.Error):  # the connection is lost: the server does it
                self._conn.execute("ROLLBACK")

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """A write transaction, atomic for all users of the store; re-entrant."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self._begin()
            self._depth = 1
            ends = False
            try:
                self._create_wanted_indexes()
                yield
                if self._conn.info.transaction_status == self.driver.pq.TransactionStatus.INERROR:
                    # Somebody caught it: COMMIT would undo everything and not say so
                    raise self.driver.InternalError(
                        "The transaction can't be stored: a statement in it had failed"
                    )
                ends = True
                self._conn.execute("COMMIT")
            except BaseException as e:
                if not ends and isinstance(e, self.driver.Error) and self._lost():
                    self._undone = weakref.ref(e)  # after COMMIT was sent, nobody knows
                self._indexed.clear()  # what was made in it is gone
                self._rollback()
                raise
            finally:
                self._depth = 0

    def undone(self, error: BaseException) -> bool:
        """Whether the connection was lost in the middle of ``error``'s transaction."""
        return self._undone is not None and self._undone() is error

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """A read transaction: it neither waits for writers nor holds them up."""
        with self._lock:
            if self._lost():
                self._connect_again()
            self._conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            self._reading = True
            try:
                yield
            finally:
                self._reading = False
                self._rollback()

    def optimize(self) -> None:
        """Sample the documents (``ANALYZE``), so that the server chooses the right index."""
        with self.transaction():
            self._conn.execute(f"ANALYZE {self._table}")

    def _create_wanted_indexes(self) -> None:
        for kind, field in sorted(self._wanted - self._indexed):
            name = f"documents_{hashlib.sha256(f'{kind} {field}'.encode()).hexdigest()[:16]}"
            string = f"left({_string(field)}, {_INDEXED})"
            value = string if kind == "text" else _number(field)
            self._conn.execute(  # %% is only undone with parameters
                f"CREATE INDEX IF NOT EXISTS {name} ON {self._table}"
                f" (collection, ({value}))".replace("%%", "%")
            )
            self._indexed.add((kind, field))
        self._wanted.clear()

    # ------------------------------------------------------------------ queries

    def _where(self, collection: str, query: Optional[Dict[str, Any]]) -> Tuple[str, List[Any]]:
        """The WHERE clause and its parameters for a query dictionary."""
        clauses = ["collection = %s"]
        params: List[Any] = [collection]
        for field, value in (query or {}).items():
            operators = value if isinstance(value, dict) else {"$eq": value}
            for op, op_value in operators.items():
                if op in ("$eq", "$in") or op in _COMPARISONS:
                    for one in op_value if op == "$in" else [op_value]:
                        if isinstance(one, str):
                            self._want("text", field)
                        elif isinstance(one, (int, float)):
                            self._want("number", field)
                clause, clause_params = _condition(field, op, op_value)
                clauses.append(clause)
                params.extend(clause_params)
        return " AND ".join(clauses), params

    def _want(self, kind: str, field: str) -> None:
        if (kind, field) not in self._indexed:
            self._wanted.add((kind, field))

    # --------------------------------------------------------------------- CRUD

    def insert(self, collection: str, document: Dict[str, Any]) -> str:
        """Insert a document into a collection."""
        return self.insert_many(collection, [document])[0]

    def insert_many(
        self, collection: str, documents: List[Dict[str, Any]], keep_metadata: bool = False
    ) -> List[str]:
        """Insert multiple documents into a collection."""
        texts = [_encode(_stamped(document, keep_metadata)) for document in documents]
        with self.transaction():
            rows = self._conn.execute(
                f"INSERT INTO {self._table} (collection, doc)"
                " SELECT %s, doc::json FROM unnest(%s::text[]) WITH ORDINALITY AS new(doc, n)"
                " ORDER BY n RETURNING id",
                [collection, texts],
            )
            return sorted((str(row[0]) for row in rows), key=int)

    def find(
        self,
        collection: str,
        query: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Find documents in a collection matching a query, in insertion order."""
        with self._lock:
            where, params = self._where(collection, query)
            rows = self._read(
                f"SELECT doc::text FROM {self._table} WHERE {where} ORDER BY id LIMIT %s OFFSET %s",
                [*params, limit or None, skip or 0],
            )
        return [_decode(row[0]) for row in rows]

    def find_latest(
        self,
        collection: str,
        query: Optional[Dict[str, Any]],
        field: str,
        limit: int,
        skip: int = 0,
    ) -> List[Dict[str, Any]]:
        """The ``limit`` documents with the highest ``field`` after the first ``skip``;
        only those are loaded."""
        with self._lock:
            where, params = self._where(collection, query)
            rows = self._read(
                f"SELECT doc::text FROM {self._table} WHERE {where}"
                f" ORDER BY {_string(field)} DESC NULLS LAST, id LIMIT %s OFFSET %s",
                [*params, max(0, limit), skip],
            )
        return [_decode(row[0]) for row in rows]

    def find_without(
        self, collection: str, query: Optional[Dict[str, Any]], fields: Sequence[str]
    ) -> List[Dict[str, Any]]:
        """The documents matching the query without ``fields``, which are not loaded."""
        with self._lock:
            where, params = self._where(collection, query)
            rows = self._read(
                "SELECT (SELECT coalesce(json_object_agg(key, value), '{}')::text"
                f" FROM json_each(doc) WHERE key <> ALL(%s::text[])) FROM {self._table}"
                f" WHERE {where} ORDER BY id",
                [[_text(field) for field in fields], *params],
            )
        return [_decode(row[0]) for row in rows]

    def distinct(self, collection: str, field: str) -> List[str]:
        """The different strings that documents of a collection have as ``field``, sorted."""
        rows = self._read(
            f"SELECT DISTINCT {_string(field)} AS value FROM {self._table}"
            f" WHERE collection = %s AND {_type(field)} = 'string'",
            [collection],
        )
        values = (_decode(json.dumps(row[0])) for row in rows)
        return sorted(value for value in values if isinstance(value, str))  # not infinity

    def find_one(self, collection: str, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Find a single document matching a query."""
        found = self.find(collection, query, limit=1)
        return found[0] if found else None

    def _update(
        self, collection: str, query: Dict[str, Any], update: Dict[str, Any], limit: Optional[int]
    ) -> int:
        # The fields keep their order, which jsonb would lose: changed here, not by the server
        with self.transaction():
            where, params = self._where(collection, query)
            rows = self._read(
                f"SELECT id, doc::text FROM {self._table} WHERE {where} ORDER BY id LIMIT %s",
                [*params, limit],
            )
            change = {**update, "_updated_at": _utc_now_iso()}
            if rows:
                self._conn.execute(
                    f"UPDATE {self._table} AS old SET doc = new.doc::json"
                    " FROM unnest(%s::bigint[], %s::text[]) AS new(id, doc) WHERE old.id = new.id",
                    [
                        [row[0] for row in rows],
                        [_encode({**_decode(r[1]), **change}) for r in rows],
                    ],
                )
            return len(rows)

    def update(self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]) -> int:
        """Update documents matching a query (top-level fields are replaced)."""
        return self._update(collection, query, update_data, None)

    def update_one(
        self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]
    ) -> bool:
        """Update a single document matching a query."""
        return self._update(collection, query, update_data, 1) > 0

    def delete(self, collection: str, query: Dict[str, Any]) -> int:
        """Delete documents matching a query (an empty query deletes all)."""
        with self.transaction():
            where, params = self._where(collection, query)
            return int(
                self._conn.execute(f"DELETE FROM {self._table} WHERE {where}", params).rowcount
            )

    def delete_one(self, collection: str, query: Dict[str, Any]) -> bool:
        """Delete a single document matching a query."""
        with self.transaction():
            where, params = self._where(collection, query)
            deleted = self._conn.execute(
                f"DELETE FROM {self._table} WHERE id ="
                f" (SELECT id FROM {self._table} WHERE {where} ORDER BY id LIMIT 1)",
                params,
            )
            return bool(deleted.rowcount)

    def count(self, collection: str, query: Optional[Dict[str, Any]] = None) -> int:
        """Count documents in a collection matching a query."""
        with self._lock:
            where, params = self._where(collection, query)
            return int(
                self._read(f"SELECT count(*) FROM {self._table} WHERE {where}", params)[0][0]
            )

    def drop_collection(self, collection: str) -> bool:
        """Drop/delete an entire collection."""
        return self.delete(collection, {}) > 0

    def list_collections(self) -> List[str]:
        """List all collections that hold documents."""
        rows = self._read(f"SELECT DISTINCT collection FROM {self._table}")
        return sorted(row[0] for row in rows)

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            self._closed = True
            if self._conn is not None:
                self._conn.close()

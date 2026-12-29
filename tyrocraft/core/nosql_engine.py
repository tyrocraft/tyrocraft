"""
Document stores: the NoSQLEngine interface, TinyDBEngine, SQLiteEngine and open_store.

This module provides a generic interface for NoSQL database operations,
enabling storage and retrieval of JSON data for model registries, agent
workflows, and workflow execution tracking.

The engine is designed with an abstract interface that can be implemented
for different NoSQL databases (TinyDB, MongoDB, etc.) without changing
the client code.

Example:
    >>> from tyrocraft.core.nosql_engine import open_store
    >>> engine = open_store("./data/agent.sqlite")
    >>>
    >>> # Store a model in the registry
    >>> model_id = engine.insert("model_registry", {
    ...     "model_name": "gpt-4",
    ...     "capabilities": ["reasoning", "code_generation"],
    ...     "max_tokens": 8192
    ... })
    >>>
    >>> # Retrieve models with specific capabilities
    >>> models = engine.find("model_registry", {
    ...     "capabilities": {"$contains": "reasoning"}
    ... })
    >>>
    >>> # Update a model
    >>> engine.update("model_registry", {"model_name": "gpt-4"}, {
    ...     "max_tokens": 128000
    ... })
"""

import contextlib
import hashlib
import json
import math
import os
import re
import sqlite3
import stat
import sys
import threading
import time
import weakref
from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import (
    Any,
    Callable,
    ContextManager,
    Dict,
    Iterator,
    List,
    Literal,
    Optional,
    Self,
    Sequence,
    Set,
    Tuple,
    Union,
    cast,
)

#: How long a SQLite statement waits for the locks of other connections
_BUSY_TIMEOUT_SECONDS = 30.0


def _utc_now_iso() -> str:
    """Current UTC time as a naive ISO string (the format stored so far).

    Replaces the deprecated datetime.utcnow() without changing stored values.
    """
    return datetime.now(UTC).replace(tzinfo=None).isoformat()


def _stamped(document: Dict[str, Any], keep_metadata: bool = False) -> Dict[str, Any]:
    """``document`` with ``_created_at`` and ``_updated_at``: now, or with
    ``keep_metadata`` the ones it carries (now where it has none)."""
    now = _utc_now_iso()
    stamps = {"_created_at": now, "_updated_at": now}
    return {**stamps, **document} if keep_metadata else {**document, **stamps}


class NoSQLEngine(ABC):
    """
    Abstract base class for NoSQL database engines.

    This class defines the interface that all concrete NoSQL engine
    implementations must follow. It provides methods for CRUD operations,
    querying, and collection management.
    """

    @abstractmethod
    def insert(self, collection: str, document: Dict[str, Any]) -> str:
        """
        Insert a document into a collection.

        Args:
            collection: The collection/table name
            document: The JSON document to insert

        Returns:
            The unique identifier of the inserted document

        Raises:
            ValueError: If the document is invalid
        """
        pass

    @abstractmethod
    def insert_many(
        self, collection: str, documents: List[Dict[str, Any]], keep_metadata: bool = False
    ) -> List[str]:
        """
        Insert multiple documents into a collection.

        Args:
            collection: The collection/table name
            documents: List of JSON documents to insert
            keep_metadata: Keep the ``_created_at`` and ``_updated_at`` the
                documents carry (as when copying a store), instead of now

        Returns:
            List of unique identifiers of the inserted documents

        Raises:
            ValueError: If any document is invalid
        """
        pass

    @abstractmethod
    def find(
        self,
        collection: str,
        query: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """
        Find documents in a collection matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria (None returns all documents)
            limit: Maximum number of documents to return
            skip: Number of documents to skip

        Returns:
            List of matching documents

        Example queries:
            {"name": "John"}  # Exact match
            {"age": {"$gt": 25}}  # Greater than
            {"tags": {"$contains": "python"}}  # Array contains
        """
        pass

    @abstractmethod
    def find_one(self, collection: str, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        Find a single document matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria

        Returns:
            The first matching document, or None if no match found
        """
        pass

    @abstractmethod
    def update(self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]) -> int:
        """
        Update documents matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria to select documents
            update_data: Fields to update

        Returns:
            Number of documents updated
        """
        pass

    @abstractmethod
    def update_one(
        self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]
    ) -> bool:
        """
        Update a single document matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria to select document
            update_data: Fields to update

        Returns:
            True if a document was updated, False otherwise
        """
        pass

    @abstractmethod
    def delete(self, collection: str, query: Dict[str, Any]) -> int:
        """
        Delete documents matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria to select documents

        Returns:
            Number of documents deleted
        """
        pass

    @abstractmethod
    def delete_one(self, collection: str, query: Dict[str, Any]) -> bool:
        """
        Delete a single document matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria to select document

        Returns:
            True if a document was deleted, False otherwise
        """
        pass

    @abstractmethod
    def count(self, collection: str, query: Optional[Dict[str, Any]] = None) -> int:
        """
        Count documents in a collection matching a query.

        Args:
            collection: The collection/table name
            query: Filter criteria (None counts all documents)

        Returns:
            Number of matching documents
        """
        pass

    @abstractmethod
    def drop_collection(self, collection: str) -> bool:
        """
        Drop/delete an entire collection.

        Args:
            collection: The collection/table name

        Returns:
            True if the collection was dropped, False if it didn't exist
        """
        pass

    @abstractmethod
    def list_collections(self) -> List[str]:
        """
        List all collections in the database.

        Returns:
            List of collection names
        """
        pass

    def find_latest(
        self,
        collection: str,
        query: Optional[Dict[str, Any]],
        field: str,
        limit: int,
        skip: int = 0,
    ) -> List[Dict[str, Any]]:
        """The ``limit`` documents matching the query with the highest ``field`` (a string,
        e.g. an ISO time), highest first, after the first ``skip``; those without it last."""
        found = self.find(collection, query)
        return sorted(found, key=lambda doc: doc.get(field) or "", reverse=True)[skip:][:limit]

    def find_without(
        self, collection: str, query: Optional[Dict[str, Any]], fields: Sequence[str]
    ) -> List[Dict[str, Any]]:
        """The documents matching the query without ``fields`` (large ones not needed)."""
        found = self.find(collection, query)
        return [{k: v for k, v in doc.items() if k not in fields} for doc in found]

    def distinct(self, collection: str, field: str) -> List[str]:
        """The different strings that documents of a collection have as ``field``, sorted."""
        values = (doc.get(field) for doc in self.find(collection))
        return sorted({value for value in values if isinstance(value, str)})

    def transaction(self) -> ContextManager[Any]:
        """A re-entrant block whose reads and writes no other user of the store interleaves.

        Use it for check-then-write sequences. The default is a lock per
        instance, so it is atomic within one process only; engines with real
        transactions override it.
        """
        lock = self.__dict__.setdefault("_transaction_lock", threading.RLock())
        return cast("ContextManager[Any]", lock)

    def snapshot(self) -> Optional[ContextManager[Any]]:
        """A block whose reads all see the store as it was at the first one, while others
        write on; don't write in it. None if the engine can't: hold
        :meth:`transaction` of the instance that writes instead."""
        return None

    def undone(self, error: BaseException) -> bool:
        """Whether ``error`` is that of a transaction of which surely nothing was stored, as the
        connection to the store was lost: it can be done again."""
        return False

    def optimize(self) -> None:
        """Let the engine prepare for faster queries, now and then (maintenance)."""
        return None  # nothing to do by default

    def refresh(self) -> None:
        """Drop anything cached, so the next read sees what other processes wrote."""
        return None  # nothing cached by default

    def __enter__(self) -> Self:
        """Context manager support: the engine closes when the block ends."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        """Context manager cleanup."""
        self.close()
        return False

    @abstractmethod
    def close(self) -> None:
        """
        Close the database connection and release resources.
        """
        pass


_new_tinydb_lock = threading.Lock()


class TinyDBEngine(NoSQLEngine):
    """
    TinyDB implementation of the NoSQL engine.

    This engine uses TinyDB for lightweight, file-based JSON storage.
    Only one process may use a file: a second one that writes can destroy it.

    Features:
        - File-based storage (no server required)
        - Thread-safe operations
        - Support for complex queries
        - Automatic ID generation

    Args:
        db_path: Path to the database file (default: ":memory:" for in-memory)
        auto_create_dir: Automatically create parent directories if needed

    Example:
        >>> engine = TinyDBEngine(db_path="./data/agent.json")
        >>> doc_id = engine.insert("workflows", {"name": "data-pipeline"})
        >>> workflows = engine.find("workflows", {"name": "data-pipeline"})
    """

    def __init__(self, db_path: str = ":memory:", auto_create_dir: bool = True):
        """Initialize the TinyDB engine."""
        try:
            from tinydb import Query, TinyDB
            from tinydb.storages import MemoryStorage
        except ImportError:
            raise ImportError(
                "TinyDB is required for TinyDBEngine. Install it with: pip install tinydb"
            ) from None

        self._db_path = db_path
        self._lock = threading.RLock()
        self._Query = Query

        # Create parent directory if needed
        if db_path != ":memory:" and auto_create_dir:
            db_file = Path(db_path)
            db_file.parent.mkdir(parents=True, exist_ok=True)

        # Initialize database
        if db_path == ":memory:":
            self._db = TinyDB(storage=MemoryStorage)
        else:
            with _new_tinydb_lock:  # or another instance could write before the size is known
                self._db = TinyDB(db_path)
                path = Path(db_path)
                if path.suffix.lower() != ".json" and not path.stat().st_size:
                    # Or is_sqlite_store() takes it for a new SQLite store before its first write
                    self._db.storage.write({})

    def _get_table(self, collection: str) -> Any:
        """Get or create a table for a collection."""
        with self._lock:
            return self._db.table(collection)

    def _build_query(self, query_dict: Dict[str, Any]) -> Any:
        """
        Build a TinyDB query from a dictionary.

        Supports operators:
            - $eq: Equal (default if no operator specified)
            - $gt: Greater than
            - $gte: Greater than or equal
            - $lt: Less than
            - $lte: Less than or equal
            - $ne: Not equal
            - $in: In array
            - $contains: Array contains value
            - $exists: Field exists
        """
        if not query_dict:
            return None

        Q = self._Query()  # Instantiate Query object
        conditions = []

        for field, value in query_dict.items():
            if isinstance(value, dict):
                # Handle operators
                for op, op_value in value.items():
                    if op == "$gt":
                        conditions.append(Q[field] > op_value)
                    elif op == "$gte":
                        conditions.append(Q[field] >= op_value)
                    elif op == "$lt":
                        conditions.append(Q[field] < op_value)
                    elif op == "$lte":
                        conditions.append(Q[field] <= op_value)
                    elif op == "$ne":
                        conditions.append(Q[field] != op_value)
                    elif op == "$in":
                        conditions.append(Q[field].one_of(op_value))
                    elif op == "$contains":
                        # For array fields
                        conditions.append(Q[field].any([op_value]))
                    elif op == "$exists":
                        if op_value:
                            conditions.append(Q[field].exists())
                        else:
                            conditions.append(~Q[field].exists())
                    elif op == "$eq":
                        conditions.append(Q[field] == op_value)
                    else:
                        raise ValueError(f"Unsupported query operator: {op}")
            else:
                # Simple equality
                conditions.append(Q[field] == value)

        # Combine all conditions with AND
        if len(conditions) == 0:
            return None
        elif len(conditions) == 1:
            return conditions[0]
        else:
            result = conditions[0]
            for condition in conditions[1:]:
                result = result & condition
            return result

    def insert(self, collection: str, document: Dict[str, Any]) -> str:
        """Insert a document into a collection."""
        with self._lock:
            table = self._get_table(collection)
            # Add metadata
            doc_with_metadata = {
                **document,
                "_created_at": _utc_now_iso(),
                "_updated_at": _utc_now_iso(),
            }
            doc_id = table.insert(doc_with_metadata)
            return str(doc_id)

    def insert_many(
        self, collection: str, documents: List[Dict[str, Any]], keep_metadata: bool = False
    ) -> List[str]:
        """Insert multiple documents into a collection."""
        with self._lock:
            table = self._get_table(collection)
            docs_with_metadata = [_stamped(doc, keep_metadata) for doc in documents]
            doc_ids = table.insert_multiple(docs_with_metadata)
            return [str(doc_id) for doc_id in doc_ids]

    def find(
        self,
        collection: str,
        query: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
        skip: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        """Find documents in a collection matching a query."""
        with self._lock:
            table = self._get_table(collection)

            if query is None:
                results = table.all()
            else:
                tinydb_query = self._build_query(query)
                if tinydb_query is None:
                    results = table.all()
                else:
                    results = table.search(tinydb_query)

            # Apply skip and limit
            if skip:
                results = results[skip:]
            if limit:
                results = results[:limit]

            return cast("List[Dict[str, Any]]", results)

    def find_one(self, collection: str, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Find a single document matching a query."""
        with self._lock:
            table = self._get_table(collection)
            tinydb_query = self._build_query(query)

            if tinydb_query is None:
                result = table.all()
                return result[0] if result else None
            else:
                return cast("Optional[Dict[str, Any]]", table.get(tinydb_query))

    def update(self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]) -> int:
        """Update documents matching a query."""
        with self._lock:
            table = self._get_table(collection)
            tinydb_query = self._build_query(query)

            # Add updated timestamp
            update_with_metadata = {**update_data, "_updated_at": _utc_now_iso()}

            if tinydb_query is None:
                # Update all documents
                doc_ids = table.update(update_with_metadata)
            else:
                doc_ids = table.update(update_with_metadata, tinydb_query)

            return len(doc_ids) if isinstance(doc_ids, list) else 1

    def update_one(
        self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]
    ) -> bool:
        """Update a single document matching a query."""
        with self._lock:
            table = self._get_table(collection)
            tinydb_query = self._build_query(query)

            # Find the first matching document
            doc = table.get(tinydb_query) if tinydb_query else None
            if not doc:
                return False

            # Add updated timestamp
            update_with_metadata = {**update_data, "_updated_at": _utc_now_iso()}

            # Update using doc_id
            table.update(update_with_metadata, doc_ids=[doc.doc_id])
            return True

    def delete(self, collection: str, query: Dict[str, Any]) -> int:
        """Delete documents matching a query."""
        with self._lock:
            table = self._get_table(collection)
            tinydb_query = self._build_query(query)

            if tinydb_query is None:
                # Delete all documents
                count = len(table.all())
                table.truncate()
                return count
            else:
                doc_ids = table.remove(tinydb_query)
                return len(doc_ids) if isinstance(doc_ids, list) else 1

    def delete_one(self, collection: str, query: Dict[str, Any]) -> bool:
        """Delete a single document matching a query."""
        with self._lock:
            table = self._get_table(collection)
            tinydb_query = self._build_query(query)

            # Find the first matching document
            doc = table.get(tinydb_query) if tinydb_query else None
            if not doc:
                return False

            # Delete using doc_id
            table.remove(doc_ids=[doc.doc_id])
            return True

    def count(self, collection: str, query: Optional[Dict[str, Any]] = None) -> int:
        """Count documents in a collection matching a query."""
        with self._lock:
            table = self._get_table(collection)

            if query is None:
                return len(table.all())
            else:
                tinydb_query = self._build_query(query)
                if tinydb_query is None:
                    return len(table.all())
                else:
                    return len(table.search(tinydb_query))

    def drop_collection(self, collection: str) -> bool:
        """Drop/delete an entire collection."""
        with self._lock:
            tables = self._db.tables()
            if collection in tables:
                self._db.drop_table(collection)
                return True
            return False

    def list_collections(self) -> List[str]:
        """List all collections in the database."""
        with self._lock:
            # Filter out the default table if it's empty
            tables = self._db.tables()
            return [t for t in tables if t != "_default" or len(self._db.table(t)) > 0]

    def transaction(self) -> ContextManager[Any]:
        """The engine's own lock: atomic within this process, not across processes."""
        return cast("ContextManager[Any]", self._lock)

    def refresh(self) -> None:
        """Clear the query cache and next document ID of every table (TinyDB keeps them
        per table)."""
        with self._lock:
            for name in self._db.tables():
                table = self._db.table(name)
                table.clear_cache()
                table._next_id = None  # another process may have inserted since

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            self._db.close()


class SQLiteEngine(NoSQLEngine):
    """
    SQLite implementation of NoSQLEngine: JSON documents, indexes, WAL.

    Uses only the standard library. All collections share one table of JSON
    documents. A field gets an index once a query has filtered on it by
    equality, ``$in`` or a comparison (created with the next write). Queries
    give the same results as :class:`TinyDBEngine`, except that comparing values of
    different types (a string with a number) matches nothing instead of
    raising, and ``$contains`` matches array elements only (TinyDB also
    matches the characters of a string and the keys of an object).

    Several processes can share a file: readers never wait, writers take
    turns, and :meth:`transaction` is atomic across processes. WAL does not
    work on network file systems; keep the file on a local disk.

    Args:
        db_path: Path to the database file, or ":memory:" for in-memory storage
        auto_create_dir: Create the parent directory if it doesn't exist

    Example:
        >>> engine = SQLiteEngine(db_path="./data/agent.sqlite")
        >>> engine.insert("users", {"name": "Alice", "age": 30})
    """

    #: The database module, with its own error classes
    driver: Any = sqlite3

    def __init__(self, db_path: str = ":memory:", auto_create_dir: bool = True):
        """Open (or create) the database."""
        self._db_path = db_path
        self._lock = threading.RLock()
        self._depth = 0  # nesting of transaction() in this instance
        self._indexed: Set[str] = set()  # fields with an index
        self._wanted: Set[str] = set()  # fields the next write indexes
        if db_path != ":memory:" and auto_create_dir:
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with _open_sqlite_lock:
            self._check_open_elsewhere(db_path)
            self._conn = self._connect(db_path)
            _open_sqlite.add(self)
        try:
            self._prepare()
        except BaseException:
            self.close()
            raise

    def _check_open_elsewhere(self, db_path: str) -> None:
        """Refuse a file that this process has open with another library or key: the two don't
        know of each other's locks, and a failed attempt would delete the ``-wal`` in use."""
        mine = self.driver, getattr(self, "_key", None)
        for engine in _open_sqlite:
            if (engine.driver, getattr(engine, "_key", None)) != mine and _is_same_file(
                Path(db_path), engine._db_path
            ):
                raise StoreKeyError(f"{db_path} is open already, with another key or without one")

    def _connect(self, db_path: str) -> sqlite3.Connection:
        connection: sqlite3.Connection = self.driver.connect(
            db_path, isolation_level=None, check_same_thread=False
        )
        return connection

    def _prepare(self) -> None:
        """Configure the connection; create the table if it is missing."""
        self._conn.create_function("json_equal", 2, _json_equal, deterministic=True)
        self._conn.execute(f"PRAGMA busy_timeout = {int(_BUSY_TIMEOUT_SECONDS * 1000)}")
        self._use_wal()
        self._conn.execute("PRAGMA synchronous = NORMAL")
        if not self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'documents'"
        ).fetchone():
            with self.transaction():
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS documents (id INTEGER PRIMARY KEY,"
                    " collection TEXT NOT NULL, doc TEXT NOT NULL)"
                )
                self._conn.execute(
                    "CREATE INDEX IF NOT EXISTS documents_collection ON documents (collection)"
                )

    def _use_wal(self) -> None:
        """Switch to WAL mode, waiting for other connections.

        SQLite ignores the busy timeout for this statement while another connection holds
        the write lock, as when several processes open a new file at once.
        """
        deadline = time.monotonic() + _BUSY_TIMEOUT_SECONDS
        while True:
            try:
                self._conn.execute("PRAGMA journal_mode = WAL")
                return
            except self.driver.OperationalError as error:
                code = getattr(error, "sqlite_errorcode", None)  # sqlcipher3 may not give one
                busy = (  # any kind of it
                    "locked" in str(error) if code is None else code & 0xFF == sqlite3.SQLITE_BUSY
                )
                if not busy or time.monotonic() >= deadline:
                    raise
            time.sleep(0.005)

    # ------------------------------------------------------------ transactions

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """A write transaction (BEGIN IMMEDIATE), atomic across processes; re-entrant."""
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self._conn.execute("BEGIN IMMEDIATE")
            self._depth = 1
            try:
                self._create_wanted_indexes()
                yield
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            else:
                self._conn.execute("COMMIT")
            finally:
                self._depth = 0

    @contextmanager
    def snapshot(self) -> Iterator[None]:
        """A read transaction: in WAL mode it neither waits for writers nor holds them up."""
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield
            finally:
                self._conn.execute("ROLLBACK")  # nothing was written

    def optimize(self) -> None:
        """Sample the indexes (``ANALYZE``): without statistics, SQLite guesses which index
        of several finds the fewest documents. They are kept in the file."""
        with self.transaction():
            self._conn.execute("PRAGMA analysis_limit = 400")  # rows per index: takes ms
            self._conn.execute("ANALYZE")

    def backup(self, target: Path) -> None:
        """Copy the database to a new file ``target`` while others use it, encrypted with the
        same key if this one is. Raises ``FileExistsError``."""
        os.close(os.open(target, os.O_CREAT | os.O_EXCL, 0o600))
        try:
            copy = self._connect(str(target))
            try:
                with self._lock:
                    self._conn.backup(copy)
            finally:
                copy.close()
        except BaseException:
            target.unlink()
            raise

    def _create_wanted_indexes(self) -> None:
        # Only inside a write transaction: creating an index needs the write
        # lock, and a read must never wait for it
        for field in sorted(self._wanted - self._indexed):
            name = "documents_" + hashlib.sha1(field.encode()).hexdigest()[:16]
            self._conn.execute(
                f"CREATE INDEX IF NOT EXISTS {name} ON documents (collection, {_value(field)})"
            )
            self._indexed.add(field)
        self._wanted.clear()

    # ------------------------------------------------------------------ queries

    def _where(self, collection: str, query: Optional[Dict[str, Any]]) -> Tuple[str, List[Any]]:
        """The WHERE clause and its parameters for a query dictionary."""
        clauses = ["collection = ?"]
        params: List[Any] = [collection]
        for field, value in (query or {}).items():
            operators = value if isinstance(value, dict) else {"$eq": value}
            for op, op_value in operators.items():
                if (op in ("$eq", "$in") or op in _COMPARISONS) and field not in self._indexed:
                    self._wanted.add(field)
                clause, clause_params = _condition(field, op, op_value)
                clauses.append(clause)
                params.extend(clause_params)
        return " AND ".join(clauses), params

    def _ids(self, collection: str, query: Optional[Dict[str, Any]], limit: int = -1) -> List[int]:
        where, params = self._where(collection, query)
        rows = self._conn.execute(
            f"SELECT id FROM documents WHERE {where} ORDER BY id LIMIT ?", [*params, limit]
        )
        return [row[0] for row in rows]

    # --------------------------------------------------------------------- CRUD

    def insert(self, collection: str, document: Dict[str, Any]) -> str:
        """Insert a document into a collection."""
        return self.insert_many(collection, [document])[0]

    def insert_many(
        self, collection: str, documents: List[Dict[str, Any]], keep_metadata: bool = False
    ) -> List[str]:
        """Insert multiple documents into a collection."""
        with self.transaction():
            ids = []
            for document in documents:
                doc = json.dumps(_stamped(document, keep_metadata))
                cursor = self._conn.execute(
                    "INSERT INTO documents (collection, doc) VALUES (?, ?)", (collection, doc)
                )
                ids.append(str(cursor.lastrowid))
            return ids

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
            # ORDER BY id makes SQLite read the whole collection in that order rather than
            # look up a list or range in the field's index; +id sorts what the index finds
            sort = any(
                isinstance(v, dict) and ("$in" in v or _COMPARISONS.keys() & v.keys())
                for v in (query or {}).values()
            )
            rows = self._conn.execute(
                f"SELECT doc FROM documents WHERE {where}"
                f" ORDER BY {'+id' if sort else 'id'} LIMIT ? OFFSET ?",
                [*params, limit or -1, skip or 0],
            )
            return [json.loads(row[0]) for row in rows]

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
            rows = self._conn.execute(
                f"SELECT doc FROM documents WHERE {where}"
                f" ORDER BY {_value(field)} DESC, id LIMIT ? OFFSET ?",
                [*params, max(0, limit), skip],
            )
            return [json.loads(row[0]) for row in rows]

    def find_without(
        self, collection: str, query: Optional[Dict[str, Any]], fields: Sequence[str]
    ) -> List[Dict[str, Any]]:
        """The documents matching the query without ``fields``, which are not loaded."""
        with self._lock:
            where, params = self._where(collection, query)
            doc = ", ".join(["doc", *map(_path, fields)])
            rows = self._conn.execute(
                f"SELECT json_remove({doc}) FROM documents WHERE {where} ORDER BY id", params
            )
            return [json.loads(row[0]) for row in rows]

    def distinct(self, collection: str, field: str) -> List[str]:
        """The different strings that documents of a collection have as ``field``, sorted."""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT DISTINCT {_value(field)} FROM documents"
                f" WHERE collection = ? AND {_type(field)} = 'text' ORDER BY 1",
                [collection],
            )
            return [row[0] for row in rows]

    def find_one(self, collection: str, query: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Find a single document matching a query."""
        found = self.find(collection, query, limit=1)
        return found[0] if found else None

    def update(self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]) -> int:
        """Update documents matching a query (top-level fields are replaced)."""
        with self.transaction():
            where, params = self._where(collection, query)
            setter, set_params = _setter({**update_data, "_updated_at": _utc_now_iso()})
            cursor = self._conn.execute(
                f"UPDATE documents SET doc = {setter} WHERE {where}", [*set_params, *params]
            )
            return cursor.rowcount

    def update_one(
        self, collection: str, query: Dict[str, Any], update_data: Dict[str, Any]
    ) -> bool:
        """Update a single document matching a query."""
        with self.transaction():
            ids = self._ids(collection, query, limit=1)
            if not ids:
                return False
            setter, set_params = _setter({**update_data, "_updated_at": _utc_now_iso()})
            self._conn.execute(
                f"UPDATE documents SET doc = {setter} WHERE id = ?", [*set_params, ids[0]]
            )
            return True

    def delete(self, collection: str, query: Dict[str, Any]) -> int:
        """Delete documents matching a query (an empty query deletes all)."""
        with self.transaction():
            where, params = self._where(collection, query)
            return self._conn.execute(f"DELETE FROM documents WHERE {where}", params).rowcount

    def delete_one(self, collection: str, query: Dict[str, Any]) -> bool:
        """Delete a single document matching a query."""
        with self.transaction():
            ids = self._ids(collection, query, limit=1)
            if ids:
                self._conn.execute("DELETE FROM documents WHERE id = ?", ids)
            return bool(ids)

    def count(self, collection: str, query: Optional[Dict[str, Any]] = None) -> int:
        """Count documents in a collection matching a query."""
        with self._lock:
            where, params = self._where(collection, query)
            row = self._conn.execute(f"SELECT count(*) FROM documents WHERE {where}", params)
            return cast(int, row.fetchone()[0])

    def drop_collection(self, collection: str) -> bool:
        """Drop/delete an entire collection."""
        return self.delete(collection, {}) > 0

    def list_collections(self) -> List[str]:
        """List all collections that hold documents."""
        with self._lock:
            rows = self._conn.execute("SELECT DISTINCT collection FROM documents ORDER BY 1")
            return [row[0] for row in rows]

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            self._conn.close()
        with _open_sqlite_lock:
            _open_sqlite.discard(self)


def _literal(text: str) -> str:
    """A string as an SQL literal."""
    return "'" + text.replace("'", "''") + "'"


def _path(field: str) -> str:
    """The JSON path of a top-level field (a dot is part of the name, as in TinyDB)."""
    if '"' in field:
        raise ValueError(f"Field names with double quotes are not supported: {field!r}")
    return _literal('$."' + field + '"')


def _value(field: str) -> str:
    """The SQL expression for a field's value (true and false read as 1 and 0)."""
    return f"json_extract(doc, {_path(field)})"


def _type(field: str) -> str:
    """The SQL expression for a field's JSON type (NULL when the field is missing)."""
    return f"json_type(doc, {_path(field)})"


#: The JSON types that compare as numbers, as SQL literals
_NUMBER_TYPES = "'integer', 'real', 'true', 'false'"


def _json_equal(stored: str, wanted: str) -> bool:
    """Python equality of two JSON texts (SQL function json_equal)."""
    return bool(json.loads(stored) == json.loads(wanted))


def _equals(value_sql: str, type_sql: str, value: Any) -> Tuple[str, List[Any]]:
    """Python equality of a stored JSON value with ``value``, as TinyDB compares."""
    if value is None:
        return f"{type_sql} = 'null'", []
    if isinstance(value, (bool, int, float)):  # True == 1 == 1.0, as in Python
        return f"{type_sql} IN ({_NUMBER_TYPES}) AND {value_sql} = ?", [value]
    if isinstance(value, str):
        return f"{type_sql} = 'text' AND {value_sql} = ?", [value]
    # Objects and arrays: compared in Python, so key order doesn't matter
    return f"{type_sql} IN ('object', 'array') AND json_equal({value_sql}, ?)", [json.dumps(value)]


def _condition(field: str, op: str, value: Any) -> Tuple[str, List[Any]]:
    """One query condition as SQL with its parameters."""
    value_sql, type_sql = _value(field), _type(field)
    if op == "$eq":
        return _equals(value_sql, type_sql, value)
    if op == "$ne":  # the field must exist, as in TinyDB
        clause, params = _equals(value_sql, type_sql, value)
        return f"{type_sql} IS NOT NULL AND NOT coalesce({clause}, 0)", params
    if op in _COMPARISONS:
        if isinstance(value, (bool, int, float)):
            types = _NUMBER_TYPES
        elif isinstance(value, str):
            types = "'text'"
        else:
            return "0", []
        return f"{type_sql} IN ({types}) AND {value_sql} {_COMPARISONS[op]} ?", [value]
    if op == "$in":
        # Strings and numbers as one list each: SQLite looks it up in the field's index
        texts = [v for v in value if isinstance(v, str)]
        numbers = [v for v in value if isinstance(v, (bool, int, float)) and math.isfinite(v)]
        parts = [
            (
                f"{type_sql} IN ({types}) AND {value_sql} IN (SELECT value FROM json_each(?))",
                [json.dumps(items)],
            )
            for types, items in (("'text'", texts), (_NUMBER_TYPES, numbers))
            if items
        ]
        parts += [
            _equals(value_sql, type_sql, v)
            for v in value
            if not isinstance(v, (str, bool, int, float))
            or (isinstance(v, float) and not math.isfinite(v))
        ]
        if not parts:
            return "0", []
        clause = " OR ".join(f"({c})" for c, _ in parts)
        return f"({clause})", [p for _, ps in parts for p in ps]
    if op == "$contains":  # an array with an element equal to the value
        clause, params = _equals("value", "type", value)
        return (
            f"{type_sql} = 'array' AND EXISTS"
            f" (SELECT 1 FROM json_each(doc, {_path(field)}) WHERE {clause})",
            params,
        )
    if op == "$exists":
        return f"{type_sql} IS {'NOT ' if value else ''}NULL", []
    raise ValueError(f"Unsupported query operator: {op}")


_COMPARISONS = {"$gt": ">", "$gte": ">=", "$lt": "<", "$lte": "<="}


def _setter(update: Dict[str, Any]) -> Tuple[str, List[Any]]:
    """``json_set`` replacing each top-level field (a None value is stored as null)."""
    parts, params = [], []
    for field, value in update.items():
        parts.append(f"{_path(field)}, json(?)")
        params.append(json.dumps(value))
    return f"json_set(doc, {', '.join(parts)})", params


SQLITE_SCHEME = "sqlite:///"
#: An encrypted SQLite file (:mod:`.sqlcipher_engine`)
SQLCIPHER_SCHEME = "sqlcipher:///"
_SCHEMES = (SQLITE_SCHEME, SQLCIPHER_SCHEME)
#: A schema in a PostgreSQL database (:mod:`.postgres_engine`): not a file, but shared by machines
POSTGRES_SCHEME = "postgresql://"
_SQLITE_HEADER = b"SQLite format 3\x00"

# The SQLite engines open in this process. Closing any descriptor of a file drops
# all POSIX locks the process holds on it, SQLite's included, and other processes
# may then corrupt the database (https://www.sqlite.org/howtocorrupt.html, 2.2).
# So is_sqlite_store() never reads a file that one of them has open; the lock
# keeps one from connecting during the read.
_open_sqlite: "weakref.WeakSet[SQLiteEngine]" = weakref.WeakSet()
_open_sqlite_lock = threading.Lock()


#: The format of what the framework stores. A change that older versions of it can't read, or
#: that needs what is stored to be changed, raises it, with a step in ``UPGRADES``
STORE_FORMAT = 2
#: The collection whose one document names a store's format
FORMAT_COLLECTION = "store_format"


def _lesson_changes(store: NoSQLEngine) -> None:
    """A lesson's ``suggestion`` is its ``proposed_change``, and decisions are about a
    ``lesson_change`` (#41)."""
    names = {"suggestion_id": "change_id", "suggested_at": "proposed_at"}  # former names
    # Lessons, in whatever collection a NodeMemory has them, and nothing else that looks similar
    fields = ("lesson_id", "fingerprint", "suggestion")
    former: Dict[str, Any] = {field: {"$exists": True} for field in fields}
    for collection in store.list_collections():
        old = store.find(collection, former)
        if not old:
            continue
        lessons = store.find(collection, {"lesson_id": {"$exists": True}})
        # TinyDB can't roll back: whenever this stops, each lesson is there in one of its forms,
        # and those that have the new one already are left out the next time
        done = {lesson["lesson_id"] for lesson in lessons if "suggestion" not in lesson}
        renamed = []
        for lesson in old:
            change = lesson.pop("suggestion")
            if change is not None:
                change = {names.get(key, key): value for key, value in change.items()}
            # One that was renamed already was changed since, by a version between the releases
            lesson.setdefault("proposed_change", change)
            if lesson["lesson_id"] not in done:
                renamed.append(lesson)
        if renamed:
            store.insert_many(collection, renamed, keep_metadata=True)
        store.delete(collection, former)
    for collection in ("workflow_decisions", "workflow_sources_shown_again"):
        store.update(collection, {"about": "suggestion"}, {"about": "lesson_change"})


#: ``{n: step}``: what turns a store of format ``n`` into one of ``n + 1``. A step names what
#: it changes itself, not by constants that may change after it, and leaves alone what has the
#: new form already
UPGRADES: Dict[int, Callable[[NoSQLEngine], None]] = {1: _lesson_changes}


class StoreFormatError(ValueError):
    """The store was written by a newer version of the framework, can't be upgraded, or can't
    be read at all."""


class StoreKeyError(StoreFormatError):
    """An encrypted store can't be opened with the key there is, or there is none."""


def check_format(store: NoSQLEngine) -> None:
    """Upgrade ``store`` to :data:`STORE_FORMAT`, or give a new one its format.

    A store without a format is of the first one: it was written before formats were.

    Raises:
        StoreFormatError: Its format is newer, or older and the store can only be read
    """
    from tyrocraft import __version__

    found = store.find_one(FORMAT_COLLECTION, {})
    if found is not None and found["format"] == STORE_FORMAT:
        return
    check_not_newer(store)
    try:
        _set_format(store, __version__)
    except (getattr(store, "driver", sqlite3).OperationalError, OSError) as e:
        read_only = isinstance(e, PermissionError) or "readonly" in str(e)
        if not read_only:
            raise
        raise StoreFormatError(
            f"This store has format {found['format'] if found else 1} and can only be read, so "
            f"version {__version__} can't upgrade it to format {STORE_FORMAT}: make it "
            "writable, or open a copy"
        ) from e


def check_not_newer(store: NoSQLEngine) -> None:
    """Raise ``StoreFormatError`` if a newer version wrote ``store``, without upgrading it."""
    from tyrocraft import __version__

    found = store.find_one(FORMAT_COLLECTION, {})
    if found is not None and found["format"] > STORE_FORMAT:
        raise _newer(found, __version__)


def _newer(found: Dict[str, Any], version: str) -> StoreFormatError:
    return StoreFormatError(
        f"This store has format {found['format']}, written by version {found['version']}; "
        f"version {version} reads up to format {STORE_FORMAT}: use a newer version"
    )


def _set_format(store: NoSQLEngine, version: str) -> None:
    with store.transaction():  # several processes may open it at once
        store.refresh()
        found = store.find_one(FORMAT_COLLECTION, {})
        current = found["format"] if found else 1
        if found is not None and current > STORE_FORMAT:
            raise _newer(found, version)
        if store.list_collections():  # a new store has nothing to upgrade
            for step in range(current, STORE_FORMAT):
                UPGRADES[step](store)
        document = {"format": STORE_FORMAT, "version": version}
        if found is None:
            store.insert(FORMAT_COLLECTION, document)
        else:
            store.update(FORMAT_COLLECTION, {}, document)


class StoreNotEmpty(ValueError):
    """The store a copy would write to already holds documents."""


def check_empty(store: NoSQLEngine) -> None:
    """Raise ``StoreNotEmpty``, naming the collections, if ``store`` holds documents."""
    if occupied := sorted(
        c
        for c in store.list_collections()
        if c not in (FORMAT_COLLECTION, SETTINGS_COLLECTION) and store.count(c)
    ):
        raise StoreNotEmpty(f"the target store is not empty: {', '.join(occupied)}")


#: Collections of process state (the scheduler's lease, the event log, tokens of runs in progress), not copied with a store,
#: nor is its format: the new one has its own
#: The project's settings (``application/project_settings.py``): a store that is chosen as the
#: next one has them already, and counts as empty nevertheless
SETTINGS_COLLECTION = "project_settings"
RUN_TOKENS_COLLECTION = "run_tokens"
NOT_COPIED = frozenset({"leases", "events", "events_seq", RUN_TOKENS_COLLECTION, FORMAT_COLLECTION})


def copy_store(source: NoSQLEngine, target: NoSQLEngine) -> Dict[str, int]:
    """Copy every document of every collection from ``source`` to ``target``.

    For moving a project to another store (e.g. TinyDB to SQLite): runs, node
    executions, Inbox items, log records, assets with all their revisions,
    ... keep their fields, ``_created_at`` and ``_updated_at`` included.
    ``target`` must be empty, so two histories never mix; else
    ``StoreNotEmpty`` names the collections that hold documents. The source
    is read in one transaction, the target written in one. Returns the
    number of documents copied per collection. ``NOT_COPIED`` collections
    are left out. If the source has an older format, the copy is upgraded and the source isn't.

    Raises:
        StoreNotEmpty: ``target`` holds documents
        StoreFormatError: A newer version of the framework wrote the source
    """
    check_not_newer(source)
    with source.transaction():
        found = source.find_one(FORMAT_COLLECTION, {})
        documents = {c: source.find(c) for c in source.list_collections() if c not in NOT_COPIED}
    with target.transaction():
        check_empty(target)
        for collection, docs in documents.items():
            if docs:
                if collection == SETTINGS_COLLECTION:
                    target.delete(collection, {})
                target.insert_many(collection, [dict(d) for d in docs], keep_metadata=True)
        # A source without a format may also be a new one in memory: a step finds nothing then
        for step in range(found["format"] if found else 1, STORE_FORMAT):
            UPGRADES[step](target)
    return {c: len(docs) for c, docs in documents.items() if docs}


def store_file(location: Union[str, Path]) -> str:
    """The file (or ":memory:") a store location names, without its scheme."""
    location = str(location)
    return location.removeprefix(_scheme(location))


def is_database(location: Union[str, Path]) -> bool:
    """Whether the store is in a database server, not in a file."""
    return str(location).startswith(POSTGRES_SCHEME)


def store_exists(location: Union[str, Path]) -> bool:
    """Whether there is a store that is kept at ``location``.

    Raises:
        StoreFormatError: Its database can't be reached
    """
    if is_database(location):
        from . import postgres_engine

        return postgres_engine.exists(str(location))
    return Path(store_file(location)).is_file()


def same_store(one: str, other: str) -> bool:
    """Whether two locations name the same store."""
    if is_database(one) or is_database(other):
        if not (is_database(one) and is_database(other)):
            return False
        from .postgres_engine import place

        a, b = place(one), place(other)
        return (a.host, a.port or 5432, a.database, a.schema) == (
            b.host,
            b.port or 5432,
            b.database,
            b.schema,
        )
    return Path(store_file(one)).resolve() == Path(store_file(other)).resolve()


def is_taken(location: str) -> bool:
    """Whether the schema of a store in a database exists, whatever is in it."""
    from . import postgres_engine

    return postgres_engine.is_taken(location)


def drop_store(location: str) -> None:
    """Delete a store in a database with all of its documents."""
    from . import postgres_engine

    postgres_engine.drop(location)


def beside(location: str, name: str) -> str:
    """The location of a store that belongs to the one in a database: a schema named after it."""
    from .postgres_engine import place

    where = place(location)
    return where.location(f"{where.schema}_{name}")


def _misspelled(location: Union[str, Path]) -> Optional[str]:
    """The scheme that ``location`` starts with but for its slashes or case, also after it was
    made absolute. As a file's name it would create a store that isn't encrypted."""
    if is_database(location):
        return None
    text = store_file(location)
    found = re.search(r"(?:^|/)(sqlite|sqlcipher|postgres(?:ql)?):", text, re.IGNORECASE)
    if not found:
        return None
    kind = found[1].lower()
    return POSTGRES_SCHEME if kind.startswith("postgres") else f"{kind}:///"


def _scheme(location: Union[str, Path]) -> str:
    return next((s for s in _SCHEMES if str(location).startswith(s)), "")


def resolve_store(root: Path, location: Optional[str]) -> Optional[str]:
    """``location`` with its path resolved against ``root``; a scheme such as ``sqlite:///`` is kept,
    as ``Path`` would fold its slashes. None and ":memory:" are returned as they are."""
    if location is None or is_database(location) or store_file(location) == ":memory:":
        return location
    return _scheme(location) + str(root / Path(store_file(location)).expanduser())


def _is_same_file(path: Path, other: str) -> bool:
    try:
        return path.samefile(other)
    except OSError:  # ":memory:", or the file is gone
        return False


def is_open_store(path: Path) -> bool:
    """Whether this process has the SQLite file open, encrypted or not."""
    with _open_sqlite_lock:
        return any(_is_same_file(path, engine._db_path) for engine in _open_sqlite)


def is_sqlite_store(location: Union[str, Path]) -> bool:
    """Whether :func:`open_store` opens ``location`` with :class:`SQLiteEngine`, or its encrypted kind.

    ``sqlite:///path`` and ``sqlcipher:///path`` always do. Otherwise an existing, non-empty file is
    SQLite if it starts with SQLite's header; a new or empty file is SQLite
    unless its name ends in .json. Everything else is TinyDB.
    """
    if _scheme(location):
        return True
    if is_database(location):
        return False
    if str(location) == ":memory:":
        return False
    path = Path(location)
    if path.is_file():
        with _open_sqlite_lock:
            if any(_is_same_file(path, engine._db_path) for engine in _open_sqlite):
                return True
            if path.stat().st_size:
                with path.open("rb") as file:
                    return file.read(len(_SQLITE_HEADER)) == _SQLITE_HEADER
    return path.suffix.lower() != ".json"


def store_problem(location: str, creatable: bool = False) -> Optional[str]:
    """Why the store at ``location`` can't be opened, or None.

    With ``creatable``, a missing store is fine if its directory exists: opening
    it creates it (:func:`is_sqlite_store`).
    """
    if is_database(location):
        from . import postgres_engine

        return postgres_engine.problem(location, creatable)
    if scheme := _misspelled(location):  # first: it may have a password, as no message does
        return _how_to_write(scheme)
    path = Path(store_file(location))
    if str(path) == ":memory:":
        return None
    try:
        # Not is_file(): some versions of Python hide that a path can't be used
        mode = os.stat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        pass
    except (OSError, ValueError):  # a name too long, a null byte
        return "not a path that can be used"
    else:
        if stat.S_ISREG(mode):
            return None
        if creatable:
            return f"not a file: {path}"
    if creatable:
        return None if path.parent.is_dir() else f"no directory at {path.parent}"
    return f"no file at {path}"


def _how_to_write(scheme: str) -> str:
    if scheme == POSTGRES_SCHEME:
        return f"write {scheme}USER@HOST/DATABASE, in lower case and with two slashes"
    return f"write {scheme}path, with three slashes"


def open_engine(
    location: Union[str, Path], auto_create_dir: bool = True, create: bool = True
) -> NoSQLEngine:
    """:func:`open_store` without a look at the format, for a store that is open already: a
    second instance that reads a TinyDB file mustn't do so while the first one writes it.
    ``create``: whether a store that is missing in a database is made (a file's always is)."""
    if scheme := _misspelled(location):
        # Not the location itself: it may have a password
        raise StoreFormatError(f"The store's location: {_how_to_write(scheme)}")
    if is_database(location):
        from .postgres_engine import PostgresEngine

        return PostgresEngine(str(location), create=create)
    engine: Callable[..., NoSQLEngine]
    if _scheme(location) == SQLCIPHER_SCHEME:
        from .sqlcipher_engine import SQLCipherEngine as engine
    else:
        engine = SQLiteEngine if is_sqlite_store(location) else TinyDBEngine
    path = store_file(location)
    try:
        return engine(db_path=path, auto_create_dir=auto_create_dir)
    except sqlite3.DatabaseError as e:
        if "not a database" not in str(e):
            raise
        raise _unreadable(path) from e


def _unreadable(path: str) -> StoreFormatError:
    return StoreFormatError(
        f"{path} is encrypted, damaged or no store. An encrypted one opens as "
        f"{SQLCIPHER_SCHEME}{path}"
    )


def open_store(
    location: Union[str, Path] = ":memory:", auto_create_dir: bool = True
) -> NoSQLEngine:
    """Open the store at ``location`` with the engine that location calls for.

    Every part of the framework that opens a store by location goes through
    here, so a new engine only needs to be added in this function. A new store
    is SQLite, unless its name ends in .json: that asks for TinyDB. See
    :func:`is_sqlite_store`.

    Args:
        location: A file path, ``sqlite:///path`` (``sqlite:///:memory:`` for
            an SQLite store that is not kept), ``sqlcipher:///path`` for an encrypted one,
            ``postgresql://user@host/database?schema=name`` for one in PostgreSQL, or ``":memory:"`` for a TinyDB
            store that is not kept
        auto_create_dir: Create the file's parent directory if it is missing

    Raises:
        StoreFormatError: A newer version of the framework wrote it, or it is an older one that
            can only be read (:func:`check_format`); or it is no store
        StoreKeyError: It is encrypted, and there is no key or another one
    """
    with _one_at_a_time(location):
        store = open_engine(location, auto_create_dir)
        if store_file(location) != ":memory:":
            try:
                check_format(store)
            except UnicodeDecodeError as e:  # TinyDB's file is text
                store.close()
                raise _unreadable(store_file(location)) from e
            except BaseException:
                store.close()
                raise
    return store


@contextmanager
def _one_at_a_time(location: Union[str, Path]) -> Iterator[None]:
    """Processes that open the same TinyDB file wait for each other: one that upgrades it
    rewrites it, and another one mustn't read half of it. SQLite has its own locks.

    Raises:
        StoreFormatError: Another process has had the lock for too long, and the store still
            needs an upgrade
    """
    path = Path(store_file(location))
    # Windows isn't supported; without a lock there
    if is_database(location):  # it has locks of its own
        yield
        return
    if sys.platform == "win32" or not path.is_file() or is_sqlite_store(location):
        yield
        return
    import fcntl

    with path.open("rb") as file:
        deadline = time.monotonic() + _BUSY_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:  # perhaps not by an upgrade, but by flock(1) around a command
                if _has_this_format(path):
                    break
                if time.monotonic() >= deadline:
                    raise StoreFormatError(
                        f"{path} has to be upgraded to format {STORE_FORMAT}, but another "
                        "process has it locked: end that one first"
                    ) from None
                time.sleep(0.05)
            except OSError:  # a file system without locks: as before
                break
        try:
            yield
        finally:  # not only by closing the file: a child process may have it open, too
            with contextlib.suppress(OSError):
                fcntl.flock(file, fcntl.LOCK_UN)


def _has_this_format(path: Path) -> bool:
    """Whether a TinyDB file needs no upgrade; not while another process writes it."""
    try:
        [found] = json.loads(path.read_bytes())[FORMAT_COLLECTION].values()
        return bool(found["format"] == STORE_FORMAT)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False

"""
Generic NoSQL Engine for Agent Framework

This module provides a generic interface for NoSQL database operations,
enabling storage and retrieval of JSON data for model registries, agent
workflows, and workflow execution tracking.

The engine is designed with an abstract interface that can be implemented
for different NoSQL databases (TinyDB, MongoDB, etc.) without changing
the client code.

Example:
    >>> from agent_framework.core.nosql_engine import TinyDBEngine
    >>> engine = TinyDBEngine(db_path="./data/agent.db")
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

import threading
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, cast


def _utc_now_iso() -> str:
    """Current UTC time as a naive ISO string (the format stored so far).

    Replaces the deprecated datetime.utcnow() without changing stored values.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat()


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
    def insert_many(self, collection: str, documents: List[Dict[str, Any]]) -> List[str]:
        """
        Insert multiple documents into a collection.

        Args:
            collection: The collection/table name
            documents: List of JSON documents to insert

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

    @abstractmethod
    def close(self) -> None:
        """
        Close the database connection and release resources.
        """
        pass


class TinyDBEngine(NoSQLEngine):
    """
    TinyDB implementation of the NoSQL engine.

    This engine uses TinyDB for lightweight, file-based JSON storage.
    It's suitable for development, testing, and small-scale deployments.

    Features:
        - File-based storage (no server required)
        - Thread-safe operations
        - Support for complex queries
        - Automatic ID generation

    Args:
        db_path: Path to the database file (default: ":memory:" for in-memory)
        auto_create_dir: Automatically create parent directories if needed

    Example:
        >>> engine = TinyDBEngine(db_path="./data/agent.db")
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
            self._db = TinyDB(db_path)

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

    def insert_many(self, collection: str, documents: List[Dict[str, Any]]) -> List[str]:
        """Insert multiple documents into a collection."""
        with self._lock:
            table = self._get_table(collection)
            # Add metadata to all documents
            docs_with_metadata = [
                {
                    **doc,
                    "_created_at": _utc_now_iso(),
                    "_updated_at": _utc_now_iso(),
                }
                for doc in documents
            ]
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

    def close(self) -> None:
        """Close the database connection."""
        with self._lock:
            self._db.close()

    def __enter__(self) -> "TinyDBEngine":
        """Context manager support."""
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Literal[False]:
        """Context manager cleanup."""
        self.close()
        return False

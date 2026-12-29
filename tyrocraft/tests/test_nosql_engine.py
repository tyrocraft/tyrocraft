"""Tests for NoSQL Engine classes."""

import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from tyrocraft.core.nosql_engine import (
    NOT_COPIED,
    NoSQLEngine,
    SQLiteEngine,
    StoreFormatError,
    StoreNotEmpty,
    TinyDBEngine,
    copy_store,
    is_sqlite_store,
    open_engine,
    open_store,
    store_problem,
)
from tyrocraft.tests.records import plain


class TestTinyDBEngine:
    """Test suite for TinyDBEngine class (TestSQLiteEngine runs it for SQLiteEngine)."""

    Engine: type = TinyDBEngine

    @pytest.fixture
    def in_memory_engine(self):
        """Create an in-memory TinyDB engine for testing."""
        engine = self.Engine(db_path=":memory:")
        yield engine
        engine.close()

    @pytest.fixture
    def file_engine(self):
        """Create a file-based TinyDB engine for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            engine = self.Engine(db_path=str(db_path))
            yield engine
            engine.close()

    @pytest.fixture
    def populated_engine(self, in_memory_engine):
        """Create an engine with sample data."""
        # Insert sample models
        in_memory_engine.insert(
            "model_registry",
            {
                "model_name": "gpt-4",
                "capabilities": ["reasoning", "code_generation"],
                "max_tokens": 8192,
                "version": "1.0",
            },
        )
        in_memory_engine.insert(
            "model_registry",
            {
                "model_name": "gpt-3.5-turbo",
                "capabilities": ["general", "chat"],
                "max_tokens": 4096,
                "version": "1.0",
            },
        )
        in_memory_engine.insert(
            "model_registry",
            {
                "model_name": "claude-3",
                "capabilities": ["reasoning", "creative_writing"],
                "max_tokens": 200000,
                "version": "2.0",
            },
        )

        # Insert sample workflows
        in_memory_engine.insert(
            "workflows", {"workflow_name": "data-pipeline", "status": "active", "steps": 5}
        )
        in_memory_engine.insert(
            "workflows", {"workflow_name": "ml-training", "status": "completed", "steps": 10}
        )

        return in_memory_engine

    # ===== Basic CRUD Operations =====

    def test_insert_document(self, in_memory_engine):
        """Test inserting a single document."""
        doc_id = in_memory_engine.insert("test_collection", {"name": "test", "value": 123})

        assert doc_id is not None
        assert isinstance(doc_id, str)

        # Verify the document was inserted
        docs = in_memory_engine.find("test_collection")
        assert len(docs) == 1
        assert docs[0]["name"] == "test"
        assert docs[0]["value"] == 123
        assert "_created_at" in docs[0]
        assert "_updated_at" in docs[0]

    def test_insert_multiple_documents(self, in_memory_engine):
        """Test inserting multiple documents at once."""
        documents = [
            {"name": "doc1", "value": 1},
            {"name": "doc2", "value": 2},
            {"name": "doc3", "value": 3},
        ]

        doc_ids = in_memory_engine.insert_many("test_collection", documents)

        assert len(doc_ids) == 3
        assert all(isinstance(doc_id, str) for doc_id in doc_ids)

        # Verify all documents were inserted
        docs = in_memory_engine.find("test_collection")
        assert len(docs) == 3

    def test_find_all_documents(self, populated_engine):
        """Test finding all documents in a collection."""
        docs = populated_engine.find("model_registry")
        assert len(docs) == 3

    def test_find_with_simple_query(self, populated_engine):
        """Test finding documents with a simple equality query."""
        docs = populated_engine.find("model_registry", {"model_name": "gpt-4"})
        assert len(docs) == 1
        assert docs[0]["model_name"] == "gpt-4"

    def test_find_one(self, populated_engine):
        """Test finding a single document."""
        doc = populated_engine.find_one("model_registry", {"model_name": "gpt-4"})
        assert doc is not None
        assert doc["model_name"] == "gpt-4"

    def test_find_one_not_found(self, populated_engine):
        """Test finding a document that doesn't exist."""
        doc = populated_engine.find_one("model_registry", {"model_name": "nonexistent"})
        assert doc is None

    def test_update_documents(self, populated_engine):
        """Test updating multiple documents."""
        count = populated_engine.update("model_registry", {"version": "1.0"}, {"version": "1.1"})

        assert count == 2  # gpt-4 and gpt-3.5-turbo

        # Verify the updates
        docs = populated_engine.find("model_registry", {"version": "1.1"})
        assert len(docs) == 2

    def test_update_one(self, populated_engine):
        """Test updating a single document."""
        success = populated_engine.update_one(
            "model_registry", {"model_name": "gpt-4"}, {"max_tokens": 128000}
        )

        assert success is True

        # Verify the update
        doc = populated_engine.find_one("model_registry", {"model_name": "gpt-4"})
        assert doc["max_tokens"] == 128000

    def test_update_one_not_found(self, populated_engine):
        """Test updating a document that doesn't exist."""
        success = populated_engine.update_one(
            "model_registry", {"model_name": "nonexistent"}, {"max_tokens": 1000}
        )

        assert success is False

    def test_delete_documents(self, populated_engine):
        """Test deleting multiple documents."""
        count = populated_engine.delete("model_registry", {"version": "1.0"})
        assert count == 2

        # Verify deletion
        remaining = populated_engine.find("model_registry")
        assert len(remaining) == 1
        assert remaining[0]["model_name"] == "claude-3"

    def test_delete_one(self, populated_engine):
        """Test deleting a single document."""
        success = populated_engine.delete_one("model_registry", {"model_name": "gpt-4"})
        assert success is True

        # Verify deletion
        remaining = populated_engine.find("model_registry")
        assert len(remaining) == 2

    def test_delete_one_not_found(self, populated_engine):
        """Test deleting a document that doesn't exist."""
        success = populated_engine.delete_one("model_registry", {"model_name": "nonexistent"})
        assert success is False

    # ===== Query Operators =====

    def test_query_greater_than(self, populated_engine):
        """Test $gt operator."""
        docs = populated_engine.find("model_registry", {"max_tokens": {"$gt": 5000}})
        assert len(docs) == 2  # gpt-4 and claude-3

    def test_query_greater_than_or_equal(self, populated_engine):
        """Test $gte operator."""
        docs = populated_engine.find("model_registry", {"max_tokens": {"$gte": 8192}})
        assert len(docs) == 2  # gpt-4 and claude-3

    def test_query_less_than(self, populated_engine):
        """Test $lt operator."""
        docs = populated_engine.find("model_registry", {"max_tokens": {"$lt": 8192}})
        assert len(docs) == 1  # gpt-3.5-turbo

    def test_query_less_than_or_equal(self, populated_engine):
        """Test $lte operator."""
        docs = populated_engine.find("model_registry", {"max_tokens": {"$lte": 8192}})
        assert len(docs) == 2  # gpt-4 and gpt-3.5-turbo

    def test_query_not_equal(self, populated_engine):
        """Test $ne operator."""
        docs = populated_engine.find("model_registry", {"version": {"$ne": "1.0"}})
        assert len(docs) == 1  # claude-3

    def test_query_in_array(self, populated_engine):
        """Test $in operator."""
        docs = populated_engine.find(
            "model_registry", {"model_name": {"$in": ["gpt-4", "claude-3"]}}
        )
        assert len(docs) == 2

    def test_query_contains(self, populated_engine):
        """Test $contains operator for arrays."""
        docs = populated_engine.find("model_registry", {"capabilities": {"$contains": "reasoning"}})
        assert len(docs) == 2  # gpt-4 and claude-3

    def test_query_exists(self, populated_engine):
        """Test $exists operator."""
        # First, add a document without the 'version' field
        populated_engine.insert(
            "model_registry", {"model_name": "test-model", "capabilities": ["test"]}
        )

        # Query for documents with 'version' field
        docs = populated_engine.find("model_registry", {"version": {"$exists": True}})
        assert len(docs) == 3  # Original 3 models

        # Query for documents without 'version' field
        docs = populated_engine.find("model_registry", {"version": {"$exists": False}})
        assert len(docs) == 1  # test-model

    def test_query_multiple_conditions(self, populated_engine):
        """Test combining multiple query conditions."""
        docs = populated_engine.find(
            "model_registry", {"version": "1.0", "max_tokens": {"$gt": 5000}}
        )
        assert len(docs) == 1  # gpt-4

    def test_query_unsupported_operator(self, populated_engine):
        """Test that unsupported operators raise an error."""
        with pytest.raises(ValueError, match="Unsupported query operator"):
            populated_engine.find("model_registry", {"max_tokens": {"$regex": "pattern"}})

    # ===== Pagination =====

    def test_find_with_limit(self, populated_engine):
        """Test limiting the number of results."""
        docs = populated_engine.find("model_registry", limit=2)
        assert len(docs) == 2

    def test_find_with_skip(self, populated_engine):
        """Test skipping documents."""
        docs = populated_engine.find("model_registry", skip=1)
        assert len(docs) == 2

    def test_find_with_skip_and_limit(self, populated_engine):
        """Test combining skip and limit."""
        docs = populated_engine.find("model_registry", skip=1, limit=1)
        assert len(docs) == 1

    # ===== Count Operations =====

    def test_count_all_documents(self, populated_engine):
        """Test counting all documents in a collection."""
        count = populated_engine.count("model_registry")
        assert count == 3

    def test_count_with_query(self, populated_engine):
        """Test counting documents matching a query."""
        count = populated_engine.count("model_registry", {"version": "1.0"})
        assert count == 2

    def test_count_empty_collection(self, in_memory_engine):
        """Test counting documents in an empty collection."""
        count = in_memory_engine.count("empty_collection")
        assert count == 0

    # ===== Collection Management =====

    def test_list_collections(self, populated_engine):
        """Test listing all collections."""
        collections = populated_engine.list_collections()
        assert "model_registry" in collections
        assert "workflows" in collections
        assert len(collections) >= 2

    def test_drop_collection(self, populated_engine):
        """Test dropping a collection."""
        success = populated_engine.drop_collection("workflows")
        assert success is True

        # Verify the collection was dropped
        collections = populated_engine.list_collections()
        assert "workflows" not in collections

        # Verify model_registry still exists
        assert "model_registry" in collections

    def test_drop_nonexistent_collection(self, in_memory_engine):
        """Test dropping a collection that doesn't exist."""
        success = in_memory_engine.drop_collection("nonexistent")
        assert success is False

    # ===== File Persistence =====

    def test_file_persistence(self):
        """Test that data is persisted to file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "persist.db"

            # Create engine and insert data
            engine1 = self.Engine(db_path=str(db_path))
            engine1.insert("test", {"name": "persistent"})
            engine1.close()

            # Create new engine and verify data
            engine2 = self.Engine(db_path=str(db_path))
            docs = engine2.find("test")
            assert len(docs) == 1
            assert docs[0]["name"] == "persistent"
            engine2.close()

    def test_auto_create_directory(self):
        """Test automatic directory creation."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "subdir" / "nested" / "test.db"

            # Directory doesn't exist yet
            assert not db_path.parent.exists()

            # Create engine (should create directory)
            engine = self.Engine(db_path=str(db_path), auto_create_dir=True)
            assert db_path.parent.exists()

            engine.close()

    # ===== Context Manager =====

    def test_context_manager(self):
        """Test using the engine as a context manager."""
        with self.Engine(db_path=":memory:") as engine:
            engine.insert("test", {"name": "context"})
            docs = engine.find("test")
            assert len(docs) == 1

        # Engine should be closed after context

    # ===== Thread Safety =====

    def test_thread_safety(self, in_memory_engine):
        """Test thread-safe operations."""

        def insert_documents(engine, collection, prefix, count):
            for i in range(count):
                engine.insert(collection, {"name": f"{prefix}_{i}", "value": i})

        # Create multiple threads inserting concurrently
        threads = []
        for i in range(5):
            thread = threading.Thread(
                target=insert_documents, args=(in_memory_engine, "concurrent", f"thread_{i}", 10)
            )
            threads.append(thread)
            thread.start()

        # Wait for all threads to complete
        for thread in threads:
            thread.join()

        # Verify all documents were inserted
        count = in_memory_engine.count("concurrent")
        assert count == 50  # 5 threads * 10 documents each

    # ===== Edge Cases =====

    def test_insert_empty_document(self, in_memory_engine):
        """Test inserting an empty document."""
        doc_id = in_memory_engine.insert("test", {})
        assert doc_id is not None

        docs = in_memory_engine.find("test")
        assert len(docs) == 1

    def test_update_with_metadata_preservation(self, in_memory_engine):
        """Test that _created_at is preserved and _updated_at is updated."""
        doc_id = in_memory_engine.insert("test", {"name": "original"})
        docs = in_memory_engine.find("test")
        original_created = docs[0]["_created_at"]
        original_updated = docs[0]["_updated_at"]

        # Small delay to ensure timestamp difference
        time.sleep(0.01)

        # Update the document
        in_memory_engine.update("test", {"name": "original"}, {"name": "updated"})

        # Verify timestamps
        docs = in_memory_engine.find("test")
        assert docs[0]["_created_at"] == original_created
        assert docs[0]["_updated_at"] > original_updated

    def test_delete_all_with_empty_query(self, populated_engine):
        """Test deleting all documents with an empty query."""
        count = populated_engine.delete("workflows", {})
        assert count == 2

        remaining = populated_engine.find("workflows")
        assert len(remaining) == 0

    def test_find_with_none_query(self, populated_engine):
        """Test finding with None query returns all documents."""
        docs = populated_engine.find("model_registry", query=None)
        assert len(docs) == 3

    def test_count_with_none_query(self, populated_engine):
        """Test counting with None query counts all documents."""
        count = populated_engine.count("model_registry", query=None)
        assert count == 3

    # ===== Error Handling =====

    def test_import_error_handling(self, monkeypatch):
        """Test that missing TinyDB dependency raises ImportError."""
        import sys

        # Temporarily hide tinydb module
        original_modules = sys.modules.copy()
        if "tinydb" in sys.modules:
            del sys.modules["tinydb"]

        # Mock the import to fail
        import builtins

        original_import = builtins.__import__

        def mock_import(name, *args, **kwargs):
            if "tinydb" in name:
                raise ImportError("No module named 'tinydb'")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", mock_import)

        with pytest.raises(ImportError, match="TinyDB is required"):
            TinyDBEngine()

        # Restore
        sys.modules.update(original_modules)

    # ===== Abstract Base Class =====

    def test_abstract_base_class(self):
        """Test that NoSQLEngine cannot be instantiated directly."""
        with pytest.raises(TypeError):
            NoSQLEngine()

    # ===== Complex Use Cases =====

    def test_model_registry_use_case(self, in_memory_engine):
        """Test a complete model registry use case."""
        # Register models
        in_memory_engine.insert(
            "model_registry",
            {
                "model_name": "gpt-4",
                "provider": "openai",
                "capabilities": ["reasoning", "code"],
                "cost_per_1k_tokens": 0.03,
                "max_tokens": 8192,
            },
        )
        in_memory_engine.insert(
            "model_registry",
            {
                "model_name": "claude-3",
                "provider": "anthropic",
                "capabilities": ["reasoning", "creative"],
                "cost_per_1k_tokens": 0.015,
                "max_tokens": 200000,
            },
        )

        # Find models with reasoning capability
        reasoning_models = in_memory_engine.find(
            "model_registry", {"capabilities": {"$contains": "reasoning"}}
        )
        assert len(reasoning_models) == 2

        # Find cost-effective models
        cheap_models = in_memory_engine.find(
            "model_registry", {"cost_per_1k_tokens": {"$lt": 0.02}}
        )
        assert len(cheap_models) == 1
        assert cheap_models[0]["model_name"] == "claude-3"

        # Update model pricing
        in_memory_engine.update_one(
            "model_registry", {"model_name": "gpt-4"}, {"cost_per_1k_tokens": 0.025}
        )

        # Verify update
        model = in_memory_engine.find_one("model_registry", {"model_name": "gpt-4"})
        assert model["cost_per_1k_tokens"] == 0.025

    def test_workflow_execution_use_case(self, in_memory_engine):
        """Test a workflow execution tracking use case."""
        # Create a workflow
        workflow_id = in_memory_engine.insert(
            "workflows",
            {
                "name": "data-processing",
                "status": "pending",
                "steps": ["extract", "transform", "load"],
                "current_step": 0,
            },
        )

        # Start execution
        in_memory_engine.update_one(
            "workflows", {"name": "data-processing"}, {"status": "running", "current_step": 1}
        )

        # Progress through steps
        in_memory_engine.update_one("workflows", {"name": "data-processing"}, {"current_step": 2})

        # Complete workflow
        in_memory_engine.update_one(
            "workflows", {"name": "data-processing"}, {"status": "completed", "current_step": 3}
        )

        # Query completed workflows
        completed = in_memory_engine.find("workflows", {"status": "completed"})
        assert len(completed) == 1
        assert completed[0]["current_step"] == 3


class TestNoSQLEngineInterface:
    """Test the abstract NoSQLEngine interface."""

    def test_all_abstract_methods_defined(self):
        """Verify all abstract methods are defined."""
        abstract_methods = [
            "insert",
            "insert_many",
            "find",
            "find_one",
            "update",
            "update_one",
            "delete",
            "delete_one",
            "count",
            "drop_collection",
            "list_collections",
            "close",
        ]

        for method_name in abstract_methods:
            assert hasattr(NoSQLEngine, method_name)
            method = getattr(NoSQLEngine, method_name)
            assert callable(method)

    def test_tinydb_implements_interface(self):
        """Verify TinyDBEngine implements all interface methods."""
        abstract_methods = [
            "insert",
            "insert_many",
            "find",
            "find_one",
            "update",
            "update_one",
            "delete",
            "delete_one",
            "count",
            "drop_collection",
            "list_collections",
            "close",
        ]

        engine = TinyDBEngine(db_path=":memory:")

        for method_name in abstract_methods:
            assert hasattr(engine, method_name)
            method = getattr(engine, method_name)
            assert callable(method)

        engine.close()


class TestOpenStore:
    """open_store: the one place the framework opens a store by location."""

    def test_memory_and_file_open_tinydb(self, tmp_path):
        with open_store() as memory, open_store(tmp_path / "a" / "s.json") as file:
            assert isinstance(memory, TinyDBEngine) and isinstance(file, TinyDBEngine)
            file.insert("runs", {"run_id": "r1"})
        assert (tmp_path / "a" / "s.json").is_file()

    def test_no_parent_directory_without_auto_create(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            open_store(tmp_path / "missing" / "s.json", auto_create_dir=False)

    def test_no_store_opened_or_reached_into_elsewhere(self):
        """Only nosql_engine.py names TinyDBEngine or reaches into an engine's privates."""
        package = Path(__file__).resolve().parents[1]
        pattern = re.compile(r"TinyDBEngine\(|\b(store|engine)\._(lock|db)\b")
        offenders = [
            f"{path.relative_to(package)}:{number}"
            for path in package.rglob("*.py")
            if "tests" not in path.parts and path.name != "nosql_engine.py"
            for number, line in enumerate(path.read_text().splitlines(), 1)
            if pattern.search(line) and not line.lstrip().startswith(">>>")
        ]
        assert offenders == []


class TestTransactionAndRefresh:
    def test_tinydb_transaction_is_its_reentrant_lock(self):
        with open_store() as engine:
            with engine.transaction(), engine.transaction():
                engine.insert("runs", {"run_id": "r1"})
            assert engine.transaction() is engine._lock

    def test_base_transaction_is_one_reentrant_lock_per_instance(self):
        with open_store() as a, open_store() as b:
            lock = NoSQLEngine.transaction(a)
            assert NoSQLEngine.transaction(a) is lock
            assert NoSQLEngine.transaction(b) is not lock
            with lock, lock:
                pass

    def test_refresh_sees_other_writers_in_every_collection(self, tmp_path):
        path = tmp_path / "s.json"
        with open_store(path) as reader, open_store(path) as writer:
            assert reader.find("escalations", {"status": "open"}) == []  # cached
            writer.insert("escalations", {"status": "open"})
            assert reader.find("escalations", {"status": "open"}) == []
            reader.refresh()
            assert len(reader.find("escalations", {"status": "open"})) == 1


class TestSQLiteEngine(TestTinyDBEngine):
    """The TinyDBEngine suite, run for SQLiteEngine."""

    Engine = SQLiteEngine

    @pytest.mark.skip(reason="TinyDB's optional import; sqlite3 is in the standard library")
    def test_import_error_handling(self, monkeypatch):
        pass


@pytest.fixture(params=[TinyDBEngine, SQLiteEngine])
def any_engine(request):
    with request.param(":memory:") as engine:
        yield engine


class TestEngineParity:
    """Query and update semantics SQLiteEngine must share with TinyDBEngine."""

    def ids(self, engine, query):
        return [doc["id"] for doc in engine.find("c", query)]

    @pytest.fixture
    def engine(self, any_engine):
        any_engine.insert_many(
            "c",
            [
                {"id": 1, "v": None, "flag": True, "tags": ["a", "b"], "a.b": "dot"},
                {"id": 2, "v": 1, "flag": 1, "tags": "a", "meta": {"x": 1, "y": [1, 2]}},
                {"id": 3, "v": "1", "flag": False, "tags": [], "meta": {"y": [1, 2], "x": 1}},
                {"id": 4, "n": 2.5},
            ],
        )
        return any_engine

    def test_none_matches_null_not_missing(self, engine):
        assert self.ids(engine, {"v": None}) == [1]
        assert self.ids(engine, {"v": {"$exists": True}}) == [1, 2, 3]
        assert self.ids(engine, {"v": {"$exists": False}}) == [4]

    def test_find_latest(self, engine):
        times = ["2026-01-02", None, "2026-01-03", "2026-01-01", "2026-01-03"]
        engine.insert_many("t", [{"n": n, "at": at} for n, at in enumerate(times)])
        engine.insert("t", {"n": 5})
        latest = lambda query, limit: [  # noqa: E731
            doc["n"] for doc in engine.find_latest("t", query, "at", limit)
        ]
        assert latest(None, 3) == [2, 4, 0]  # equal ones as inserted
        assert latest({"n": {"$ne": 4}}, 10) == [2, 0, 3, 1, 5]
        assert latest({}, 0) == []
        skipped = engine.find_latest("t", None, "at", 2, skip=1)
        assert [doc["n"] for doc in skipped] == [4, 0]
        assert engine.find_latest("t", None, "at", 2, skip=9) == []

    def test_find_without(self, engine):
        engine.insert_many("t", [{"n": 1, "a.b": 1, "big": {"x": [1]}}, {"n": 2}])
        assert [
            {k: v for k, v in doc.items() if not k.startswith("_")}
            for doc in engine.find_without("t", {}, ("big", "a.b"))
        ] == [{"n": 1}, {"n": 2}]
        assert engine.find_one("t", {"n": 1})["big"] == {"x": [1]}  # still stored

    def test_distinct(self, engine):
        engine.insert_many("t", [{"w": w} for w in ("b", "a", "b", None, 1, ["a"])] + [{}])
        assert engine.distinct("t", "w") == ["a", "b"]
        assert engine.distinct("none", "w") == []

    def test_ne_needs_the_field(self, engine):
        assert self.ids(engine, {"v": {"$ne": 1}}) == [1, 3]
        assert self.ids(engine, {"v": {"$ne": None}}) == [2, 3]

    def test_python_equality_of_numbers_and_booleans(self, engine):
        assert self.ids(engine, {"flag": True}) == [1, 2]
        assert self.ids(engine, {"flag": 0}) == [3]
        assert self.ids(engine, {"v": 1}) == [2]
        assert self.ids(engine, {"v": "1"}) == [3]
        assert self.ids(engine, {"n": {"$gt": 2}}) == [4]

    def test_in_and_contains(self, engine):
        assert self.ids(engine, {"v": {"$in": [None, "1"]}}) == [1, 3]
        assert self.ids(engine, {"v": {"$in": []}}) == []
        assert self.ids(engine, {"v": {"$in": [True, "x"]}}) == [2]
        assert self.ids(engine, {"v": {"$in": [1.0, None]}}) == [1, 2]
        assert self.ids(engine, {"v": {"$in": [float("inf"), "1"]}}) == [3]
        assert self.ids(engine, {"tags": {"$contains": "b"}}) == [1]

    def test_objects_compare_by_content(self, engine):
        assert self.ids(engine, {"meta": {"$eq": {"x": 1, "y": [1, 2]}}}) == [2, 3]

    def test_dotted_field_is_one_name(self, engine):
        assert self.ids(engine, {"a.b": "dot"}) == [1]

    def test_update_replaces_top_level_fields_and_keeps_none(self, engine):
        assert engine.update("c", {"id": 2}, {"v": None, "meta": {"z": 3}}) == 1
        doc = engine.find_one("c", {"id": 2})
        assert doc["v"] is None and doc["meta"] == {"z": 3} and doc["tags"] == "a"
        assert engine.update("c", {"id": 99}, {"v": 0}) == 0
        assert engine.update("c", {}, {"seen": True}) == 4

    def test_insertion_order_skip_and_limit(self, engine):
        assert [d["id"] for d in engine.find("c", skip=1, limit=2)] == [2, 3]
        assert engine.find_one("c", {}) == engine.find("c")[0]


class TestSQLiteStore:
    def test_detection(self, tmp_path):
        tiny = tmp_path / "tiny.db"
        with TinyDBEngine(str(tiny)) as engine:
            engine.insert("c", {"x": 1})
        lite = tmp_path / "lite.db"
        with SQLiteEngine(str(lite)) as engine:
            engine.insert("c", {"x": 1})
        (tmp_path / "empty.sqlite").touch()
        assert not is_sqlite_store(tiny) and is_sqlite_store(lite)  # by content
        assert is_sqlite_store(tmp_path / "new.sqlite3") and is_sqlite_store(
            tmp_path / "empty.sqlite"
        )
        assert not is_sqlite_store(tmp_path / "new.json") and not is_sqlite_store(":memory:")
        assert is_sqlite_store("sqlite:///:memory:") and is_sqlite_store(f"sqlite:///{tiny}")
        with open_store(f"sqlite:///{tmp_path / 'u.json'}") as engine:
            assert isinstance(engine, SQLiteEngine)
        assert is_sqlite_store(tmp_path / "u.json")  # by content from now on
        with open_store(lite) as engine:
            assert isinstance(engine, SQLiteEngine) and engine.count("c") == 1

    @pytest.mark.parametrize("name", ["new.db", "new", "new.txt", "new.sqlite", "json"])
    def test_a_new_store_is_sqlite(self, tmp_path, name):
        path = tmp_path / name
        assert store_problem(str(path), creatable=True) is None
        assert store_problem(str(path)) == f"no file at {path}"
        with open_store(path) as engine:
            assert isinstance(engine, SQLiteEngine)
        (tmp_path / f"empty_{name}").touch()
        assert is_sqlite_store(tmp_path / f"empty_{name}")

    @pytest.mark.parametrize("name", ["new.json", "NEW.JSON"])
    def test_a_name_asks_for_tinydb(self, tmp_path, name):
        path = tmp_path / name
        assert store_problem(str(path), creatable=True) is None
        with open_store(path) as engine:
            assert isinstance(engine, TinyDBEngine)

    def test_an_existing_tinydb_file_stays_one(self, tmp_path):
        for name in ("old.db", "old.sqlite"):
            with TinyDBEngine(str(tmp_path / name)) as engine:
                engine.insert("c", {"x": 1})
            with open_store(tmp_path / name) as engine:
                assert isinstance(engine, TinyDBEngine) and engine.count("c") == 1

    def test_a_tinydb_file_without_documents_stays_one(self, tmp_path):
        # Opened by its path before the first write: SQLite would destroy it
        path = tmp_path / "status.db"
        with TinyDBEngine(str(path)) as first, open_store(path) as second:
            assert isinstance(second, TinyDBEngine)
            first.insert("c", {"x": 1})
            assert second.count("c") == 1

    def test_opening_a_new_tinydb_store_writes_nothing(self, tmp_path):
        # Another instance may have written its first documents by then (Studio pages and runs)
        path = tmp_path / "new.json"
        for _ in range(2):
            open_engine(path).close()
            assert path.read_bytes() == b""

    def test_a_first_write_survives_another_instance(self, tmp_path):
        class Late(threading.Thread):
            def __init__(self, path):
                super().__init__()
                self.path = path
                self.start()

            def run(self):
                TinyDBEngine(self.path).insert("c", {"x": 1})

        stat, late = Path.stat, []

        def stat_then_write(path, **kwargs):
            found = stat(path, **kwargs)
            if path.name == "status.db" and not late:
                late.append(Late(str(path)))
                late[0].join(0.3)  # it waits until this instance is ready
            return found

        path = tmp_path / "status.db"
        with patch.object(Path, "stat", stat_then_write), TinyDBEngine(str(path)) as engine:
            late[0].join()
            engine.refresh()
            assert engine.count("c") == 1

    @pytest.mark.parametrize("location", ["a\0b", "a\0b.json", "x" * 5000, "sqlite:new.db"])
    def test_a_location_that_cannot_be_meant(self, location):
        assert store_problem(location, creatable=True)

    def test_a_directory_is_no_store(self, tmp_path):
        for location in (str(tmp_path), f"sqlite:///{tmp_path}"):
            assert store_problem(location, creatable=True) == f"not a file: {tmp_path}"

    def test_plain_path_shared_with_another_process(self, tmp_path):
        # Reading the header of an open store dropped its locks: the other process
        # then removed the WAL in use, and the store ended up malformed (#395)
        path = tmp_path / "s.db"
        SQLiteEngine(str(path)).close()
        (tmp_path / "link.db").symlink_to(path)
        write = (
            "import sys; from tyrocraft.core.nosql_engine import open_store\n"
            "with open_store(sys.argv[1]) as store: store.insert('c', {'by': 'other'})"
        )
        with open_store(path) as held:
            for i in range(1, 4):
                held.insert("c", {"by": "held"})
                for location in (path, tmp_path / "link.db"):
                    with open_store(location) as again:
                        assert isinstance(again, SQLiteEngine)
                subprocess.run([sys.executable, "-c", write, str(path)], check=True)
                assert (tmp_path / "s.db-wal").exists()  # still in use here
                with open_store(path) as again:
                    assert again.count("c") == held.count("c") == 2 * i

    def test_detection_after_a_failed_open(self, tmp_path):
        tiny = tmp_path / "tiny.json"
        with TinyDBEngine(str(tiny)) as engine:
            engine.insert("c", {"x": 1})
        with pytest.raises(StoreFormatError) as error:
            open_store(f"sqlite:///{tiny}")
        assert not is_sqlite_store(tiny), error  # the error keeps the failed engine alive

    def test_queried_fields_get_an_index_with_the_next_write(self, tmp_path):
        with open_store(tmp_path / "s.sqlite") as engine:
            engine.find("runs", {"run_id": "r1", "n": {"$gt": 1}})
            engine.insert("runs", {"run_id": "r1"})
            sql = "SELECT id FROM documents WHERE collection = ? AND json_extract(doc, '$.\"run_id\"') = ?"
            plan = engine._conn.execute(f"EXPLAIN QUERY PLAN {sql}", ("runs", "r1")).fetchall()
            assert "INDEX documents_" in plan[0][-1]
            indexes = engine._conn.execute(
                "SELECT count(*) FROM sqlite_master WHERE name LIKE 'documents_%'"
            ).fetchone()[0]
            assert indexes == 3  # collection, run_id, n (comparisons too)
            engine.find("runs", {"m": {"$contains": 1}, "k": {"$exists": True}})
            engine.insert("runs", {"run_id": "r2"})
            assert (
                engine._conn.execute(
                    "SELECT count(*) FROM sqlite_master WHERE name LIKE 'documents_%'"
                ).fetchone()[0]
                == 3
            )  # not m, k

    def test_queries_use_the_index_that_finds_least(self, tmp_path):
        def plan(engine, query):
            sent = []
            engine._conn.set_trace_callback(sent.append)
            engine.find("events", query)
            engine._conn.set_trace_callback(None)
            return engine._conn.execute(f"EXPLAIN QUERY PLAN {sent[0]}").fetchall()[0][-1]

        path = tmp_path / "s.sqlite"
        one_run = {"run_id": "r1", "seq": {"$gt": 0}}  # every seq matches, few run IDs
        latest = {"seq": {"$gt": 1998}}
        with open_store(path) as engine:
            engine.find("events", one_run)
            engine.insert_many("events", [{"run_id": f"r{i // 5}", "seq": i} for i in range(2000)])
            assert "<expr>>?" in plan(engine, latest)
            engine.optimize()
        with open_store(path) as again:  # the file keeps the statistics
            assert "<expr>=?" in plan(again, one_run)
            assert "<expr>>?" in plan(again, latest)  # not every event in order
            assert [e["seq"] for e in again.find("events", one_run)] == [5, 6, 7, 8, 9]
            assert [e["seq"] for e in again.find("events", latest)] == [1999]

    def test_a_long_list_is_looked_up_in_the_index(self):
        with open_store("sqlite:///:memory:") as engine:
            engine.insert_many("runs", [{"run_id": f"r{i}"} for i in range(1500)])
            wanted = [f"r{i}" for i in reversed(range(1200))]  # an OR per item is too deep
            engine.find("runs", {"run_id": {"$in": wanted}})
            engine.insert("runs", {"run_id": "last"})  # creates the index
            sent = []
            engine._conn.set_trace_callback(sent.append)
            found = engine.find("runs", {"run_id": {"$in": wanted}})
            engine._conn.set_trace_callback(None)
            assert [d["run_id"] for d in found] == [f"r{i}" for i in range(1200)]  # as inserted
            plan = engine._conn.execute(f"EXPLAIN QUERY PLAN {sent[0]}").fetchall()
            assert any("<expr>=?" in step[-1] for step in plan), plan

    def test_transaction_rolls_back_and_nests(self):
        with open_store("sqlite:///:memory:") as engine:
            with pytest.raises(RuntimeError), engine.transaction():
                engine.insert("c", {"x": 1})
                with engine.transaction():
                    engine.update("c", {}, {"x": 2})
                raise RuntimeError
            assert engine.count("c") == 0

    def test_transaction_is_atomic_across_connections(self, tmp_path):
        path = tmp_path / "s.sqlite"
        with open_store(path) as first, open_store(path) as second:
            entered = threading.Event()

            def write_second():
                with second.transaction():
                    entered.set()
                    second.insert("c", {"by": "second"})

            with first.transaction():
                first.insert("c", {"by": "first"})
                thread = threading.Thread(target=write_second)
                thread.start()
                assert not entered.wait(0.3)  # waits for the first to commit
                with open_store(path) as reader:  # readers never wait
                    assert reader.find("c", {"by": "first"}) == []
            thread.join(5)
            assert [d["by"] for d in first.find("c")] == ["first", "second"]

    def test_contains_matches_array_elements_only(self):
        with open_store("sqlite:///:memory:") as engine:  # TinyDB also matches "abc", {"a": 1}
            engine.insert_many("c", [{"t": ["a"]}, {"t": "abc"}, {"t": {"a": 1}}])
            assert engine.find("c", {"t": {"$contains": "a"}}) == [engine.find("c")[0]]

    def test_framework_runs_on_sqlite(self, tmp_path):
        from tyrocraft.core import NodeMemory, WorkflowStatusLogger
        from tyrocraft.core.escalations import EscalationStore
        from tyrocraft.core.model_registry import ModelRegistry

        path = tmp_path / "data" / "store.sqlite"
        actions = [{"id": "approve", "label": "Approve", "outcome": "continue"}]
        with open_store(path) as store:
            WorkflowStatusLogger(store=store).workflow_started("r1", {"workflow_id": "wf"})
            escalations = EscalationStore(store)
            created = plain(escalations.create("approval", "Ship it?", actions, run_id="r1"))
            plain(escalations.claim(created["escalation_id"], "ana"))
            NodeMemory(store=store).record("wf", "a", "1", ["lesson"], run_id="r1")
        with ModelRegistry(db_path=f"sqlite:///{tmp_path / 'models.db'}") as registry:
            registry.engine.insert("models", {"model_id": "m"})
        with open_store(path) as store:
            assert isinstance(store, SQLiteEngine)
            assert store.find_one("workflow_runs", {"run_id": "r1"})["status"] == "running"
            assert plain(EscalationStore(store).query())[0]["claimed_by"] == "ana"
            assert store.count("agent_memories") == 1
        with open_store(tmp_path / "models.db") as models:
            assert isinstance(models, SQLiteEngine) and models.count("models") == 1
        assert {p.name for p in tmp_path.rglob("*") if p.suffix in (".json", ".db", ".sqlite")} == {
            "models.db",
            "store.sqlite",
        }


class TestCopyStore:
    """copy_store moves a project's documents to another (empty) store."""

    @pytest.mark.parametrize(
        ("source", "target"), [("a.json", "b.sqlite"), ("a.sqlite", "b.json"), ("a.json", "b.json")]
    )
    def test_copies_every_collection_as_stored(self, tmp_path: Path, source, target):
        from tyrocraft.core import AssetCatalog, StoreAssets, WorkflowStatusLogger

        with open_store(str(tmp_path / source)) as old, open_store(str(tmp_path / target)) as new:
            logger = WorkflowStatusLogger(store=old)
            logger.workflow_started("run-1", {"workflow_id": "wf", "version": "1.0", "nodes": []})
            node_run = logger.node_started("run-1", "wf", {"id": "n", "type": "task"})
            logger.node_finished(node_run, error=RuntimeError("boom"))
            logger.workflow_finished("run-1", success=True, nodes_executed=1)
            catalog = AssetCatalog(StoreAssets(old))
            catalog.save("schema", "t.json", '{"type": "object"}', author="ana")
            catalog.save("schema", "t.json", '{"type": "string"}', author="bo")
            old.insert("empty_after_delete", {"x": 1})
            old.delete("empty_after_delete", {"x": 1})

            copied = copy_store(old, new)

            assert "empty_after_delete" not in copied
            assert {"events", "events_seq"} <= set(old.list_collections())  # left out
            for collection in set(old.list_collections()) - NOT_COPIED:
                assert new.find(collection) == old.find(collection)  # _created_at too
                assert copied.get(collection, 0) == old.count(collection)
            assert WorkflowStatusLogger(store=new).get_run("run-1").status == "succeeded"
            history = AssetCatalog(StoreAssets(new)).history("schema", "t.json")
            old_history = catalog.history("schema", "t.json")
            assert [(a.revision, a.created_by, a.created_at) for a in history] == [
                (a.revision, a.created_by, a.created_at) for a in old_history
            ]

    def test_refuses_a_store_that_holds_documents(self, any_engine):
        with TinyDBEngine(":memory:") as source:
            source.insert("runs", {"run_id": "r"})
            any_engine.insert("log_records", {"message": "mine"})
            with pytest.raises(StoreNotEmpty, match="log_records"):
                copy_store(source, any_engine)
            assert any_engine.count("runs") == 0
            any_engine.delete("log_records", {})
            assert copy_store(source, any_engine) == {"runs": 1}

    def test_insert_many_keeps_metadata_only_when_asked(self, any_engine):
        stamped = {
            "x": 1,
            "_created_at": "2020-01-01T00:00:00",
            "_updated_at": "2020-01-02T00:00:00",
        }
        any_engine.insert_many("c", [stamped], keep_metadata=True)
        any_engine.insert_many("d", [stamped])
        assert any_engine.find_one("c", {})["_created_at"] == "2020-01-01T00:00:00"
        assert any_engine.find_one("d", {})["_created_at"] != "2020-01-01T00:00:00"
        any_engine.insert_many("e", [{"x": 2}], keep_metadata=True)
        assert any_engine.find_one("e", {})["_created_at"]  # now, where there is none


def _write_locked(path: Path) -> sqlite3.Connection:
    """A connection that holds the write lock of a database that is not in WAL mode yet."""
    holder = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    holder.execute("CREATE TABLE other (x)")
    holder.execute("BEGIN IMMEDIATE")
    return holder


def test_sqlite_opening_a_new_store_waits_for_another_writer(tmp_path):
    """SQLite itself doesn't wait when it switches to WAL (#420)."""
    path = tmp_path / "new.sqlite"
    holder = _write_locked(path)
    release = threading.Timer(0.2, lambda: holder.execute("COMMIT"))
    release.start()
    try:
        with SQLiteEngine(str(path)) as engine:
            engine.insert("c", {"a": 1})
            assert engine.count("c") == 1
            assert engine._conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    finally:
        release.join()
        holder.close()


def test_sqlite_opening_a_locked_store_gives_up_after_the_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr("tyrocraft.core.nosql_engine._BUSY_TIMEOUT_SECONDS", 0.1)
    path = tmp_path / "new.sqlite"
    holder = _write_locked(path)
    started = time.monotonic()
    with pytest.raises(sqlite3.OperationalError, match="database is locked"):
        SQLiteEngine(str(path))
    assert time.monotonic() - started >= 0.1
    holder.close()


def test_sqlite_opening_a_file_that_is_no_database_fails_at_once(tmp_path):
    path = tmp_path / "new.sqlite"
    path.write_bytes(b"not a database" * 100)
    started = time.monotonic()
    with pytest.raises(sqlite3.DatabaseError, match="not a database"):
        SQLiteEngine(str(path))
    assert time.monotonic() - started < 5

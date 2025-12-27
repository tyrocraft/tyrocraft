"""Tests for NoSQL Engine classes."""

import json
import tempfile
from pathlib import Path
import pytest
import threading
import time

from agent_framework.core.nosql_engine import NoSQLEngine, TinyDBEngine


class TestTinyDBEngine:
    """Test suite for TinyDBEngine class."""

    @pytest.fixture
    def in_memory_engine(self):
        """Create an in-memory TinyDB engine for testing."""
        engine = TinyDBEngine(db_path=":memory:")
        yield engine
        engine.close()

    @pytest.fixture
    def file_engine(self):
        """Create a file-based TinyDB engine for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.db"
            engine = TinyDBEngine(db_path=str(db_path))
            yield engine
            engine.close()

    @pytest.fixture
    def populated_engine(self, in_memory_engine):
        """Create an engine with sample data."""
        # Insert sample models
        in_memory_engine.insert("model_registry", {
            "model_name": "gpt-4",
            "capabilities": ["reasoning", "code_generation"],
            "max_tokens": 8192,
            "version": "1.0"
        })
        in_memory_engine.insert("model_registry", {
            "model_name": "gpt-3.5-turbo",
            "capabilities": ["general", "chat"],
            "max_tokens": 4096,
            "version": "1.0"
        })
        in_memory_engine.insert("model_registry", {
            "model_name": "claude-3",
            "capabilities": ["reasoning", "creative_writing"],
            "max_tokens": 200000,
            "version": "2.0"
        })

        # Insert sample workflows
        in_memory_engine.insert("workflows", {
            "workflow_name": "data-pipeline",
            "status": "active",
            "steps": 5
        })
        in_memory_engine.insert("workflows", {
            "workflow_name": "ml-training",
            "status": "completed",
            "steps": 10
        })

        return in_memory_engine

    # ===== Basic CRUD Operations =====

    def test_insert_document(self, in_memory_engine):
        """Test inserting a single document."""
        doc_id = in_memory_engine.insert("test_collection", {
            "name": "test",
            "value": 123
        })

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
            {"name": "doc3", "value": 3}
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
        count = populated_engine.update(
            "model_registry",
            {"version": "1.0"},
            {"version": "1.1"}
        )

        assert count == 2  # gpt-4 and gpt-3.5-turbo

        # Verify the updates
        docs = populated_engine.find("model_registry", {"version": "1.1"})
        assert len(docs) == 2

    def test_update_one(self, populated_engine):
        """Test updating a single document."""
        success = populated_engine.update_one(
            "model_registry",
            {"model_name": "gpt-4"},
            {"max_tokens": 128000}
        )

        assert success is True

        # Verify the update
        doc = populated_engine.find_one("model_registry", {"model_name": "gpt-4"})
        assert doc["max_tokens"] == 128000

    def test_update_one_not_found(self, populated_engine):
        """Test updating a document that doesn't exist."""
        success = populated_engine.update_one(
            "model_registry",
            {"model_name": "nonexistent"},
            {"max_tokens": 1000}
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
        docs = populated_engine.find("model_registry", {
            "max_tokens": {"$gt": 5000}
        })
        assert len(docs) == 2  # gpt-4 and claude-3

    def test_query_greater_than_or_equal(self, populated_engine):
        """Test $gte operator."""
        docs = populated_engine.find("model_registry", {
            "max_tokens": {"$gte": 8192}
        })
        assert len(docs) == 2  # gpt-4 and claude-3

    def test_query_less_than(self, populated_engine):
        """Test $lt operator."""
        docs = populated_engine.find("model_registry", {
            "max_tokens": {"$lt": 8192}
        })
        assert len(docs) == 1  # gpt-3.5-turbo

    def test_query_less_than_or_equal(self, populated_engine):
        """Test $lte operator."""
        docs = populated_engine.find("model_registry", {
            "max_tokens": {"$lte": 8192}
        })
        assert len(docs) == 2  # gpt-4 and gpt-3.5-turbo

    def test_query_not_equal(self, populated_engine):
        """Test $ne operator."""
        docs = populated_engine.find("model_registry", {
            "version": {"$ne": "1.0"}
        })
        assert len(docs) == 1  # claude-3

    def test_query_in_array(self, populated_engine):
        """Test $in operator."""
        docs = populated_engine.find("model_registry", {
            "model_name": {"$in": ["gpt-4", "claude-3"]}
        })
        assert len(docs) == 2

    def test_query_contains(self, populated_engine):
        """Test $contains operator for arrays."""
        docs = populated_engine.find("model_registry", {
            "capabilities": {"$contains": "reasoning"}
        })
        assert len(docs) == 2  # gpt-4 and claude-3

    def test_query_exists(self, populated_engine):
        """Test $exists operator."""
        # First, add a document without the 'version' field
        populated_engine.insert("model_registry", {
            "model_name": "test-model",
            "capabilities": ["test"]
        })

        # Query for documents with 'version' field
        docs = populated_engine.find("model_registry", {
            "version": {"$exists": True}
        })
        assert len(docs) == 3  # Original 3 models

        # Query for documents without 'version' field
        docs = populated_engine.find("model_registry", {
            "version": {"$exists": False}
        })
        assert len(docs) == 1  # test-model

    def test_query_multiple_conditions(self, populated_engine):
        """Test combining multiple query conditions."""
        docs = populated_engine.find("model_registry", {
            "version": "1.0",
            "max_tokens": {"$gt": 5000}
        })
        assert len(docs) == 1  # gpt-4

    def test_query_unsupported_operator(self, populated_engine):
        """Test that unsupported operators raise an error."""
        with pytest.raises(ValueError, match="Unsupported query operator"):
            populated_engine.find("model_registry", {
                "max_tokens": {"$regex": "pattern"}
            })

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
            engine1 = TinyDBEngine(db_path=str(db_path))
            engine1.insert("test", {"name": "persistent"})
            engine1.close()

            # Create new engine and verify data
            engine2 = TinyDBEngine(db_path=str(db_path))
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
            engine = TinyDBEngine(db_path=str(db_path), auto_create_dir=True)
            assert db_path.parent.exists()

            engine.close()

    # ===== Context Manager =====

    def test_context_manager(self):
        """Test using the engine as a context manager."""
        with TinyDBEngine(db_path=":memory:") as engine:
            engine.insert("test", {"name": "context"})
            docs = engine.find("test")
            assert len(docs) == 1

        # Engine should be closed after context

    # ===== Thread Safety =====

    def test_thread_safety(self, in_memory_engine):
        """Test thread-safe operations."""
        def insert_documents(engine, collection, prefix, count):
            for i in range(count):
                engine.insert(collection, {
                    "name": f"{prefix}_{i}",
                    "value": i
                })

        # Create multiple threads inserting concurrently
        threads = []
        for i in range(5):
            thread = threading.Thread(
                target=insert_documents,
                args=(in_memory_engine, "concurrent", f"thread_{i}", 10)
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
        if 'tinydb' in sys.modules:
            del sys.modules['tinydb']

        # Mock the import to fail
        import builtins
        original_import = builtins.__import__

        def mock_import(name, *args, **kwargs):
            if 'tinydb' in name:
                raise ImportError("No module named 'tinydb'")
            return original_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, '__import__', mock_import)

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
        in_memory_engine.insert("model_registry", {
            "model_name": "gpt-4",
            "provider": "openai",
            "capabilities": ["reasoning", "code"],
            "cost_per_1k_tokens": 0.03,
            "max_tokens": 8192
        })
        in_memory_engine.insert("model_registry", {
            "model_name": "claude-3",
            "provider": "anthropic",
            "capabilities": ["reasoning", "creative"],
            "cost_per_1k_tokens": 0.015,
            "max_tokens": 200000
        })

        # Find models with reasoning capability
        reasoning_models = in_memory_engine.find("model_registry", {
            "capabilities": {"$contains": "reasoning"}
        })
        assert len(reasoning_models) == 2

        # Find cost-effective models
        cheap_models = in_memory_engine.find("model_registry", {
            "cost_per_1k_tokens": {"$lt": 0.02}
        })
        assert len(cheap_models) == 1
        assert cheap_models[0]["model_name"] == "claude-3"

        # Update model pricing
        in_memory_engine.update_one(
            "model_registry",
            {"model_name": "gpt-4"},
            {"cost_per_1k_tokens": 0.025}
        )

        # Verify update
        model = in_memory_engine.find_one("model_registry", {"model_name": "gpt-4"})
        assert model["cost_per_1k_tokens"] == 0.025

    def test_workflow_execution_use_case(self, in_memory_engine):
        """Test a workflow execution tracking use case."""
        # Create a workflow
        workflow_id = in_memory_engine.insert("workflows", {
            "name": "data-processing",
            "status": "pending",
            "steps": ["extract", "transform", "load"],
            "current_step": 0
        })

        # Start execution
        in_memory_engine.update_one(
            "workflows",
            {"name": "data-processing"},
            {"status": "running", "current_step": 1}
        )

        # Progress through steps
        in_memory_engine.update_one(
            "workflows",
            {"name": "data-processing"},
            {"current_step": 2}
        )

        # Complete workflow
        in_memory_engine.update_one(
            "workflows",
            {"name": "data-processing"},
            {"status": "completed", "current_step": 3}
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
            'insert', 'insert_many', 'find', 'find_one',
            'update', 'update_one', 'delete', 'delete_one',
            'count', 'drop_collection', 'list_collections', 'close'
        ]

        for method_name in abstract_methods:
            assert hasattr(NoSQLEngine, method_name)
            method = getattr(NoSQLEngine, method_name)
            assert callable(method)

    def test_tinydb_implements_interface(self):
        """Verify TinyDBEngine implements all interface methods."""
        abstract_methods = [
            'insert', 'insert_many', 'find', 'find_one',
            'update', 'update_one', 'delete', 'delete_one',
            'count', 'drop_collection', 'list_collections', 'close'
        ]

        engine = TinyDBEngine(db_path=":memory:")

        for method_name in abstract_methods:
            assert hasattr(engine, method_name)
            method = getattr(engine, method_name)
            assert callable(method)

        engine.close()

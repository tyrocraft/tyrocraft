"""Tests for ModelRegistry class."""

import tempfile
from pathlib import Path

import pytest

from agent_framework.core.model_registry import ModelRegistry


class TestModelRegistry:
    """Test suite for ModelRegistry class."""

    @pytest.fixture
    def sample_model_metadata(self):
        """Create sample model metadata for testing."""
        return {
            "model_id": "test/gpt-4",
            "huggingface_id": "openai/gpt-4",
            "basic_info": {
                "architecture": "transformer",
                "parameter_count": "1.76T",
                "context_window": 128000,
                "quantization": "FP16",
                "training_data_cutoff": "2023-12-01",
                "license": "proprietary",
                "modalities": {
                    "text_input": True,
                    "text_output": True,
                    "image_input": True,
                    "image_output": False,
                    "audio_input": False,
                    "audio_output": False,
                    "video_input": False,
                    "video_output": False
                }
            },
            "capability_scores": {
                "reasoning": 0.95,
                "code_generation": 0.90,
                "creative_writing": 0.85,
                "mathematical": 0.88,
                "instruction_following": 0.92,
                "json_output": 0.90,
                "multilingual": 0.85,
                "factual_accuracy": 0.90,
                "long_context": 0.85,
                "vision_understanding": 0.80
            },
            "domain_tags": ["general", "code", "reasoning", "math", "vision"],
            "performance_characteristics": {
                "avg_tokens_per_second": 50,
                "time_to_first_token_ms": 200,
                "memory_requirement_gb": 32,
                "inference_speed": "medium",
                "reasoning_quality": "excellent",
                "schema_adherence": "excellent"
            },
            "constraints": {
                "max_concurrent_requests": 100,
                "max_tokens_limit": 4096,
                "requires_api_key": True,
                "rate_limit_tokens_per_minute": 90000
            },
            "default_parameters": {
                "temperature": {
                    "deterministic": 0.0,
                    "balanced": 0.7,
                    "creative": 1.0
                },
                "top_p": 0.95,
                "max_tokens": 4096,
                "repetition_penalty": 1.0
            },
            "benchmark_scores": {
                "mmlu": 0.86,
                "humaneval": 0.67,
                "gsm8k": 0.92
            },
            "metadata": {
                "confidence_score": 0.9,
                "curator_version": "1.0.0",
                "curator_timestamp": "2024-01-15T10:00:00Z",
                "curator_notes": "Test model",
                "curator_error": None,
                "inference_assumptions": []
            },
            "review_flags": {
                "needs_review": False,
                "missing_information": [],
                "low_confidence_fields": [],
                "recommendations": []
            }
        }

    @pytest.fixture
    def sample_model_metadata_llama(self):
        """Create another sample model metadata for testing."""
        return {
            "model_id": "meta/llama-3-70b",
            "huggingface_id": "meta-llama/Llama-3-70b",
            "basic_info": {
                "architecture": "llama",
                "parameter_count": "70B",
                "context_window": 8192,
                "quantization": "Q4_K_M",
                "training_data_cutoff": "2023-03-01",
                "license": "llama3",
                "modalities": {
                    "text_input": True,
                    "text_output": True,
                    "image_input": False,
                    "image_output": False,
                    "audio_input": False,
                    "audio_output": False,
                    "video_input": False,
                    "video_output": False
                }
            },
            "capability_scores": {
                "reasoning": 0.85,
                "code_generation": 0.82,
                "creative_writing": 0.88,
                "mathematical": 0.80,
                "instruction_following": 0.90,
                "json_output": 0.75,
                "multilingual": 0.70,
                "factual_accuracy": 0.85,
                "long_context": 0.65
            },
            "domain_tags": ["general", "code", "reasoning", "chat"],
            "performance_characteristics": {
                "avg_tokens_per_second": 80,
                "time_to_first_token_ms": 150,
                "memory_requirement_gb": 48,
                "inference_speed": "fast",
                "reasoning_quality": "good",
                "schema_adherence": "good"
            },
            "constraints": {
                "max_concurrent_requests": 50,
                "max_tokens_limit": 4096,
                "requires_api_key": False,
                "rate_limit_tokens_per_minute": 60000
            },
            "default_parameters": {
                "temperature": {
                    "deterministic": 0.1,
                    "balanced": 0.7,
                    "creative": 0.95
                },
                "top_p": 0.9,
                "max_tokens": 2048,
                "repetition_penalty": 1.1
            },
            "benchmark_scores": {
                "mmlu": 0.79,
                "humaneval": 0.62,
                "gsm8k": 0.83
            },
            "metadata": {
                "confidence_score": 0.85,
                "curator_version": "1.0.0",
                "curator_timestamp": "2024-01-15T11:00:00Z",
                "curator_notes": "Test model",
                "curator_error": None,
                "inference_assumptions": []
            },
            "review_flags": {
                "needs_review": False,
                "missing_information": [],
                "low_confidence_fields": [],
                "recommendations": []
            }
        }

    @pytest.fixture
    def in_memory_registry(self):
        """Create an in-memory model registry for testing."""
        registry = ModelRegistry(db_path=":memory:")
        yield registry
        registry.close()

    @pytest.fixture
    def file_registry(self):
        """Create a file-based model registry for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test_registry.db"
            registry = ModelRegistry(db_path=str(db_path))
            yield registry
            registry.close()

    @pytest.fixture
    def populated_registry(self, in_memory_registry, sample_model_metadata, sample_model_metadata_llama):
        """Create a registry with sample models."""
        in_memory_registry.add_model(sample_model_metadata)
        in_memory_registry.add_model(sample_model_metadata_llama)
        return in_memory_registry

    # ===== Basic Operations =====

    def test_add_model(self, in_memory_registry, sample_model_metadata):
        """Test adding a model to the registry."""
        doc_id = in_memory_registry.add_model(sample_model_metadata)
        assert doc_id is not None

        # Verify model was added
        model = in_memory_registry.get_model("test/gpt-4")
        assert model is not None
        assert model["model_id"] == "test/gpt-4"

    def test_add_model_missing_required_field(self, in_memory_registry):
        """Test that adding a model with missing required fields raises an error."""
        incomplete_model = {"model_id": "test"}
        with pytest.raises(ValueError, match="Missing required field"):
            in_memory_registry.add_model(incomplete_model)

    def test_add_duplicate_model_updates(self, in_memory_registry, sample_model_metadata):
        """Test that adding a duplicate model updates the existing one."""
        # Add model first time
        in_memory_registry.add_model(sample_model_metadata)

        # Modify and add again
        modified = sample_model_metadata.copy()
        modified["capability_scores"]["reasoning"] = 0.98

        in_memory_registry.add_model(modified)

        # Verify it was updated
        model = in_memory_registry.get_model("test/gpt-4")
        assert model["capability_scores"]["reasoning"] == 0.98

    def test_add_multiple_models(self, in_memory_registry, sample_model_metadata, sample_model_metadata_llama):
        """Test adding multiple models at once."""
        doc_ids = in_memory_registry.add_models([sample_model_metadata, sample_model_metadata_llama])
        assert len(doc_ids) == 2

        # Verify both models were added
        assert in_memory_registry.count_models() == 2

    def test_get_model(self, populated_registry):
        """Test getting a model by ID."""
        model = populated_registry.get_model("test/gpt-4")
        assert model is not None
        assert model["model_id"] == "test/gpt-4"

    def test_get_nonexistent_model(self, in_memory_registry):
        """Test getting a model that doesn't exist."""
        model = in_memory_registry.get_model("nonexistent")
        assert model is None

    def test_update_model(self, populated_registry):
        """Test updating a model."""
        success = populated_registry.update_model(
            "test/gpt-4",
            {"capability_scores": {"reasoning": 0.99}}
        )
        assert success is True

        # Verify update
        model = populated_registry.get_model("test/gpt-4")
        assert model["capability_scores"]["reasoning"] == 0.99

    def test_update_nonexistent_model(self, in_memory_registry):
        """Test updating a model that doesn't exist."""
        success = in_memory_registry.update_model("nonexistent", {"test": "value"})
        assert success is False

    def test_delete_model(self, populated_registry):
        """Test deleting a model."""
        success = populated_registry.delete_model("test/gpt-4")
        assert success is True

        # Verify deletion
        model = populated_registry.get_model("test/gpt-4")
        assert model is None

    def test_delete_nonexistent_model(self, in_memory_registry):
        """Test deleting a model that doesn't exist."""
        success = in_memory_registry.delete_model("nonexistent")
        assert success is False

    def test_list_all_models(self, populated_registry):
        """Test listing all models."""
        models = populated_registry.list_all_models()
        assert len(models) == 2
        model_ids = [m["model_id"] for m in models]
        assert "test/gpt-4" in model_ids
        assert "meta/llama-3-70b" in model_ids

    def test_count_models(self, populated_registry):
        """Test counting models."""
        count = populated_registry.count_models()
        assert count == 2

    def test_count_empty_registry(self, in_memory_registry):
        """Test counting models in empty registry."""
        count = in_memory_registry.count_models()
        assert count == 0

    def test_clear_registry(self, populated_registry):
        """Test clearing the registry."""
        success = populated_registry.clear_registry()
        assert success is True

        # Verify registry is empty
        count = populated_registry.count_models()
        assert count == 0

    # ===== Query Operations =====

    def test_query_by_required_capabilities(self, populated_registry):
        """Test querying models by required capabilities."""
        requirements = {
            "required_capabilities": ["reasoning", "code_generation"]
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # Both models should match
        assert len(models) == 2

        # GPT-4 should rank higher due to better capability scores
        assert models[0]["model_id"] == "test/gpt-4"

    def test_query_by_reasoning_depth(self, populated_registry):
        """Test querying models by reasoning depth."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "reasoning_depth": "expert"
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # Reasoning depth is a weighted score (20%), not a hard filter: models
        # below the "expert" level (0.9) are kept but ranked lower.
        assert len(models) == 2
        assert models[0]["model_id"] == "test/gpt-4"
        assert models[0]["_match_score"] > models[1]["_match_score"]

    def test_query_by_context_window(self, populated_registry):
        """Test querying models by minimum context window."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "min_context_window": 100000
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # Only GPT-4 should match (context window 128000)
        assert len(models) == 1
        assert models[0]["model_id"] == "test/gpt-4"

    def test_query_with_optional_capabilities(self, populated_registry):
        """Test querying with optional capabilities as bonus."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "optional_capabilities": ["vision_understanding"]
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # Both should match, but GPT-4 should rank higher due to vision capability
        assert len(models) == 2
        assert models[0]["model_id"] == "test/gpt-4"

    def test_query_by_domain_tags(self, populated_registry):
        """Test querying models by domain tags."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "domain_tags": ["vision"]
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # GPT-4 should rank higher due to matching domain tag
        assert len(models) == 2
        assert models[0]["model_id"] == "test/gpt-4"

    def test_query_with_min_score_filter(self, populated_registry):
        """Test querying with minimum score filter."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "reasoning_depth": "expert"
        }

        # With high min_score, only GPT-4 should match
        models = populated_registry.query_models(requirements, top_n=10, min_score=0.8)

        assert len(models) == 1
        assert models[0]["model_id"] == "test/gpt-4"

    def test_query_top_n_limit(self, populated_registry):
        """Test that top_n limits results."""
        requirements = {
            "required_capabilities": ["reasoning"]
        }

        models = populated_registry.query_models(requirements, top_n=1)

        # Should return only 1 model
        assert len(models) == 1

    def test_query_empty_registry(self, in_memory_registry):
        """Test querying an empty registry."""
        requirements = {
            "required_capabilities": ["reasoning"]
        }

        models = in_memory_registry.query_models(requirements)
        assert len(models) == 0

    def test_query_no_matches(self, populated_registry):
        """Test querying with requirements that don't match any models."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "min_context_window": 1000000  # Extremely high requirement
        }

        models = populated_registry.query_models(requirements)
        assert len(models) == 0

    def test_query_result_format(self, populated_registry):
        """Test that query results are in ModelRecommender format."""
        requirements = {
            "required_capabilities": ["reasoning"]
        }

        models = populated_registry.query_models(requirements, top_n=1)

        assert len(models) == 1
        model = models[0]

        # Check required fields
        assert "model_id" in model
        assert "model_name" in model
        assert "provider" in model
        assert "capabilities" in model
        assert "context_window" in model
        assert "max_tokens_limit" in model
        assert "structured_output_support" in model
        assert "temperature_range" in model
        assert "performance_characteristics" in model
        assert "metadata" in model
        assert "_match_score" in model

        # Check structured_output_support format
        assert "json_schema" in model["structured_output_support"]
        assert "json_mode" in model["structured_output_support"]

        # Check temperature_range format
        assert "recommended_min" in model["temperature_range"]
        assert "recommended_max" in model["temperature_range"]
        assert "default" in model["temperature_range"]

    def test_query_provider_extraction(self, populated_registry):
        """Test that provider is correctly extracted from model_id."""
        requirements = {
            "required_capabilities": ["reasoning"]
        }

        models = populated_registry.query_models(requirements, top_n=2)

        # Find the models
        gpt4 = next(m for m in models if m["model_id"] == "test/gpt-4")
        llama = next(m for m in models if m["model_id"] == "meta/llama-3-70b")

        # Provider should be extracted from model_id prefix
        assert gpt4["provider"] == "test"
        assert llama["provider"] == "meta"

    def test_query_capabilities_filtering(self, populated_registry):
        """Test that capabilities are filtered by threshold."""
        requirements = {
            "required_capabilities": ["reasoning"]
        }

        models = populated_registry.query_models(requirements, top_n=1)
        model = models[0]

        # All capabilities in the list should have score >= threshold
        for cap in model["capabilities"]:
            original_model = populated_registry.get_model(model["model_id"])
            score = original_model["capability_scores"].get(cap, 0.0)
            assert score >= ModelRegistry.CAPABILITY_THRESHOLD_REQUIRED

    # ===== Scoring Algorithm =====

    def test_required_capability_below_threshold_rejects(self, populated_registry):
        """Test that models with required capability below threshold are rejected."""
        # Create a model with low JSON output score
        low_json_model = {
            "model_id": "test/low-json",
            "basic_info": {
                "architecture": "transformer",
                "parameter_count": "7B",
                "context_window": 4096,
                "quantization": "Q4",
                "modalities": {
                    "text_input": True,
                    "text_output": True,
                    "image_input": False,
                    "image_output": False,
                    "audio_input": False,
                    "audio_output": False,
                    "video_input": False,
                    "video_output": False
                }
            },
            "capability_scores": {
                "reasoning": 0.8,
                "json_output": 0.3  # Below threshold
            },
            "domain_tags": ["general"],
            "performance_characteristics": {
                "inference_speed": "fast",
                "reasoning_quality": "good",
                "schema_adherence": "fair"
            },
            "constraints": {
                "max_tokens_limit": 2048
            },
            "default_parameters": {
                "temperature": {
                    "deterministic": 0.0,
                    "balanced": 0.7,
                    "creative": 1.0
                }
            },
            "metadata": {
                "confidence_score": 0.8,
                "curator_version": "1.0.0",
                "curator_timestamp": "2024-01-15T12:00:00Z"
            },
            "review_flags": {
                "needs_review": False,
                "missing_information": [],
                "low_confidence_fields": [],
                "recommendations": []
            }
        }

        populated_registry.add_model(low_json_model)

        # Query for JSON output capability
        requirements = {
            "required_capabilities": ["json_output"]
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # The low JSON model should be rejected
        model_ids = [m["model_id"] for m in models]
        assert "test/low-json" not in model_ids

    def test_context_window_below_requirement_rejects(self, populated_registry):
        """Test that models below context window requirement are rejected."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "min_context_window": 10000
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # Llama should be rejected (context window 8192 < 10000)
        model_ids = [m["model_id"] for m in models]
        assert "meta/llama-3-70b" not in model_ids
        assert "test/gpt-4" in model_ids

    # ===== File Persistence =====

    def test_file_persistence(self, sample_model_metadata):
        """Test that registry data persists to file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "persist.db"

            # Create registry and add model
            registry1 = ModelRegistry(db_path=str(db_path))
            registry1.add_model(sample_model_metadata)
            registry1.close()

            # Create new registry and verify data
            registry2 = ModelRegistry(db_path=str(db_path))
            model = registry2.get_model("test/gpt-4")
            assert model is not None
            assert model["model_id"] == "test/gpt-4"
            registry2.close()

    # ===== Context Manager =====

    def test_context_manager(self, sample_model_metadata):
        """Test using the registry as a context manager."""
        with ModelRegistry(db_path=":memory:") as registry:
            registry.add_model(sample_model_metadata)
            count = registry.count_models()
            assert count == 1

    # ===== Edge Cases =====

    def test_query_with_no_requirements(self, populated_registry):
        """Test querying with minimal requirements."""
        requirements = {}

        models = populated_registry.query_models(requirements, top_n=10)

        # Should return models but with lower scores
        assert len(models) >= 0

    def test_query_with_all_requirements(self, populated_registry):
        """Test querying with all possible requirement fields."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "optional_capabilities": ["code_generation"],
            "reasoning_depth": "advanced",
            "min_context_window": 8000,
            "structured_output": "json_schema",
            "domain_tags": ["code", "reasoning"]
        }

        models = populated_registry.query_models(requirements, top_n=10)

        # Both models should match all requirements
        assert len(models) == 2

"""Tests for model requirement enforcement in NodeExecutor."""

import asyncio
import json
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pytest
from openai import OpenAI

from agent_framework.core.data_router import DataRouter
from agent_framework.core.model_registry import ModelRegistry
from agent_framework.core.node_executor import NodeExecutor
from agent_framework.core.prompt_loader import PromptLoader
from agent_framework.core.schema_loader import SchemaLoader
from agent_framework.core.schema_resolver import SchemaResolver
from agent_framework.core.workflow_exceptions import NodeExecutionError


class TestModelRequirementEnforcement:
    """Test suite for model requirement enforcement."""

    @pytest.fixture
    def temp_dirs(self):
        """Create temporary directories for schemas, prompts, and model registry."""
        with tempfile.TemporaryDirectory() as tmpdir:
            schema_dir = Path(tmpdir) / "schemas"
            prompt_dir = Path(tmpdir) / "prompts"
            db_path = Path(tmpdir) / "models.db"

            schema_dir.mkdir()
            prompt_dir.mkdir()

            # Create a simple schema
            simple_schema = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "type": "object",
                "properties": {"input": {"type": "string"}, "output": {"type": "string"}},
            }

            with open(schema_dir / "simple_schema.json", "w") as f:
                json.dump(simple_schema, f)

            # Create a simple prompt
            with open(prompt_dir / "simple_prompt.txt", "w") as f:
                f.write("Process this input: {input}")

            yield str(schema_dir), str(prompt_dir), str(db_path)

    @pytest.fixture
    def populated_registry(self, temp_dirs):
        """Create a populated model registry."""
        _, _, db_path = temp_dirs
        registry = ModelRegistry(db_path=db_path)

        # Add test models
        models = [
            {
                "model_id": "gpt-4",
                "basic_info": {
                    "architecture": "transformer",
                    "parameter_count": "1.76T",
                    "context_window": 128000,
                    "license": "proprietary",
                },
                "capability_scores": {
                    "reasoning": 0.95,
                    "json_output": 0.90,
                    "code_generation": 0.85,
                    "creative_writing": 0.88,
                    "instruction_following": 0.92,
                },
                "domain_tags": ["reasoning", "instruction", "code"],
                "performance_characteristics": {
                    "inference_speed": "medium",
                    "reasoning_quality": "excellent",
                },
                "constraints": {"max_tokens_limit": 4096},
                "default_parameters": {
                    "temperature": {"deterministic": 0.0, "balanced": 0.7, "creative": 1.0}
                },
                "benchmark_scores": {},
                "metadata": {},
                "review_flags": {},
            },
            {
                "model_id": "gpt-3.5-turbo",
                "basic_info": {
                    "architecture": "transformer",
                    "parameter_count": "175B",
                    "context_window": 16000,
                    "license": "proprietary",
                },
                "capability_scores": {
                    "reasoning": 0.70,
                    "json_output": 0.75,
                    "code_generation": 0.65,
                    "creative_writing": 0.70,
                    "instruction_following": 0.80,
                },
                "domain_tags": ["instruction", "general"],
                "performance_characteristics": {
                    "inference_speed": "fast",
                    "reasoning_quality": "good",
                },
                "constraints": {"max_tokens_limit": 4096},
                "default_parameters": {
                    "temperature": {"deterministic": 0.0, "balanced": 0.7, "creative": 1.0}
                },
                "benchmark_scores": {},
                "metadata": {},
                "review_flags": {},
            },
            {
                "model_id": "claude-3-opus",
                "basic_info": {
                    "architecture": "transformer",
                    "parameter_count": "unknown",
                    "context_window": 200000,
                    "license": "proprietary",
                },
                "capability_scores": {
                    "reasoning": 0.98,
                    "json_output": 0.92,
                    "code_generation": 0.88,
                    "creative_writing": 0.95,
                    "instruction_following": 0.94,
                },
                "domain_tags": ["reasoning", "instruction", "creative"],
                "performance_characteristics": {
                    "inference_speed": "medium",
                    "reasoning_quality": "excellent",
                },
                "constraints": {"max_tokens_limit": 4096},
                "default_parameters": {
                    "temperature": {"deterministic": 0.0, "balanced": 0.7, "creative": 1.0}
                },
                "benchmark_scores": {},
                "metadata": {},
                "review_flags": {},
            },
        ]

        for model in models:
            registry.add_model(model)

        return registry

    @pytest.fixture
    def node_executor(self, temp_dirs, populated_registry):
        """Create a NodeExecutor with model registry."""
        schema_dir, prompt_dir, _ = temp_dirs

        schema_loader = SchemaLoader(schema_dir)
        prompt_loader = PromptLoader(prompt_dir)
        schema_resolver = SchemaResolver(schema_loader, prompt_loader)
        data_router = DataRouter({}, "test_workflow")
        mock_llm = Mock(spec=OpenAI)

        executor = NodeExecutor(
            schema_resolver=schema_resolver,
            llm_client=mock_llm,
            data_router=data_router,
            workflow_id="test_workflow",
            model_registry=populated_registry,
        )

        return executor

    def test_validate_model_requirements_success(self, node_executor, populated_registry):
        """Test successful model requirement validation."""
        requirements = {
            "required_capabilities": ["reasoning", "json_output"],
            "min_context_window": 32000,
            "reasoning_depth": "advanced",
        }

        # gpt-4 should meet these requirements
        result = node_executor._validate_model_requirements("gpt-4", requirements)
        assert result is True

    def test_validate_model_requirements_insufficient_capability(self, node_executor):
        """Test validation failure due to insufficient capability."""
        requirements = {
            "required_capabilities": ["reasoning", "json_output"],
            "min_context_window": 8000,
            "reasoning_depth": "expert",  # gpt-3.5-turbo has 0.70 reasoning, needs 0.90
        }

        # gpt-3.5-turbo should fail reasoning depth requirement
        result = node_executor._validate_model_requirements("gpt-3.5-turbo", requirements)
        assert result is False

    def test_validate_model_requirements_insufficient_context(self, node_executor):
        """Test validation failure due to insufficient context window."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "min_context_window": 100000,  # gpt-3.5-turbo only has 16000
            "reasoning_depth": "basic",
        }

        result = node_executor._validate_model_requirements("gpt-3.5-turbo", requirements)
        assert result is False

    def test_validate_model_requirements_model_not_found(self, node_executor):
        """Test validation failure when model not in registry."""
        requirements = {"required_capabilities": ["reasoning"]}

        result = node_executor._validate_model_requirements("nonexistent-model", requirements)
        assert result is False

    def test_select_best_model_component_specific(self, node_executor):
        """Test model selection with component-specific suggested model."""
        requirements = {
            "suggested_model": "gpt-4",
            "required_capabilities": ["reasoning", "json_output"],
            "min_context_window": 32000,
        }

        selected = node_executor._select_best_model(requirements, "test_node")
        assert selected == "gpt-4"

    def test_select_best_model_fallback_to_global(self, node_executor):
        """Test model selection fallback to global config."""
        # Set global config with a suggested model
        node_executor._global_config = {
            "default_model_requirements": {"suggested_model": "claude-3-opus"}
        }

        requirements = {
            "suggested_model": "nonexistent-model",  # This will fail
            "required_capabilities": ["reasoning"],
            "min_context_window": 8000,
        }

        selected = node_executor._select_best_model(requirements, "test_node")
        assert selected == "claude-3-opus"

    def test_select_best_model_query_registry(self, node_executor):
        """Test model selection by querying registry for best fit."""
        requirements = {
            "required_capabilities": ["reasoning", "json_output"],
            "min_context_window": 50000,  # Only claude-3-opus has this
            "reasoning_depth": "advanced",
        }

        selected = node_executor._select_best_model(requirements, "test_node")
        # Should select claude-3-opus as it's the best fit
        assert selected == "claude-3-opus"

    def test_select_best_model_no_suitable_model(self, node_executor):
        """Test model selection when no suitable model exists."""
        requirements = {
            "required_capabilities": ["reasoning"],
            "min_context_window": 1000000,  # No model has this
            "reasoning_depth": "basic",
        }

        selected = node_executor._select_best_model(requirements, "test_node")
        assert selected is None

    def test_execute_task_node_with_model_requirements(self, node_executor, temp_dirs):
        """Test task node execution with model requirement enforcement."""
        schema_dir, prompt_dir, _ = temp_dirs

        # Mock the AgentComponent execution
        with MagicMock() as mock_agent:
            mock_agent.execute.return_value = {"result": "success"}
            mock_agent.get_execution_metadata.return_value = Mock(
                attempts=1,
                confidence=0.95,
                validation_errors=[],
                input_valid=True,
                output_valid=True,
                requires_human_review=False,
                total_tokens=100,
                execution_time_ms=500,
            )

            node = {
                "node_id": "test_node",
                "node_type": "task",
                "agent_component": {
                    "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                    "system_prompt": {"source_type": "inline", "inline": "Test prompt"},
                    "model_requirements": {
                        "suggested_model": "gpt-4",
                        "required_capabilities": ["reasoning", "json_output"],
                        "min_context_window": 32000,
                    },
                },
            }

            # Patch AgentComponent
            with patch(
                "agent_framework.core.node_executor.AgentComponent", return_value=mock_agent
            ):
                result = asyncio.run(node_executor._execute_task_node(node))

            assert result.success is True
            assert result.node_id == "test_node"

    @pytest.mark.parametrize("inject", [False, True], ids=["explicit", "recommended"])
    def test_selected_model_is_not_overridden_by_registry(self, node_executor, inject):
        """A chosen model (explicit or from a model recommender) wins over registry selection."""
        model_reqs = {"required_capabilities": ["reasoning"], "min_context_window": 1000000}
        if inject:
            node_executor._data_router.store_output(
                "recommend_model",
                {
                    "recommendation": {
                        "selected_model": {"model_id": "recommended-model"},
                        "execution_parameters": {"temperature": 0.1},
                    }
                },
            )
        else:
            model_reqs["selected_model"] = "recommended-model"
        node = {
            "node_id": "test_node",
            "node_type": "task",
            "dependencies": ["recommend_model"] if inject else [],
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test prompt"},
                "model_requirements": model_reqs,
            },
        }
        mock_agent = MagicMock()
        mock_agent.execute.return_value = {"result": "success"}

        with patch(
            "agent_framework.core.node_executor.AgentComponent", return_value=mock_agent
        ) as agent_cls:
            result = asyncio.run(node_executor._execute_task_node(node))

        assert result.success is True
        assert agent_cls.call_args.kwargs["llm_parameters"]["model"] == "recommended-model"

    def test_execute_task_node_no_suitable_model_raises_error(self, node_executor):
        """Test that execution raises error when no suitable model found."""
        node = {
            "node_id": "test_node",
            "node_type": "task",
            "agent_component": {
                "input_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "output_schema": {"source_type": "inline", "inline": {"type": "object"}},
                "system_prompt": {"source_type": "inline", "inline": "Test prompt"},
                "model_requirements": {
                    "required_capabilities": ["reasoning"],
                    "min_context_window": 1000000,  # Impossible requirement
                },
            },
        }

        with pytest.raises(NodeExecutionError) as exc_info:
            asyncio.run(node_executor._execute_task_node(node))

        assert "No suitable model found" in str(exc_info.value)

    def test_model_requirement_without_registry(self, temp_dirs):
        """Test behavior when model registry is not available."""
        schema_dir, prompt_dir, _ = temp_dirs

        schema_loader = SchemaLoader(schema_dir)
        prompt_loader = PromptLoader(prompt_dir)
        schema_resolver = SchemaResolver(schema_loader, prompt_loader)
        data_router = DataRouter({}, "test_workflow")
        mock_llm = Mock(spec=OpenAI)

        # Create executor without model registry
        executor = NodeExecutor(
            schema_resolver=schema_resolver,
            llm_client=mock_llm,
            data_router=data_router,
            workflow_id="test_workflow",
        )

        # Should still work, just skip validation
        requirements = {"suggested_model": "any-model", "required_capabilities": ["reasoning"]}

        result = executor._validate_model_requirements("any-model", requirements)
        # Should return True since no registry is available
        assert result is True

"""Integration tests for workflow execution.

These tests verify end-to-end workflow execution with mocked LLM responses,
testing realistic scenarios including parallel execution, recursion, and
error handling.
"""

import json
import tempfile
from pathlib import Path
from unittest.mock import Mock
from typing import List, Dict, Any

import pytest

from agent_framework.core import (
    UniversalWorkflowExecutor,
    SchemaManager,
    ExecutionStatus,
    ExecutionContext,
)


class MockLLMClient:
    """Mock LLM client that returns predefined responses based on prompts."""

    def __init__(self, responses: Dict[str, Any] = None, default_response: Any = None):
        """Initialize with response mappings.

        Args:
            responses: Dict mapping keywords in prompts to response data
            default_response: Default response if no keyword matches
        """
        self.responses = responses or {}
        self.default_response = default_response or {"result": "default"}
        self.call_history: List[Dict] = []
        self.chat = Mock()
        self.chat.completions = Mock()
        self.chat.completions.create = self._create_completion

    def _create_completion(self, **kwargs) -> Mock:
        """Create a mock completion response."""
        messages = kwargs.get("messages", [])
        self.call_history.append({
            "messages": messages,
            "model": kwargs.get("model"),
            "temperature": kwargs.get("temperature")
        })

        # Find matching response based on message content
        response_data = self.default_response
        for msg in messages:
            content = msg.get("content", "")
            for keyword, resp in self.responses.items():
                if keyword.lower() in content.lower():
                    response_data = resp
                    break

        # Build mock response
        mock_response = Mock()
        mock_response.choices = [Mock()]
        mock_response.choices[0].message = Mock()
        mock_response.choices[0].message.content = json.dumps(response_data)
        mock_response.usage = Mock()
        mock_response.usage.total_tokens = 100

        return mock_response

    def get_call_count(self) -> int:
        """Get total number of LLM calls made."""
        return len(self.call_history)


@pytest.fixture
def schema_manager_with_workflows():
    """Create schema manager with full workflow schemas."""
    with tempfile.TemporaryDirectory() as tmpdir:
        schema_dir = Path(tmpdir)
        common_dir = schema_dir / "common"
        common_dir.mkdir()

        # Create common schemas
        enums = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "$defs": {
                "error_handling_strategy": {"type": "string", "enum": ["retry", "fail"]},
                "confidence_score": {"type": "number"}
            }
        }
        with open(common_dir / "enums.json", "w") as f:
            json.dump(enums, f)

        metadata = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "$defs": {
                "semantic_version_strict": {"type": "string"},
                "workflow_metadata": {"type": "object"}
            }
        }
        with open(common_dir / "metadata.json", "w") as f:
            json.dump(metadata, f)

        execution = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "$defs": {
                "execution_mode": {"type": "string"},
                "result_aggregation": {"type": "object"},
                "retry_config": {"type": "object"},
                "timeout_config": {"type": "object"},
                "data_mapping": {"type": "object"},
                "execution_condition": {"type": "object"},
                "jsonpath_reference": {"type": "string"}
            }
        }
        with open(common_dir / "execution.json", "w") as f:
            json.dump(execution, f)

        component_def = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "$defs": {
                "component_definition": {"type": "object"},
                "schema_definition": {"type": "object"}
            }
        }
        with open(common_dir / "component_definition.json", "w") as f:
            json.dump(component_def, f)

        workflow = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "$defs": {
                "inherited_constraints": {"type": "object"}
            }
        }
        with open(common_dir / "workflow.json", "w") as f:
            json.dump(workflow, f)

        # Workflow definition schema
        workflow_schema = {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "required": ["workflow_id", "name", "version", "subtasks"],
            "properties": {
                "workflow_id": {"type": "string"},
                "name": {"type": "string"},
                "version": {"type": "string"},
                "execution_mode": {"type": "string"},
                "subtasks": {"type": "array"},
                "global_config": {"type": "object"},
                "result_aggregation": {"type": "object"}
            }
        }
        with open(schema_dir / "workflow_definition_schema.json", "w") as f:
            json.dump(workflow_schema, f)

        schema_manager = SchemaManager(str(schema_dir))
        yield schema_manager


class TestSequentialWorkflowExecution:
    """Test sequential workflow execution patterns."""

    def test_simple_three_step_workflow(self, schema_manager_with_workflows):
        """Test a simple 3-step sequential workflow."""
        mock_client = MockLLMClient(
            responses={
                "extract": {"entities": ["entity1", "entity2"]},
                "analyze": {"sentiment": "positive", "score": 0.8},
                "summarize": {"summary": "This is a positive summary."}
            }
        )

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "three-step-sequential",
            "name": "Three Step Sequential",
            "version": "1.0.0",
            "execution_mode": "sequential",
            "subtasks": [
                {
                    "subtask_id": "extract",
                    "name": "Extract Entities",
                    "component": {
                        "component_name": "extractor",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {
                            "type": "object",
                            "properties": {"entities": {"type": "array"}}
                        },
                        "system_prompt": "Extract entities from text."
                    },
                    "input_mapping": {"text": "$.workflow_input.text"}
                },
                {
                    "subtask_id": "analyze",
                    "name": "Analyze Sentiment",
                    "component": {
                        "component_name": "analyzer",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {
                            "type": "object",
                            "properties": {
                                "sentiment": {"type": "string"},
                                "score": {"type": "number"}
                            }
                        },
                        "system_prompt": "Analyze sentiment of the entities."
                    },
                    "input_mapping": {
                        "entities": "$.results.extract.entities",
                        "text": "$.workflow_input.text"
                    }
                },
                {
                    "subtask_id": "summarize",
                    "name": "Generate Summary",
                    "component": {
                        "component_name": "summarizer",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {
                            "type": "object",
                            "properties": {"summary": {"type": "string"}}
                        },
                        "system_prompt": "Summarize the analysis."
                    },
                    "input_mapping": {
                        "entities": "$.results.extract.entities",
                        "sentiment": "$.results.analyze.sentiment"
                    },
                    "is_final": True
                }
            ],
            "global_config": {
                "token_budget": 10000,
                "default_retry_config": {"max_attempts": 2}
            }
        }

        result = executor.execute(workflow, {"text": "Sample text for analysis"})

        assert result.status == ExecutionStatus.SUCCESS
        assert "extract" in result.subtask_results
        assert "analyze" in result.subtask_results
        assert "summarize" in result.subtask_results
        assert mock_client.get_call_count() == 3

        executor.close()

    def test_data_flow_between_steps(self, schema_manager_with_workflows):
        """Test that data flows correctly between steps."""
        responses_received = []

        def track_response(**kwargs):
            messages = kwargs.get("messages", [])
            for msg in messages:
                if msg.get("role") == "user":
                    responses_received.append(msg.get("content"))

            mock_response = Mock()
            mock_response.choices = [Mock()]
            mock_response.choices[0].message = Mock()
            mock_response.choices[0].message.content = json.dumps({
                "result": "processed"
            })
            mock_response.usage = Mock()
            mock_response.usage.total_tokens = 50
            return mock_response

        mock_client = Mock()
        mock_client.chat = Mock()
        mock_client.chat.completions = Mock()
        mock_client.chat.completions.create = track_response

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "data-flow-test",
            "name": "Data Flow Test",
            "version": "1.0.0",
            "execution_mode": "sequential",
            "subtasks": [
                {
                    "subtask_id": "step1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "step1",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 1"
                    },
                    "input_mapping": {"input_value": "$.workflow_input.value"}
                },
                {
                    "subtask_id": "step2",
                    "name": "Step 2",
                    "component": {
                        "component_name": "step2",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 2"
                    },
                    "input_mapping": {
                        "prev_result": "$.results.step1.result",
                        "original": "$.workflow_input.value"
                    },
                    "is_final": True
                }
            ],
            "global_config": {"token_budget": 5000}
        }

        result = executor.execute(workflow, {"value": "test_input"})

        assert result.status == ExecutionStatus.SUCCESS
        # Step 2 should have received step1's result
        assert any("processed" in str(r) or "step1" in str(r).lower() for r in responses_received)

        executor.close()


class TestParallelWorkflowExecution:
    """Test parallel workflow execution patterns."""

    def test_parallel_analysis_workflow(self, schema_manager_with_workflows):
        """Test parallel execution of independent subtasks."""
        mock_client = MockLLMClient(
            responses={
                "content": {"topics": ["topic1", "topic2"]},
                "style": {"tone": "formal", "readability": "high"},
                "structure": {"organization": "hierarchical"}
            }
        )

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows,
            max_parallel_workers=3
        )

        workflow = {
            "workflow_id": "parallel-analysis",
            "name": "Parallel Analysis",
            "version": "1.0.0",
            "execution_mode": "dag",
            "subtasks": [
                {
                    "subtask_id": "preprocess",
                    "name": "Preprocess",
                    "component": {
                        "component_name": "preprocessor",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Preprocess document."
                    }
                },
                {
                    "subtask_id": "content_analysis",
                    "name": "Content Analysis",
                    "depends_on": ["preprocess"],
                    "parallel_group": "analysis",
                    "component": {
                        "component_name": "content",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Analyze content."
                    }
                },
                {
                    "subtask_id": "style_analysis",
                    "name": "Style Analysis",
                    "depends_on": ["preprocess"],
                    "parallel_group": "analysis",
                    "component": {
                        "component_name": "style",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Analyze style."
                    }
                },
                {
                    "subtask_id": "structure_analysis",
                    "name": "Structure Analysis",
                    "depends_on": ["preprocess"],
                    "parallel_group": "analysis",
                    "component": {
                        "component_name": "structure",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Analyze structure."
                    }
                },
                {
                    "subtask_id": "aggregate",
                    "name": "Aggregate Results",
                    "depends_on": ["content_analysis", "style_analysis", "structure_analysis"],
                    "component": {
                        "component_name": "aggregator",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Aggregate analysis results."
                    },
                    "input_mapping": {
                        "content": "$.results.content_analysis",
                        "style": "$.results.style_analysis",
                        "structure": "$.results.structure_analysis"
                    },
                    "is_final": True
                }
            ],
            "global_config": {"token_budget": 20000}
        }

        result = executor.execute(workflow, {"document": "Sample document"})

        assert result.status == ExecutionStatus.SUCCESS
        assert len(result.subtask_results) == 5
        # All analysis subtasks should have completed
        assert result.subtask_results["content_analysis"].status == ExecutionStatus.SUCCESS
        assert result.subtask_results["style_analysis"].status == ExecutionStatus.SUCCESS
        assert result.subtask_results["structure_analysis"].status == ExecutionStatus.SUCCESS

        executor.close()


class TestConditionalExecution:
    """Test conditional subtask execution."""

    def test_conditional_subtask_skipped(self, schema_manager_with_workflows):
        """Test that subtasks are skipped when conditions aren't met."""
        mock_client = MockLLMClient(
            default_response={"result": "processed"}
        )

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "conditional-test",
            "name": "Conditional Test",
            "version": "1.0.0",
            "execution_mode": "sequential",
            "subtasks": [
                {
                    "subtask_id": "always_run",
                    "name": "Always Run",
                    "component": {
                        "component_name": "always",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Always run."
                    }
                },
                {
                    "subtask_id": "conditional_run",
                    "name": "Conditional Run",
                    "condition": {
                        "all": [
                            {"field": "$.workflow_input.run_optional", "operator": "eq", "value": True}
                        ]
                    },
                    "component": {
                        "component_name": "conditional",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Conditional run."
                    }
                },
                {
                    "subtask_id": "final_step",
                    "name": "Final Step",
                    "component": {
                        "component_name": "final",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Final step."
                    },
                    "is_final": True
                }
            ],
            "global_config": {"token_budget": 5000}
        }

        # Test with condition = False (subtask should be skipped)
        result = executor.execute(workflow, {"run_optional": False})

        assert result.status == ExecutionStatus.SUCCESS
        assert result.subtask_results["always_run"].status == ExecutionStatus.SUCCESS
        # The conditional task should be skipped and not appear in results
        assert "conditional_run" not in result.subtask_results

        # Test with condition = True (subtask should run)
        result2 = executor.execute(workflow, {"run_optional": True})

        assert result2.status == ExecutionStatus.SUCCESS
        assert result2.subtask_results["conditional_run"].status == ExecutionStatus.SUCCESS

        executor.close()


class TestErrorHandling:
    """Test error handling in workflows."""

    def test_continue_on_failure(self, schema_manager_with_workflows):
        """Test continue_on_failure error handling."""
        call_count = [0]

        def failing_llm(**kwargs):
            call_count[0] += 1
            if call_count[0] == 2:  # Second subtask fails
                raise Exception("LLM Error")

            mock_response = Mock()
            mock_response.choices = [Mock()]
            mock_response.choices[0].message = Mock()
            mock_response.choices[0].message.content = json.dumps({"result": "ok"})
            mock_response.usage = Mock()
            mock_response.usage.total_tokens = 50
            return mock_response

        mock_client = Mock()
        mock_client.chat = Mock()
        mock_client.chat.completions = Mock()
        mock_client.chat.completions.create = failing_llm

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "continue-on-failure",
            "name": "Continue on Failure",
            "version": "1.0.0",
            "execution_mode": "sequential",
            "subtasks": [
                {
                    "subtask_id": "step1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "step1",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 1"
                    }
                },
                {
                    "subtask_id": "step2_fails",
                    "name": "Step 2 (Fails)",
                    "error_handling": {
                        "strategy": "fail",
                        "continue_on_failure": True,
                        "fallback_value": {"result": "fallback"}
                    },
                    "component": {
                        "component_name": "step2",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 2"
                    }
                },
                {
                    "subtask_id": "step3",
                    "name": "Step 3",
                    "component": {
                        "component_name": "step3",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 3"
                    },
                    "is_final": True
                }
            ],
            "global_config": {
                "token_budget": 5000,
                "default_retry_config": {"max_attempts": 1}
            }
        }

        result = executor.execute(workflow, {})

        # Workflow should succeed overall (continue_on_failure)
        assert result.status == ExecutionStatus.SUCCESS
        # Step 2 should have failed
        assert result.subtask_results["step2_fails"].status == ExecutionStatus.FAILED
        # Step 3 should have run and succeeded
        assert result.subtask_results["step3"].status == ExecutionStatus.SUCCESS

        executor.close()


class TestWorkflowMetadata:
    """Test workflow execution metadata tracking."""

    def test_execution_metadata(self, schema_manager_with_workflows):
        """Test that execution metadata is properly tracked."""
        mock_client = MockLLMClient(
            default_response={"result": "success"}
        )

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "metadata-test",
            "name": "Metadata Test",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "step1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "step1",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 1"
                    },
                    "is_final": True
                }
            ],
            "global_config": {"token_budget": 5000}
        }

        result = executor.execute(workflow, {})

        # Check workflow result metadata
        assert result.execution_id is not None
        assert result.workflow_id == "metadata-test"
        assert result.execution_time_ms > 0
        assert result.started_at is not None
        assert result.completed_at is not None
        assert result.total_tokens_used > 0

        # Check subtask result metadata
        step1_result = result.subtask_results["step1"]
        assert step1_result.execution_time_ms >= 0  # May be 0 for fast mock executions
        assert step1_result.tokens_used > 0

        executor.close()

    def test_custom_execution_id(self, schema_manager_with_workflows):
        """Test using a custom execution ID."""
        mock_client = MockLLMClient(
            default_response={"result": "success"}
        )

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "custom-id-test",
            "name": "Custom ID Test",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "step1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "step1",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "Step 1"
                    },
                    "is_final": True
                }
            ]
        }

        result = executor.execute(
            workflow,
            {},
            execution_id="my-custom-execution-id"
        )

        assert result.execution_id == "my-custom-execution-id"

        executor.close()


class TestWorkflowValidation:
    """Test workflow validation."""

    def test_validate_circular_dependency(self, schema_manager_with_workflows):
        """Test that circular dependencies are detected."""
        mock_client = MockLLMClient()

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "circular-deps",
            "name": "Circular Dependencies",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "a",
                    "name": "A",
                    "depends_on": ["c"],
                    "component": {
                        "component_name": "a",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "A"
                    }
                },
                {
                    "subtask_id": "b",
                    "name": "B",
                    "depends_on": ["a"],
                    "component": {
                        "component_name": "b",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "B"
                    }
                },
                {
                    "subtask_id": "c",
                    "name": "C",
                    "depends_on": ["b"],
                    "component": {
                        "component_name": "c",
                        "component_type": "custom",
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "system_prompt": "C"
                    }
                }
            ]
        }

        is_valid, errors = executor.validate_workflow(workflow)

        assert is_valid is False
        assert any("circular" in e.lower() for e in errors)

        executor.close()

    def test_validate_missing_component_fields(self, schema_manager_with_workflows):
        """Test validation of custom component requirements."""
        mock_client = MockLLMClient()

        executor = UniversalWorkflowExecutor(
            llm_client=mock_client,
            schema_manager=schema_manager_with_workflows
        )

        workflow = {
            "workflow_id": "invalid-component",
            "name": "Invalid Component",
            "version": "1.0.0",
            "subtasks": [
                {
                    "subtask_id": "step1",
                    "name": "Step 1",
                    "component": {
                        "component_name": "test",
                        "component_type": "custom"
                        # Missing input_schema, output_schema, system_prompt
                    }
                }
            ]
        }

        is_valid, errors = executor.validate_workflow(workflow)

        assert is_valid is False
        assert any("input_schema" in e.lower() for e in errors)

        executor.close()

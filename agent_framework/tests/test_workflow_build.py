"""Tests for WorkflowEngine.build() and the bundled workflow builder definition."""

from unittest.mock import Mock

import pytest
from openai import OpenAI

from agent_framework.core import (
    WorkflowEngine,
    WorkflowExecutionResult,
    get_workflow_builder_definition,
)


@pytest.fixture
def engine():
    """Create a WorkflowEngine with a mock LLM client and the bundled schemas."""
    return WorkflowEngine(llm_client=Mock(spec=OpenAI))


def test_get_workflow_builder_definition():
    """The builder definition is a workflow with an id and nodes."""
    definition = get_workflow_builder_definition()
    assert isinstance(definition, dict)
    assert definition["workflow_id"] == "workflow_builder"
    assert definition["nodes"]


def test_workflow_builder_definition_is_valid(engine):
    """The bundled builder definition must validate against the workflow schema.

    build() executes this definition, so an invalid definition makes build()
    fail before any node runs.
    """
    is_valid, errors = engine.validate(get_workflow_builder_definition())
    assert is_valid, errors


def test_build_returns_execution_result(engine):
    """build() runs the builder workflow and reports failures as a result."""
    engine._llm_client.chat.completions.create.side_effect = Exception("LLM unavailable")

    result = engine.build(
        {"task_specification": {"task_name": "Test Task"}, "metadata": {}},
        timeout_seconds=30,
    )

    assert isinstance(result, WorkflowExecutionResult)
    assert result.workflow_id == "workflow_builder"
    assert not result.success
    assert result.error

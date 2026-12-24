"""Tests for models the bundled curator adds to the registry: entries valid by its output schema."""

import logging
from pathlib import Path
from typing import Any, Dict, Iterator, Optional

import pytest

from agent_framework.core import ModelRegistry, SchemaLoader, SchemaValidator, WorkflowEngine
from agent_framework.tests.mcp_test_server import build_server
from agent_framework.tests.test_mcp_tools import ADD, ScriptedLLM, _answer, _task, _workflow

SCHEMA = SchemaLoader().get_resolved_schema("model_metadata_curator_output_schema")
DIMENSIONS = SchemaLoader().load_schema("common/enums")["$defs"]["capability_dimension"]["enum"]
NEEDS_TOOLS = {"required_capabilities": ["json_output", "function_calling"]}


def curated(
    *,
    function_calling: Optional[bool] = True,
    streaming: bool = True,
    temperature: Optional[float] = None,
    **scores: Optional[float],
) -> Dict[str, Any]:
    """A registry entry as the curator writes it."""
    required = SCHEMA["properties"]["capability_scores"]["required"]
    entry = {
        "model_id": "curated",
        "basic_info": {
            "architecture": "transformer",
            "parameter_count": "7B",
            "context_window": 32768,
            "quantization": "FP16",
            "modalities": {
                f"{kind}_{way}": kind == "text"
                for kind in ("text", "image", "audio", "video")
                for way in ("input", "output")
            },
        },
        "capability_scores": {**dict.fromkeys(required, 0.9), **scores},
        "domain_tags": ["general"],
        "performance_characteristics": {
            "memory_requirement_gb": 16,
            "supports_function_calling": function_calling,
            "supports_streaming": streaming,
        },
        "constraints": {"max_concurrent_requests": 8},
        "default_parameters": {} if temperature is None else {"temperature": temperature},
        "metadata": {
            "curator_version": "1.0.0",
            "created_at": "2025-01-01T00:00:00Z",
            "confidence_score": 0.9,
        },
        "review_flags": {"needs_review": False},
    }
    assert SchemaValidator.validate(entry, SCHEMA) == (True, [])
    return entry


@pytest.fixture
def registry(tmp_path: Path) -> Iterator[ModelRegistry]:
    with ModelRegistry(db_path=str(tmp_path / "models.db")) as registry:
        yield registry


@pytest.mark.parametrize("suggested", [False, True], ids=["query", "suggested"])
@pytest.mark.parametrize("supported", [True, False, None])
def test_node_with_tools_runs_on_a_model_that_supports_them(
    registry: ModelRegistry, supported: Optional[bool], suggested: bool
) -> None:
    registry.add_model(curated(function_calling=supported))
    llm = ScriptedLLM(_answer(answer="ok"))
    engine = WorkflowEngine(
        llm_client=llm.client,
        model_registry_path=registry.db_path,
        mcp_servers={"calc": build_server([])},
    )
    requirements = {"suggested_model": "curated"} if suggested else {}
    result = engine.execute(
        _workflow(_task("research", [ADD], model_requirements=requirements)), {}
    )

    assert result.success is (supported is True)
    if supported:
        assert llm.requests[0]["model"] == "curated"
    else:
        assert "No suitable model found" in str(result.error)


@pytest.mark.parametrize(
    "capability,flag",
    [
        ("function_calling", "supports_function_calling"),
        ("tool_use", "supports_function_calling"),
        ("streaming", "supports_streaming"),
    ],
)
def test_supports_flags_answer_for_capabilities_without_a_score(
    registry: ModelRegistry, capability: str, flag: str
) -> None:
    requirements = {"required_capabilities": [capability]}
    entry = curated()
    registry.add_model(entry)
    assert capability in registry.query_models(requirements)[0]["capabilities"]
    assert capability in registry.list_models_for_recommender()[0]["capabilities"]

    entry["performance_characteristics"][flag] = False
    registry.add_model(entry)
    assert registry.query_models(requirements) == []
    assert capability not in registry.list_models_for_recommender()[0]["capabilities"]


def test_a_handwritten_score_wins_over_the_flag(registry: ModelRegistry) -> None:
    entry = curated(function_calling=True)
    entry["capability_scores"]["function_calling"] = 0.2
    registry.add_model(entry)
    assert registry.query_models(NEEDS_TOOLS) == []

    entry = curated(function_calling=False)
    entry["capability_scores"]["function_calling"] = 0.8
    registry.add_model(entry)
    assert registry.query_models(NEEDS_TOOLS)[0]["model_id"] == "curated"


@pytest.mark.parametrize("supported,logged", [(None, True), (False, False)])
def test_unknown_support_is_logged_with_the_model(
    registry: ModelRegistry,
    caplog: pytest.LogCaptureFixture,
    supported: Optional[bool],
    logged: bool,
) -> None:
    registry.add_model(curated(function_calling=supported))
    with caplog.at_level(logging.WARNING, logger="agent_framework.core.model_registry"):
        assert registry.query_models(NEEDS_TOOLS) == []
    named = [m for m in caplog.messages if "curated" in m and "function_calling" in m]
    assert bool(named) is logged


def test_a_capability_scored_null_is_not_supported(registry: ModelRegistry) -> None:
    registry.add_model(curated(vision_understanding=None))
    assert registry.query_models({"required_capabilities": ["vision_understanding"]}) == []
    model = registry.query_models({"optional_capabilities": ["vision_understanding"]})[0]
    assert "vision_understanding" not in model["capabilities"]


def test_temperature_given_as_a_number(registry: ModelRegistry) -> None:
    registry.add_model(curated(temperature=0.3))
    assert registry.query_models({})[0]["temperature_range"] == {
        "recommended_min": 0.0,
        "recommended_max": 1.0,
        "default": 0.3,
    }


def test_capability_scores_take_the_shared_dimensions() -> None:
    """A score per shared dimension; null only for those that are not required."""
    schema = SCHEMA["properties"]["capability_scores"]
    scores = dict.fromkeys(DIMENSIONS, 0.5)

    def valid(**changes: Any) -> bool:
        return SchemaValidator.validate({**scores, **changes}, schema)[0]

    assert valid()
    assert not valid(function_calling=0.5)
    for dimension in DIMENSIONS:
        assert valid(**{dimension: None}) is (dimension not in schema["required"])
        assert not valid(**{dimension: 1.5})


def test_the_model_recommender_accepts_every_dimension(registry: ModelRegistry) -> None:
    """Also a high score in one that a workflow can't require, such as ocr_quality."""
    registry.add_model(curated(ocr_quality=0.9))
    models = registry.list_models_for_recommender()
    assert "ocr_quality" in models[0]["capabilities"]
    schema = SchemaLoader().get_resolved_schema("model_recommender_input_schema")
    assert SchemaValidator.validate(models, schema["properties"]["available_models"]) == (True, [])

    models[0]["capabilities"].append("unheard_of")
    assert not SchemaValidator.validate(models, schema["properties"]["available_models"])[0]

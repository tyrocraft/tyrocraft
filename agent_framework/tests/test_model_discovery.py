"""Tests for model discovery from an OpenAI-compatible base URL."""

import json
from typing import Any, Callable, Dict, List
from unittest.mock import Mock

import httpx
import pytest
from openai import OpenAI

from agent_framework.core import model_discovery
from agent_framework.core.llm_client import openai_client
from agent_framework.core.model_discovery import (
    MAX_RECOMMENDER_MODELS,
    ModelDiscoveryError,
    assumed_model,
    client_endpoint,
    discover_models,
    merge_models,
    reported_max_tokens,
)
from agent_framework.dry_run import DryRunClient

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture(autouse=True)
def _empty_cache() -> None:
    model_discovery._cache.clear()


def server(routes: Dict[str, Any], requests: List[httpx.Request]) -> httpx.Client:
    """An HTTP client answering ``routes`` (path: JSON body or a handler), else 404."""

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        answer = routes.get(request.url.path)
        if answer is None:
            return httpx.Response(404)
        if callable(answer):
            return answer(request)  # type: ignore[no-any-return]
        return httpx.Response(200, json=answer)

    return httpx.Client(transport=httpx.MockTransport(handle))


def discover(routes: Dict[str, Any], **kwargs: Any) -> List[Dict[str, Any]]:
    return discover_models("http://host/v1", http=server(routes, []), **kwargs)


def by_id(models: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return {model["model_id"]: model for model in models}


def test_plain_models_list_uses_assumed_details() -> None:
    models = discover({"/v1/models": {"data": [{"id": "m1"}, {"id": "m2"}]}})

    assert [m["model_id"] for m in models] == ["m1", "m2"]  # the server's order
    expected = {**assumed_model("m1"), "metadata": {"source": "discovered"}}
    assert models[0] == expected
    assert "function_calling" not in models[0]["capabilities"]


def test_vllm_max_model_len() -> None:
    models = discover({"/v1/models": {"data": [{"id": "q", "max_model_len": 4096}]}})

    assert models[0]["context_window"] == 4096
    assert models[0]["max_tokens_limit"] == 4096  # never above the context window


def test_openrouter_fields() -> None:
    entry = {
        "id": "vendor/model",
        "context_length": 200000,
        "supported_parameters": ["tools", "temperature"],
        "top_provider": {"max_completion_tokens": 64000},
        "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]},
    }
    image_only = {"id": "vendor/painter", "architecture": {"output_modalities": ["image"]}}
    models = by_id(discover({"/v1/models": {"data": [entry, image_only]}}))

    assert list(models) == ["vendor/model"]
    model = models["vendor/model"]
    assert model["context_window"] == 200000
    assert model["max_tokens_limit"] == 64000
    assert {"function_calling", "vision_understanding"} <= set(model["capabilities"])


def test_reported_max_tokens_is_never_an_assumed_limit() -> None:
    entries = [
        {"id": "reported", "top_provider": {"max_completion_tokens": 64000}},
        {"id": "assumed", "max_model_len": 4096},
    ]
    models = discover({"/v1/models": {"data": entries}})  # fills the cache

    assert reported_max_tokens("http://host/v1", None, "reported") == 64000
    assert reported_max_tokens("http://host/v1", None, "assumed") is None
    assert reported_max_tokens("http://host/v1", None, "unlisted") is None
    assert not [key for model in models for key in model if key.startswith("_")]


def test_reported_max_tokens_of_an_unreachable_server_is_unknown() -> None:
    with pytest.raises(ModelDiscoveryError):
        discover({})
    assert reported_max_tokens("http://host/v1", None, "m") is None


def test_lmstudio_v1_details() -> None:
    models = by_id(
        discover(
            {
                "/v1/models": {"data": [{"id": "qwen/qwen3"}, {"id": "nomic"}, {"id": "gemma"}]},
                "/api/v1/models": {
                    "models": [
                        {
                            "type": "llm",
                            "key": "qwen/qwen3",
                            "publisher": "qwen",
                            "max_context_length": 32768,
                            "capabilities": {"vision": False, "trained_for_tool_use": True},
                            "loaded_instances": [{"id": "qwen/qwen3"}],
                            "quantization": {"name": "Q4_K_M"},
                            "params_string": "4B",
                        },
                        {"type": "embedding", "key": "nomic"},
                        {
                            "type": "llm",
                            "key": "gemma",
                            "capabilities": {"vision": True, "trained_for_tool_use": False},
                            "loaded_instances": [],
                        },
                    ]
                },
            }
        )
    )

    assert list(models) == ["qwen/qwen3", "gemma"]  # no embedding model
    qwen = models["qwen/qwen3"]
    assert qwen["provider"] == "qwen"
    assert qwen["context_window"] == 32768
    assert "function_calling" in qwen["capabilities"]
    assert qwen["metadata"] == {
        "source": "discovered",
        "loaded": True,
        "quantization": "Q4_K_M",
        "parameter_count": "4B",
    }
    gemma = models["gemma"]
    assert "vision_understanding" in gemma["capabilities"]
    assert "function_calling" not in gemma["capabilities"]
    assert gemma["metadata"]["loaded"] is False


def test_lmstudio_v0_when_v1_is_missing() -> None:
    models = by_id(
        discover(
            {
                "/v1/models": {"data": [{"id": "a"}, {"id": "b"}, {"id": "e"}]},
                "/api/v0/models": {
                    "data": [
                        {
                            "id": "a",
                            "type": "llm",
                            "state": "loaded",
                            "max_context_length": 8192,
                            "capabilities": ["tool_use"],
                            "quantization": "4bit",
                        },
                        {"id": "b", "type": "vlm", "state": "not-loaded"},
                        {"id": "e", "type": "embeddings"},
                    ]
                },
            }
        )
    )

    assert list(models) == ["a", "b"]
    assert models["a"]["context_window"] == 8192
    assert "function_calling" in models["a"]["capabilities"]
    assert models["a"]["metadata"]["loaded"] is True
    assert models["a"]["metadata"]["quantization"] == "4bit"
    assert "vision_understanding" in models["b"]["capabilities"]
    assert models["b"]["metadata"]["loaded"] is False


def test_ollama_details() -> None:
    def show(request: httpx.Request) -> httpx.Response:
        name = json.loads(request.content)["model"]
        if name.startswith("nomic"):
            return httpx.Response(200, json={"capabilities": ["embedding"]})
        return httpx.Response(
            200,
            json={
                "capabilities": ["completion", "tools", "vision"],
                "model_info": {"general.architecture": "llama", "llama.context_length": 131072},
            },
        )

    models = by_id(
        discover(
            {
                "/v1/models": {"data": [{"id": "llama3.2:latest"}, {"id": "nomic:latest"}]},
                "/api/tags": {
                    "models": [
                        {
                            "name": "llama3.2:latest",
                            "details": {"parameter_size": "3.2B", "quantization_level": "Q4_K_M"},
                        },
                        {"name": "nomic:latest", "details": {}},
                    ]
                },
                "/api/ps": {"models": [{"name": "llama3.2:latest"}]},
                "/api/show": show,
            }
        )
    )

    assert list(models) == ["llama3.2:latest"]
    llama = models["llama3.2:latest"]
    assert llama["context_window"] == 131072
    assert {"function_calling", "vision_understanding"} <= set(llama["capabilities"])
    assert llama["metadata"] == {
        "source": "discovered",
        "loaded": True,
        "quantization": "Q4_K_M",
        "parameter_count": "3.2B",
    }


def test_broken_details_add_nothing() -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    models = discover(
        {
            "/v1/models": {"data": [{"id": "m"}]},
            "/api/v1/models": broken,
            "/api/v0/models": {"unexpected": True},
            "/api/tags": "not a dict",
        }
    )

    assert models == [{**assumed_model("m"), "metadata": {"source": "discovered"}}]


def test_ids_that_are_not_for_chat_are_left_out_without_a_type() -> None:
    models = discover(
        {"/v1/models": {"data": [{"id": "gpt-x"}, {"id": "text-embedding-3"}, {"id": "whisper-1"}]}}
    )

    assert [m["model_id"] for m in models] == ["gpt-x"]


def test_api_key_is_sent() -> None:
    requests: List[httpx.Request] = []
    discover_models("http://host/v1", "secret", http=server({"/v1/models": {"data": []}}, requests))

    assert requests[0].headers["Authorization"] == "Bearer secret"


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(500), httpx.Response(200, text="no json"), httpx.Response(200, json={})],
)
def test_unreadable_models_list_raises(answer: httpx.Response) -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: answer))

    with pytest.raises(ModelDiscoveryError):
        discover_models("http://host/v1", http=client)


def test_results_and_failures_are_cached() -> None:
    requests: List[httpx.Request] = []
    client = server({"/v1/models": {"data": [{"id": "m"}]}}, requests)
    first = discover_models("http://host/v1", http=client)
    first[0]["model_id"] = "changed"  # callers get copies
    count = len(requests)

    assert discover_models("http://host/v1", http=client)[0]["model_id"] == "m"
    assert len(requests) == count
    discover_models("http://host/v1", http=client, refresh=True)
    assert len(requests) > count

    failing = server({}, requests)
    with pytest.raises(ModelDiscoveryError):
        discover_models("http://down/v1", http=failing)
    count = len(requests)
    with pytest.raises(ModelDiscoveryError):
        discover_models("http://down/v1", http=failing)
    assert len(requests) == count


def test_merge_registry_first_without_duplicates() -> None:
    registry = [{"model_id": "a", "from": "registry"}, {"model_id": "b"}]
    discovered = [{"model_id": "b", "from": "server"}, {"model_id": "c"}]

    assert merge_models(registry, discovered) == registry + [{"model_id": "c"}]


def test_merge_keeps_at_most_the_recommender_limit() -> None:
    discovered = [{"model_id": f"m{i}"} for i in range(MAX_RECOMMENDER_MODELS + 5)]

    assert merge_models([], discovered) == discovered[:MAX_RECOMMENDER_MODELS]


def test_client_endpoint() -> None:
    assert client_endpoint(openai_client("http://localhost:1234/v1", "key")) == (
        "http://localhost:1234/v1/",
        "key",
    )
    assert client_endpoint(DryRunClient()) is None
    assert client_endpoint(Mock(spec=OpenAI)) is None
    assert client_endpoint(object()) is None

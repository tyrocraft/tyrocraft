"""The models an OpenAI-compatible server serves, with what it says about them.

``GET {base_url}/models`` lists the model ids. Each server's own details are added
where it gives them; every source but ``/models`` is optional (a 404, an error or
an answer of another shape adds nothing):

- the ``/models`` entries themselves: vLLM's ``max_model_len``; OpenRouter's
  ``context_length``, ``supported_parameters`` (``tools``),
  ``top_provider.max_completion_tokens`` and ``architecture.input_modalities``
- LM Studio: ``{root}/api/v1/models`` (0.4 and later), else ``{root}/api/v0/models``
  (type, maximum context, tool use, vision, loaded, quantization)
- Ollama: ``{root}/api/tags``, ``{root}/api/ps`` and ``POST {root}/api/show`` per
  model (capabilities, context length, parameter size, quantization, loaded)

``{root}`` is ``base_url`` without a trailing ``/v1``. Each detail comes from the
first source that has it; what none gives is assumed (:func:`assumed_model`).
Models a server reports as not for chat (embeddings) are left out.
"""

import copy
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

Record = Dict[str, Any]

#: What a model is assumed to do when nothing says otherwise (no tool calling)
ASSUMED_MODEL_CAPABILITIES = ("reasoning", "json_output", "instruction_following")
#: Context window and output limit assumed when the server doesn't report them
ASSUMED_CONTEXT_WINDOW = 128000
ASSUMED_MAX_TOKENS = 8000
#: The most models the model recommender takes (``available_models`` ``maxItems``)
MAX_RECOMMENDER_MODELS = 50
#: Seconds to wait for each discovery request
DISCOVERY_TIMEOUT = 5.0
#: Seconds a discovery result is reused (a failure: FAILURE_CACHE_SECONDS)
CACHE_SECONDS = 300.0
FAILURE_CACHE_SECONDS = 30.0
#: Ollama answers one ``/api/show`` request per model: at most this many
MAX_DETAIL_REQUESTS = 50

# Ids of models that aren't for chat, for servers that don't report a model's type
_NOT_CHAT = re.compile(r"embed|whisper|tts|dall-e|moderation|transcribe|rerank", re.IGNORECASE)


class ModelDiscoveryError(Exception):
    """The server's ``/models`` could not be read."""


def assumed_model(model_id: str) -> Record:
    """A model in the ModelRecommender ``available_models`` format, its details assumed.

    Its capabilities are :data:`ASSUMED_MODEL_CAPABILITIES` (no tool calling), so
    workflows built with it use no tools.
    """
    return {
        "model_id": model_id,
        "model_name": model_id,
        "provider": "openai-compatible",
        "capabilities": list(ASSUMED_MODEL_CAPABILITIES),
        "context_window": ASSUMED_CONTEXT_WINDOW,
        "max_tokens_limit": ASSUMED_MAX_TOKENS,
    }


def client_endpoint(llm_client: Any) -> Optional[Tuple[str, Optional[str]]]:
    """The base URL and API key of an OpenAI SDK client (sync, async, or the async
    one inside :class:`~agent_framework.core.llm_client.SyncLLMClient`); None for
    any other client (a dry run's, a test double)."""
    client = getattr(llm_client, "async_client", llm_client)
    url = getattr(client, "base_url", None)
    # The URL of httpx, or of httpx2 (openai from version 3); a test double has another type
    if not (isinstance(url, str) or type(url).__name__ == "URL") or not str(url):
        return None
    key = getattr(client, "api_key", None)
    return str(url), key if isinstance(key, str) else None


# In a cached record: the output limit the server reported (max_tokens_limit may be assumed)
_REPORTED_MAX_TOKENS = "_reported_max_tokens"

_cache: Dict[Tuple[str, Optional[str]], Tuple[float, Optional[List[Record]], str]] = {}
_cache_lock = threading.Lock()


def discover_models(
    base_url: str,
    api_key: Optional[str] = None,
    *,
    refresh: bool = False,
    http: Optional[httpx.Client] = None,
    timeout: float = DISCOVERY_TIMEOUT,
) -> List[Record]:
    """The chat models served at ``base_url``, in the server's order, in the
    ModelRecommender ``available_models`` format with ``metadata.source``
    ``"discovered"`` (and ``loaded``, ``quantization``, ``parameter_count`` where
    the server reports them).

    Results are reused for :data:`CACHE_SECONDS` per base URL and key (failures for
    :data:`FAILURE_CACHE_SECONDS`) unless ``refresh``.

    Args:
        base_url: The OpenAI-compatible API's base URL (e.g. ``http://localhost:1234/v1``)
        api_key: Sent as ``Authorization: Bearer`` (None: no header)
        refresh: Ask the server even if a result is cached
        http: The HTTP client to use (tests); None: one of its own
        timeout: Seconds to wait for each request

    Raises:
        ModelDiscoveryError: ``/models`` could not be read
    """
    models = copy.deepcopy(_discover_cached(base_url, api_key, refresh, http, timeout))
    for model in models:
        model.pop(_REPORTED_MAX_TOKENS, None)
    return models


def reported_max_tokens(base_url: str, api_key: Optional[str], model_id: str) -> Optional[int]:
    """The output limit the server at ``base_url`` reports for a model (cached as in
    :func:`discover_models`); None if it reports none or can't be asked."""
    try:
        models = _discover_cached(base_url, api_key)
    except ModelDiscoveryError as e:
        logger.debug("Output limit of %s unknown: %s", model_id, e)
        return None
    return next((m.get(_REPORTED_MAX_TOKENS) for m in models if m["model_id"] == model_id), None)


def _discover_cached(
    base_url: str,
    api_key: Optional[str],
    refresh: bool = False,
    http: Optional[httpx.Client] = None,
    timeout: float = DISCOVERY_TIMEOUT,
) -> List[Record]:
    """The cached records themselves (see :func:`discover_models`): not to be changed."""
    base = base_url.rstrip("/")
    key = (base, api_key)
    with _cache_lock:
        cached = _cache.get(key)
    if cached and not refresh:
        at, models, error = cached
        if time.monotonic() - at < (CACHE_SECONDS if models is not None else FAILURE_CACHE_SECONDS):
            if models is None:
                raise ModelDiscoveryError(error)
            return models
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    client = http or httpx.Client(timeout=timeout)
    try:
        models = _discover(client, base, headers)
    except ModelDiscoveryError as e:
        with _cache_lock:
            _cache[key] = (time.monotonic(), None, str(e))
        raise
    finally:
        if http is None:
            client.close()
    with _cache_lock:
        _cache[key] = (time.monotonic(), models, "")
    return models


def merge_models(registry: List[Record], discovered: List[Record]) -> List[Record]:
    """The registry's models, then the discovered ones it lacks (by ``model_id``), at
    most :data:`MAX_RECOMMENDER_MODELS` (the rest are left out, logged at WARNING)."""
    ids = {model.get("model_id") for model in registry}
    merged = list(registry) + [m for m in discovered if m["model_id"] not in ids]
    if len(merged) > MAX_RECOMMENDER_MODELS:
        logger.warning(
            "%d models available; the model recommender takes the first %d",
            len(merged),
            MAX_RECOMMENDER_MODELS,
        )
    return merged[:MAX_RECOMMENDER_MODELS]


def _discover(http: httpx.Client, base: str, headers: Dict[str, str]) -> List[Record]:
    try:
        response = http.get(f"{base}/models", headers=headers)
        response.raise_for_status()
        entries = response.json().get("data")
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        raise ModelDiscoveryError(f"Could not list the models at {base}/models: {e}") from e
    if not isinstance(entries, list):
        raise ModelDiscoveryError(f"{base}/models answered without a 'data' list")
    details: Dict[str, Record] = {}
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("id"), str):
            details[entry["id"]] = _openai_fields(entry)
    root = base[: -len("/v1")] if base.endswith("/v1") else base
    enrichers: List[Callable[[httpx.Client, str, Dict[str, str], List[str]], Dict[str, Record]]]
    enrichers = [_lmstudio, _ollama]
    for enrich in enrichers:
        try:
            found = enrich(http, root, headers, list(details))
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError) as e:
            logger.debug("Model details from %s (%s) unavailable: %s", root, enrich.__name__, e)
            continue
        for model_id, fields in found.items():
            if model_id in details:
                for name, value in fields.items():
                    if value is not None:
                        details[model_id].setdefault(name, value)
    return [
        _record(model_id, fields)
        for model_id, fields in details.items()
        if fields.get("chat", not _NOT_CHAT.search(model_id))
    ]


def _int(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _dict(value: Any) -> Record:
    return value if isinstance(value, dict) else {}


def _set(fields: Record, **values: Any) -> Record:
    """``fields`` with the values that are not None."""
    fields.update({name: value for name, value in values.items() if value is not None})
    return fields


def _openai_fields(entry: Record) -> Record:
    """vLLM's and OpenRouter's extra fields of a ``/models`` entry."""
    top = _dict(entry.get("top_provider"))
    architecture = _dict(entry.get("architecture"))
    parameters = entry.get("supported_parameters")
    inputs = architecture.get("input_modalities")
    outputs = architecture.get("output_modalities")
    return _set(
        {},
        context_window=_int(entry.get("max_model_len")) or _int(entry.get("context_length")),
        max_tokens_limit=_int(top.get("max_completion_tokens")),
        tools=("tools" in parameters) if isinstance(parameters, list) else None,
        vision=("image" in inputs) if isinstance(inputs, list) else None,
        chat=("text" in outputs) if isinstance(outputs, list) else None,
    )


def _get_json(http: httpx.Client, url: str, headers: Dict[str, str]) -> Any:
    response = http.get(url, headers=headers)
    response.raise_for_status()
    return response.json()


def _lmstudio(
    http: httpx.Client, root: str, headers: Dict[str, str], ids: List[str]
) -> Dict[str, Record]:
    """LM Studio's REST API: ``/api/v1/models`` (0.4+), else ``/api/v0/models``."""
    try:
        body = _get_json(http, f"{root}/api/v1/models", headers)
        entries = body.get("models", body.get("data"))
    except (httpx.HTTPError, ValueError, AttributeError):
        entries = None
    if not isinstance(entries, list):
        entries = _get_json(http, f"{root}/api/v0/models", headers).get("data")
    found: Dict[str, Record] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        model_id = entry.get("key", entry.get("id"))
        if not isinstance(model_id, str):
            continue
        kind = entry.get("type")
        capabilities = entry.get("capabilities")
        quantization = entry.get("quantization")
        if isinstance(quantization, dict):
            quantization = quantization.get("name")
        instances = entry.get("loaded_instances")
        if "state" in entry:  # v0
            loaded: Optional[bool] = entry["state"] == "loaded"
        else:
            loaded = bool(instances) if isinstance(instances, list) else None
        if isinstance(capabilities, dict):  # v1
            tools, vision = capabilities.get("trained_for_tool_use"), capabilities.get("vision")
        elif isinstance(capabilities, list):  # v0
            tools, vision = "tool_use" in capabilities, None
        else:
            tools = vision = None
        found[model_id] = _set(
            {},
            chat=kind in ("llm", "vlm") if isinstance(kind, str) else None,
            vision=True if kind == "vlm" else vision if isinstance(vision, bool) else None,
            tools=tools if isinstance(tools, bool) else None,
            context_window=_int(entry.get("max_context_length")),
            loaded=loaded,
            quantization=quantization if isinstance(quantization, str) else None,
            parameter_count=entry.get("params_string")
            if isinstance(entry.get("params_string"), str)
            else None,
            provider=entry.get("publisher") if isinstance(entry.get("publisher"), str) else None,
        )
    return found


def _ollama(
    http: httpx.Client, root: str, headers: Dict[str, str], ids: List[str]
) -> Dict[str, Record]:
    """Ollama's API: ``/api/tags``, ``/api/ps`` and ``/api/show`` per listed model."""
    tags = _get_json(http, f"{root}/api/tags", headers).get("models")
    if not isinstance(tags, list):
        return {}
    try:
        running = _get_json(http, f"{root}/api/ps", headers).get("models") or []
        loaded = {m.get("name") for m in running if isinstance(m, dict)}
    except (httpx.HTTPError, ValueError, AttributeError):
        loaded = None
    found: Dict[str, Record] = {}
    for tag in tags:
        name = tag.get("name") if isinstance(tag, dict) else None
        if not isinstance(name, str) or name not in ids:
            continue
        info = _dict(tag.get("details"))
        found[name] = _set(
            {},
            loaded=None if loaded is None else name in loaded,
            parameter_count=info.get("parameter_size"),
            quantization=info.get("quantization_level"),
        )
    for name in list(found)[:MAX_DETAIL_REQUESTS]:
        try:
            response = http.post(f"{root}/api/show", json={"model": name}, headers=headers)
            response.raise_for_status()
            shown = response.json()
        except (httpx.HTTPError, ValueError):
            continue
        capabilities = shown.get("capabilities") if isinstance(shown, dict) else None
        model_info = shown.get("model_info") if isinstance(shown, dict) else None
        context = None
        if isinstance(model_info, dict):
            context = next(
                (_int(v) for k, v in model_info.items() if k.endswith(".context_length")), None
            )
        if isinstance(capabilities, list):
            _set(
                found[name],
                chat="completion" in capabilities,
                tools="tools" in capabilities,
                vision="vision" in capabilities,
            )
        _set(found[name], context_window=context)
    return found


def _record(model_id: str, fields: Record) -> Record:
    """A discovered model in the ModelRecommender format: what the server said, the rest assumed."""
    record = assumed_model(model_id)
    if fields.get("provider"):
        record["provider"] = fields["provider"]
    if fields.get("tools"):
        record["capabilities"].append("function_calling")
    if fields.get("vision"):
        record["capabilities"].append("vision_understanding")
    record["context_window"] = fields.get("context_window", ASSUMED_CONTEXT_WINDOW)
    record["max_tokens_limit"] = fields.get(
        "max_tokens_limit", min(ASSUMED_MAX_TOKENS, record["context_window"])
    )
    record["metadata"] = _set(
        {"source": "discovered"},
        loaded=fields.get("loaded"),
        quantization=fields.get("quantization"),
        parameter_count=fields.get("parameter_count"),
    )
    return _set(record, **{_REPORTED_MAX_TOKENS: fields.get("max_tokens_limit")})

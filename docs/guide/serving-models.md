# Serving LLMs with vLLM and SGlang

The framework integrates with LLM serving engines through OpenAI-compatible APIs. Here's how to set up your models:

## vLLM Deployment

```bash
# Install vLLM
uv pip install vllm

# Serve Llama 3.1 70B with tensor parallelism
python -m vllm.entrypoints.openai.api_server \
    --model meta-llama/Meta-Llama-3.1-70B-Instruct \
    --tensor-parallel-size 8 \
    --gpu-memory-utilization 0.95 \
    --max-model-len 128000 \
    --max-num-seqs 512 \
    --port 8000

# Serve quantized Qwen 2.5 72B (reduced memory footprint)
python -m vllm.entrypoints.openai.api_server \
    --model Qwen/Qwen2.5-72B-Instruct \
    --quantization awq \
    --tensor-parallel-size 4 \
    --gpu-memory-utilization 0.9 \
    --max-model-len 32768 \
    --port 8001
```

## SGlang Deployment

```bash
# Install SGlang
uv pip install "sglang[all]"

# Serve with SGlang runtime
python -m sglang.launch_server \
    --model-path meta-llama/Meta-Llama-3.1-70B-Instruct \
    --tp 8 \
    --port 8000

# With quantization
python -m sglang.launch_server \
    --model-path Qwen/Qwen2.5-72B-Instruct \
    --quantization awq \
    --tp 4 \
    --port 8001
```

## LM Studio

1. Start LM Studio and load a model
2. Enable API server (default: http://localhost:1234)
3. Configure OpenAI-compatible client:

```python
from openai import OpenAI

llm_client = OpenAI(
    base_url="http://localhost:1234/v1",
    api_key="not-needed"
)

# Test connection
response = llm_client.chat.completions.create(
    model="local-model",
    messages=[{"role": "user", "content": "Hello"}]
)
print(response.choices[0].message.content)
```

Name the loaded model and limit the response length through `llm_parameters`, for example for a 20k context window:

```python
from agent_framework.core import PrebuiltAgentComponent

component = PrebuiltAgentComponent(
    "task_decomposer",
    llm_client,
    llm_parameters={
        "model": "local-model",   # the model identifier shown by LM Studio
        "temperature": 0.7,       # Balanced creativity
        "max_tokens": 4096,       # Limit response length
    },
)
```

## Connecting to Served Models

```python
from openai import OpenAI

# Connect to vLLM or SGlang endpoint
llm_client = OpenAI(
    base_url="http://gpu-cluster-1:8000/v1",
    api_key="not-needed"
)

# Test the connection
response = llm_client.chat.completions.create(
    model="meta-llama/Meta-Llama-3.1-70B-Instruct",
    messages=[{"role": "user", "content": "Hello!"}],
    max_tokens=100
)
print(response.choices[0].message.content)
```

The engine sends every task node to this client unless the node's model is served elsewhere. With a [model registry](model-registry.md), a node whose model's entry has a `deployment_config.endpoint_url` (with `api_type` `"openai"` or none) goes to that URL instead, through a client derived from `llm_client` with `llm_client.with_options(base_url=...)` (same API key, timeout and retry settings). These clients are created on first use and reused for the rest of the run, one per URL. Deriving needs `llm_client` to be an `openai.OpenAI`; with any other client, nodes stay on `llm_client` (logged at INFO). To choose a model's client yourself, pass `model_endpoints`, which takes precedence over the registry:

```python
engine = WorkflowEngine(
    llm_client=llm_client,  # every other model
    model_registry_path="./data/model_registry.db",
    model_endpoints={
        "Qwen/Qwen2.5-72B-Instruct": OpenAI(base_url="http://gpu-node-1:8000/v1", api_key="not-needed"),
    },
)
```

The endpoint's host (`host:port`, without credentials or path) is recorded as `endpoint_host` in each task node's result metadata and status-logger node document.

## Discovering the served models

The models a server at a base URL serves are discovered with `discover_models(base_url, api_key)` in `agent_framework.core.model_discovery`. It lists them with `GET {base_url}/models`, which every OpenAI-compatible server answers, and adds what the server says about each model where it says it:

| Server | Asked | Details |
|---|---|---|
| vLLM | the `/models` entries | context window (`max_model_len`) |
| OpenRouter | the `/models` entries | context window (`context_length`), output limit (`top_provider.max_completion_tokens`), tools (`supported_parameters`), vision and text output (`architecture`) |
| LM Studio | `{root}/api/v1/models` (0.4 and later), else `{root}/api/v0/models` | type (LLM, vision LLM, embeddings), context window, tool use, vision, loaded, quantization, parameter count, publisher |
| Ollama | `{root}/api/tags`, `{root}/api/ps`, `POST {root}/api/show` per model | capabilities (completion, tools, vision, embedding), context window, parameter size, quantization, loaded |

`{root}` is the base URL without a trailing `/v1`. Every source but `/models` is optional: one that answers 404, fails or answers in another shape adds nothing. Each detail comes from the first source that has it; what no source gives is assumed: the capabilities `reasoning`, `json_output` and `instruction_following` (tool calling and vision only when the server reports them), a 128,000-token context window and an 8,000-token output limit (at most the context window). Models the server reports as not for chat (embeddings, image output) are left out, as are, on servers that report no type, ids naming embedding, speech, image or moderation models. The models are returned in the server's order, in the model recommender's `available_models` format with `metadata.source` `"discovered"` and, where reported, `loaded`, `quantization` and `parameter_count`; the `model_id` is the id the server accepts in requests. A result is reused for 5 minutes per base URL and key (a failure, which raises `ModelDiscoveryError`, for 30 seconds) unless `refresh=True`.

They are used by [`engine.build()`](building-workflows.md#using-the-workflow-builder), which offers the model recommender the model registry's models followed by the discovered ones, and by the [Studio](studio.md), which offers them on the Settings and Create pages.

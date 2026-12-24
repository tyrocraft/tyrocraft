# Model Registry

The model registry stores metadata about available models, enabling intelligent model selection based on task requirements. An entry's `deployment_config.endpoint_url` is where the engine sends the nodes that use the model (see [Connecting to Served Models](serving-models.md#connecting-to-served-models)).

## Model Cards

Create markdown files describing model capabilities. Store in `examples/model_registry/model_cards/`:

```markdown
# Llama 3.1 70B Instruct

## Model Details

**Model Name:** Llama 3.1 70B Instruct
**Model Architecture:** Llama 3.1
**Model Size:** 70B parameters
**License:** Llama 3.1 Community License
**Developer:** Meta

## Capabilities

### Advanced Reasoning
- Multi-step reasoning and planning
- Complex problem-solving
- Chain-of-thought reasoning

### Code Generation
- Proficient in 20+ programming languages
- Code review and debugging
- Test generation

## Benchmarks

- **MMLU:** 86.0%
- **HumanEval:** 72.9%
- **GSM8K:** 91.2%

## Limitations

- Knowledge cutoff: December 2023
- Requires significant computational resources
```

## Deployment Configurations

Create JSON files with serving parameters. Store in `examples/model_registry/deployment_configs/`:

**`llama-3.1-70b-instruct.json`** (vLLM, FP16, 8-GPU):

```json
{
  "huggingface_id": "meta-llama/Meta-Llama-3.1-70B-Instruct",
  "engine": "vllm",
  "quantization": "FP16",
  "tensor_parallel_size": 8,
  "gpu_memory_utilization": 0.95,
  "max_model_len": 128000,
  "max_num_seqs": 512,
  "memory_requirement_gb": 160,
  "max_concurrent_requests": 256,
  "max_batch_size": 128,
  "avg_tokens_per_second": 120,
  "time_to_first_token_ms": 80,
  "endpoint_url": "http://gpu-cluster-1:8000/v1",
  "api_format": "openai"
}
```

**`qwen-2.5-72b-instruct-q4.json`** (vLLM, Quantized, 4-GPU):

```json
{
  "huggingface_id": "Qwen/Qwen2.5-72B-Instruct",
  "engine": "vllm",
  "quantization": "Q4_K_M",
  "tensor_parallel_size": 4,
  "gpu_memory_utilization": 0.9,
  "max_model_len": 32768,
  "max_num_seqs": 256,
  "memory_requirement_gb": 48,
  "max_concurrent_requests": 128,
  "max_batch_size": 64,
  "avg_tokens_per_second": 85,
  "time_to_first_token_ms": 120,
  "endpoint_url": "http://gpu-node-1:8000/v1",
  "api_format": "openai"
}
```

## Populating the Registry

Use the population script to process model cards and deployment configs. It curates each model with an LLM through the `openai` client: `--model` names the curating model (default: `OPENAI_MODEL`; without either the script exits with an error) and `--base-url` points it at a local OpenAI-compatible server (default: `OPENAI_BASE_URL`, else the OpenAI API):

```bash
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --model gpt-4o-mini \
    --api-key $OPENAI_API_KEY

# Local OpenAI-compatible server (vLLM, SGLang, ...)
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --base-url http://localhost:8000/v1 \
    --model Qwen/Qwen2.5-7B-Instruct \
    --api-key not-needed

# Dry run to preview without writing
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --model gpt-4o-mini \
    --dry-run
```

`--dry-run` curates without writing to the registry; `--verbose` enables debug logging. The registry database (`--registry-db`) is created if missing. Model cards are `{model_id}.md` in `model_cards/` and deployment configs `{model_id}.json` in `deployment_configs/`: the `model_id` must match between the two (see [`examples/model_registry/`](../../examples/model_registry/README.md)). Curated entries whose `review_flags.needs_review` is set should be checked before they are added.

**Programmatic population:**

```python
import json
from pathlib import Path
from openai import OpenAI
from agent_framework.core import ModelRegistry
from agent_framework.components import ModelMetadataCurator

# Initialize components
llm_client = OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")
curator = ModelMetadataCurator(llm_client=llm_client, llm_parameters={"model": "my-served-model"})
registry = ModelRegistry(db_path="./data/model_registry.db")

# Load model card and deployment config
model_card = Path("./examples/model_registry/model_cards/llama-3.1-70b-instruct.md").read_text()
deployment_config = json.loads(
    Path("./examples/model_registry/deployment_configs/llama-3.1-70b-instruct.json").read_text()
)

# Curate metadata using LLM
curated = curator.execute({
    "model_id": "llama-3.1-70b-instruct",
    "raw_model_card": model_card,
    "deployment_config": deployment_config,
    "huggingface_id": deployment_config["huggingface_id"]
})

# Add deployment endpoint info
curated["deployment_config"] = {
    "endpoint_url": deployment_config["endpoint_url"],
    "api_type": deployment_config["api_format"],
    "health_check": True
}

# Store in registry
registry.add_model(curated)
print(f"Added model: {curated['model_id']}")
```

## Querying the registry

`ModelRegistry` (on a `NoSQLEngine`, opened with `open_store()`; also a context manager) stores the curated entries and ranks them against a node's `model_requirements`.

```python
from agent_framework.core import ModelRegistry

# Initialize registry
registry = ModelRegistry(db_path="./data/model_registry.db")

# Add model (from ModelMetadataCurator output)
registry.add_model(curated_model_metadata)

# Query models based on requirements
requirements = {
    "required_capabilities": ["reasoning", "json_output"],
    "optional_capabilities": ["code_generation"],
    "reasoning_depth": "advanced",
    "min_context_window": 32000,
    "domain_tags": ["code", "reasoning"]
}

# Get top 5 matching models
top_models = registry.query_models(requirements, top_n=5)

# Returns models in ModelRecommender input format
for model in top_models:
    print(f"{model['model_id']}: {model['_match_score']:.2f}")
    print(f"  Capabilities: {model['capabilities']}")
    print(f"  Context: {model['context_window']} tokens")
```

**Methods**:
- `add_model(metadata)`: Add single model to registry
- `add_models(models)`: Add multiple models at once
- `get_model(model_id)`: Retrieve model by ID
- `update_model(model_id, data)`: Update model metadata
- `delete_model(model_id)`: Remove model from registry
- `list_all_models()`: Get all models
- `list_models_for_recommender()`: Every model in the `ModelRecommender` format (what `build()` offers the model recommender)
- `count_models()`: Count total models
- `query_models(requirements, top_n, min_score)`: Intelligent model search
- `clear_registry()`: Remove all models

`query_models(requirements, top_n, min_score)` scores each model from 0 to 1:

| Part | Weight | Scoring |
|---|---|---|
| Required capabilities | 40% | Mean score of the required capabilities; a model with one below `CAPABILITY_THRESHOLD_REQUIRED` (0.6) is rejected (score 0). Full weight when none are required |
| Optional capabilities | 15% | Mean score of the optional capabilities at or above `CAPABILITY_THRESHOLD_OPTIONAL` (0.5); half weight when none are given |
| Reasoning depth | 20% | The model's `reasoning` score against the level required (`basic` 0.4, `intermediate` 0.6, `advanced` 0.75, `expert` 0.9): full weight when it meets it, else at most 10% in proportion |
| Context window | 15% | A model below `min_context_window` is rejected; one that meets it (or no minimum) gets the full weight |
| Domain tags | 10% | Share of the requested tags the model has; half weight when none are given |

**Capability scores.** `capability_scores` counts first. The curator records no score for `function_calling`, `tool_use` and `streaming`: without one, `performance_characteristics.supports_function_calling` (for the first two) and `supports_streaming` count, `true` as 1.0 and `false` as 0.0. A capability that is `null` or missing is unknown and counts as not supported; when it is required, the log warns with the model's ID, so you know which entry to complete.

**Requirements:**
```python
requirements = {
    # Required fields
    "required_capabilities": ["reasoning", "json_output"],  # Must meet threshold

    # Optional fields
    "optional_capabilities": ["code_generation"],           # Bonus if met
    "reasoning_depth": "advanced",                          # basic|intermediate|advanced|expert
    "min_context_window": 32000,                            # Minimum context size
    "structured_output": "json_schema",                     # json_schema|json_mode|none
    "domain_tags": ["code", "reasoning"]                    # Domain expertise
}
```

**Result.** Models are returned in the `ModelRecommender` input format (`available_models`):

Models are returned in `ModelRecommender` input format (available_models):
```python
{
    "model_id": "qwen/qwen-2.5-72b",
    "model_name": "qwen/qwen-2.5-72b",
    "provider": "qwen",                              # Extracted from model_id
    "capabilities": ["reasoning", "code_generation"], # Filtered by threshold
    "context_window": 32768,
    "max_tokens_limit": 4096,
    "structured_output_support": {
        "json_schema": True,                         # json_output >= 0.8
        "json_mode": True                            # json_output >= 0.6
    },
    "temperature_range": {
        "recommended_min": 0.0,                      # From default_parameters.temperature: a number is the default,
        "recommended_max": 1.0,                      # an object has deterministic (min), creative (max), balanced
        "default": 0.7
    },
    "performance_characteristics": {
        "inference_speed": "fast",
        "reasoning_quality": "excellent",
        "schema_adherence": "excellent"
    },
    "deployment_config": {                           # If available
        "endpoint_url": "http://...",
        "api_type": "openai",
        "health_check": True
    },
    "metadata": {
        "release_date": "2024-01-15T10:00:00Z",
        "parameter_count": "72B",
        "specializations": ["code", "reasoning"]     # domain_tags
    },
    "_match_score": 0.87                             # Internal ranking score
}
```

**With the model recommender.** In a built workflow this happens for you; by hand:

```python
from agent_framework.core import ModelRegistry
from agent_framework.components import ModelRecommender

# Initialize components
registry = ModelRegistry(db_path="./data/model_registry.db")

# Requirements, normally the `orchestration` block of a prompt builder's output
orchestration_requirements = {
    "model_requirements": {
        "required_capabilities": ["reasoning", "json_output"],
        "reasoning_depth": "advanced",
        "min_context_window": 16000
    },
    "execution_config": {"temperature": 0.3, "max_tokens": 2000},
    "metadata": {"prompt_version": "1.0.0", "method": "RICE", "estimated_tokens": 1500}
}

# Query registry for matching models
available_models = registry.query_models(
    orchestration_requirements["model_requirements"],
    top_n=5
)

# Use ModelRecommender to select optimal model (it may only choose from available_models)
recommender = ModelRecommender(llm_client, llm_parameters={"model": "my-served-model"})
recommendation = recommender.execute({
    "subtask_id": "task_1",
    "orchestration_requirements": orchestration_requirements,
    "available_models": available_models
})

print(f"Selected: {recommendation['recommendation']['selected_model']['model_id']}")
print(f"Temperature: {recommendation['recommendation']['execution_parameters']['temperature']}")
```

Use a small `top_n` (e.g. 3) when a model recommender chooses, a larger one for people; raise `min_score` for stricter matching.

# Model Registry Example Data

This directory contains example model cards and deployment configurations for testing the model registry population script.

## Directory Structure

```
examples/model_registry/
├── model_cards/              # Model card markdown files
│   ├── qwen-2.5-72b-instruct-q4.md
│   └── llama-3.1-70b-instruct.md
├── deployment_configs/       # Deployment configuration JSON files
│   ├── qwen-2.5-72b-instruct-q4.json
│   └── llama-3.1-70b-instruct.json
└── README.md
```

## Usage

To populate the model registry with these example models (`--model` defaults to `OPENAI_MODEL`; add `--base-url http://localhost:8000/v1` for a local OpenAI-compatible server):

```bash
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --model MODEL_ID \
    --api-key YOUR_API_KEY
```

### Dry Run

To test without actually writing to the database:

```bash
python agent_framework/scripts/populate_model_registry.py \
    --model-cards-dir ./examples/model_registry/model_cards \
    --deployment-configs-dir ./examples/model_registry/deployment_configs \
    --registry-db ./data/model_registry.db \
    --llm-client openai \
    --model MODEL_ID \
    --api-key YOUR_API_KEY \
    --dry-run
```

## File Naming Convention

- **Model Cards:** `{model_id}.md`
- **Deployment Configs:** `{model_id}.json`

The `model_id` must match between the model card and deployment config files.

## Model Card Format

Model cards should be in Markdown format and include:
- Model description and overview
- Capabilities and features
- Benchmark scores
- Limitations and considerations
- License information

See the example files for reference.

## Deployment Config Format

Deployment configs should be JSON files with the following structure:

```json
{
  "huggingface_id": "organization/model-name",
  "engine": "vllm|sglang|lmstudio|tgi|other",
  "quantization": "Q4_K_M|Q8_0|FP16|INT8|AWQ|GPTQ",
  "tensor_parallel_size": 4,
  "gpu_memory_utilization": 0.9,
  "max_model_len": 32768,
  "max_num_seqs": 256,
  "memory_requirement_gb": 48,
  "max_concurrent_requests": 128,
  "max_batch_size": 64,
  "avg_tokens_per_second": 85,
  "time_to_first_token_ms": 120,
  "endpoint_url": "http://hostname:port/v1",
  "api_format": "openai|anthropic|custom"
}
```

## Adding Your Own Models

1. Create a model card markdown file in `model_cards/`
2. Create a corresponding deployment config JSON file in `deployment_configs/`
3. Ensure both files use the same `model_id` as the filename (without extension)
4. Run the population script

## Notes

- The model cards are processed by the ModelMetadataCurator component, which uses an LLM to extract structured metadata
- Missing or incomplete information will be handled gracefully with lower confidence scores
- The curator will flag models that need human review
- The engine sends the nodes that use a model to its `endpoint_url` (stored as the entry's `deployment_config.endpoint_url`) when `api_format` is `openai`; see "Connecting to Served Models" in the main README

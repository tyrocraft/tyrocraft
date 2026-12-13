"""A stand-in for an OpenAI-compatible LLM server, so the examples run without one.

``WorkflowEngine`` accepts any client with ``chat.completions.create``; the stand-in is a
``Mock(spec=OpenAI)`` whose ``chat.completions.create`` replays scripted replies.
A reply is either a message (``tool_call(...)`` or ``answer(...)``) or a function
that receives the request and returns one, to react to what the "model" was sent.

``schema_llm()`` needs no script: it answers every request with the smallest
value that satisfies the output schema sent with it. That runs any workflow whose
nodes don't call tools, to see the control flow without a model.
``full_instance()`` fills every property of a schema instead, for stand-ins that
patch a few fields of an otherwise valid answer.

To use a real model instead, replace ``scripted_llm(...)`` with
``OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")``.
"""

import json
import re
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Union
from unittest.mock import Mock

from openai import OpenAI

Request = Dict[str, Any]
Reply = Union[SimpleNamespace, Callable[[Request], SimpleNamespace]]


def tool_call(function: str, **arguments: Any) -> SimpleNamespace:
    """An assistant message calling one tool (``<server>__<tool>``)."""
    call = SimpleNamespace(
        id=f"call_{function}",
        function=SimpleNamespace(name=function, arguments=json.dumps(arguments)),
    )
    return SimpleNamespace(content=None, tool_calls=[call])


def answer(output: Dict[str, Any]) -> SimpleNamespace:
    """An assistant message with the final JSON answer."""
    return SimpleNamespace(content=json.dumps(output), tool_calls=None)


def completion(message: SimpleNamespace) -> SimpleNamespace:
    """A chat completion response carrying ``message``."""
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=SimpleNamespace(total_tokens=0)
    )


def request_input(request: Request) -> Dict[str, Any]:
    """The node input in a request (the JSON block after "## Input Data")."""
    match = re.search(
        r"## Input Data\s*```json\n(.*?)\n```", request["messages"][0]["content"], re.S
    )
    if match is None:
        raise ValueError("No input data block in the request")
    return json.loads(match.group(1))  # type: ignore[no-any-return]


def tool_results(request: Request) -> List[str]:
    """The tool results sent since the model's last message."""
    results: List[str] = []
    for message in reversed(request["messages"]):
        if message["role"] != "tool":
            break
        results.insert(0, message["content"])
    return results


def scripted_llm(*replies: Reply, verbose: bool = True) -> OpenAI:
    """An OpenAI client stand-in answering each request with the next reply."""
    pending = list(replies)

    def create(**request: Any) -> SimpleNamespace:
        if not pending:
            raise RuntimeError("The scripted LLM has no reply left")
        reply = pending.pop(0)
        message = reply(request) if callable(reply) else reply
        if verbose:
            for result in tool_results(request):
                print(f"  tool   -> {_short(result)}")
            if message.tool_calls:
                for call in message.tool_calls:
                    print(f"  model  -> calls {call.function.name}({call.function.arguments})")
            else:
                print(f"  model  -> answers {_short(message.content)}")
        return completion(message)

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client  # type: ignore[no-any-return]


def _short(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def schema_llm() -> OpenAI:
    """An OpenAI client stand-in answering with a minimal instance of the output schema.

    Task nodes send their output schema as ``response_format``; requests without
    one (a node in its tool-calling loop) are not supported.
    """

    def create(**request: Any) -> SimpleNamespace:
        response_format = request.get("response_format") or {}
        schema = response_format.get("json_schema", {}).get("schema")
        if schema is None:
            raise RuntimeError("schema_llm needs an output schema (response_format) in the request")
        return completion(answer(minimal_instance(schema, schema)))

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client  # type: ignore[no-any-return]


def minimal_instance(schema: Any, root: Dict[str, Any]) -> Any:
    """The smallest value satisfying the JSON Schema keywords the bundled workflows use."""
    if not isinstance(schema, dict):
        return None
    if "$ref" in schema and schema["$ref"].startswith("#/"):
        target: Any = root
        for part in schema["$ref"][2:].split("/"):
            target = target[part]
        return minimal_instance(target, root)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "allOf" in schema:
        merged: Dict[str, Any] = {}
        for part in schema["allOf"]:
            value = minimal_instance(part, root)
            if isinstance(value, dict):
                merged.update(value)
        return merged
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return minimal_instance(schema[key][0], root)
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = next((t for t in schema_type if t != "null"), "null")
    if schema_type == "object" or (schema_type is None and "properties" in schema):
        properties = schema.get("properties", {})
        return {
            name: minimal_instance(properties.get(name, {}), root)
            for name in schema.get("required", [])
        }
    if schema_type == "array":
        item = schema.get("items", {})
        return [minimal_instance(item, root) for _ in range(schema.get("minItems", 0))]
    if schema_type == "string":
        return "x" * max(schema.get("minLength", 1), 1)
    if schema_type in ("integer", "number"):
        return schema.get("minimum", 0)
    if schema_type == "boolean":
        return False
    return None


#: Values tried for string patterns (versions, ids, timestamps, dotted paths)
_PATTERN_CANDIDATES = ["1.0.0", "subtask_1", "2026-01-01T00:00:00Z", "module.function", "x"]


def full_instance(schema: Any) -> Any:
    """A value with every property of a (resolved) schema, honouring common keywords."""
    if not isinstance(schema, dict):
        return None
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return full_instance(schema[key][0])
    if "allOf" in schema:
        merged: Dict[str, Any] = {}
        for part in schema["allOf"]:
            value = full_instance(part)
            if isinstance(value, dict):
                merged.update(value)
        return merged
    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        schema_type = schema_type[0]
    if schema_type == "object" or (schema_type is None and "properties" in schema):
        value = {name: full_instance(sub) for name, sub in schema.get("properties", {}).items()}
        if len(value) < schema.get("minProperties", 0):
            extra = schema.get("additionalProperties")
            value["field_1"] = full_instance(extra) if isinstance(extra, dict) else "x"
        return value
    if schema_type == "array":
        count = max(schema.get("minItems", 0), 1)
        return [full_instance(schema.get("items", {})) for _ in range(count)]
    if schema_type == "string":
        min_length = schema.get("minLength", 1)
        for candidate in _PATTERN_CANDIDATES if "pattern" in schema else []:
            if re.search(schema["pattern"], candidate) and len(candidate) >= min_length:
                return candidate
        return "x" * max(min_length, 1)
    if schema_type in ("integer", "number"):
        return schema.get("minimum", 0)
    if schema_type == "boolean":
        return False
    return None

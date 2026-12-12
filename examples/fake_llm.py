"""A stand-in for an OpenAI-compatible LLM server, so the examples run without one.

``WorkflowEngine`` only accepts an ``openai.OpenAI`` client, so the stand-in is a
``Mock(spec=OpenAI)`` whose ``chat.completions.create`` replays scripted replies.
A reply is either a message (``tool_call(...)`` or ``answer(...)``) or a function
that receives the request and returns one, to react to what the "model" was sent.

To use a real model instead, replace ``scripted_llm(...)`` with
``OpenAI(base_url="http://localhost:8000/v1", api_key="not-needed")``.
"""

import json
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
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message)],
            usage=SimpleNamespace(total_tokens=0),
        )

    client = Mock(spec=OpenAI)
    client.chat.completions.create.side_effect = create
    return client  # type: ignore[no-any-return]


def _short(text: str, limit: int = 100) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."

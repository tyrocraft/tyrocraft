"""The async LLM port and the synchronous wrapper around it.

``AsyncChatCompletionsClient`` is the port: anything with an awaitable
``chat.completions.create`` in the OpenAI SDK's shape (``openai.AsyncOpenAI``,
``openai.AsyncAzureOpenAI``, wrappers and test doubles). The engine's node logic
is synchronous, so an async client is used through :class:`SyncLLMClient`, a
``ChatCompletionsClient`` that runs every request on one shared event loop in a
background thread: the requests of all nodes (and runs) of the process are in
flight together on that one thread and share the async client's connection pool.
"""

import asyncio
import inspect
import threading
from types import SimpleNamespace
from typing import Any, Coroutine, Optional, Protocol, TypeVar

T = TypeVar("T")


class AsyncChatCompletionsClient(Protocol):
    """An LLM client whose ``chat.completions.create`` is a coroutine function.

    ``openai.AsyncOpenAI`` qualifies; see :func:`is_async_client`.
    """

    @property
    def chat(self) -> Any: ...


def is_async_client(client: Any) -> bool:
    """Whether ``client.chat.completions.create`` is a coroutine function."""
    create = getattr(getattr(getattr(client, "chat", None), "completions", None), "create", None)
    return callable(create) and inspect.iscoroutinefunction(inspect.unwrap(create))


class _LoopThread:
    """An event loop running forever in a daemon thread, started on first use."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = threading.Lock()

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is None:
                loop = asyncio.new_event_loop()
                threading.Thread(target=loop.run_forever, name="llm-io", daemon=True).start()
                self._loop = loop
            return self._loop

    def run(self, coroutine: Coroutine[Any, Any, T]) -> T:
        """Run ``coroutine`` on the loop and block until it is done."""
        loop = self.loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            coroutine.close()
            raise RuntimeError("SyncLLMClient called from its own event loop; await the client")
        return asyncio.run_coroutine_threadsafe(coroutine, loop).result()


#: The loop every SyncLLMClient sends its requests on
LLM_LOOP = _LoopThread()


class SyncLLMClient:
    """A synchronous ``ChatCompletionsClient`` backed by an async client.

    ``chat.completions.create(**params)`` runs the async client's request on
    :data:`LLM_LOOP` and blocks the calling thread until it is answered, so many
    threads can wait while their requests run concurrently on one thread.

    Args:
        async_client: An ``AsyncChatCompletionsClient`` (e.g. ``openai.AsyncOpenAI``)

    Raises:
        TypeError: If ``async_client.chat.completions.create`` is not a coroutine function
    """

    def __init__(self, async_client: AsyncChatCompletionsClient) -> None:
        if not is_async_client(async_client):
            raise TypeError(
                f"Invalid async_client: {type(async_client).__name__}. Must provide an async "
                "chat.completions.create compatible with the OpenAI SDK (e.g. openai.AsyncOpenAI)."
            )
        self.async_client = async_client
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **params: Any) -> Any:
        return LLM_LOOP.run(self.async_client.chat.completions.create(**params))

    def with_options(self, **options: Any) -> "SyncLLMClient":
        """A copy with other options (``openai.AsyncOpenAI.with_options``)."""
        return SyncLLMClient(self.async_client.with_options(**options))  # type: ignore[attr-defined]

    def close(self) -> None:
        """Close the async client, if it can be closed."""
        close = getattr(self.async_client, "close", None)
        if callable(close) and inspect.iscoroutinefunction(inspect.unwrap(close)):
            LLM_LOOP.run(close())


def as_sync_client(client: Any) -> Any:
    """Wrap an async client in :class:`SyncLLMClient`; return any other unchanged."""
    return SyncLLMClient(client) if is_async_client(client) else client


def openai_client(base_url: Optional[str], api_key: str, **options: Any) -> SyncLLMClient:
    """The ``openai.AsyncOpenAI`` adapter: an async OpenAI client behind the sync port.

    Args:
        base_url: The API's base URL (None: the OpenAI default)
        api_key: The API key
        **options: More ``openai.AsyncOpenAI`` arguments (timeout, max_retries, ...)
    """
    from openai import AsyncOpenAI

    return SyncLLMClient(AsyncOpenAI(base_url=base_url, api_key=api_key, **options))

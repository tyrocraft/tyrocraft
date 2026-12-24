"""The async LLM port, the synchronous wrapper around it, and :func:`create_async`.

``AsyncChatCompletionsClient`` is the port: anything with an awaitable
``chat.completions.create`` in the OpenAI SDK's shape (``openai.AsyncOpenAI``,
``openai.AsyncAzureOpenAI``, wrappers and test doubles). The engine's node logic
is synchronous, so an async client is used through :class:`SyncLLMClient`, a
``ChatCompletionsClient`` that runs every request on one shared event loop in a
background thread: the requests of all nodes (and runs) of the process are in
flight together on that one thread and share the async client's connection pool.

A request waits in a :class:`RequestScope` (the run's, see :data:`request_scope`),
so cancelling the run aborts its in-flight requests.

The async engine doesn't block on requests: :func:`create_async` awaits them on
the run's loop. A ``SyncLLMClient``'s request still runs on :data:`LLM_LOOP` (the
async client's connection pool is bound to that loop), awaited from the run's
loop; cancelling the awaiting task cancels the request.
"""

import asyncio
import concurrent.futures
import inspect
import threading
from contextvars import ContextVar, copy_context
from functools import partial
from types import SimpleNamespace
from typing import Any, Callable, Coroutine, Optional, Protocol, Set, TypeVar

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


class RequestScope:
    """The in-flight requests (futures of coroutines on other loops) of one run.

    :meth:`abort` cancels them, which cancels the coroutines and so the requests
    (e.g. an HTTP request of ``openai.AsyncOpenAI``); the threads waiting for them
    in :meth:`wait`, and any that wait later, raise the abort's error instead.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._futures: Set[concurrent.futures.Future[Any]] = set()
        self._error: Optional[Callable[[], BaseException]] = None

    def abort(self, error: Callable[[], BaseException]) -> None:
        """Cancel every in-flight request; waiters raise ``error()``."""
        with self._lock:
            self._error = error
            futures = list(self._futures)
        for future in futures:
            future.cancel()

    def wait(self, future: "concurrent.futures.Future[T]", timeout: Optional[float] = None) -> T:
        """``future.result(timeout)``, unless the scope is (or gets) aborted."""
        with self._lock:
            error = self._error
            if error is None:
                self._futures.add(future)
        if error is not None:
            future.cancel()
            raise error()
        try:
            return future.result(timeout)
        except concurrent.futures.CancelledError:
            if self._error is not None:
                raise self._error() from None
            raise
        finally:
            with self._lock:
                self._futures.discard(future)


#: The scope of the run whose code is running (set by the engine for its run)
request_scope: ContextVar[Optional[RequestScope]] = ContextVar("request_scope", default=None)


def wait_for(future: "concurrent.futures.Future[T]", timeout: Optional[float] = None) -> T:
    """Wait for ``future`` in the current :data:`request_scope`, if any."""
    scope = request_scope.get()
    return future.result(timeout) if scope is None else scope.wait(future, timeout)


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
        """Run ``coroutine`` on the loop and block until it is done (see :func:`wait_for`)."""
        loop = self.loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            coroutine.close()
            raise RuntimeError("SyncLLMClient called from its own event loop; await the client")
        return wait_for(asyncio.run_coroutine_threadsafe(coroutine, loop))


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


#: The threads requests of synchronous clients wait in, started as needed. Not asyncio's
#: own: it has CPU count + 4 (at most 32), whatever ``max_parallel`` allows, and store
#: writes would wait for a free one behind the requests.
_REQUEST_THREADS = concurrent.futures.ThreadPoolExecutor(
    max_workers=256, thread_name_prefix="llm-request"
)


async def create_async(client: Any, **params: Any) -> Any:
    """Await ``client.chat.completions.create(**params)`` without blocking the loop.

    A :class:`SyncLLMClient`'s request runs on :data:`LLM_LOOP` (where its async
    client's connections live), an async client's on this loop, a synchronous
    client's in a thread (one of up to 256; not abortable: the thread runs on
    when the awaiting task is cancelled). Cancelling the awaiting task cancels the
    request of an async client.
    """
    if isinstance(client, SyncLLMClient):
        request = client.async_client.chat.completions.create(**params)
        loop = LLM_LOOP.loop
        if asyncio.get_running_loop() is loop:
            return await request
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(request, loop))
    if is_async_client(client):
        return await client.chat.completions.create(**params)
    create = partial(copy_context().run, client.chat.completions.create, **params)
    return await asyncio.get_running_loop().run_in_executor(_REQUEST_THREADS, create)


def openai_client(base_url: Optional[str], api_key: str, **options: Any) -> SyncLLMClient:
    """The ``openai.AsyncOpenAI`` adapter: an async OpenAI client behind the sync port.

    Args:
        base_url: The API's base URL (None: the OpenAI default)
        api_key: The API key
        **options: More ``openai.AsyncOpenAI`` arguments (timeout, max_retries, ...)
    """
    from openai import AsyncOpenAI

    return SyncLLMClient(AsyncOpenAI(base_url=base_url, api_key=api_key, **options))

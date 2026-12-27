"""Logic written once, run synchronously or awaited.

A step function is a generator that yields :class:`Effect` objects (the I/O it
needs: an LLM request, a tool call, a status write, ...) and receives each one's
result; its return value is the result. :func:`drive` runs the effects by
blocking, :func:`drive_async` awaits them, so the same logic serves a synchronous
API (``AgentComponent.execute``) and the async engine (``execute_async``).

An effect's error is thrown into the generator at its ``yield``, which may handle it.
"""

import asyncio
import inspect
from concurrent.futures import Executor
from contextvars import copy_context
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Generator, Optional, TypeVar

T = TypeVar("T")

#: A step function's generator: yields effects, receives their results, returns T
Steps = Generator["Effect", Any, T]


@dataclass(frozen=True)
class Effect:
    """One piece of I/O: ``run()`` blocks for it; ``arun()`` awaits it.

    Without ``arun``, the async driver runs ``run`` in a thread (``asyncio.to_thread``).
    """

    run: Callable[[], Any]
    arun: Optional[Callable[[], Awaitable[Any]]] = None


def drive(steps: "Steps[T]") -> T:
    """Run a step function's effects by blocking; return its result."""
    send: Callable[[Any], Effect] = steps.send
    value: Any = None
    while True:
        try:
            effect = send(value)
        except StopIteration as stop:
            return stop.value  # type: ignore[no-any-return]
        try:
            value, send = effect.run(), steps.send
        except BaseException as e:  # noqa: BLE001 - handed to the step function
            value, send = e, steps.throw


async def drive_async(steps: "Steps[T]") -> T:
    """Await a step function's effects (cancelling the awaiting task cancels the one
    in flight); return its result."""
    send: Callable[[Any], Effect] = steps.send
    value: Any = None
    while True:
        try:
            effect = send(value)
        except StopIteration as stop:
            return stop.value  # type: ignore[no-any-return]
        try:
            if effect.arun is not None:
                result = await effect.arun()
            else:
                result = await in_thread(effect.run)
            value, send = result, steps.send
        except BaseException as e:  # noqa: BLE001 - handed to the step function
            value, send = e, steps.throw


async def in_thread(
    function: Callable[..., T], *args: Any, executor: Optional[Executor] = None, **kwargs: Any
) -> T:
    """``asyncio.to_thread`` for code of users, optionally in the threads of ``executor``.

    A ``StopIteration`` is raised as a RuntimeError, as Python does for coroutines:
    before 3.13 a future can't take it, and the awaiting task would never go on.
    """

    def run() -> T:
        try:
            return function(*args, **kwargs)
        except StopIteration as e:
            name = getattr(function, "__qualname__", repr(function))
            raise RuntimeError(f"{name} raised StopIteration") from e

    return await asyncio.get_running_loop().run_in_executor(executor, copy_context().run, run)


async def call(function: Callable[..., Any], *args: Any) -> Any:
    """Await ``function(*args)``: a coroutine function on this loop, any other in a thread."""
    if inspect.iscoroutinefunction(inspect.unwrap(function)):
        return await function(*args)
    result = await in_thread(function, *args)
    return await result if inspect.isawaitable(result) else result

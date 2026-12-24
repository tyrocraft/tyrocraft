"""Tests for effects: step functions run synchronously or awaited."""

import asyncio
import threading
from types import SimpleNamespace
from typing import Any, Callable, List

import pytest

from agent_framework.core.effects import Effect, Steps, call, drive, drive_async
from agent_framework.core.llm_client import create_async
from agent_framework.core.nodes.task import _execute_component


def _steps(log: List[str]) -> "Steps[int]":
    first = yield Effect(lambda: 1)
    try:
        yield Effect(lambda: 1 / 0)
    except ZeroDivisionError:
        log.append("handled")
    second = yield Effect(lambda: 2, lambda: asyncio.sleep(0, 20))
    return first + second


def test_drive_and_drive_async_agree_and_hand_errors_to_the_steps() -> None:
    sync_log: List[str] = []
    async_log: List[str] = []

    assert drive(_steps(sync_log)) == 3
    assert asyncio.run(drive_async(_steps(async_log))) == 21  # arun is used when async
    assert sync_log == async_log == ["handled"]


def test_an_unhandled_error_propagates() -> None:
    def failing() -> "Steps[None]":
        yield Effect(lambda: 1 / 0)

    with pytest.raises(ZeroDivisionError):
        drive(failing())
    with pytest.raises(ZeroDivisionError):
        asyncio.run(drive_async(failing()))


def test_without_arun_the_effect_runs_in_a_thread() -> None:
    def steps() -> "Steps[int]":
        return (yield Effect(threading.get_ident))

    async def main() -> Any:
        return threading.get_ident(), await drive_async(steps())

    loop_thread, effect_thread = asyncio.run(main())
    assert loop_thread != effect_thread


def test_cancelling_the_task_cancels_the_effect_in_flight() -> None:
    cancelled = []

    async def hang() -> None:
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    def steps() -> "Steps[None]":
        yield Effect(lambda: None, hang)

    async def main() -> None:
        task = asyncio.create_task(drive_async(steps()))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    assert cancelled == [True]


def test_call_awaits_coroutine_functions_and_threads_the_rest() -> None:
    async def double(x: int) -> int:
        return 2 * x

    async def main() -> Any:
        return await call(double, 2), await call(lambda x: x + 1, 2)

    assert asyncio.run(main()) == (4, 3)


def empty(*args: Any, **kwargs: Any) -> Any:
    return next(iter([]))


def _step() -> "Steps[Any]":
    return (yield Effect(empty))


@pytest.mark.parametrize(
    "run",
    [
        lambda: call(empty),
        lambda: drive_async(_step()),
        lambda: create_async(
            SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=empty)))
        ),
        lambda: _execute_component(SimpleNamespace(execute=empty), {}),  # type: ignore[arg-type]
    ],
    ids=["function", "effect", "synchronous client", "component"],
)
def test_a_stop_iteration_in_a_thread_is_an_error(run: Callable[[], Any]) -> None:
    """#462: Python before 3.13 can't pass it to the waiting task, which then never ends."""

    async def main() -> None:
        with pytest.raises(RuntimeError, match="empty raised StopIteration"):
            await asyncio.wait_for(run(), 10)

    asyncio.run(main())

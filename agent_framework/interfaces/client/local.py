"""``LocalClient`` and ``AsyncLocalClient``: the
:class:`~agent_framework.interfaces.client.protocol.Client` and
:class:`~agent_framework.interfaces.client.protocol.AsyncClient` protocols over
the use cases in-process, on an
:class:`~agent_framework.application.context.AppContext`."""

from functools import partial
from typing import Any, TypeVar

import anyio.to_thread
from pydantic import BaseModel

from agent_framework.application.context import AppContext
from agent_framework.interfaces.client.protocol import AsyncClient, Call, Client

M = TypeVar("M", bound=BaseModel)


class LocalClient(Client):
    """Every Studio operation, run in this process on ``ctx`` (no server, no starlette).

    Args:
        ctx: The application context; :meth:`close` closes it
    """

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx

    def __enter__(self) -> "LocalClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self.ctx.close()

    def send(self, call: Call[M]) -> M:
        """The result of ``call``'s use case on the context."""
        return call.local(self.ctx)


class AsyncLocalClient(AsyncClient):
    """Every Studio operation as a coroutine: a :class:`LocalClient`'s, each run in a
    worker thread (``anyio.to_thread``), so the event loop never blocks on the store.

    Args:
        ctx: The application context; :meth:`close` closes it
    """

    def __init__(self, ctx: AppContext) -> None:
        self.ctx = ctx
        self.client = LocalClient(ctx)

    async def __aenter__(self) -> "AsyncLocalClient":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await anyio.to_thread.run_sync(self.ctx.close)

    async def send(self, call: Call[M]) -> M:
        """The result of ``call``'s use case, run in a worker thread."""
        return await anyio.to_thread.run_sync(partial(self.client.send, call))

"""``LocalClient`` and ``AsyncLocalClient``: the
:class:`~tyrocraft.interfaces.client.protocol.Client` and
:class:`~tyrocraft.interfaces.client.protocol.AsyncClient` protocols over
the use cases in-process, on an
:class:`~tyrocraft.application.context.AppContext`."""

from dataclasses import replace
from functools import partial
from typing import Any, TypeVar

import anyio.to_thread
from pydantic import BaseModel

from tyrocraft.application.context import AppContext
from tyrocraft.application.errors import Forbidden
from tyrocraft.application.groups import acting_in
from tyrocraft.application.roles import acting_as, caller
from tyrocraft.application.uses import refused
from tyrocraft.interfaces.client.protocol import AsyncClient, Call, Client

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
        self.ctx.close_server()

    def send(self, call: Call[M]) -> M:
        """The result of ``call``'s use case on the context, if the caller may use it: whoever
        runs this process may, a request that an MCP server answers needs the role. Who sent one is
        looked up again for each call: a tool may wait for a run while their role is taken, or
        the group deleted."""
        person = caller()
        if person.again is not None:
            person = replace(person.again(), again=person.again)
        try:
            person.check(call.operation, self.ctx.group)
            with acting_as(person), acting_in(self.ctx, call.operation):
                return call.local(self.ctx)
        except Forbidden:
            refused()
            raise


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
        await anyio.to_thread.run_sync(self.ctx.close_server)

    async def send(self, call: Call[M]) -> M:
        """The result of ``call``'s use case, run in a worker thread."""
        return await anyio.to_thread.run_sync(partial(self.client.send, call))

"""MCP tool support: server configuration, per-run connections and tool calls.

Workflows name tools by server and tool (``{"server": "files", "tool": "read_file"}``);
the servers themselves are configured on the engine (``WorkflowEngine(mcp_servers=...)``)
so the same workflow runs against different setups and holds no commands, URLs or
secrets.

Server configuration, as a mapping or the path of a JSON file in the common
``mcp.json`` layout (``{"mcpServers": {...}}``; a plain ``{name: entry}`` mapping
works too)::

    {
      "mcpServers": {
        "files": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/data"]},
        "search": {"url": "https://tools.example.com/mcp",
                   "headers": {"Authorization": "Bearer ${SEARCH_TOKEN}"}},
        "python": {"command": "python-sandbox-mcp", "side_effects": true}
      }
    }

- ``command`` (+ ``args``, ``env``, ``cwd``): a local server started as a subprocess (stdio)
- ``url`` (+ ``headers``): a remote server (streamable HTTP)
- ``side_effects``: ``true`` for all of the server's tools, or a list of tool names;
  calls to these tools need the engine's approval handler
- ``timeout_seconds``: per tool call (default 60)
- ``builder``: ``false`` keeps the server's tools from the workflow builder, and from
  the lists of available tools; workflows that name them can still call them

``${NAME}`` in ``command``, ``env``, ``headers`` and ``url`` values is replaced with the
environment variable (``${NAME:-default}``: or the default, if it is not set), so secrets
stay out of the file. ``${TYROCRAFT_PYTHON}`` is the Python the framework runs in,
unless the variable is set. In Python, an entry can also be an
in-process ``mcp.server.mcpserver.MCPServer``, alone or as ``{"server": obj, ...}``
with the options above.

A failing tool call goes back to the model as the tool result. Servers built with
the Python SDK only send the message of a ``ToolError``; any other exception reaches
the model as a bare ``Error executing tool <name>``, so tools should raise
``ToolError`` with a message the model can act on.

Connections are per workflow run: a server is started or connected the first time
a node of the run uses one of its tools and closed when the run ends. The MCP SDK
is asynchronous; the manager runs it on a private event loop thread behind a
synchronous API.
"""

import asyncio
import hashlib
import importlib
import json
import logging
import os
import re
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Awaitable, Dict, FrozenSet, List, Optional, Set, Tuple, Union, cast

from .effects import Effect, Steps, drive, drive_async
from .effects import call as call_maybe_async
from .llm_client import wait_for
from .workflow_exceptions import WorkflowCancelledError

logger = logging.getLogger(__name__)

#: Tool calls a node may make before it must give its final answer
DEFAULT_MAX_TOOL_CALLS = 10
#: Default timeout of one tool call
DEFAULT_TOOL_TIMEOUT_SECONDS = 60.0
#: Timeout for starting or connecting to a server and listing its tools
CONNECT_TIMEOUT_SECONDS = 60.0
#: How long a connection may take to close before it is cancelled
CLOSE_TIMEOUT_SECONDS = 10.0
#: Longer tool results are truncated before they are returned to the model
MAX_TOOL_RESULT_CHARS = 20_000

_SERVER_NAME = re.compile(r"^[A-Za-z0-9-]+(_[A-Za-z0-9-]+)*$")
_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_FUNCTION_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")
_MAX_FUNCTION_NAME = 64

#: Tool call outcomes recorded by the status logger
TOOL_SUCCEEDED = "succeeded"
TOOL_FAILED = "failed"
TOOL_DENIED = "denied"


#: ``${NAME}`` without an environment variable of that name: this Python, so that a server that
#: is a module of this environment starts wherever ``python`` points to (or doesn't exist)
_PROVIDED = {"TYROCRAFT_PYTHON": sys.executable or "python"}


class MCPConfigError(ValueError):
    """The MCP server configuration or a node's tool list is invalid."""


class ToolNotApprovedError(RuntimeError):
    """The call of a tool node was not approved."""

    rejected = True  # not retried (see workflow_exceptions.is_rejection)


class ToolConnectionError(RuntimeError):
    """An MCP server could not be reached, or its connection was lost.

    Unlike a failing tool call (returned to the model), this fails the node.
    """


#: Approves a side-effecting tool call: returns whether it may run, or
#: ``(approved, reason)``; the reason of a denial goes back to the model
@dataclass(frozen=True)
class Approval:
    """An approval handler's decision with what the call's status record keeps of it."""

    approved: bool
    reason: Optional[str] = None
    escalation_id: Optional[str] = None
    approved_by: Optional[str] = None
    #: Allowed by the engine's ``unattended_tools``: nobody was asked
    unattended: bool = False

    def record(self) -> Dict[str, Any]:
        """The fields it adds to the status record."""
        fields = {
            "escalation_id": self.escalation_id,
            "approved_by": self.approved_by if self.approved else None,
            "unattended": self.unattended or None,
        }
        return {name: value for name, value in fields.items() if value is not None}


ApprovalDecision = Union[bool, Tuple[bool, Optional[str]], Approval]
ApprovalHandler = Callable[[Dict[str, Any]], Union[ApprovalDecision, Awaitable[ApprovalDecision]]]
ToolCallListener = Callable[[Dict[str, Any]], None]


# ---------------------------------------------------------------- configuration


@dataclass(frozen=True)
class MCPServerConfig:
    """One configured MCP server."""

    name: str
    command: Optional[str] = None
    args: List[str] = field(default_factory=list)
    env: Optional[Dict[str, str]] = None
    cwd: Optional[str] = None
    url: Optional[str] = None
    headers: Dict[str, str] = field(default_factory=dict, repr=False)  # often secrets
    server: Any = None
    side_effect_tools: FrozenSet[str] = frozenset()
    #: ``side_effects`` as a flag for the whole server; None: not declared
    all_side_effects: Optional[bool] = None
    builder: bool = True
    #: Tool nodes call its tools without side effects in dry runs too
    dry_run: bool = False
    timeout_seconds: float = DEFAULT_TOOL_TIMEOUT_SECONDS
    #: Switched off in the settings (:func:`switch_off`): the server, or some of its tools
    disabled: bool = False
    disabled_tools: FrozenSet[str] = frozenset()

    def has_side_effects(self, tool: str, destructive: bool = False) -> bool:
        """Whether calls to this tool need approval: as declared here, else if the server
        itself calls the tool ``destructive``. A server's hints only add approvals."""
        if tool in self.side_effect_tools or self.all_side_effects:
            return True
        return destructive and self.all_side_effects is None

    def off(self, tool: str) -> Optional[str]:
        """Why this tool can't be used if it or the server is switched off, else None."""
        if self.disabled:
            return f"MCP server '{self.name}' is switched off in the settings"
        if tool in self.disabled_tools:
            return f"Tool '{tool}' of MCP server '{self.name}' is switched off in the settings"
        return None


def load_mcp_config(
    config: Union[str, Path, Mapping[str, Any]],
) -> Dict[str, MCPServerConfig]:
    """Parse an MCP server configuration (mapping or JSON file path).

    Raises:
        MCPConfigError: If the configuration is invalid
    """
    if isinstance(config, (str, Path)):
        try:
            with open(config, encoding="utf-8") as f:
                config = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise MCPConfigError(f"Cannot read MCP server configuration {config}: {e}") from e
    if not isinstance(config, Mapping):
        raise MCPConfigError("MCP server configuration must be a mapping of server names")
    servers = config.get("mcpServers", config.get("mcp_servers", config))
    if not isinstance(servers, Mapping):
        raise MCPConfigError("'mcpServers' must be a mapping of server names")
    return {name: _parse_server(name, entry) for name, entry in servers.items()}


def switch_off(
    servers: Mapping[str, MCPServerConfig], names: Iterable[str]
) -> Dict[str, MCPServerConfig]:
    """``servers`` with those ``names`` off: ``"<server>"`` or ``"<server>/<tool>"``.
    Names of servers or tools there are not have no effect."""
    off = set(names)
    return {
        name: replace(
            config,
            disabled=name in off,
            disabled_tools=frozenset(n.split("/", 1)[1] for n in off if n.startswith(f"{name}/")),
        )
        for name, config in servers.items()
    }


def _parse_server(name: Any, entry: Any) -> MCPServerConfig:
    if isinstance(entry, MCPServerConfig):
        return entry
    if not isinstance(name, str) or not _SERVER_NAME.match(name):
        raise MCPConfigError(
            f"Invalid MCP server name {name!r}: use letters, digits, '-' and single '_'"
        )
    if not isinstance(entry, Mapping):
        # An in-process server object (mcp MCPServer or low-level Server)
        return MCPServerConfig(name=name, server=entry)

    unknown = set(entry) - {
        "command",
        "args",
        "env",
        "cwd",
        "url",
        "headers",
        "side_effects",
        "builder",
        "dry_run",
        "timeout_seconds",
        "type",
        "server",
    }
    if unknown:
        raise MCPConfigError(f"MCP server '{name}': unknown keys {sorted(unknown)}")
    command, url, server = entry.get("command"), entry.get("url"), entry.get("server")
    if [bool(command), bool(url), server is not None].count(True) != 1:
        raise MCPConfigError(
            f"MCP server '{name}' needs exactly one of 'command' (stdio), 'url' (HTTP) "
            "or 'server' (an in-process server object)"
        )

    side_effects = entry.get("side_effects")
    side_effect_tools: FrozenSet[str]
    if side_effects is None or isinstance(side_effects, bool):
        all_side_effects, side_effect_tools = side_effects, frozenset()
    elif isinstance(side_effects, list) and all(isinstance(t, str) for t in side_effects):
        all_side_effects, side_effect_tools = None, frozenset(side_effects)
    else:
        raise MCPConfigError(
            f"MCP server '{name}': 'side_effects' must be true/false or a list of tool names"
        )

    builder = entry.get("builder", True)
    if not isinstance(builder, bool):
        raise MCPConfigError(f"MCP server '{name}': 'builder' must be true or false")
    dry_run = entry.get("dry_run", False)
    if not isinstance(dry_run, bool):
        raise MCPConfigError(f"MCP server '{name}': 'dry_run' must be true or false")

    timeout = entry.get("timeout_seconds", DEFAULT_TOOL_TIMEOUT_SECONDS)
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        raise MCPConfigError(f"MCP server '{name}': 'timeout_seconds' must be a positive number")

    args = entry.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise MCPConfigError(f"MCP server '{name}': 'args' must be a list of strings")

    return MCPServerConfig(
        name=name,
        command=command,
        args=list(args),
        env=_string_mapping(name, "env", entry.get("env")),
        cwd=entry.get("cwd"),
        url=url,
        headers=_string_mapping(name, "headers", entry.get("headers")) or {},
        server=server,
        side_effect_tools=side_effect_tools,
        all_side_effects=all_side_effects,
        builder=builder,
        dry_run=dry_run,
        timeout_seconds=float(timeout),
    )


def _string_mapping(server: str, key: str, value: Any) -> Optional[Dict[str, str]]:
    if value is None:
        return None
    if not isinstance(value, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise MCPConfigError(f"MCP server '{server}': '{key}' must map strings to strings")
    return dict(value)


def _expand_env(server: str, values: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """Replace ${NAME} and ${NAME:-default} with environment variables (at connection time)."""
    if values is None:
        return None

    def replace(match: "re.Match[str]") -> str:
        variable, default = match.groups()
        value = os.environ.get(variable, _PROVIDED.get(variable, default))
        if value is None:
            raise MCPConfigError(
                f"MCP server '{server}' refers to environment variable {variable}, which is not set"
            )
        return str(value)

    return {key: _ENV_REFERENCE.sub(replace, value) for key, value in values.items()}


def resolve_approval_handler(
    handler: Union[str, ApprovalHandler, None],
) -> Optional[ApprovalHandler]:
    """Resolve an approval handler given as a callable or a ``module.function`` path."""
    if handler is None or callable(handler):
        return handler
    if not isinstance(handler, str) or "." not in handler:
        raise MCPConfigError(
            f"Invalid tool approval handler {handler!r}: give a callable or 'module.function'"
        )
    module_path, func_name = handler.rsplit(".", 1)
    try:
        func = getattr(importlib.import_module(module_path), func_name)
    except (ImportError, AttributeError) as e:
        raise MCPConfigError(f"Cannot load tool approval handler '{handler}': {e}") from e
    if not callable(func):
        raise MCPConfigError(f"Tool approval handler '{handler}' is not callable")
    return func  # type: ignore[no-any-return]


# ---------------------------------------------------------------- tools


@dataclass(frozen=True)
class ToolSpec:
    """A tool offered by a connected MCP server."""

    server: str
    name: str
    description: str
    input_schema: Dict[str, Any]
    side_effects: bool
    #: The schema of the tool's structured output, if the server declares one
    output_schema: Optional[Dict[str, Any]] = None
    #: Whether the configuration or the server says if the tool has side effects
    classified: bool = True
    #: Whether the configuration or the server says that the tool changes nothing, so that
    #: calling it again does no harm. Not to be destructive isn't enough: it may create something
    read_only: bool = False

    @property
    def function_name(self) -> str:
        """The name the LLM calls this tool by (unique per server and tool, max 64 chars)."""
        name = _FUNCTION_NAME_UNSAFE.sub("_", f"{self.server}__{self.name}")
        if len(name) <= _MAX_FUNCTION_NAME:
            return name
        digest = hashlib.sha1(name.encode()).hexdigest()[:8]
        return f"{name[: _MAX_FUNCTION_NAME - 9]}_{digest}"

    def openai_tool(self) -> Dict[str, Any]:
        """The tool in the OpenAI chat completions ``tools`` format."""
        parameters = self.input_schema or {"type": "object", "properties": {}}
        return {
            "type": "function",
            "function": {
                "name": self.function_name,
                "description": self.description or f"{self.name} ({self.server})",
                "parameters": parameters,
            },
        }


@dataclass(frozen=True)
class ToolResult:
    """The outcome of one tool call, as text for the model."""

    text: str
    is_error: bool
    #: The result as data, if the tool gave any (never truncated)
    structured: Any = None
    #: Whether the call was not approved, so not made
    denied: bool = False
    #: Whether the call reached its time limit; it may have gone through all the same
    timed_out: bool = False

    def output(self) -> Dict[str, Any]:
        """The result as a node's output: the tool's JSON object, else ``{"result": ...}``
        with its JSON value or text."""
        value = self.structured
        if value is None:
            try:
                value = json.loads(self.text)
            except ValueError:
                value = self.text
        return value if isinstance(value, dict) else {"result": value}


def _describe_error(error: BaseException) -> str:
    """``Type: message`` of an exception; exception groups (the MCP SDK's task groups) are
    unwrapped to their leaf exceptions, joined with ``; ``, so the actual cause shows."""
    if isinstance(error, BaseExceptionGroup):
        return "; ".join(_describe_error(leaf) for leaf in error.exceptions)
    return f"{type(error).__name__}: {error}"


def _result_text(result: Any) -> str:
    """Flatten an MCP CallToolResult into text."""
    parts: List[str] = []
    for item in getattr(result, "content", None) or []:
        if getattr(item, "type", None) == "text":
            parts.append(item.text)
        else:
            parts.append(f"[{getattr(item, 'type', 'unknown')} content omitted]")
    structured = getattr(result, "structured_content", None)
    if structured is not None and not parts:
        parts.append(json.dumps(structured, ensure_ascii=False, default=str))
    text = "\n".join(parts)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        omitted = len(text) - MAX_TOOL_RESULT_CHARS
        text = f"{text[:MAX_TOOL_RESULT_CHARS]}\n[... {omitted} characters truncated]"
    return text


def _mcp() -> Any:
    """The MCP SDK, imported on first use: it takes a moment to load."""
    return importlib.import_module("mcp")


# ---------------------------------------------------------------- connections


class _Connection:
    """One server connection, owned by a single task on the manager's loop.

    The SDK's client must be entered and exited in the same task; calls may come
    from any task.
    """

    def __init__(self, config: MCPServerConfig) -> None:
        self.config = config
        self.client: Any = None
        self.tools: Dict[str, ToolSpec] = {}
        self._ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._stop = asyncio.Event()
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def _target(self, stack: AsyncExitStack) -> Any:
        mcp = _mcp()
        config = self.config
        if config.server is not None:
            return config.server
        if config.command:
            return mcp.StdioServerParameters(
                command=(_expand_env(config.name, {"command": config.command}) or {})["command"],
                args=config.args,
                env=_merged_env(_expand_env(config.name, config.env)),
                cwd=config.cwd,
            )
        url = (_expand_env(config.name, {"url": config.url or ""}) or {})["url"]
        if not config.headers:
            return url
        httpx2 = importlib.import_module("httpx2")
        streamable_http = importlib.import_module("mcp.client.streamable_http")
        http_client = await stack.enter_async_context(
            httpx2.AsyncClient(
                headers=_expand_env(config.name, config.headers),
                timeout=httpx2.Timeout(30.0, read=300.0),
            )
        )
        return streamable_http.streamable_http_client(url, http_client=http_client)

    async def _run(self) -> None:
        try:
            async with AsyncExitStack() as stack:
                target = await self._target(stack)
                client = _mcp().Client(target, read_timeout_seconds=self.config.timeout_seconds)
                self.client = await stack.enter_async_context(client)
                self.tools = await self._list_tools()
                self._ready.set_result(None)
                await self._stop.wait()
        except BaseException as e:  # noqa: BLE001 - reported through the ready future
            if not self._ready.done():
                self._ready.set_exception(e)
            elif not isinstance(e, asyncio.CancelledError):
                logger.warning("MCP server '%s' closed with an error: %s", self.config.name, e)

    async def _list_tools(self) -> Dict[str, ToolSpec]:
        config, tools, names = self.config, {}, set()
        cursor = None
        while True:
            listing = await self.client.list_tools(cursor=cursor)
            for tool in listing.tools:
                names.add(tool.name)
                hints = tool.annotations
                destructive = hints.destructive_hint if hints else None
                if self.config.off(tool.name):
                    continue
                tools[tool.name] = ToolSpec(
                    server=self.config.name,
                    name=tool.name,
                    description=tool.description or "",
                    input_schema=dict(tool.input_schema or {}),
                    side_effects=config.has_side_effects(tool.name, destructive is True),
                    output_schema=getattr(tool, "output_schema", None),
                    classified=config.all_side_effects is not None
                    or tool.name in config.side_effect_tools
                    or destructive is not None
                    or bool(hints and hints.read_only_hint),
                    read_only=config.all_side_effects is False
                    or bool(hints and hints.read_only_hint),
                )
            cursor = listing.next_cursor
            if not cursor:
                break
        # A misspelled name would let the tool that was meant run without approval
        if unknown := sorted(config.side_effect_tools - names):
            raise MCPConfigError(
                f"MCP server '{config.name}': 'side_effects' names tools it doesn't have: "
                f"{', '.join(unknown)} (it has: {', '.join(sorted(names))})"
            )
        return tools

    async def wait_ready(self) -> None:
        await asyncio.wait_for(asyncio.shield(self._ready), CONNECT_TIMEOUT_SECONDS)

    async def close(self) -> None:
        self._stop.set()
        if self._ready.cancel():  # it is still starting, and nobody waits for that any more
            self._task.cancel()
        # Not wait_for: it raises CancelledError if the task was cancelled before its first step
        _, pending = await asyncio.wait([self._task], timeout=CLOSE_TIMEOUT_SECONDS)
        if pending:
            self._task.cancel()
            await asyncio.wait([self._task], timeout=5)  # the loop may stop after this


_CLOSED = "The run's MCP connections are already closed"


def _not_in_time(references: List[Dict[str, Any]]) -> ToolConnectionError:
    servers = ", ".join(sorted({f"'{reference['server']}'" for reference in references}))
    return ToolConnectionError(f"Cannot connect to MCP server {servers} in time")


def _config_error(error: BaseException) -> Optional[MCPConfigError]:
    """The ``MCPConfigError`` that ``error`` is or, from the SDK's task group, contains."""
    if isinstance(error, BaseExceptionGroup):
        return next(filter(None, map(_config_error, error.exceptions)), None)
    return error if isinstance(error, MCPConfigError) else None


def _merged_env(env: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """The subprocess environment: the MCP SDK defaults (PATH, HOME, ...) plus ``env``.

    Other variables of the engine's environment are not inherited, so secrets reach
    a server only when listed in its ``env``.
    """
    if env is None:
        return None
    stdio = importlib.import_module("mcp.client.stdio")
    return {**stdio.get_default_environment(), **env}


class MCPToolManager:
    """MCP connections of one workflow run, with a synchronous API.

    Servers are connected lazily on first use; :meth:`close` ends all of them.
    Thread-safe: nodes running in parallel can use it concurrently.

    The connections live on an event loop: by default one in a thread of the
    manager's own; with ``loop`` (the async engine passes its run's loop) that
    loop, and no thread is started. The synchronous API must then be called
    from other threads (the node threads), and the manager closed with
    :meth:`aclose` on that loop.
    """

    def __init__(
        self,
        servers: Mapping[str, MCPServerConfig],
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self.servers = dict(servers)
        self._loop: Optional[asyncio.AbstractEventLoop] = loop
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()
        self._connections: Dict[str, _Connection] = {}
        self._closing: Set[asyncio.Task[None]] = set()  # of dropped connections
        self._connect_locks: Dict[str, asyncio.Lock] = {}
        self._closed = False

    # -- event loop thread

    def _manager_loop(self, coroutine: Any) -> asyncio.AbstractEventLoop:
        """The loop the connections live on (its thread started on first use)."""
        with self._start_lock:
            if self._closed:
                coroutine.close()
                raise ToolConnectionError(_CLOSED)
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(
                    target=self._loop.run_forever, name="mcp-tools", daemon=True
                )
                self._thread.start()
            return self._loop

    def _run_coroutine(self, coroutine: Any, timeout: float) -> Any:
        loop = self._manager_loop(coroutine)
        future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        try:
            return wait_for(future, timeout)
        except TimeoutError:
            future.cancel()
            raise

    async def _await_coroutine(self, coroutine: Any, seconds: float) -> Any:
        """Await ``coroutine`` on the connections' loop, at most ``seconds``: directly
        when that is the running loop (the async engine's run), else from this one."""
        loop = self._manager_loop(coroutine)
        if asyncio.get_running_loop() is not loop:
            coroutine = asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coroutine, loop))
        async with asyncio.timeout(seconds):
            return await coroutine

    # -- connections

    async def _connection(self, server: str) -> _Connection:
        if server not in self.servers:
            raise MCPConfigError(
                f"Unknown MCP server '{server}' (configured: {sorted(self.servers) or 'none'})"
            )
        lock = self._connect_locks.setdefault(server, asyncio.Lock())
        async with lock:
            if self._closed:  # while this waited for the lock: nobody would close a new one
                raise ToolConnectionError(_CLOSED)
            connection = self._connections.get(server)
            if connection is None:
                connection = _Connection(self.servers[server])
                self._connections[server] = connection
            try:
                await connection.wait_ready()
            except MCPConfigError:
                raise
            except BaseException as e:
                task = asyncio.current_task()
                if isinstance(e, asyncio.CancelledError) and task is not None and task.cancelling():
                    raise  # who waits for the server was cancelled: that isn't its failure
                self._drop(server, connection)  # not awaited: the error needn't wait for its end
                if self._closed and isinstance(e, asyncio.CancelledError):
                    raise ToolConnectionError(_CLOSED) from e
                if (wrong := _config_error(e)) is not None:
                    raise wrong from e
                raise ToolConnectionError(
                    f"Cannot connect to MCP server '{server}': {_describe_error(e)}"
                ) from e
            return connection

    def _drop(self, server: str, connection: _Connection) -> "asyncio.Task[None]":
        """Forget ``connection`` and close it, in a task that closing the manager waits for."""
        if self._connections.get(server) is connection:
            del self._connections[server]
        closing = asyncio.get_running_loop().create_task(connection.close())
        self._closing.add(closing)
        closing.add_done_callback(self._closing.discard)
        return closing

    def resolve(self, references: List[Dict[str, Any]]) -> List[ToolSpec]:
        """The specs of the referenced tools, connecting to their servers as needed.

        Raises:
            MCPConfigError: Unknown server or tool
            ToolConnectionError: A server cannot be reached
        """
        try:
            return self._run_coroutine(*self._resolving(references))  # type: ignore[no-any-return]
        except TimeoutError as e:
            raise _not_in_time(references) from e

    async def resolve_async(self, references: List[Dict[str, Any]]) -> List[ToolSpec]:
        """:meth:`resolve`, awaited."""
        try:
            return await self._await_coroutine(*self._resolving(references))  # type: ignore[no-any-return]
        except TimeoutError as e:  # e.g. another node's attempt took most of the time
            raise _not_in_time(references) from e

    def _resolving(self, references: List[Dict[str, Any]]) -> Tuple[Any, float]:
        """The coroutine resolving ``references`` and its time limit."""

        async def resolve_all() -> List[ToolSpec]:
            specs = []
            for reference in references:
                server, tool = reference["server"], reference["tool"]
                if server in self.servers and (off := self.servers[server].off(tool)):
                    raise MCPConfigError(off)
                connection = await self._connection(server)
                spec = connection.tools.get(tool)
                if spec is None:
                    raise MCPConfigError(
                        f"MCP server '{server}' has no tool '{tool}' "
                        f"(available: {sorted(connection.tools)})"
                    )
                specs.append(spec)
            return specs

        timeout = CONNECT_TIMEOUT_SECONDS * max(1, len({r["server"] for r in references})) + 5
        return resolve_all(), timeout

    def list_tools(self, server: str) -> List[ToolSpec]:
        """Every tool of a configured server (connects to it)."""

        async def listing() -> List[ToolSpec]:
            return list((await self._connection(server)).tools.values())

        return self._run_coroutine(listing(), CONNECT_TIMEOUT_SECONDS + 5)  # type: ignore[no-any-return]

    def call(self, spec: ToolSpec, arguments: Dict[str, Any]) -> ToolResult:
        """Call a tool. Tool errors come back as an error result.

        Raises:
            ToolConnectionError: The server connection failed
        """
        coroutine, timeout = self._calling(spec, arguments)
        try:
            return self._run_coroutine(coroutine, timeout + 5)  # type: ignore[no-any-return]
        except Exception as e:
            return self._call_failed(spec, timeout, e)

    async def call_async(self, spec: ToolSpec, arguments: Dict[str, Any]) -> ToolResult:
        """:meth:`call`, awaited; cancelling the awaiting task cancels the call."""
        coroutine, timeout = self._calling(spec, arguments)
        try:
            return await self._await_coroutine(coroutine, timeout + 5)  # type: ignore[no-any-return]
        except Exception as e:
            return self._call_failed(spec, timeout, e)

    def _calling(self, spec: ToolSpec, arguments: Dict[str, Any]) -> Tuple[Any, float]:
        """The coroutine calling the tool and the server's time limit."""
        mcp = _mcp()
        types = importlib.import_module("mcp_types")
        timeout = self.servers[spec.server].timeout_seconds

        async def call() -> ToolResult:
            connection = await self._connection(spec.server)
            try:
                result = await connection.client.call_tool(spec.name, arguments)
            except mcp.MCPError as e:
                if e.code == types.CONNECTION_CLOSED:
                    # Lost connection: fail the node; a retry or later node reconnects
                    await asyncio.shield(self._drop(spec.server, connection))
                    raise ToolConnectionError(
                        f"Lost the connection to MCP server '{spec.server}' during '{spec.name}'"
                    ) from e
                # Any other protocol error (e.g. a timeout): the model can react to it
                timed_out = e.code == types.REQUEST_TIMEOUT
                return ToolResult(text=str(e), is_error=True, timed_out=timed_out)
            return ToolResult(
                text=_result_text(result),
                is_error=bool(result.is_error),
                structured=getattr(result, "structured_content", None),
            )

        return call(), timeout

    @staticmethod
    def _call_failed(spec: ToolSpec, timeout: float, error: Exception) -> ToolResult:
        """A timed-out call's error result; raise any other failure."""
        if isinstance(error, (MCPConfigError, ToolConnectionError)):
            raise error
        if isinstance(error, TimeoutError):
            text = f"The tool call timed out after {timeout:g}s"
            return ToolResult(text=text, is_error=True, timed_out=True)
        raise ToolConnectionError(
            f"MCP server '{spec.server}' failed during '{spec.name}': {_describe_error(error)}"
        ) from error

    async def _close_all(self) -> None:
        await asyncio.gather(*(c.close() for c in self._connections.values()), *self._closing)

    async def aclose(self) -> None:
        """Close every connection; await it on the loop the connections live on."""
        with self._start_lock:
            if self._closed:
                return
            self._closed = True
        try:
            await asyncio.wait_for(self._close_all(), 30)
        except Exception as e:  # noqa: BLE001 - closing is best effort
            logger.warning("Closing MCP connections failed: %s", e)

    def close(self) -> None:
        """Close every connection and stop the event loop thread."""
        with self._start_lock:
            if self._closed:
                return
            self._closed = True
            loop, thread = self._loop, self._thread
        if loop is None:
            return
        if thread is None:
            # A borrowed loop: close the connections on it, and leave it running
            if not loop.is_closed():
                asyncio.run_coroutine_threadsafe(self._close_all(), loop).result(30)
            return

        try:
            asyncio.run_coroutine_threadsafe(self._close_all(), loop).result(30)
        except Exception as e:  # noqa: BLE001 - closing is best effort
            logger.warning("Closing MCP connections failed: %s", e)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(10)
        if not thread.is_alive():
            loop.close()

    def __enter__(self) -> "MCPToolManager":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()


# ---------------------------------------------------------------- node toolbox


def _arguments_json(arguments: Dict[str, Any]) -> str:
    return json.dumps(arguments, ensure_ascii=False, default=str)


def tool_arguments(arguments: Dict[str, Any]) -> Dict[str, Any]:
    """The arguments a tool gets from :meth:`NodeToolbox.result_async`."""
    return cast(Dict[str, Any], json.loads(_arguments_json(arguments)))


class NodeToolbox:
    """The tools of one task node execution: what the model may call, and the budget.

    Args:
        manager: The run's MCP connections
        references: The node's ``agent_component.tools`` entries
        max_tool_calls: Tool calls the node may make
        approval_handler: Called before every side-effecting tool call with
            ``{workflow_id, node_id, server, tool, arguments}``; returns whether
            the call may run
        workflow_id: For approval and status records
        node_id: For approval and status records
        listener: Receives a metadata record of every call (status logging)

    Raises:
        MCPConfigError: Unknown server or tool, or a side-effecting tool without
            an approval handler
        ToolConnectionError: A server cannot be reached
    """

    def __init__(
        self,
        manager: MCPToolManager,
        references: List[Dict[str, Any]],
        max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS,
        approval_handler: Optional[ApprovalHandler] = None,
        workflow_id: Optional[str] = None,
        node_id: Optional[str] = None,
        listener: Optional[ToolCallListener] = None,
        specs: Optional[List[ToolSpec]] = None,
    ) -> None:
        self._manager = manager
        self.max_tool_calls = max_tool_calls
        self._approval_handler = approval_handler
        self._workflow_id = workflow_id
        self._node_id = node_id
        self._listener = listener
        self.calls_used = 0

        if specs is None:
            specs = manager.resolve(references)
        needs_approval = sorted(f"{s.server}.{s.name}" for s in specs if s.side_effects)
        if needs_approval and approval_handler is None:
            raise MCPConfigError(
                f"Node '{node_id}' uses side-effecting tools {needs_approval}, "
                "but the engine has no tool_approval_handler and no escalation store "
                "(escalations) through which a person could approve the calls"
            )
        self._tools = {spec.function_name: spec for spec in specs}

    @classmethod
    async def open(
        cls, manager: MCPToolManager, references: List[Dict[str, Any]], **options: Any
    ) -> "NodeToolbox":
        """A toolbox whose tools are resolved without blocking (``resolve_async``)."""
        specs = await manager.resolve_async(references)
        return cls(manager, references, specs=specs, **options)

    @property
    def specs(self) -> List[ToolSpec]:
        """The node's tools, in the order the model gets them."""
        return list(self._tools.values())

    @property
    def openai_tools(self) -> List[Dict[str, Any]]:
        """The node's tools in the OpenAI ``tools`` format."""
        return [spec.openai_tool() for spec in self.specs]

    @property
    def remaining(self) -> int:
        """Tool calls left in the budget."""
        return max(0, self.max_tool_calls - self.calls_used)

    def call(self, function_name: str, raw_arguments: Optional[str]) -> str:
        """Run one tool call requested by the model; the text goes back to the model.

        Failing calls (unknown tool, invalid arguments, not approved, tool error)
        return an error text and count against the budget.

        Raises:
            ToolConnectionError: The server connection failed
        """
        return drive(self._calling(function_name, raw_arguments))

    async def call_async(self, function_name: str, raw_arguments: Optional[str]) -> str:
        """:meth:`call`, awaited (approval, tool call and status record)."""
        return await drive_async(self._calling(function_name, raw_arguments))

    def _calling(self, function_name: str, raw_arguments: Optional[str]) -> "Steps[str]":
        """The steps of :meth:`call`."""
        result = yield from self._result(function_name, raw_arguments)
        return f"Error: {result.text}" if result.is_error else result.text

    async def result_async(self, spec: ToolSpec, arguments: Dict[str, Any]) -> ToolResult:
        """Call a tool of the node without a model: the result, a failed or not approved
        call's too. Approval, status record and errors are those of :meth:`call`."""
        return await drive_async(self._result(spec.function_name, _arguments_json(arguments)))

    def _result(self, function_name: str, raw_arguments: Optional[str]) -> "Steps[ToolResult]":
        self.calls_used += 1
        spec = self._tools.get(function_name)
        if spec is None:
            available = ", ".join(sorted(self._tools))
            return ToolResult(
                f"unknown tool '{function_name}'. Available tools: {available}", is_error=True
            )

        record: Dict[str, Any] = {
            "workflow_id": self._workflow_id,
            "node_id": self._node_id,
            "server": spec.server,
            "tool": spec.name,
            "argument_chars": len(raw_arguments or ""),
            "result_chars": 0,
            "error_type": None,
        }
        if spec.side_effects or spec.read_only:  # else it isn't known
            record["side_effects"] = spec.side_effects
        started = time.monotonic()
        try:
            arguments = json.loads(raw_arguments) if raw_arguments else {}
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be a JSON object")
        except ValueError as e:
            yield self._report(record, started, TOOL_FAILED, "invalid_arguments")
            return ToolResult(f"invalid arguments for '{function_name}': {e}", is_error=True)

        if spec.side_effects:
            decision = yield from self._approved(spec, arguments)
            record.update(decision.record())
            if not decision.approved:
                yield self._report(record, started, TOOL_DENIED, "not_approved")
                because = f" Reason: {decision.reason}" if decision.reason else ""
                return ToolResult(
                    f"the call to '{function_name}' was not approved.{because}",
                    is_error=True,
                    denied=True,
                )

        try:
            result = yield Effect(
                lambda: self._manager.call(spec, arguments),
                lambda: self._manager.call_async(spec, arguments),
            )
        except ToolConnectionError as e:
            yield self._report(record, started, TOOL_FAILED, type(e).__name__)
            raise
        record["result_chars"] = len(result.text)
        if result.is_error:
            if result.timed_out:
                record["timeout_seconds"] = self._manager.servers[spec.server].timeout_seconds
            error_type = "timeout" if result.timed_out else "tool_error"
            yield self._report(record, started, TOOL_FAILED, error_type)
        else:
            yield self._report(record, started, TOOL_SUCCEEDED, None)
        return cast(ToolResult, result)

    def _approved(self, spec: ToolSpec, arguments: Dict[str, Any]) -> "Steps[Approval]":
        handler = self._approval_handler
        assert handler is not None  # checked in __init__
        context = {
            "workflow_id": self._workflow_id,
            "node_id": self._node_id,
            "server": spec.server,
            "tool": spec.name,
            "arguments": arguments,
        }
        try:
            decision = yield Effect(
                lambda: handler(context), lambda: call_maybe_async(handler, context)
            )
        except WorkflowCancelledError:
            raise  # the run was cancelled while the call waited for approval
        except Exception as e:  # noqa: BLE001 - a failing handler denies the call
            logger.warning("Tool approval handler failed for %s.%s: %s", spec.server, spec.name, e)
            return Approval(False)
        if isinstance(decision, Approval):
            return decision
        if isinstance(decision, tuple):
            return Approval(bool(decision[0]), decision[1])
        return Approval(bool(decision))

    def _report(
        self, record: Dict[str, Any], started: float, status: str, error_type: Optional[str]
    ) -> Effect:
        """The status record of a call: the listener gets it (in a thread when awaited)."""
        record.update(
            {
                "status": status,
                "error_type": error_type,
                "duration_ms": round((time.monotonic() - started) * 1000, 3),
            }
        )
        return Effect(lambda: self._notify(record))

    def _notify(self, record: Dict[str, Any]) -> None:
        if self._listener is None:
            return
        try:
            self._listener(record)
        except Exception:  # noqa: BLE001 - status logging never breaks a node
            logger.warning("Tool call listener failed", exc_info=True)

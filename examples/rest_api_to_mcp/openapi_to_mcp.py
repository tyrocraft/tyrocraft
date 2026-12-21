#!/usr/bin/env python3
"""Serve any REST API that has an OpenAPI spec as an MCP server.

Every operation of the spec becomes an MCP tool; a call sends the HTTP request to the
API and returns its response body. The conversion is done by mcp-openapi-proxy
(``pip install -e ".[openapi]"``); this script gives it a command line.

    python examples/rest_api_to_mcp/openapi_to_mcp.py SPEC [options]             # stdio
    python examples/rest_api_to_mcp/openapi_to_mcp.py SPEC --http 8100 [options] # HTTP

SPEC is the spec's URL or file path; without it, ``OPENAPI_SPEC_URL`` is used. Requests
go to the spec's first ``servers`` URL unless ``--base-url`` is given.

The API key is read from an environment variable (``--api-key-env``, default
``API_KEY``), never from the command line, and is sent as ``Authorization: Bearer
<key>`` (``--auth-type`` and ``--auth-header`` change that).

To give the tools to a workflow, add the server to the engine's MCP configuration:

    "my_api": {
      "command": "python",
      "args": ["examples/rest_api_to_mcp/openapi_to_mcp.py", "https://api.example.com/openapi.json"],
      "env": {"API_KEY": "${MY_API_KEY}"},
      "side_effects": ["post_items"]
    }

or, for a server started with ``--http 8100``: ``"url": "http://127.0.0.1:8100/mcp"``.

Tool names come from the HTTP method and path, not the ``operationId``: ``GET
/orders/{order_id}`` becomes ``get_orders_by_order_id``, ``POST /tickets`` becomes
``post_tickets``. ``--list`` prints them, to fill in a node's ``tools`` and the
``side_effects`` of the calls that change something. An HTTP error (such as 404)
reaches the model as text, but is not marked as a tool error.
"""

import argparse
import os
import sys
from pathlib import Path
from typing import List, Optional


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Serve a REST API with an OpenAPI spec as an MCP server (stdio or HTTP)."
    )
    parser.add_argument(
        "spec",
        nargs="?",
        default=os.environ.get("OPENAPI_SPEC_URL"),
        help="URL or file path of the OpenAPI spec (default: $OPENAPI_SPEC_URL)",
    )
    parser.add_argument("--base-url", help="send requests here instead of the spec's servers URL")
    parser.add_argument(
        "--api-key-env",
        default="API_KEY",
        metavar="NAME",
        help="environment variable holding the API key (default: API_KEY)",
    )
    parser.add_argument(
        "--auth-type",
        help="'Bearer' (default), 'api-key' (the key alone in --auth-header) or another "
        "scheme such as 'Token' (Authorization: Token <key>)",
    )
    parser.add_argument(
        "--auth-header", help="header for --auth-type api-key (default: Authorization)"
    )
    parser.add_argument(
        "--paths",
        help="comma-separated path prefixes to expose, such as /orders,/tickets (default: all)",
    )
    parser.add_argument("--http", type=int, metavar="PORT", help="serve streamable HTTP at /mcp")
    parser.add_argument("--host", default="127.0.0.1", help="HTTP host (default: 127.0.0.1)")
    parser.add_argument("--list", action="store_true", help="print the tools and exit")
    args = parser.parse_args(argv)
    if not args.spec:
        parser.error("give the spec's URL or file path, or set OPENAPI_SPEC_URL")
    if args.list and args.http:
        parser.error("--list starts the server over stdio; leave out --http")
    return args


def configure(args: argparse.Namespace) -> None:
    """Translate the options into the environment variables mcp-openapi-proxy reads."""
    spec = args.spec
    if "://" not in spec:
        spec = Path(spec).resolve().as_uri()
    settings = {
        "OPENAPI_SPEC_URL": spec,
        "SERVER_URL_OVERRIDE": args.base_url,
        "API_KEY": os.environ.get(args.api_key_env),
        "API_AUTH_TYPE": args.auth_type,
        "API_AUTH_HEADER": args.auth_header,
        "TOOL_WHITELIST": args.paths,
        "MCP_TRANSPORT": "streamable-http" if args.http else "stdio",
        "MCP_HOST": args.host,
        "MCP_PORT": str(args.http) if args.http else None,
    }
    for name, value in settings.items():
        if value:
            os.environ[name] = value
        else:
            os.environ.pop(name, None)


def list_tools(argv: List[str]) -> None:
    """Start this script over stdio, as the engine would, and print its tools."""
    from agent_framework.core.mcp_tools import MCPToolManager, load_mcp_config

    args = [__file__, *(a for a in argv if a != "--list")]
    manager = MCPToolManager(load_mcp_config({"api": {"command": sys.executable, "args": args}}))
    try:
        for tool in manager.list_tools("api"):
            print(f"{tool.name}: {tool.description.splitlines()[0] if tool.description else ''}")
    finally:
        manager.close()


def main(argv: Optional[List[str]] = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    args = parse_args(argv)
    if args.list:
        return list_tools(argv)
    configure(args)
    try:
        from mcp_openapi_proxy import main as run_proxy
    except ImportError as e:
        raise SystemExit('Needs mcp-openapi-proxy: pip install -e ".[openapi]"') from e
    run_proxy()


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""A small REST API with an OpenAPI spec: the shop of the MCP examples, without MCP.

It stands in for any existing REST API you want to give to an agent. It serves:

- ``GET /openapi.json``: the OpenAPI 3 spec (no authentication)
- ``GET /orders/{order_id}``: look an order up; 404 for an unknown id
- ``POST /tickets``: open a support ticket (a side effect)

The other endpoints need ``Authorization: Bearer <SHOP_API_TOKEN>``; other requests
get 401. Only the standard library is used.

    SHOP_API_TOKEN=demo-token python examples/rest_api_to_mcp/api_server.py --port 8000
"""

import argparse
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List

ORDERS: Dict[str, Dict[str, Any]] = {
    "A-100": {"status": "shipped", "carrier": "DHL", "eta_days": 2},
    "A-101": {"status": "processing", "carrier": None, "eta_days": 5},
}


def openapi_spec(base_url: str) -> Dict[str, Any]:
    """The API's OpenAPI spec; ``servers`` tells clients where to send requests."""
    return {
        "openapi": "3.0.3",
        "info": {"title": "Shop API", "version": "1.0.0"},
        "servers": [{"url": base_url}],
        "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
        "security": [{"bearer": []}],
        "paths": {
            "/orders/{order_id}": {
                "get": {
                    "operationId": "get_order",
                    "summary": "Look up an order's status, carrier and delivery estimate",
                    "parameters": [
                        {
                            "name": "order_id",
                            "in": "path",
                            "required": True,
                            "description": "Order id, such as A-100",
                            "schema": {"type": "string"},
                        }
                    ],
                    "responses": {
                        "200": {"description": "The order"},
                        "404": {"description": "No such order"},
                    },
                }
            },
            "/tickets": {
                "post": {
                    "operationId": "open_ticket",
                    "summary": "Open a support ticket so the team follows up on an order",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "required": ["order_id", "summary"],
                                    "properties": {
                                        "order_id": {"type": "string"},
                                        "summary": {"type": "string"},
                                    },
                                }
                            }
                        },
                    },
                    "responses": {"201": {"description": "The ticket"}},
                }
            },
        },
    }


def make_handler(token: str, tickets: List[str]) -> type:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # keep the output quiet
            pass

        def _send(self, status: int, body: Dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            sent = self.headers.get("Authorization", "")
            if hmac.compare_digest(sent.encode(), f"Bearer {token}".encode()):
                return True
            self._send(401, {"error": "missing or wrong bearer token"})
            return False

        def do_GET(self) -> None:
            if self.path == "/openapi.json":
                host, port = self.server.server_address[:2]
                return self._send(200, openapi_spec(f"http://{host}:{port}"))
            if not self.path.startswith("/orders/"):
                return self._send(404, {"error": f"no route {self.path}"})
            if not self._authorized():
                return
            order_id = self.path.removeprefix("/orders/")
            if order_id not in ORDERS:
                return self._send(404, {"error": f"no order {order_id!r}; ids look like A-100"})
            self._send(200, {"order_id": order_id, **ORDERS[order_id]})

        def do_POST(self) -> None:
            if self.path != "/tickets":
                return self._send(404, {"error": f"no route {self.path}"})
            if not self._authorized():
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if body.get("order_id") not in ORDERS:
                return self._send(404, {"error": f"no order {body.get('order_id')!r}"})
            tickets.append(f"{body['order_id']}: {body.get('summary', '')}")
            self._send(201, {"ticket_id": f"T-{len(tickets)}"})

    return Handler


def build_server(port: int, token: str, tickets: List[str]) -> ThreadingHTTPServer:
    """The API on 127.0.0.1:``port`` (0 picks a free port); opened tickets go to ``tickets``."""
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(token, tickets))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    token = os.environ.get("SHOP_API_TOKEN")
    if not token:
        raise SystemExit("Set SHOP_API_TOKEN to the bearer token clients must send")
    server = build_server(args.port, token, [])
    print(f"Shop API on http://127.0.0.1:{server.server_port} (spec: /openapi.json)", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

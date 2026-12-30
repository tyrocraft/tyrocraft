"""The page that asks for the key of the encrypted data, before the Studio starts.

The Studio can't answer anything without its data, not even who may log in. So another small server
has its address until somebody enters the key: it knows the page, and refuses all other requests.
"""

import hmac
import json
import sys
from contextlib import suppress
from typing import Any, List, Sequence, Tuple

from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..core.sqlcipher_engine import KeyQuestion, earlier_key_file, earlier_key_hint
from ..interfaces.guard import HostGuard, from_another_site, is_local, send_safely
from . import STATIC_DIR

#: The most that a request with a key can have, in bytes
_MAX_BODY = 4096
_WAITING = "The Studio waits for the key of its data: open its page in a browser and enter it"


class Unlock:
    """Asks ``question``. ``code`` is in the link that whoever starts the Studio gets: a ``new``
    key, which decides who has the data, is only taken from them."""

    def __init__(self, question: KeyQuestion, code: str, login: bool = True) -> None:
        self.question, self.code, self.login = question, code, login
        self.key: str = ""
        self.with_code = False
        self.stop: Any = lambda: None

    def app(self, allowed_hosts: Sequence[str] = ()) -> Any:
        """The page and what it calls, as an ASGI app."""
        app = Starlette(
            routes=[
                Route("/", self.page),
                Route("/index.html", self.page),
                Route("/api/unlock", self.enter, methods=["POST"]),
                Route("/api/{path:path}", self.wait, methods=["GET", "POST", "PUT", "DELETE"]),
                Route("/mcp", self.wait, methods=["GET", "POST", "DELETE"]),
                Route("/health", self.wait),
                Mount("/", StaticFiles(directory=STATIC_DIR)),
            ]
        )
        guarded = HostGuard(app, allowed_hosts)

        async def safe(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                if not self.login and not is_local(Request(scope)):
                    refused = JSONResponse({"error": "Only from this computer"}, 403)
                    await refused(scope, receive, send)
                    return
                send = send_safely(send, no_store=True)
            await guarded(scope, receive, send)

        return safe

    async def page(self, _: Request) -> Response:
        return FileResponse(STATIC_DIR / "unlock.html")

    async def wait(self, _: Request) -> Response:
        return JSONResponse({"error": _WAITING}, 503)

    async def enter(self, request: Request) -> Response:
        """``{"code"}`` asks what is wanted, ``{"code", "key"}`` answers it."""
        if from_another_site(request):
            return JSONResponse({"error": "Only from the Studio's own page"}, 403)
        body = b""
        async for part in request.stream():
            body += part
            if len(body) > _MAX_BODY:
                return JSONResponse({"error": "Too long for a key"}, 413)
        try:
            sent = json.loads(body)
            code, key = str(sent.get("code") or ""), sent.get("key")
        except (ValueError, AttributeError, RecursionError):
            return JSONResponse({"error": "Send JSON with the key"}, 400)
        known = hmac.compare_digest(code.encode(), self.code.encode())
        new = self.question.new
        if key is None:
            earlier = earlier_key_file() if known else None
            return JSONResponse(
                {
                    "new": new,
                    "known": known,
                    "path": str(self.question.path or "") if known else "",
                    "hint": earlier_key_hint(earlier) if earlier else "",
                }
            )
        if new and not known:
            error = "Only whoever starts the Studio makes the key: open the link in its terminal"
            return JSONResponse({"error": error}, 403)
        if self.key:
            return JSONResponse({"error": "Somebody has just entered the key"}, 409)
        key = str(key).strip()
        if problem := await run_in_threadpool(self.question.problem, key):
            # The path is for whoever starts the Studio
            error = problem if known else "This isn't the key of the Studio's data"
            return JSONResponse({"error": error}, 422)
        if self.key:  # meanwhile
            return JSONResponse({"error": "Somebody has just entered the key"}, 409)
        self.key, self.with_code = key, known
        done = {"next": f"#/login/{self.code}" if known and self.login else ""}
        return JSONResponse(done, background=BackgroundTask(self.stop))


def ask_for_key(
    question: KeyQuestion, code: str, allowed_hosts: List[str], login: bool, **options: Any
) -> Tuple[str, bool]:
    """Serve the page until somebody enters the key: the key, and whether they had the ``code``.
    ``options`` are uvicorn's. Ends the process if a signal stops it."""
    import uvicorn

    unlock = Unlock(question, code, login)
    config = uvicorn.Config(
        unlock.app(allowed_hosts),
        log_level="warning",
        lifespan="off",
        timeout_graceful_shutdown=3,
        **options,
    )
    server = uvicorn.Server(config)

    def stop() -> None:
        server.should_exit = True

    unlock.stop = stop
    with suppress(KeyboardInterrupt):
        server.run()
        if unlock.key:
            return unlock.key, unlock.with_code
    sys.exit(0 if server.started else 3)

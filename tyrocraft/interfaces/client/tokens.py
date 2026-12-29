"""The token that commands send to a running Studio (``--server``): from ``TYROCRAFT_TOKEN``, else
the one that ``tyrocraft studio`` keeps for whoever started it, in a file only they can read."""

import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Collection, Dict, Iterator, Optional
from urllib.parse import urlsplit

from tyrocraft.core.user_folder import config_folder, only_one_process, write_private

#: The environment variable with a personal token
TOKEN_VARIABLE = "TYROCRAFT_TOKEN"
#: The addresses of ``localhost``
LOOPBACK = ("127.0.0.1", "::1")


def _file() -> Path:
    return config_folder() / "tokens.json"


@contextmanager
def _changing() -> Iterator[None]:
    """A block that changes the file: each Studio of this account does."""
    lock = _file().with_name(".tokens.json.lock")
    lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.close(os.open(lock, os.O_CREAT, 0o600))  # whoever can open it can hold it
    with only_one_process(lock):
        yield


def _origin(url: str, host: Optional[str] = None) -> str:
    """The server that ``url`` names, or the one at the same port of ``host``."""
    parts = urlsplit(url)
    port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    return f"{parts.scheme}://{host or parts.hostname}:{port}"


def _kept() -> Dict[str, Any]:
    try:
        kept = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def kept_token(url: str) -> Optional[str]:
    """The token that the Studio at ``url`` keeps for the commands of whoever started it: for that
    server only. One that was started with ``--host localhost`` is at both its addresses."""
    kept, server = _kept(), _origin(url)
    if server not in kept and urlsplit(url).hostname in LOOPBACK:
        server = _origin(url, "localhost")
    return kept.get(server)


def keep_token(url: str, token: str) -> None:
    """Keep the token of whoever starts the Studio at ``url``. Raises ``OSError``."""
    host = urlsplit(url).hostname
    others = LOOPBACK if host == "localhost" else ("localhost",) if host in LOOPBACK else ()
    with _changing():
        kept = _kept()
        # Of a Studio that was killed: this one has the port now
        for name in others:
            kept.pop(_origin(url, name), None)
        write_private(_file(), json.dumps({**kept, _origin(url): token}, indent=2))


def forget_token(url: str, tokens: Collection[str]) -> None:
    """Remove the token for the Studio at ``url`` if it is one of ``tokens``: another Studio may
    have kept its own there meanwhile. Raises ``OSError``."""
    if kept_token(url) not in tokens:
        return
    with _changing():
        kept = _kept()
        if kept.get(_origin(url)) in tokens:
            del kept[_origin(url)]
            write_private(_file(), json.dumps(kept, indent=2))

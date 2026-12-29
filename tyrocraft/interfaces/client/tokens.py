"""The token that commands send to a running Studio (``--server``): from ``TYROCRAFT_TOKEN``, else
the one that ``tyrocraft studio`` keeps for whoever started it, in a file only they can read."""

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from tyrocraft.core.user_folder import config_folder, write_private

#: The environment variable with a personal token
TOKEN_VARIABLE = "TYROCRAFT_TOKEN"


def _file() -> Path:
    return config_folder() / "tokens.json"


def _origin(url: str) -> str:
    """The server that ``url`` names; the names of this machine are one."""
    parts = urlsplit(url)
    host = "127.0.0.1" if parts.hostname in ("localhost", "::1") else parts.hostname
    port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    return f"{parts.scheme}://{host}:{port}"


def _kept() -> Dict[str, Any]:
    try:
        kept = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def token_for(url: str) -> Optional[str]:
    """The token for the Studio at ``url``; a kept one only goes to the server it is for."""
    return os.environ.get(TOKEN_VARIABLE, "").strip() or _kept().get(_origin(url))


def keep_token(url: str, token: str) -> None:
    """Keep the token of whoever starts the Studio at ``url``. Raises ``OSError``."""
    write_private(_file(), json.dumps({**_kept(), _origin(url): token}, indent=2))

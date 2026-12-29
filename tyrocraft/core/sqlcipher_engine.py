"""Encrypted SQLite stores (``sqlcipher:///path``), on SQLCipher.

Imported only for such a location: the package ``sqlcipher3`` comes with the ``studio`` extra.
The key is 32 random bytes as 64 hexadecimal digits, used as they are: deriving one from a
passphrase would take longer than most reads. It is never in a message, a log or a ``repr``.
"""

import os
import re
from pathlib import Path
from typing import Any, Union

from .nosql_engine import SQLCIPHER_SCHEME, SQLITE_SCHEME, SQLiteEngine, StoreKeyError

#: The environment variable with the key, or with ``file:`` and the path of a file that has it
KEY_VARIABLE = "TYROCRAFT_STORE_KEY"

_KEY = re.compile(r"[0-9a-fA-F]{64}")
_PLAIN_HEADER = b"SQLite format 3\x00"


def store_key() -> str:
    """The key of encrypted stores.

    Raises:
        StoreKeyError: There is none, or it isn't one
    """
    given = os.environ.get(KEY_VARIABLE, "").strip()
    source = KEY_VARIABLE
    if given.startswith("file:"):
        path = Path(given.removeprefix("file:"))
        source = f"The file {path} that {KEY_VARIABLE} names"
        try:
            given = path.read_text(encoding="ascii").strip()
        except (OSError, ValueError) as e:
            reason = e.strerror if isinstance(e, OSError) else "it isn't text"
            raise StoreKeyError(f"{source} can't be read: {reason}") from None
    if not given:
        raise StoreKeyError(
            f"An encrypted store needs its key: set {KEY_VARIABLE} to it, or to file:PATH"
        )
    if not _KEY.fullmatch(given):
        raise StoreKeyError(f"{source} has no valid key: it has 64 hexadecimal digits (0-9, a-f)")
    return given


class SQLCipherEngine(SQLiteEngine):
    """:class:`SQLiteEngine` on an encrypted file: the same documents, queries and locks.

    Args:
        db_path: Path to the database file, or ":memory:" (which isn't encrypted)
        auto_create_dir: Create the parent directory if it doesn't exist
        key: 64 hexadecimal digits; default: :func:`store_key`

    Raises:
        StoreKeyError: Without a key, with one that isn't the file's, or without ``sqlcipher3``;
            nothing is created then
    """

    scheme = SQLCIPHER_SCHEME

    def __init__(
        self, db_path: str = ":memory:", auto_create_dir: bool = True, key: Union[str, None] = None
    ) -> None:
        try:
            from sqlcipher3 import dbapi2  # type: ignore[import-untyped]
        except ImportError as e:
            raise StoreKeyError(
                'Encrypted stores need the studio extra: pip install -e ".[studio]" in a checkout'
            ) from e
        if key is not None and not _KEY.fullmatch(key):
            raise StoreKeyError("The store's key has 64 hexadecimal digits (0-9, a-f)")
        self._key = key or store_key()
        self.driver = dbapi2
        super().__init__(db_path, auto_create_dir)

    def _connect(self, db_path: str) -> Any:
        connection = super()._connect(db_path)
        connection.execute(f"PRAGMA key = \"x'{self._key}'\"")
        try:
            connection.execute("SELECT count(*) FROM sqlite_master")  # the first read decrypts
        except self.driver.DatabaseError as e:
            connection.close()
            if "not a database" not in str(e):
                raise
            with open(db_path, "rb") as file:  # it isn't open as a store, so no lock is lost
                plain = file.read(len(_PLAIN_HEADER)) == _PLAIN_HEADER
            if plain:
                raise StoreKeyError(
                    f"{db_path} isn't encrypted: open it as {SQLITE_SCHEME}{db_path}, or copy it "
                    "to an encrypted store with tyrocraft store copy"
                ) from None
            raise StoreKeyError(
                f"The key ({KEY_VARIABLE}) isn't that of {db_path}, or the file is damaged"
            ) from None
        return connection

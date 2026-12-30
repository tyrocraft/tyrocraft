"""Encrypted SQLite stores (``sqlcipher:///path``), on SQLCipher.

Imported only for such a location: the package ``sqlcipher3`` comes with the ``studio`` extra.
The key is 32 random bytes as 64 hexadecimal digits, used as they are: deriving one from a
passphrase would take longer than most reads. It is never in a message, a log or a ``repr``.

The key can be in the keychain of the operating system instead (:func:`move_to_keychain`). The
key's file then stays and names the entry: so nobody takes the key for missing, and makes another.
"""

import hmac
import importlib
import logging
import os
import re
import secrets
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Union

from .nosql_engine import SQLCIPHER_SCHEME, SQLITE_SCHEME, SQLiteEngine, StoreKeyError
from .user_folder import config_folder, only_one_process, write_private

logger = logging.getLogger(__name__)

#: The environment variable with the key, or with ``file:`` and the path of a file that has it
KEY_VARIABLE = "TYROCRAFT_STORE_KEY"

_KEY = re.compile(r"[0-9a-fA-F]{64}")
#: What the key's file has instead of the key while that is in the keychain: the entry's name
#: and the key's fingerprint
_IN_KEYCHAIN = re.compile(r"keychain:([0-9a-f]{16}):([0-9a-f]{16})")
#: The service that the entries belong to
KEYCHAIN_SERVICE = "tyrocraft"
#: Keys that this process read, by fingerprint. Asking the keychain takes long, or asks the user;
#: and a process goes on when its key is moved there, as it may run where there is no keychain
_read: Dict[str, str] = {}
_PLAIN_HEADER = b"SQLite format 3\x00"


def key_file() -> Path:
    """The key that is made with this account's first encrypted project, for all of them."""
    return config_folder() / "store.key"


def key_place() -> str:
    """Where the key comes from: what the variable names, or the file."""
    given = os.environ.get(KEY_VARIABLE, "").strip()
    if given and not given.startswith("file:"):
        return KEY_VARIABLE
    path = Path(given.removeprefix("file:")) if given else key_file()
    if entry := _entry(path):
        return f"the system's keychain, as {KEYCHAIN_SERVICE} {entry}"
    return f"the file {path}, which {KEY_VARIABLE} names" if given else str(path)


def kept_for_user() -> bool:
    """Whether this account keeps the key, made by :func:`ensure_key`, so that its user may not
    know about it. Whoever sets :data:`KEY_VARIABLE` does."""
    return not os.environ.get(KEY_VARIABLE, "").strip()


def store_key() -> str:
    """The key of encrypted stores: from :data:`KEY_VARIABLE`, else from :func:`key_file` or the
    keychain entry that it names.

    Raises:
        StoreKeyError: There is none, or it isn't one
    """
    given = os.environ.get(KEY_VARIABLE, "").strip()
    source = KEY_VARIABLE
    if not given or given.startswith("file:"):
        path = Path(given.removeprefix("file:")) if given else key_file()
        source = f"The file {path} that {KEY_VARIABLE} names" if given else f"The file {path}"
        try:
            if not given:
                _keep_private(path)
            given = path.read_text(encoding="ascii").strip()
        except (OSError, ValueError) as e:
            reason = e.strerror if isinstance(e, OSError) else "it isn't text"
            raise StoreKeyError(f"{source} can't be read: {reason}. {_HOW}") from None
        if named := _IN_KEYCHAIN.fullmatch(given):
            return _read.get(named[2]) or _from_keychain(named[1], named[2], path)
        if _KEY.fullmatch(given):
            _read[_fingerprint(given)] = given
    if not _KEY.fullmatch(given):
        raise StoreKeyError(f"{source} has no valid key: it has 64 hexadecimal digits (0-9, a-f)")
    return given


def _fingerprint(key: str) -> str:
    """Tells keys apart. It gives nothing away: they are random."""
    return hmac.digest(key.encode(), b"tyrocraft store key", "sha256").hex()[:16]


def _entry(path: Path) -> Optional[str]:
    """The keychain entry that the key's file names, if it does."""
    try:
        named = _IN_KEYCHAIN.fullmatch(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None
    return named[1] if named else None


def _keychain() -> Any:
    """The module ``keyring`` with a keychain of the system. Raises ``StoreKeyError`` without."""
    try:
        keyring = importlib.import_module("keyring")
    except ImportError as e:
        raise StoreKeyError(
            "The system's keychain needs the keychain extra: uv sync --extra studio --extra "
            'keychain, or pip install -e ".[studio,keychain]", in a checkout'
        ) from e
    try:
        ring = keyring.get_keyring()
        # Below 1: none, or a file of its own. A chain of several always says 10
        usable = max((r.priority for r in getattr(ring, "backends", [ring])), default=0) >= 1
    except Exception as e:  # each backend has its own
        raise StoreKeyError(f"The system's keychain can't be used: {type(e).__name__}") from None
    if not usable:
        raise StoreKeyError(
            "There is no keychain of the system here, as on a server without a desktop"
        )
    return keyring


def _from_keychain(entry: str, fingerprint: str, path: Path) -> str:
    name = f"{KEYCHAIN_SERVICE} {entry}"
    try:
        key: Optional[str] = _keychain().get_password(KEYCHAIN_SERVICE, entry)
    except StoreKeyError as e:
        raise StoreKeyError(f"The key is in the system's keychain, as {name}. {e}") from None
    except Exception as e:  # locked, refused; each backend has its own
        raise StoreKeyError(
            f"The system's keychain didn't give the key, {name}: {type(e).__name__}"
        ) from None
    if not key or not _KEY.fullmatch(key) or _fingerprint(key) != fingerprint:
        raise StoreKeyError(
            f"The system's keychain doesn't have the key as {name}, which {path} names. If you "
            f"have a copy of the key, put it into this file, or set {KEY_VARIABLE} to it"
        )
    _read[fingerprint] = key
    return key


def move_to_keychain() -> bool:
    """Keep the account's key in the system's keychain instead of its file; False if it is there.
    The file changes last, once the keychain gives the key back.

    Raises:
        StoreKeyError: There is no key or no keychain, or it can't keep the key
        OSError: The file can't be written; the key stays in it
    """
    with _moving() as path:
        key = store_key()
        if _entry(path):
            return False
        keyring, entry = _keychain(), secrets.token_hex(8)
        try:
            try:
                keyring.set_password(KEYCHAIN_SERVICE, entry, key)
                kept = keyring.get_password(KEYCHAIN_SERVICE, entry)
            except Exception as e:  # locked, refused; each backend has its own
                raise StoreKeyError(
                    f"The system's keychain didn't take the key ({type(e).__name__}): "
                    "it stays in its file"
                ) from None
            if kept != key:
                raise StoreKeyError(
                    "The system's keychain didn't keep the key: it stays in its file"
                )
            write_private(path, f"keychain:{entry}:{_fingerprint(key)}\n")
        except BaseException:
            if _entry(path) != entry:
                _delete_entry(keyring, entry)
            raise
        return True


def move_to_file() -> bool:
    """Keep the account's key in its file again; False if it is there.

    Raises:
        StoreKeyError: The key can't be read
        OSError: The file can't be written; the key stays in the keychain
    """
    with _moving() as path:
        key, entry = store_key(), _entry(path)
        if not entry:
            return False
        write_private(path, f"{key}\n")
        try:
            keyring = _keychain()
        except StoreKeyError:
            keyring = None
        _delete_entry(keyring, entry)
        return True


@contextmanager
def _moving() -> Iterator[Path]:
    """The key's file, itself if it is a link to one, while no other process moves the key."""
    if not kept_for_user():
        raise StoreKeyError(f"The key comes from {KEY_VARIABLE}: unset it to move the account's")
    path = key_file().resolve()
    if not path.is_file():
        store_key()  # says what is missing
    with only_one_process(path.with_name(f".{path.name}.lock")):
        yield path


def _delete_entry(keyring: Any, entry: str) -> None:
    try:
        keyring.delete_password(KEYCHAIN_SERVICE, entry)
    except Exception as e:  # the key is in the file all the same
        logger.warning(
            "The entry %s %s may still be in the system's keychain, with the key: %s",
            KEYCHAIN_SERVICE,
            entry,
            type(e).__name__,
        )


#: What to do without a key
_HOW = (
    f"An encrypted store needs the key it was made with: put it there, or set {KEY_VARIABLE} to it "
    "or to file:PATH. For a new store, openssl rand -hex 32 makes one. A store without encryption "
    "is named as sqlite:///PATH"
)


def _keep_private(path: Path) -> None:
    """Take away the rights of others to the key, and say so."""
    mode = path.stat().st_mode
    if mode & 0o077:
        path.chmod(0o600)
        logger.warning("Others could read %s, the key of your stores: they can't any more", path)


def ensure_key() -> bool:
    """Make sure that there is a key for a new store; whether one was made just now.

    Raises:
        StoreKeyError: Without ``sqlcipher3``, or if the key there is can't be used
    """
    _driver()
    made = kept_for_user() and write_private(
        key_file(), secrets.token_hex(32) + "\n", replace=False
    )
    store_key()
    return made


def _driver() -> Any:
    try:
        from sqlcipher3 import dbapi2  # type: ignore[import-untyped]
    except ImportError as e:
        raise StoreKeyError(
            'Encrypted stores need the studio extra: pip install -e ".[studio]" in a checkout'
        ) from e
    return dbapi2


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
        driver = _driver()
        if key is not None and not _KEY.fullmatch(key):
            raise StoreKeyError("The store's key has 64 hexadecimal digits (0-9, a-f)")
        try:
            self._key = key or store_key()
        except StoreKeyError as e:
            raise StoreKeyError(f"{db_path} can't be opened. {e}") from None
        self.driver = driver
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
            with open(db_path, "rb") as file:  # not open with this library
                plain = file.read(len(_PLAIN_HEADER)) == _PLAIN_HEADER
            if plain:
                raise StoreKeyError(
                    f"{db_path} isn't encrypted: open it as {SQLITE_SCHEME}{db_path}, or copy it "
                    "to an encrypted store with tyrocraft store copy"
                ) from None
            raise StoreKeyError(
                f"The key from {key_place()} isn't that of {db_path}, or the file is damaged"
            ) from None
        return connection

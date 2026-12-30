"""Encrypted SQLite stores (``sqlcipher:///path``), on SQLCipher.

Imported only for such a location: the package ``sqlcipher3`` comes with the ``studio`` extra.
The key is 32 random bytes as 64 hexadecimal digits, used as they are: deriving one from a
passphrase would take longer than most reads. It is never in a message, a log or a ``repr``.

It is never written to a file either. A process takes it from :data:`KEY_VARIABLE`, else from the
keychain of the operating system if somebody moved it there (:func:`move_to_keychain`), else it
asks for it (:func:`ask_with`) and keeps it in its memory.
"""

import importlib
import logging
import os
import re
import secrets
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Union

from .nosql_engine import SQLCIPHER_SCHEME, SQLITE_SCHEME, SQLiteEngine, StoreKeyError
from .user_folder import config_folder, only_one_process, write_private

logger = logging.getLogger(__name__)

#: The environment variable with the key, or with ``file:`` and the path of a file that has it
KEY_VARIABLE = "TYROCRAFT_STORE_KEY"
#: The service that entries in the system's keychain belong to
KEYCHAIN_SERVICE = "tyrocraft"

_KEY = re.compile(r"[0-9a-fA-F]{64}")
_PLAIN_HEADER = b"SQLite format 3\x00"
_NO_KEY = "A key has 64 hexadecimal digits (0-9, a-f)"


@dataclass(frozen=True)
class KeyQuestion:
    """What somebody is asked for: the key of the store ``path``, or a ``new`` one for it.
    Without a path, nothing here can tell whether a key is the right one."""

    path: Optional[Path] = None

    @property
    def new(self) -> bool:
        """Whether the store has no data yet, so that any key will do."""
        return self.path is not None and not _has_data(self.path)

    def problem(self, key: str) -> Optional[str]:
        """Why ``key`` isn't the one, None if it is."""
        if not _KEY.fullmatch(key):
            return _NO_KEY
        if self.path is not None and not self.new:
            try:
                SQLCipherEngine(str(self.path), auto_create_dir=False, key=key).close()
            except StoreKeyError:
                return f"This isn't the key of {self.path}, or the file is damaged"
        return None


Asker = Callable[[KeyQuestion], str]


class _Memory:
    """The key that this process works with, and how it asks for it."""

    key: Optional[str] = None
    ask: Optional[Asker] = None
    lock = threading.RLock()


def ask_with(ask: Optional[Asker]) -> None:
    """How this process asks for a key that it needs and doesn't have; None: it fails then.
    ``ask`` returns a key for which :meth:`KeyQuestion.problem` finds none."""
    _Memory.ask = ask


def forget_key() -> None:
    """Ask for the key again when it is needed next."""
    _Memory.key = None


def keychain_file() -> Path:
    """Names the entry of the system's keychain that has the key, if somebody moved it there."""
    return config_folder() / "store.keychain"


def earlier_key_file() -> Optional[Path]:
    """The file in which versions before a release kept the key. It isn't read any more."""
    file = config_folder() / "store.key"
    return file if file.is_file() else None


def key_place() -> Optional[str]:
    """Where the key comes from; None: it isn't kept here, somebody enters it."""
    given = os.environ.get(KEY_VARIABLE, "").strip()
    if given.startswith("file:"):
        return f"the file {given.removeprefix('file:')}, which {KEY_VARIABLE} names"
    if given:
        return KEY_VARIABLE
    entry = _entry()
    return f"the system's keychain, as {KEYCHAIN_SERVICE} {entry}" if entry else None


def store_key(path: Union[str, Path, None] = None) -> str:
    """The key of encrypted stores, of which ``path`` is one: see above where it comes from.

    Raises:
        StoreKeyError: There is none, or it isn't one
    """
    if given := os.environ.get(KEY_VARIABLE, "").strip():
        return _from_variable(given)
    with _Memory.lock:
        if _Memory.key is None:
            if entry := _entry():
                _Memory.key = _from_keychain(entry)
            else:
                question = KeyQuestion(Path(path) if path is not None else None)
                if question.path is not None:
                    _refuse_plain(question.path)
                if _Memory.ask is None:
                    raise StoreKeyError(f"There is no key. {_how()}")
                _Memory.key = _Memory.ask(question)
        return _Memory.key


def _from_variable(given: str) -> str:
    source = KEY_VARIABLE
    if given.startswith("file:"):
        path = Path(given.removeprefix("file:"))
        source = f"The file {path} that {KEY_VARIABLE} names"
        try:
            given = path.read_text(encoding="ascii").strip()
        except (OSError, ValueError) as e:
            reason = e.strerror if isinstance(e, OSError) else "it isn't text"
            raise StoreKeyError(f"{source} can't be read: {reason}. {_how()}") from None
    if not _KEY.fullmatch(given):
        raise StoreKeyError(f"{source} has no valid key: it has 64 hexadecimal digits (0-9, a-f)")
    return given


def _how() -> str:
    """What to do without a key."""
    earlier = earlier_key_file()
    return (
        "An encrypted store needs the key it was made with: the Studio asks for it, and so do "
        f"commands in a terminal. Without anybody to ask, set {KEY_VARIABLE} to it or to "
        "file:PATH. For a new store, openssl rand -hex 32 makes one. A store without encryption "
        "is named as sqlite:///PATH" + (f". {earlier_key_hint(earlier)}" if earlier else "")
    )


def earlier_key_hint(file: Path) -> str:
    """What to do with an :func:`earlier_key_file`."""
    return (
        f"The key of projects made before is still in {file}, which isn't read any more: put it "
        "into a password manager, then delete the file"
    )


def _has_data(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def _entry() -> Optional[str]:
    """The entry of the system's keychain that has the key."""
    file = keychain_file()
    try:
        entry = file.read_text(encoding="ascii").strip()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise StoreKeyError(f"{file} can't be read: {type(e).__name__}") from None
    if not re.fullmatch(r"[0-9a-f]{16}", entry):
        raise StoreKeyError(f"{file} names no entry of the system's keychain: delete it")
    return entry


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


def _from_keychain(entry: str) -> str:
    name = f"{KEYCHAIN_SERVICE} {entry}"
    enter = f"To enter the key instead, delete {keychain_file()}"
    try:
        key = _keychain().get_password(KEYCHAIN_SERVICE, entry)
    except StoreKeyError as e:
        raise StoreKeyError(f"The key is in the system's keychain, as {name}. {e}") from None
    except Exception as e:  # locked, refused; each backend has its own
        raise StoreKeyError(
            f"The system's keychain didn't give the key, {name}: {type(e).__name__}. {enter}"
        ) from None
    if not key or not _KEY.fullmatch(key):
        raise StoreKeyError(f"The system's keychain has no key as {name}. {enter}")
    return str(key)


def move_to_keychain(key: str) -> bool:
    """Keep ``key`` in the system's keychain, for all processes of this account; False if one is
    there.

    Raises:
        StoreKeyError: There is no keychain, or it can't keep the key
        OSError: The entry's name can't be written down
    """
    if not _KEY.fullmatch(key):
        raise StoreKeyError(_NO_KEY)
    file = keychain_file()
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with only_one_process(file.with_name(f".{file.name}.lock")):
        if _entry():
            return False
        keyring, entry = _keychain(), secrets.token_hex(8)
        try:
            try:
                keyring.set_password(KEYCHAIN_SERVICE, entry, key)
                kept = keyring.get_password(KEYCHAIN_SERVICE, entry)
            except Exception as e:  # locked, refused; each backend has its own
                raise StoreKeyError(
                    f"The system's keychain didn't take the key: {type(e).__name__}"
                ) from None
            if kept != key:
                raise StoreKeyError("The system's keychain didn't keep the key")
            write_private(file, f"{entry}\n")
        except BaseException:
            if _entry() != entry:
                _delete_entry(keyring, entry)
            raise
        return True


def remove_from_keychain(key: str) -> bool:
    """Delete the key from the system's keychain; False if none is there. ``key`` shows that
    somebody has a copy: without one, the data would be lost.

    Raises:
        StoreKeyError: ``key`` is another one, or the keychain doesn't give its own
    """
    file = keychain_file()
    if not file.exists():
        return False
    with only_one_process(file.with_name(f".{file.name}.lock")):
        entry = _entry()
        if entry is None:
            return False
        if _from_keychain(entry).lower() != key.lower():
            raise StoreKeyError("This isn't the key in the system's keychain: it stays there")
        file.unlink()
        _delete_entry(_keychain(), entry)
        return True


def _delete_entry(keyring: Any, entry: str) -> None:
    try:
        keyring.delete_password(KEYCHAIN_SERVICE, entry)
    except Exception as e:
        logger.warning(
            "The entry %s %s may still be in the system's keychain, with the key: %s",
            KEYCHAIN_SERVICE,
            entry,
            type(e).__name__,
        )


def _refuse_plain(path: Path) -> None:
    """Say that a store isn't encrypted. Not while it is open here with SQLite: closing the file
    ends its locks."""
    try:
        with open(path, "rb") as file:
            plain = file.read(len(_PLAIN_HEADER)) == _PLAIN_HEADER
    except OSError:  # there is none, or opening it says what is wrong
        return
    if plain:
        raise StoreKeyError(
            f"{path} isn't encrypted: open it as {SQLITE_SCHEME}{path}, or copy it "
            "to an encrypted store with tyrocraft store copy"
        )


def ensure_key(path: Path) -> None:
    """Make sure that there is a key for the new store ``path``.

    Raises:
        StoreKeyError: Without ``sqlcipher3``, or without a key
    """
    _driver()
    store_key(path)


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
            self._key = key or store_key(None if db_path == ":memory:" else db_path)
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
            try:
                _refuse_plain(Path(db_path))
            except StoreKeyError as plain:
                raise plain from None
            place = key_place()
            raise StoreKeyError(
                f"The key{f' from {place}' if place else ''} isn't that of {db_path}, or the file "
                "is damaged"
            ) from None
        return connection

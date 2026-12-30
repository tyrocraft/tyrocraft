"""Files of this account: what belongs into no project (the key of its stores, its tokens), and
changes of files that only one process may make at a time."""

import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)


def config_folder() -> Path:
    """``$XDG_CONFIG_HOME/tyrocraft``, else ``~/.config/tyrocraft``. Not ``~/.tyrocraft``: that is
    a project itself, so a copy of it would have the key too."""
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "tyrocraft"


def write_private(path: Path, text: str, replace: bool = True) -> bool:
    """Write a file that only this account reads, in one step. Without ``replace``, a file that is
    there stays as it is, also if another process makes it just now: False then."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    new = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        if replace:
            os.replace(new, path)
        else:
            os.link(new, path)
    except FileExistsError:
        return False
    finally:
        new.unlink(missing_ok=True)
    if sys.platform != "win32":  # the new name, too, survives a power cut
        with contextlib.suppress(OSError):  # some file systems can't
            folder = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
    return True


@contextlib.contextmanager
def only_one_process(lock: Path) -> Iterator[None]:
    """A block that other processes, and other threads, wait for. ``lock`` stays as a file."""
    with lock.open("a") as file:
        if sys.platform != "win32":
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX)  # ends when the file is closed
        yield


@contextlib.contextmanager
def folder_lock(folder: Path) -> Iterator[None]:
    """Lets one thread or process at a time replace files in ``folder``. It leaves no file there,
    which would end up in Git."""
    if sys.platform == "win32":  # not supported; without a lock between processes there
        yield
        return
    import fcntl

    handle = os.open(folder, os.O_RDONLY)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError as e:  # some network file systems
            logger.warning("Can't lock %s against other processes: %s", folder, e)
        yield
    finally:
        os.close(handle)  # and with it the lock

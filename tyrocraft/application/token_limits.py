"""The setting ``max_token_days`` among all settings files that share the users.

Files in one folder have the same ``access.sqlite``: it knows the names of those that use it, and
their limits are read where they are kept. Users in a database are shared with files on other
machines, which nobody here can read: the store of the users has a copy of the limit of each.
"""

import json
import logging
import socket
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ..core.nosql_engine import NoSQLEngine, is_database, same_store, store_file
from .errors import Unavailable
from .project_settings import (
    SETTINGS_FILE,
    SettingsError,
    StudioSettings,
    latest_limits,
    load_settings,
    stored_settings,
)
from .roles import DEFAULT_GROUP

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

#: The collection in the store of the users: ``{"file": name}`` for a file beside it; for users in a
#: database ``{"file": path, "host": machine, "days": limit}``, only of files that have a limit
SETTINGS_FILES = "settings_files"
#: Of the copy of a limit that was in the store, whose file isn't known
_NOBODY = {"file": "", "host": ""}


def max_days(ctx: "AppContext") -> Optional[int]:
    """The setting ``max_token_days``: that of the server's own project counts, for every group,
    as it is kept now. Of several settings files with the same users, the lowest limit counts.
    Raises ``Unavailable`` if one can't be read."""
    project = ctx.groups.default
    path, here = project.settings_path, (project.store, project.run_store)
    users, location = project.access.store(), project.access.location
    read = path  # the file that is to blame if that fails
    try:
        project.refresh_settings(at_once=True)
        limits = [latest_limits(project.settings, path, *here).max_token_days]
        if users is not None:
            note_file(project, users)
        if is_database(project.store):
            # A process with ``assets: files`` doesn't use the settings in the store
            try:
                limits.append(_limit_in_store(project))
            except SettingsError as e:
                raise Unavailable("The server's settings in its store can't be read") from e
            limits += [copy.get("days") for copy in _copies(users)]
        elif location is not None:
            folder = Path(store_file(location)).parent
            noted = users.find(SETTINGS_FILES) if users else []
            names = {str(f["file"]) for f in noted if "host" not in f}  # with it: a copied store
            for read in (folder / name for name in sorted({SETTINGS_FILE, *names})):
                if path is not None and read == path.resolve():
                    continue
                if read.name == SETTINGS_FILE or not _moved_to_database(read):
                    limits.append(latest_limits(StudioSettings(), read, *here).max_token_days)
        return min(filter(None, limits), default=None)
    except SettingsError as e:
        # Not why: that names a path, which not everybody may see, nor in the log
        raise Unavailable(
            f"The server's settings can't be read: is {read.name if read else 'its file'} valid, "
            "and is the store that it names there?"
        ) from e


def why(ctx: "AppContext", most: int) -> str:
    """Where the limit of ``most`` days is set, for whoever is refused."""
    project = ctx.groups.default
    here = (project.settings_path, project.store, project.run_store)
    with suppress(SettingsError):  # changed since max_days read it
        if latest_limits(project.settings, *here).max_token_days == most:
            return "its setting max_token_days"
    where = "max_token_days of another settings file with the same users"
    if not is_database(project.store):
        return where
    lift = """tyrocraft settings import '{"max_token_days": null}'"""
    return f"{where}, perhaps of a machine or container that is gone: {lift} lifts it"


def _moved_to_database(path: Path) -> bool:
    """Whether the settings file has a store in a database now, and so other users."""
    return path.is_file() and is_database(load_settings(path).store or "")


def note_file(ctx: "AppContext", users: NoSQLEngine) -> None:
    """Note in the store of the ``users`` that the settings file of the server's project uses it,
    in a database with its limit as it is now. Raises ``SettingsError`` if that can't be read."""
    path = ctx.settings_path
    if path is None or not path.is_file():
        return
    if not is_database(ctx.store):
        name = {"file": path.resolve().name}
        if not users.find_one(SETTINGS_FILES, name):
            try:  # as another process reads it
                latest_limits(StudioSettings(), path, ":memory:", ctx.run_store)
            except SettingsError:  # its store isn't there yet: that would keep all from new tokens
                return
            with users.transaction():
                if not users.find_one(SETTINGS_FILES, name):
                    users.insert(SETTINGS_FILES, name)
        return
    file, own = load_settings(path), _own(path)
    # One left in a file whose settings are in the store has no effect. Not looked up in the
    # transaction: a save has the lock of that store first, and then takes the one of the users
    in_store = file.assets == "store" and file.max_token_days is not None
    in_store = in_store and stored_settings(ctx.run_store()) is not None
    noted = users.find_one(SETTINGS_FILES, own)
    if (noted or {}).get("days") == _limit_to_copy(ctx, path, in_store):
        return
    with users.transaction():
        # Read in here: else what a save has changed meanwhile would be replaced by what was before
        days = _limit_to_copy(ctx, path, in_store)
        users.delete(SETTINGS_FILES, own)
        if days is not None:
            users.insert(SETTINGS_FILES, {**own, "days": days})


def share(ctx: "AppContext", users: NoSQLEngine, again: bool = False) -> None:
    """:func:`note_file` as the store of the users is opened, and regularly in a server. A failure
    is only logged. ``again``: every few seconds, so not if that takes asking another store."""
    try:
        path = ctx.settings_path
        if again and path is not None and path.is_file() and is_database(ctx.store):
            if _names_another_store(ctx, path, load_settings(path)):
                return
        note_file(ctx, users)
    except Exception as e:  # each kind of store has errors of its own
        logger.log(
            logging.DEBUG if again else logging.WARNING,
            "The limit for new tokens isn't noted with the users: %s",
            type(e).__name__,
        )


def after_save(
    ctx: "AppContext", before: Optional[int], saved: Optional[int], everywhere: bool
) -> None:
    """Share the limit that was just ``saved``; ``before``: the one that this save replaced. A
    container has another name after each restart, so copies of ``before`` for a file at the same
    path go too.
    ``everywhere``: the limit is lifted for all files, also of machines that are gone. One that is
    still in a file counts again once a process with that file looks."""
    try:
        users = ctx.access.store()
        if users is None:
            return
        if is_database(ctx.store) and ctx.settings_path is not None:
            if everywhere:
                users.delete(SETTINGS_FILES, {})
            elif saved != before:  # so a super admin did it, who confirmed it
                file = _own(ctx.settings_path)["file"]
                users.delete(SETTINGS_FILES, {"file": file, "days": before})
                if ctx.settings.assets == "store":  # the one that was in the store
                    users.delete(SETTINGS_FILES, _NOBODY)
        note_file(ctx, users)
    except Exception as e:  # the settings are saved: this is done again with the next token
        logger.warning("The limit for new tokens isn't noted with the users: %s", type(e).__name__)


def before_leaving_store(ctx: "AppContext") -> None:
    """Copy the limit in the store before a save ends the settings there, if they aren't those of
    this process's file but of another one's. Raises ``SettingsError`` if they are damaged."""
    if not is_database(ctx.store) or ctx.settings_seen_in_file.assets == "store":
        return
    days = _limit_in_store(ctx)
    if days is None:
        return
    users = ctx.access.store(create=True)  # also for those who are added later
    assert users is not None
    with users.transaction():
        users.delete(SETTINGS_FILES, _NOBODY)
        users.insert(SETTINGS_FILES, {**_NOBODY, "days": days})


def before_joining_store(ctx: "AppContext", days: Optional[int]) -> None:
    """Refuse to replace a limit in the store that this process, with its settings in a file,
    didn't show, by a higher one or none. Raises ``SettingsError``."""
    if ctx.settings_seen_in_file.assets == "store":
        return
    # That of the server's store, not of a group's
    noted = _copies(ctx.access.store()) if ctx.group == DEFAULT_GROUP else []
    copies = [copy["days"] for copy in noted if copy["file"] == _NOBODY["file"]]
    refuse_higher(ctx, days, [_limit_in_store(ctx), *copies])


def refuse_higher(ctx: "AppContext", days: Optional[int], there: List[Optional[int]]) -> None:
    """Raise ``SettingsError`` if ``days`` would lift one of the limits that a store has."""
    kept = min(filter(None, there), default=None)
    if kept is not None and (days is None or days > kept):
        if ctx.group != DEFAULT_GROUP:  # it can't have a limit, so none to save either
            why = f"it has another project's max_token_days ({kept}): choose another store for this group"
            raise SettingsError({"store": why})
        why = f"the settings in the store have {kept}: save that, or less, and change it afterwards"
        raise SettingsError({"max_token_days": why})


def others_have_one(ctx: "AppContext") -> bool:
    """Whether lifting the limit everywhere changes more than the settings of this process: there
    are copies, or one in the store. Raises ``SettingsError`` if that one can't be read."""
    if not is_database(ctx.store):
        return False
    return bool(_copies(ctx.access.store())) or _limit_in_store(ctx) is not None


def _limit_in_store(ctx: "AppContext") -> Optional[int]:
    return limit_of(stored_settings(ctx.run_store()))


def limit_of(stored: Optional[Dict[str, Any]]) -> Optional[int]:
    """The limit in settings of a store, also if a newer version wrote them, with settings that this
    one doesn't know. Raises ``SettingsError`` if they are damaged."""
    if stored is None:
        return None
    try:
        days = json.loads(stored["settings"]).get("max_token_days")
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise SettingsError({"settings": "those in the store are damaged"}) from e
    return StudioSettings.from_dict({"max_token_days": days}).max_token_days


def _copies(users: Optional[NoSQLEngine]) -> List[Dict[str, Any]]:
    return users.find(SETTINGS_FILES) if users else []


def _own(path: Path) -> Dict[str, Any]:
    return {"file": str(path.resolve()), "host": socket.gethostname()}


def _limit_to_copy(ctx: "AppContext", path: Path, in_store: bool) -> Optional[int]:
    """The limit in the settings file, or in the store that it names. None for one in the store of
    this process (``in_store``: it has settings): everybody who shares the users finds it there."""
    file = load_settings(path)
    if _names_another_store(ctx, path, file):
        return latest_limits(file, path, ctx.store, ctx.run_store).max_token_days
    return None if in_store else file.max_token_days


def _names_another_store(ctx: "AppContext", path: Path, file: StudioSettings) -> bool:
    """Whether the ``file`` at ``path`` has its settings in another store than this process uses."""
    if file.assets != "store" or file.store is None:
        return False
    named = file.resolve_store(path.resolve().parent, file.store)
    return named is not None and not same_store(named, ctx.store)

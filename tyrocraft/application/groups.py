"""Groups: each is a project of its own, with its own store, settings, MCP configuration, worker,
scheduler and log. So nothing has to remember to keep them apart.

The group ``default`` is the server's own project. Every other one lives in the folder
``groups/<id>`` beside the users (``access.sqlite``), which also knows its name. Folders, roles and
tokens go by the ID, so a group can be renamed, and one of the same name made later has nothing
of an earlier one.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from contextvars import Context
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Optional

from ..core.escalations import EscalationStore
from ..core.nosql_engine import (
    FORMAT_COLLECTION,
    POSTGRES_SCHEME,
    SQLCIPHER_SCHEME,
    SQLITE_SCHEME,
    StoreFormatError,
    beside,
    drop_store,
    is_database,
    is_taken,
    open_store,
    resolve_store,
    same_store,
    store_exists,
    store_file,
    store_problem,
)
from ..core.nosql_engine import copy_store as copy_documents
from ..core.status_logger import QUEUED, RUNNING, SUSPENDED, WorkflowStatusLogger
from . import evaluations, models, token_limits
from .access import _bury, now
from .access import location as access_location
from .errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    Invalid,
    NotFound,
    Unauthorized,
    Unavailable,
)
from .logs import ProjectLogs, logged_for
from .project_settings import (
    SETTINGS_FILE,
    SettingsError,
    StudioSettings,
    create_served_project,
    load_settings,
    save_settings,
)
from .roles import DEFAULT_GROUP, TokenLimited, acting_as, caller
from .token_limits import SETTINGS_FILES
from .uses import USES

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)

#: How often a server looks for groups that another process made, renamed or deleted
SYNC_SECONDS = 2.0
#: How long deleting a group waits for its runs to stop
STOP_SECONDS = 10.0
#: After this time, another process goes on with deleting a group
DELETING = timedelta(minutes=2)
#: How long requests that were under way may make the folder of a deleted group again. Later,
#: whoever put it there wants it
LATE_SECONDS = 60.0
SERVER_LOG = "server.sqlite"
#: How other parts name an unfinished run
_UNFINISHED = {"$in": [QUEUED, RUNNING, SUSPENDED]}

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_ID = re.compile(r"[0-9a-f]{12}")

#: Why a request is refused whose group was deleted while it was under way
DELETED = "This group was deleted meanwhile"

#: Starts what a project does by itself (its worker, its schedules); returns how to stop it
Start = Callable[["AppContext"], Callable[[], None]]


class Groups:
    """The groups of the server whose own project is ``default``; their contexts, opened on first
    use, or all once :meth:`start` was called."""

    def __init__(self, default: "AppContext") -> None:
        self.default = default
        #: Why the projects of some groups can't be used, by ID
        self.problems: Dict[str, str] = {}
        #: Most runs at a time in all groups together (None: no limit), beside each one's own
        self.max_jobs: Optional[int] = None
        self._open: Dict[str, AppContext] = {}
        self._stops: Dict[str, Callable[[], None]] = {}
        self._start: Optional[Start] = None
        self._guard = threading.RLock()
        self._stopped = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._several = False
        self._removed: Dict[str, float] = {}  # by this process: deleted groups, and when
        self._server_log: Optional[ProjectLogs] = None

    # ------------------------------------------------------------------ which there are

    def names(self) -> Dict[str, str]:
        """The name of each group by its ID."""
        store = self.default.access.store()
        found = [d for d in store.find("groups") if not d.get("deleting")] if store else []
        self._several = bool(found)
        others = {d["group_id"]: d["name"] for d in found}
        return {DEFAULT_GROUP: DEFAULT_GROUP, **dict(sorted(others.items(), key=lambda g: g[1]))}

    @property
    def several(self) -> bool:
        """Whether there is another group than ``default``, as last seen."""
        return self._several

    def find(self, name: Any) -> str:
        """The ID of the group with this name, or ID. Raises ``NotFound``."""
        names = self.names()
        if isinstance(name, str):
            if name in names:
                return name
            for group_id, known in names.items():
                if known == name:
                    return group_id
        raise NotFound("Not found")

    def check(self, group_id: str) -> None:
        """Raise ``NotFound`` if the group was deleted, by any process, since it was opened."""
        if group_id != DEFAULT_GROUP and group_id not in self.names():
            raise NotFound(DELETED)

    def name_of(self, group_id: str) -> str:
        """The group's name. Raises ``NotFound`` if it was deleted meanwhile."""
        if (name := self.names().get(group_id)) is None:
            raise NotFound(DELETED)
        return name

    def folder(self) -> Path:
        """Where the groups are. Raises ``Unavailable`` without a place for them."""
        location = self.default.access.location
        if location is None:
            raise Unavailable("Groups need a project with a settings file or a store in a file")
        if is_database(location):  # the groups' settings files name their schemas
            path = self.default.settings_path
            if path is None:
                raise Unavailable("Groups need a project with a settings file")
            return path.resolve().parent / "groups"
        return Path(store_file(location)).parent / "groups"

    def _make_files(self, group_id: str) -> None:
        """Make the group's folder with its settings file: that of an encrypted project, or in a
        database, whose groups another machine may have made, one with the group's schema."""
        folder = self.folder() / group_id
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        if is_database(self.default.store):
            settings = StudioSettings(store=beside(self.default.store, group_id), assets="store")
            if load_settings(folder / SETTINGS_FILE) != settings:
                save_settings(folder / SETTINGS_FILE, settings)
        else:
            create_served_project(folder / SETTINGS_FILE)

    # ------------------------------------------------------------------ their projects

    def open(self, group_id: str) -> "AppContext":
        """The project of a group.

        Raises:
            NotFound: There is no such group (any more)
            Unavailable: Its project can't be opened (:attr:`problems` says why)
        """
        if group_id == DEFAULT_GROUP:
            return self.default
        with self._guard:  # deleting removes the files under it
            names = self.names()
            if group_id not in names:
                raise NotFound("Not found")
            if (known := self._open.get(group_id)) is not None:
                return known
            # Of a fresh context: neither whose request it was nor their group's log are its own
            try:
                ctx = Context().run(self._open_project, group_id)
            except Exception as e:  # damaged, without its key, its folder is gone: others go on
                if self.problems.get(group_id) != str(e):
                    Context().run(
                        logger.error, "The group %s can't be opened: %s", names[group_id], e
                    )
                self.problems[group_id] = str(e)
                raise Unavailable(
                    "The project of this group can't be opened: ask a super admin"
                ) from e
            self.problems.pop(group_id, None)
            self._open[group_id] = ctx
            return ctx

    def _open_project(self, group_id: str) -> "AppContext":
        """Open a group's project, and start it once :meth:`start` was called."""
        from .context import AppContext

        default = self.default
        if is_database(default.store):  # also when the database has moved
            if not store_exists(beside(default.store, group_id)):  # never made anew: deleted
                raise StoreFormatError("the group's data isn't in the database")
            self._make_files(group_id)
        ctx = AppContext.from_settings(settings_path=self.folder() / group_id / SETTINGS_FILE)
        ctx.join(self, group_id)
        ctx.login, ctx.run_worker = default.login, default.run_worker
        ctx.own_runs = None if default.own_runs is None else set()
        ctx.terminal_logs = default.terminal_logs
        try:
            if self._start is not None:
                self._stops[group_id] = self._start(ctx)
            else:
                ctx.check_run_store()
        except BaseException:  # what had started already ends again
            ctx.close()
            raise
        return ctx

    def every(self) -> Iterator["AppContext"]:
        """The projects of all groups that can be opened."""
        for group_id in self.names():
            try:
                yield self.open(group_id)
            except ApplicationError:
                continue

    def start(self, start: Start) -> None:
        """Open every group but ``default`` and ``start`` it, now and as groups are made."""
        self._start = start
        self._stopped.clear()
        with self._guard:  # those that somebody used before
            for group_id, ctx in list(self._open.items()):
                try:
                    self._stops[group_id] = start(ctx)
                except Exception:  # opened again below, which keeps the reason
                    logger.exception("The group %s can't be started", group_id)
                    self._close(group_id)
        self.sync()
        self._thread = threading.Thread(target=self._keep_in_sync, name="groups", daemon=True)
        self._thread.start()

    def _keep_in_sync(self) -> None:
        while not self._stopped.wait(SYNC_SECONDS):
            try:
                self.sync()
            except Exception:  # e.g. the users can't be read for a moment
                logger.exception("Looking for groups failed")

    def sync(self) -> None:
        """Start the projects of new groups, and close those of deleted ones."""
        names = self.names()
        with self._guard:
            for group_id in [g for g in self._open if g not in names]:
                self._close(group_id)
        store = self.default.access.store()
        if store:  # what was edited in the file, or a machine with the same path has lifted
            token_limits.share(self.default, store, again=True)
        for left in store.find("groups") if store else []:  # by a process that ended meanwhile
            if left.get("deleting") and left["deleting"] < (now() - DELETING).isoformat():
                self._remove(left["group_id"])
        for group_id, removed in list(self._removed.items()):
            if group_id in names or time.monotonic() - removed > LATE_SECONDS:
                self._removed.pop(group_id, None)
            elif (folder := self.folder() / group_id).exists():
                logger.warning("A late request made the folder of a deleted group: %s", folder)
                shutil.rmtree(folder, ignore_errors=True)
        for _ in self.every():
            pass
        self._start_server_log()

    def _start_server_log(self) -> None:
        """What isn't about one group belongs into a log of the server, once there are several."""
        if not self._several or self._server_log is not None or self._start is None:
            return
        location = self.server_log()
        assert location is not None
        level = self.default.settings.stored_log_level()
        self._server_log = ProjectLogs(
            None, open_store(location), level, False, process=lambda: self._several
        )

    def server_log(self) -> Optional[str]:
        """Where the server's log is."""
        location = self.default.access.location
        if location is None:
            return None
        if is_database(self.default.store):
            return beside(self.default.store, "server")
        scheme = SQLCIPHER_SCHEME if location.startswith(SQLCIPHER_SCHEME) else SQLITE_SCHEME
        return f"{scheme}{self.folder().parent / SERVER_LOG}"

    def flush_server_log(self) -> None:
        if self._server_log is not None:
            self._server_log.flush()

    def _close(self, group_id: str) -> None:
        ctx, stop = self._open.pop(group_id, None), self._stops.pop(group_id, None)
        if stop is not None:
            stop()
        if ctx is not None:
            ctx.close()

    def stop(self) -> None:
        """Close every project but ``default``."""
        self._stopped.set()
        if self._thread is not None:
            self._thread.join(5)
            self._thread = None
        with self._guard:
            self._start = None
            for group_id in list(self._open):
                self._close(group_id)
        if self._server_log is not None:
            self._server_log.stop()
            self._server_log = None

    def full(self) -> bool:
        """Whether the runs of all groups leave no room for another (:attr:`max_jobs`)."""
        if self.max_jobs is None:
            return False
        return sum(c.active_jobs() for c in self.opened()) >= self.max_jobs

    def opened(self) -> List["AppContext"]:
        """The projects that are open now, with ``default``."""
        return [self.default, *list(self._open.values())]

    # ------------------------------------------------------------------ changing them

    def _check_name(self, name: Any) -> str:
        name = name.strip().lower() if isinstance(name, str) else ""
        if not _NAME.fullmatch(name) or _ID.fullmatch(name):
            raise BadRequest(
                "A group's name has up to 40 letters, digits, - and _, and starts with a letter or "
                "digit"
            )
        if name in self.names().values():
            raise Conflict(f"There is a group {name} already")
        return str(name)

    def create(self, name: Any) -> str:
        """Make a group with an encrypted project of its own; its ID."""
        if self.default.settings.assets != "store":
            raise Conflict("A project with files is for one person: groups need a served one")
        store = self.default.access.store(create=True)
        assert store is not None
        name = self._check_name(name)
        group_id: str = uuid.uuid4().hex[:12]
        folder = self.folder() / group_id
        try:
            self._make_files(group_id)
            if is_database(self.default.store):
                open_store(beside(self.default.store, group_id)).close()
            with store.transaction():
                self._check_name(name)  # nobody took it meanwhile
                created = {"group_id": group_id, "name": name, "created_at": now().isoformat()}
                store.insert("groups", created)
                self.names()  # several now: from here on, the log of default has none of them
                self.default.access.note(store, f"made the group {name}")
        except Exception as e:
            shutil.rmtree(folder, ignore_errors=True)
            if is_database(self.default.store):
                with contextlib.suppress(Exception):
                    drop_store(beside(self.default.store, group_id))
            if isinstance(e, (OSError, StoreFormatError, SettingsError)):
                raise Unavailable(f"The project of the group can't be made: {e}") from e
            raise
        self.sync()
        return group_id

    def rename(self, name: str, new_name: Any) -> str:
        group_id = self.find(name)
        if group_id == DEFAULT_GROUP:
            raise Conflict("The group default keeps its name")
        new_name, store = self._check_name(new_name), self.default.access.store()
        assert store is not None
        with store.transaction():
            name = self.name_of(group_id)  # as it is now
            self._check_name(new_name)
            store.update("groups", {"group_id": group_id}, {"name": new_name})
            self.default.access.note(store, f"renamed the group {name} to {new_name}")
        return group_id

    def delete(self, group_id: str) -> None:
        """Stop a group's runs, take away its roles and tokens, and remove its data."""
        name, store = self.name_of(group_id), self.default.access.store()
        assert store is not None
        try:
            ctx: Optional[AppContext] = self.open(group_id)
        except Unavailable:  # damaged: there is nothing to stop
            ctx = None
        # From here on it is gone for everybody, and other processes close it (sync)
        with store.transaction():
            store.update("groups", {"group_id": group_id}, {"deleting": now().isoformat()})
            for user in store.find("users"):
                if group_id in user["groups"]:
                    left = {g: r for g, r in user["groups"].items() if g != group_id}
                    store.update("users", {"user_id": user["user_id"]}, {"groups": left})
            _bury(store, {"only_group": group_id})
            store.delete("sessions", {"only_group": group_id})
            self.default.access.note(store, f"deleted the group {name}")
        if ctx is not None:
            try:
                _stop_runs(ctx)
            except Exception:  # its store broke: its files go all the same
                # Not in the log of the group whose page it was done on
                Context().run(
                    logger.error, "The runs of the group %s can't be stopped", name, exc_info=True
                )
        self._remove(group_id)
        self.sync()

    def _remove(self, group_id: str) -> None:
        """Delete the files of a group that is being deleted, then its record: if that fails,
        :meth:`sync` tries again."""
        folder = self.folder() / group_id
        with self._guard:
            self._close(group_id)
            if is_database(self.default.store):
                try:
                    drop_store(beside(self.default.store, group_id))
                except Exception:
                    logger.exception("The data of a deleted group can't be removed")
                    return
            shutil.rmtree(folder, ignore_errors=True)
        store = self.default.access.store()
        if folder.exists() or store is None:
            logger.error("The files of a deleted group can't be removed: %s", folder)
            return
        store.delete("groups", {"group_id": group_id})
        self._removed[group_id] = time.monotonic()


#: What a request is answered with also if its group is gone
REFUSED = (Unauthorized, Forbidden, NotFound)
#: Operations and routes whose changes aren't in the group's own data: they stay done when it is
#: deleted right after, or are about that. Not ``copy_assets``, as it also imports into the group
NOT_IN_GROUP = frozenset(
    """
    create_group rename_group delete_group copy_workflow copy_store
    add_user disable_user enable_user remove_user set_role login_link
    create_token revoke_token activity_seen end_login log_in log_out set_preferences""".split()
)


@contextlib.contextmanager
def acting_in(ctx: "AppContext", operation: str = "") -> Iterator[None]:
    """A block that acts in the project's group: if it is deleted before or meanwhile, it raises
    ``NotFound``, whatever error that led to; that the caller may not do it stays the answer. Also
    without an error: a file that another process deleted can be written to as long as it is open.
    Deleting marks the group before it removes anything, so what was stored in a group that is
    still there afterwards was stored before. An ``operation`` of :data:`NOT_IN_GROUP` stays done.
    Of ``default``, which stays, only the name is asked: the store-only commands have a context
    without groups."""
    if ctx.group == DEFAULT_GROUP:
        yield
        return
    ctx.groups.check(ctx.group)
    try:
        yield
    except REFUSED:
        raise
    except Exception as e:
        try:
            ctx.groups.check(ctx.group)
        except NotFound as gone:
            raise gone from e
        raise
    if operation not in NOT_IN_GROUP:
        ctx.groups.check(ctx.group)


def _stop_runs(ctx: "AppContext") -> None:
    """Cancel every unfinished run of a project, and wait a while until they have stopped."""
    store = ctx.run_store()
    runs = WorkflowStatusLogger(store=store).runs_collection
    asked = EscalationStore(store)
    for run in store.find(runs, {"status": _UNFINISHED}):
        try:
            asked.cancel_run(run["run_id"], caller().name)
        except Exception as e:  # it ended just now
            logger.info("Run %s: %s", run["run_id"], e)
    for evaluation in evaluations._active(store):
        evaluations._stop(store, evaluation["run_id"])
    deadline = time.monotonic() + STOP_SECONDS
    while time.monotonic() < deadline and store.count("jobs", {"status": "claimed"}):
        time.sleep(0.05)


# ---------------------------------------------------------------------- use cases


def list_groups(ctx: "AppContext") -> models.GroupList:
    """The groups in which the caller has a role, with how many requests wait there."""
    from .escalations import list_escalations

    person, groups = caller(), ctx.groups
    listed = []
    for group_id, name in groups.names().items():
        role = person.role_in(group_id)
        if role is None:
            continue
        problem, count = None, 0
        try:
            count = list_escalations(groups.open(group_id), limit=1).open_count
        except ApplicationError as e:
            problem = groups.problems.get(group_id, e.message)
        except Exception as e:  # its store broke while it was open
            problem = str(e) or type(e).__name__
        if problem is not None and (person.limited or not person.super_admin):
            problem = "The project of this group can't be opened: ask a super admin"
        listed.append(
            models.Group(name=name, group_id=group_id, role=role, open_count=count, problem=problem)
        )
    return models.GroupList(groups=listed)


def _manages() -> None:
    if caller().limited:
        raise TokenLimited("A limited token can't manage groups")


def _group(ctx: "AppContext", group_id: str) -> models.Group:
    name = ctx.groups.name_of(group_id)
    role = caller().role_in(group_id) or "none"
    return models.Group(name=name, group_id=group_id, role=role, open_count=0, problem=None)


def create_group(ctx: "AppContext", name: Any) -> models.Group:
    """Make a group with a project of its own. Raises ``BadRequest``, ``Conflict``,
    ``Unavailable`` (its store can't be made)."""
    _manages()
    return _group(ctx, ctx.groups.create(name))


def rename_group(ctx: "AppContext", name: str, new_name: Any) -> models.Group:
    """Give a group another name. Raises ``NotFound``, ``BadRequest``, ``Conflict``."""
    _manages()
    return _group(ctx, ctx.groups.rename(name, new_name))


def delete_group(ctx: "AppContext", name: str, confirm: Any) -> models.Deleted:
    """Stop a group's runs and delete all of its data. ``confirm``: its name once more.

    Raises:
        NotFound: No such group
        BadRequest: ``confirm`` isn't its name
        Conflict: It is ``default``, the server's own project
    """
    _manages()
    group_id = ctx.groups.find(name)
    if group_id == DEFAULT_GROUP:
        raise Conflict("The group default is the server's own project and stays")
    if confirm != ctx.groups.name_of(group_id):
        raise BadRequest("confirm has to be the group's name: deleting it can't be undone")
    ctx.groups.delete(group_id)
    return models.Deleted(deleted=True)


def copy_server(ctx: "AppContext", target: Any, dry_run: bool = False) -> models.StoreCopied:
    """Copy the project to a new store ``target``, and with it the users with their roles
    and tokens, and the project of every group, to the places that belong to that store. Browsers
    have to log in anew. Everything is looked at first; if something fails later, what was made is
    removed again.

    Raises:
        BadRequest: ``target`` is no store location, or this is the project of a group
        Conflict: The users are there already, as the new store is beside the old one
        Invalid: A target can't be made, or exists already
        Unavailable: The project of a group can't be opened
    """
    from .assets import copy_store, count_documents

    if ctx.group != DEFAULT_GROUP:
        raise BadRequest("Copy the whole server from the project of the group default")
    if not isinstance(target, str) or not target.strip():
        raise BadRequest("target must be a store location")
    place = resolve_store(ctx.root, target.strip())
    assert place is not None
    if store_file(place) == ":memory:":
        raise BadRequest("Users and groups can't be copied to a store in memory")
    if problem := store_problem(place, creatable=True):
        raise Invalid(f"Target store: {problem}")
    schemes = (SQLCIPHER_SCHEME, SQLITE_SCHEME, POSTGRES_SCHEME)
    if ctx.store.startswith(SQLCIPHER_SCHEME) and not place.startswith(schemes):
        raise Invalid(  # nobody would notice that the copy isn't
            "Target store: this server is encrypted. Write sqlcipher:///PATH, or sqlite:///PATH "
            "for a copy that everybody with its files can read"
        )
    users, users_place = ctx.access.store(), access_location(None, place)
    assert users_place is not None and ctx.access.location is not None
    if same_store(users_place, ctx.access.location):
        raise Conflict(
            "The users and groups stay where they are, as the new store is beside the old one: "
            "copy the project alone"
        )
    names = ctx.groups.names()
    projects = {g: ctx.groups.open(g) for g in names if g != DEFAULT_GROUP}
    places = {g: _place_beside(place, g) for g in projects}
    copy_store(ctx, target, dry_run=True)  # looks at it
    for other in (place, users_place):  # before anything is written
        _check_free(other)
    for other in places.values():
        _check_free(other, of_group=True)
    made: List[str] = []

    def copy(source: "AppContext", to: str) -> Dict[str, int]:
        with logged_for(source):
            if dry_run:  # the folders of the groups aren't there yet
                return count_documents(source)
            made.append(to)
            return copy_store(source, to).copied

    counts: Dict[str, int] = {}
    try:
        copied = copy(ctx, place)
        groups = {}
        for group_id, project in projects.items():
            if not dry_run and not is_database(place):
                made.append(places[group_id])
                folder = Path(store_file(places[group_id])).parent
                folder.mkdir(mode=0o700, parents=True)
                kept = StudioSettings(
                    store=f"{_store_scheme(places[group_id])}studio.sqlite", assets="store"
                )
                save_settings(folder / SETTINGS_FILE, kept)
            groups[names[group_id]] = copy(project, places[group_id])
        if users is not None:
            if dry_run:
                counts = {c: users.count(c) for c in users.list_collections()}
                counts["tokens"] = counts.get("tokens", 0) - users.count("tokens", {"local": True})
            else:
                made.append(users_place)
                counts = _copy_users(users, users_place)
            counts = {c: n for c, n in counts.items() if n and c not in _NOT_MOVED}
    except BaseException:
        if not dry_run:
            for one in made:
                _remove_copy(one, place)
        raise
    return models.StoreCopied(
        dry_run=bool(dry_run),
        copied=copied,
        source=ctx.store,
        target=place,
        users=counts,
        groups=groups,
    )


#: In the store of the users: logins of browsers, where logins were used, and which settings files
#: share the users, stay with the old server
_NOT_MOVED = ("sessions", "links", USES, SETTINGS_FILES, FORMAT_COLLECTION)


def _place_beside(place: str, group_id: str) -> str:
    """Where the project of a group is that belongs to the store ``place``."""
    if is_database(place):
        return beside(place, group_id)
    folder = Path(store_file(place)).parent / "groups" / group_id
    return f"{_store_scheme(place)}{folder / 'studio.sqlite'}"


def _store_scheme(place: str) -> str:
    """The scheme of the files that belong to ``place``: encrypted if it is."""
    return SQLCIPHER_SCHEME if place.startswith(SQLCIPHER_SCHEME) else SQLITE_SCHEME


def _check_free(place: str, of_group: bool = False) -> None:
    """Raise unless nothing at all is there, so that what a failed copy removes is its own."""
    if is_database(place):
        if is_taken(place):
            raise Invalid("Target store: its schema, or one that belongs to it, exists already")
        return
    file = Path(store_file(place))
    taken = file.parent if of_group else file
    if taken.exists() or taken.is_symlink():
        raise Invalid(f"Target store: there is {taken} already")


def _copy_users(users: Any, place: str) -> Dict[str, int]:
    if not is_database(place):
        os.close(os.open(store_file(place), os.O_CREAT | os.O_EXCL, 0o600))
    with open_store(place, auto_create_dir=False) as there, there.transaction():
        counts = copy_documents(users, there)
        for collection in ("sessions", "links", USES, SETTINGS_FILES):
            there.delete(collection, {})
        local = there.delete("tokens", {"local": True})  # for the commands on this machine
        counts["tokens"] = counts.get("tokens", 0) - local
    return counts


def _remove_copy(place: str, project: str) -> None:
    """Remove a store that was made by a copy which failed."""
    with contextlib.suppress(Exception):
        if is_database(place):
            drop_store(place)
            return
        file = Path(store_file(place))
        for one in (file, *(file.with_name(f"{file.name}{end}") for end in ("-wal", "-shm"))):
            one.unlink(missing_ok=True)
        if file.parent != Path(store_file(project)).parent:  # a group's folder
            shutil.rmtree(file.parent, ignore_errors=True)


def copy_workflow(
    ctx: "AppContext", file: str, to_group: str, name: Optional[str] = None
) -> models.SavedWorkflow:
    """Copy a workflow to another group, as a new file there, with the schemas and prompts it
    refers to in it. The caller needs to be creator there.

    Raises:
        NotFound: No such workflow, or no role in such a group
        Forbidden: The role there is too low
        Conflict: There is a file of that name
        Invalid: References that resolve to nothing, or it isn't valid there
    """
    from .workflows import export_workflow, save_workflow

    target_id = ctx.groups.find(to_group)
    person = caller()
    person.check("save_workflow", target_id)
    exported = export_workflow(ctx, file, "self_contained")
    target = ctx.groups.open(target_id)
    if name is None:
        name = file.removeprefix("prebuilt:").rpartition("/")[2]
    text = json.dumps(json.loads(exported.content), indent=2)
    try:
        with acting_as(person), logged_for(target), acting_in(target):
            if name in target.workflow_files():  # in a store, saving would make a new revision
                raise Conflict(f"There is a workflow {name} in the group already")
            return save_workflow(target, name, text.encode("utf-8"), None, person.name)
    except Invalid as e:
        raise Invalid(f"It isn't valid there: {e.message}", e.errors) from e

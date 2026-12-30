"""Users, their roles and personal tokens, in a store of their own (:class:`Access`).

The store is ``access.sqlite`` beside the settings file, not the project's own: that one gets
copied and belongs to one group. Of a token only the SHA-256 is kept: it is random, so a slow
password hash wouldn't add anything. What is changed, and by whom, is kept in ``changes``.
"""

import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from contextvars import Context
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple, Union

from ..core.escalations import EscalationStore
from ..core.nosql_engine import (
    SQLCIPHER_SCHEME,
    SQLITE_SCHEME,
    NoSQLEngine,
    beside,
    is_database,
    is_open_store,
    is_sqlite_store,
    open_store,
    store_exists,
    store_file,
)
from ..core.user_folder import only_one_process
from . import addresses, models, uses, visibility
from .errors import (
    ApplicationError,
    BadRequest,
    Conflict,
    Forbidden,
    NotFound,
    Unauthorized,
    Unavailable,
)
from .logs import logged_for
from .project_settings import SETTINGS_FILE, SettingsError, StudioSettings, latest_limits
from .roles import (
    ADMIN,
    GROUP_ROLES,
    SUPER_ADMIN,
    Caller,
    TokenLimited,
    acting_as,
    at_least,
    caller,
    confirm,
    confirm_login,
)

if TYPE_CHECKING:
    from .context import AppContext

#: An unfinished run's record, with the project it is in
_RunOf = Tuple["AppContext", Dict[str, Any]]

logger = logging.getLogger(__name__)

ACCESS_FILE = "access.sqlite"
#: How every personal token starts, so that people and secret scanners recognise one
TOKEN_PREFIX = "tyro_"
#: How long a token is valid unless it says otherwise, or ``max_token_days`` is less
TOKEN_DAYS = 90
NEVER = "never"
#: How many users a project can get whose workflows and settings are files
FILE_PROJECT_USERS = 1
MOVING = (
    "https://github.com/tyrocraft/tyrocraft/blob/main/docs/guide/stores.md"
    "#from-a-project-with-files-to-a-served-one"
)
#: A role to take away the one there is
NO_ROLE = "none"
#: ``last_used_at`` is written at most this often per token
_USE_NOTED_EVERY = timedelta(minutes=5)

#: A browser's session ends after this long without use, and at the latest after that
SESSION_IDLE, SESSION_LONGEST = timedelta(hours=12), timedelta(days=30)
#: How long a one-time login link works
LINK_LASTS = timedelta(minutes=15)

_USER_NAME = re.compile(r"[a-z0-9][a-z0-9._@+-]{0,99}")


def now() -> datetime:
    return datetime.now(UTC)


def location(settings_path: Optional[Path], store: str) -> Optional[str]:
    """Where a project's :class:`Access` is: beside its settings, else beside its store;
    encrypted if the store is, with the same key."""
    if is_database(store):  # for every machine that uses it
        return beside(store, "access")
    scheme = SQLCIPHER_SCHEME if store.startswith(SQLCIPHER_SCHEME) else SQLITE_SCHEME
    if settings_path is not None:
        return f"{scheme}{settings_path.resolve().parent / ACCESS_FILE}"
    file = store_file(store)
    return None if file == ":memory:" else f"{scheme}{Path(file).parent / ACCESS_FILE}"


def digest(secret: str) -> str:
    """What is kept of a token."""
    return hashlib.sha256(secret.encode("utf-8", "surrogatepass")).hexdigest()


def _is_past(moment: Optional[str]) -> bool:
    return moment is not None and datetime.fromisoformat(moment) <= now()


def _after(moment: str, time: timedelta) -> str:
    return (datetime.fromisoformat(moment) + time).isoformat()


def _session_over(session: Dict[str, Any]) -> bool:
    return (
        _is_past(_after(session["last_used_at"], SESSION_IDLE))
        or _is_past(_after(session["created_at"], SESSION_LONGEST))
        or _is_past(session["token_expires"])
    )


def session_name(session: Dict[str, Any]) -> str:
    """How people and the API call a session: nobody can get the cookie from it."""
    return str(session["hash"])[:12]


def _as_it_is(location: str) -> str:
    """The users of a project that went back to an unencrypted store stay encrypted."""
    if is_database(location):
        return location
    file = Path(store_file(location))
    if location.startswith(SQLCIPHER_SCHEME) or not file.stat().st_size or is_sqlite_store(file):
        return location
    return f"{SQLCIPHER_SCHEME}{file}"


def _encrypt(location: str) -> bool:
    """Encrypt the users of a project that was moved to an encrypted store; whether it did.

    Raises:
        Unavailable: Another process uses them: what it writes meanwhile would be lost
    """
    file = Path(store_file(location))
    if not location.startswith(SQLCIPHER_SCHEME):
        return False
    with only_one_process(file.with_name(f".{file.name}.lock")):  # look, convert and replace
        if not file.stat().st_size or is_open_store(file) or not is_sqlite_store(file):
            return False
        plain = sqlite3.connect(file, isolation_level=None, timeout=5)
        try:
            # Only possible without other connections; it folds the -wal into the file, too
            if plain.execute("PRAGMA journal_mode = DELETE").fetchone()[0] != "delete":
                raise sqlite3.OperationalError("in use")
            plain.execute("BEGIN EXCLUSIVE")
            documents: Dict[str, List[Dict[str, Any]]] = {}
            for collection, text in plain.execute("SELECT collection, doc FROM documents"):
                documents.setdefault(collection, []).append(json.loads(text))
            new = file.with_name(f".{file.name}.encrypted")
            new.unlink(missing_ok=True)
            os.close(os.open(new, os.O_CREAT, 0o600))
            with open_store(f"{SQLCIPHER_SCHEME}{new}") as encrypted, encrypted.transaction():
                for collection, found in documents.items():
                    encrypted.drop_collection(collection)  # the new store has its format already
                    encrypted.insert_many(collection, found, keep_metadata=True)
            with new.open("rb") as written:
                os.fsync(written.fileno())
            os.replace(new, file)
        except sqlite3.OperationalError as e:
            # Not where it is: this also answers requests whose token isn't checked yet
            raise Unavailable(
                f"{file.name} has to be encrypted, as the project's store is, but another process uses "
                f"it ({e}): stop the Studio and all commands of the project first"
            ) from e
        finally:
            plain.close()
    logger.info("%s is encrypted now, as the project's store", file)
    return True


class Access:
    """The store of users and tokens at ``location`` (None: this server has no place for one).

    It is created with the first user, so nothing changes for a project without users.
    """

    def __init__(self, location: Optional[str]) -> None:
        self.location = location
        self._guard = threading.Lock()
        self._opened: Optional[Tuple[Any, NoSQLEngine]] = None
        #: Where the logins are used
        self.uses = uses.Uses(self.store)

    def _file(self) -> Optional[Tuple[int, int]]:
        """Which file the store is now; None: there is none."""
        if self.location is not None and is_database(self.location):
            return (0, 0) if self._opened or store_exists(self.location) else None
        try:
            found = os.stat(store_file(self.location or ""))
        except OSError:
            return None
        return found.st_dev, found.st_ino

    def store(self, create: bool = False) -> Optional[NoSQLEngine]:
        """The store; None if there is none yet, unless ``create``.

        Raises:
            Unavailable: ``create`` without a location
        """
        if self.location is None:
            if create:
                raise Unavailable("Users need a project with a settings file or a store in a file")
            return None
        outdated: Optional[NoSQLEngine] = None
        try:
            with self._guard:
                found = self._file()
                if self._opened and self._opened[0] != found:  # deleted or replaced meanwhile
                    outdated, self._opened = self._opened[1], None
                if found is None:
                    if not create:
                        return None
                    if not is_database(self.location):
                        path = Path(store_file(self.location))
                        path.parent.mkdir(parents=True, exist_ok=True)
                        # Nobody else reads who has access
                        os.close(os.open(path, os.O_CREAT, 0o600))
                    found = self._file() or (0, 0)
                if self._opened is None:
                    if _encrypt(self.location):
                        found = self._file()
                    self._opened = (
                        found,
                        open_store(_as_it_is(self.location), auto_create_dir=False),
                    )
                return self._opened[1]
        finally:
            if (
                outdated is not None
            ):  # without the guard: it waits for a transaction that may need it
                outdated.close()

    def close(self) -> None:
        with self._guard:
            opened, self._opened = self._opened, None
        if opened:
            opened[1].close()

    # ------------------------------------------------------------------ reading

    def users(self) -> List[Dict[str, Any]]:
        store = self.store()
        return sorted(store.find("users"), key=lambda u: str(u["name"])) if store else []

    def user(self, name: Any) -> Dict[str, Any]:
        """The user called ``name``. Raises ``NotFound``."""
        store = self.store()
        found = store.find_one("users", {"name": str(name).strip().lower()}) if store else None
        if found is None:
            raise NotFound(f"There is no user {name!r}")
        return found

    # ------------------------------------------------------------------ who calls

    def authenticate(self, token: str) -> Caller:
        """The user of a personal ``token``, as they are now.

        Raises:
            Unauthorized: It is unknown, revoked or expired, it doesn't work from where the request
                comes from, or its user is disabled
        """
        store = self.store()
        found = store.find_one("tokens", {"hash": digest(token)}) if store else None
        if store is None or found is None:
            ended = store.find_one(uses.ENDED, {"hash": digest(token)}) if store else None
            if ended is not None and not ended.get("local"):
                self.uses.note(uses.TOKEN, ended["token_id"], ended["user_id"], 1, uses.ENDED_TOKEN)
            raise Unauthorized("This token isn't valid: it is misspelled or was revoked")
        if _is_past(found["expires_at"]):
            self.uses.note(uses.TOKEN, found["token_id"], found["user_id"], 1, uses.ENDED_TOKEN)
            raise Unauthorized(
                "This token has expired. Ask a super admin for a login link, and create another one"
            )
        self._check_place(found.get("only_from"), found["token_id"], found["user_id"])
        person = self.person(found["user_id"], found["only_group"], found["max_role"])
        # Read after the user: whoever becomes super admin loses their tokens in the same moment
        if not store.find_one("tokens", {"token_id": found["token_id"]}):
            raise Unauthorized("This token isn't valid: it is misspelled or was revoked")
        used = found["last_used_at"]
        if used is None or _is_past(_after(used, _USE_NOTED_EVERY)):
            store.update_one(
                "tokens", {"token_id": found["token_id"]}, {"last_used_at": now().isoformat()}
            )
        person = replace(person, token_id=found["token_id"], only_from=found.get("only_from"))
        self.uses.of(person)
        return person

    def _check_place(
        self, only_from: Optional[List[str]], token_id: Optional[str], user_id: str
    ) -> None:
        """Raise ``Unauthorized`` unless the request comes from one of these addresses, which has
        to be known then. ``token_id``: the token of the login, whose user is warned."""
        here = uses.place()
        address = here.address if here else None
        if addresses.allows(only_from, address):
            return
        if token_id is not None:
            self.uses.note(uses.TOKEN, token_id, user_id, 1, uses.ELSEWHERE)
        raise Unauthorized(
            f"This login only works from certain addresses, not from {address or 'an unknown one'}"
        )

    def by_name(self, name: str) -> Caller:
        """The user whom a trusted proxy names, as they are now.

        Raises:
            Forbidden: There is no such user here, or they are disabled
        """
        try:
            person = replace(self.person(self.user(name)["user_id"]), by_proxy=True)
        except (NotFound, Unauthorized):
            raise Forbidden(
                f"You are logged in as {name}, but may not use this Studio: ask an admin to add "
                "or enable you"
            ) from None
        self.uses.of(person)
        return person

    def person(
        self, user_id: str, only_group: Optional[str] = None, max_role: Optional[str] = None
    ) -> Caller:
        """The user with ``user_id`` as they are now, with a token's limits.

        Raises:
            Unauthorized: They were removed or disabled
        """
        store = self.store()
        user = store.find_one("users", {"user_id": user_id}) if store else None
        if user is None or user["disabled"]:
            raise Unauthorized("This user is disabled or was removed: ask an admin")
        return Caller(
            user["name"], user_id, user["super_admin"], user["groups"], only_group, max_role
        )

    def studio_id(self) -> str:
        """A name for this server, for its cookies: a browser shares them between ports."""
        store = self.store()
        found = store.find_one("server", {}) if store else None
        return str(found["id"]) if found else ""

    def start_session(
        self,
        caller: Caller,
        replaces: Optional[str] = None,
        token_expires: Optional[str] = None,
        by_link: bool = False,
    ) -> str:
        """A new session for ``caller``: its random ID for the browser's cookie. The session the
        browser had (``replaces``) ends. ``by_link``: they just followed a one-time link."""
        session_id, store = secrets.token_urlsafe(32), self.store(create=True)
        assert store is not None
        moment = now()
        with store.transaction():
            # Revoked since it was looked up, or its group deleted: the session wouldn't work
            if caller.token_id and not store.find_one("tokens", {"token_id": caller.token_id}):
                raise Unauthorized("The token of this login was revoked just now")
            if replaces:
                store.delete("sessions", {"hash": digest(replaces)})
            for old in store.find("sessions"):
                if _session_over(old):
                    store.delete("sessions", {"hash": old["hash"]})
            if not store.find_one("server", {}):
                store.insert("server", {"id": uuid.uuid4().hex[:8]})
            store.insert(
                "sessions",
                {
                    "hash": digest(session_id),
                    "user_id": caller.user_id,
                    "token_id": caller.token_id,
                    "token_expires": token_expires,
                    "by_link": by_link,
                    "only_group": caller.only_group,
                    "max_role": caller.max_role,
                    "only_from": caller.only_from,
                    "created_at": moment.isoformat(),
                    "last_used_at": moment.isoformat(),
                },
            )
        return session_id

    def session(self, session_id: str) -> Caller:
        """Whose session it is, as they are now.

        Raises:
            Unauthorized: It has ended: by time or logout, with its token, or its user is disabled;
                or its token doesn't work from where the request comes from
        """
        store = self.store()
        found = store.find_one("sessions", {"hash": digest(session_id)}) if store else None
        if store is None or found is None or _session_over(found):
            raise Unauthorized("Your session has ended: log in again")
        only_from = found.get("only_from")
        if found["token_id"]:
            token = store.find_one("tokens", {"token_id": found["token_id"]})
            if token is None or _is_past(token["expires_at"]):  # it may end earlier than it did
                raise Unauthorized("Your session has ended: log in again")
            only_from = addresses.common(only_from, token.get("only_from"))
        self._check_place(only_from, found["token_id"], found["user_id"])
        person = self.person(found["user_id"], found["only_group"], found["max_role"])
        if not store.find_one("sessions", {"hash": found["hash"]}):  # as with tokens
            raise Unauthorized("Your session has ended: log in again")
        if _is_past(_after(found["last_used_at"], _USE_NOTED_EVERY)):
            store.update_one(
                "sessions", {"hash": found["hash"]}, {"last_used_at": now().isoformat()}
            )
        # Whoever just followed a one-time link has no token at hand, and proved who they are
        by_link = found.get("by_link", not found["token_id"])  # not there: an earlier version's
        fresh = by_link and not _is_past(_after(found["created_at"], LINK_LASTS))
        login_id = session_name(found)
        person = replace(
            person,
            token_id=found["token_id"],
            only_from=only_from,
            login_id=login_id,
            confirmed=fresh,
        )
        self.uses.of(person)
        return person

    def end_session(self, session_id: str) -> None:
        if store := self.store():
            store.delete("sessions", {"hash": digest(session_id)})

    def add_link(
        self,
        user_id: str,
        made_with: Optional[str] = None,
        only_from: Optional[List[str]] = None,
    ) -> Tuple[str, str]:
        """A code that logs the user in once, and until when it works. ``made_with``: the ID of
        their token that made it, with which the login ends. ``only_from``: where it works."""
        code, store = secrets.token_urlsafe(32), self.store(create=True)
        assert store is not None
        until = (now() + LINK_LASTS).isoformat()
        with store.transaction():
            for old in store.find("links"):
                if _is_past(old["expires_at"]):
                    store.delete("links", {"hash": old["hash"]})
            link = {"hash": digest(code), "user_id": user_id, "expires_at": until}
            store.insert("links", {**link, "made_with": made_with, "only_from": only_from})
        return code, until

    def check_link(self, code: str) -> None:
        """Raise ``Unauthorized`` if ``code`` doesn't work from where the request comes from. It
        isn't used up then. Not in a transaction, which would take back that this is noted."""
        store = self.store()
        found = store.find_one("links", {"hash": digest(code)}) if store else None
        if found and not _is_past(found["expires_at"]):
            place = found.get("only_from"), found.get("made_with"), found["user_id"]
            self._check_place(*place)

    def use_link(self, code: str) -> Caller:
        """The user of a one-time ``code``, which doesn't work again. Raises ``Unauthorized``."""
        store = self.store()
        found = None
        if store:
            with store.transaction():
                found = store.find_one("links", {"hash": digest(code)})
                store.delete("links", {"hash": digest(code)})
        if found is None or _is_past(found["expires_at"]):
            raise Unauthorized(
                "This link was used already or has expired. For another one, start the Studio "
                "again, or run: tyrocraft users link NAME"
            )
        return replace(
            self.person(found["user_id"]),
            token_id=found.get("made_with"),
            only_from=found.get("only_from"),
        )

    def person_name(self, user_id: str) -> str:
        """The name of a user, also of one who is disabled."""
        store = self.store()
        found = store.find_one("users", {"user_id": user_id}) if store else None
        return str(found["name"]) if found else "somebody who was removed"

    # ------------------------------------------------------------------ writing

    def note(self, store: NoSQLEngine, change: str, user_id: Optional[str] = None) -> None:
        """Keep ``change`` with who made it; ``user_id``: whose access it is about, who may see it
        too (:func:`token_changes`)."""
        by = caller()
        name = by.name if by.user_id else f"{by.name} (on the server)"
        noted = {"at": now().isoformat(), "by": name, "change": change, "user_id": user_id}
        store.insert("changes", noted)
        # About the server, not the group whose page it was done on: its creators read its log
        Context().run(logger.info, "%s: %s", name, change)

    def add_token(
        self,
        store: NoSQLEngine,
        user: Dict[str, Any],
        name: str,
        expires_at: Optional[datetime],
        only_group: Optional[str] = None,
        max_role: Optional[str] = None,
        local: bool = False,
        made_with: Optional[str] = None,
        made_by: Optional[Dict[str, Any]] = None,
        only_from: Optional[List[str]] = None,
    ) -> models.NewToken:
        """Store a new token; the only time that it is known. ``local``: for the commands on the
        server (:func:`renew_local_token`). ``made_with``: the ID of the token it ends with.
        ``made_by``: who made it from where, if its user should hear of it."""
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        document = {
            "token_id": uuid.uuid4().hex[:12],
            "name": name,
            "user": user["name"],
            "user_id": user["user_id"],
            "hash": digest(token),
            "created_at": now().isoformat(),
            "last_used_at": None,
            "expires_at": expires_at and expires_at.isoformat(),
            "only_group": only_group,
            "max_role": max_role,
            "local": local,
            "made_with": made_with,
            "made_by": made_by,
            "only_from": only_from,
        }
        store.insert("tokens", document)
        return models.NewToken(token=token, **_token(document, {}).model_dump())


# ---------------------------------------------------------------------- use cases: users


def _unlimited() -> Caller:
    """The caller, who manages users or tokens. Raises ``Forbidden`` with a limited token."""
    person = caller()
    if person.limited:
        raise TokenLimited("A limited token can't manage users or tokens")
    return person


@contextmanager
def _changing(ctx: "AppContext", store: NoSQLEngine, operation: str) -> Iterator[Caller]:
    """A transaction for ``operation``, called by the caller as they are in it. Since the request
    came in, their login may have ended or their role changed.

    Raises:
        ApplicationError: They may not do it any more
    """
    with store.transaction():
        person = caller()
        if person.again is not None:
            person = person.again()
            person.check(operation, ctx.group)
        with acting_as(person):
            yield _unlimited()


def _role(role: Any) -> str:
    if role not in (*GROUP_ROLES, SUPER_ADMIN):
        raise BadRequest(f"Unknown role {role!r}: choose {', '.join(GROUP_ROLES)} or {SUPER_ADMIN}")
    return str(role)


def _keep_a_super_admin(store: NoSQLEngine, user: Dict[str, Any]) -> None:
    """Raise ``Conflict`` if ``user`` is the only super admin who can log in."""
    left = [u for u in store.find("users", {"super_admin": True}) if not u["disabled"]]
    if [u["user_id"] for u in left] == [user["user_id"]]:
        raise Conflict(f"{user['name']} is the last super admin: make somebody else one first")


def _release_claims(ctx: "AppContext", name: str) -> None:
    """Open what a user holds in the Inboxes of groups in which they can't answer (any more)."""
    for project in ctx.groups.every():
        _release_claims_in(project, name)


def _release_claims_in(ctx: "AppContext", name: str) -> None:
    try:
        ctx.access.person(ctx.access.user(name)["user_id"]).check("act_on_escalation", ctx.group)
        return
    except ApplicationError:
        pass
    if store_exists(ctx.store):
        by = caller().name
        if released := EscalationStore(ctx.run_store()).release_claims(name, by):
            logger.info("%d requests that %s had claimed are open again", released, name)


def _end_logins(store: NoSQLEngine, user_id: str) -> None:
    """End the user's sessions and login links, also for when they are enabled again."""
    store.delete("sessions", {"user_id": user_id})
    store.delete("links", {"user_id": user_id})


def _user(ctx: "AppContext", document: Dict[str, Any]) -> models.User:
    fields = {name: document[name] for name in models.User.model_fields}
    return models.User(**{**fields, "groups": _by_name(ctx, document["groups"])})


def _by_name(ctx: "AppContext", roles: Dict[str, str]) -> Dict[str, str]:
    """Roles by the names of their groups, instead of the IDs."""
    names = ctx.groups.names()
    return {names[group_id]: role for group_id, role in roles.items() if group_id in names}


def list_users(ctx: "AppContext") -> models.UserList:
    """Every user with their roles."""
    return models.UserList(users=[_user(ctx, u) for u in ctx.access.users()])


def list_members(ctx: "AppContext") -> models.MemberList:
    """Who has a role in the group; super admins aren't listed, they have every group."""
    members = [
        models.Member(name=u["name"], role=u["groups"][ctx.group], disabled=u["disabled"])
        for u in ctx.access.users()
        if ctx.group in u["groups"] and not u["super_admin"]
    ]
    return models.MemberList(group=ctx.groups.name_of(ctx.group), members=members)


def _new_user(name: str, role: Optional[str], group: str) -> Dict[str, Any]:
    return {
        "user_id": uuid.uuid4().hex,
        "name": name,
        "super_admin": role == SUPER_ADMIN,
        "groups": {group: role} if role in GROUP_ROLES else {},
        "disabled": False,
        "created_at": now().isoformat(),
    }


def add_user(
    ctx: "AppContext",
    name: Any,
    role: Optional[str] = None,
    expires: Union[str, int, None] = None,
) -> models.NewUser:
    """Add a user, with ``role`` in the group, and a first token (``expires`` as in
    :func:`create_token`).

    Raises:
        BadRequest: The name, role or expiry isn't valid
        Conflict: The name is taken
        NotFound: The group was deleted meanwhile
        Forbidden: The caller isn't super admin, or has to confirm it: who gets the token could
            be whoever got hold of their session
    """
    _unlimited()
    name = name.strip().lower() if isinstance(name, str) else ""
    if not _USER_NAME.fullmatch(name):
        raise BadRequest(
            "A user's name has up to 100 letters, digits and . _ @ + - and starts with a letter "
            "or digit"
        )
    role, expires_at = role if role is None else _role(role), _expiry(expires, _max_days(ctx))
    if ctx.settings.assets != "store" and len(ctx.access.users()) >= FILE_PROJECT_USERS:
        raise Conflict(
            "A project with files is for one person. For several, move it to a served one: see "
            f"{MOVING}"
        )
    access = ctx.access
    store = access.store(create=True)
    assert store is not None
    with _changing(ctx, store, "add_user"):
        ctx.groups.check(ctx.group)  # a role would outlive it
        confirm()
        if store.find_one("users", {"name": name}):
            raise Conflict(f"There is a user {name} already")
        user = _new_user(name, role, ctx.group)
        store.insert("users", user)
        access.note(store, f"added the user {name}{f' as {role}' if role else ''}", user["user_id"])
        token = access.add_token(store, user, "first token", expires_at)
    return models.NewUser(user=_user(ctx, user), token=token)


def set_role(ctx: "AppContext", name: str, role: Any) -> models.User:
    """Make ``role`` the user's role in the group (``none``: take it away), or make them super admin.
    A super admin who gets a role in a group is none any more. Whoever becomes one has to log in
    anew, and their earlier tokens without limits end.

    Raises:
        BadRequest: Unknown role
        NotFound: No such user; or the group was deleted meanwhile
        Forbidden: The caller isn't the group's admin; or only a super admin may do this
        Conflict: They are the last super admin
    """
    person = _unlimited()
    role = None if role == NO_ROLE else _role(role)
    if not at_least(person.role_in(ctx.group), ADMIN):
        raise Forbidden("Only an admin of the group can change its members")
    access = ctx.access
    user = access.user(name)
    store = access.store(create=True)
    assert store is not None
    with _changing(ctx, store, "set_role") as person:
        ctx.groups.check(ctx.group)  # a role would outlive it
        user = access.user(name)  # as it is now
        if (role == SUPER_ADMIN or user["super_admin"]) and not person.super_admin:
            raise Forbidden("Only a super admin can make or change a super admin")
        if role == SUPER_ADMIN:
            confirm()
            change: Dict[str, Any] = {"super_admin": True, "groups": {}}
            if not user["super_admin"]:
                # Who has one of those may not be meant to get these rights. Tokens with limits
                # never count as a super admin's, and stay unless they were made with such a one
                unlimited = {
                    "user_id": user["user_id"],
                    "only_group": None,
                    "max_role": None,
                }
                ending = [t["token_id"] for t in store.find("tokens", unlimited)]
                _end_tokens(store, user["user_id"], ending)
                _end_logins(store, user["user_id"])
        else:
            if user["super_admin"]:
                _keep_a_super_admin(store, user)
            groups = {g: r for g, r in user["groups"].items() if g != ctx.group}
            change = {"super_admin": False, "groups": groups | ({ctx.group: role} if role else {})}
        store.update_one("users", {"user_id": user["user_id"]}, change)
        if role == SUPER_ADMIN:
            access.note(store, f"made {user['name']} super admin", user["user_id"])
        else:
            access.note(
                store,
                f"set the role of {user['name']} in {ctx.groups.names()[ctx.group]} to {role or 'none'}",
                # Who had no role there and gets none, needn't learn of the group
                user["user_id"] if role or ctx.group in user["groups"] else None,
            )
    _release_claims(ctx, user["name"])
    # An admin learns nothing of the groups they aren't in
    seen = {g: r for g, r in change["groups"].items() if person.role_in(g) is not None}
    return _user(ctx, {**user, **change, "groups": seen})


def disable_user(ctx: "AppContext", name: str) -> models.User:
    """Lock a user out: their tokens stop working at once. Raises ``NotFound``, ``Conflict``."""
    return _set_disabled(ctx, name, True)


def enable_user(ctx: "AppContext", name: str) -> models.User:
    """Let a disabled user in again, with the tokens they had. Raises ``NotFound``."""
    return _set_disabled(ctx, name, False)


def _set_disabled(ctx: "AppContext", name: str, disabled: bool) -> models.User:
    _unlimited()
    access = ctx.access
    access.user(name)
    store = access.store(create=True)
    assert store is not None
    with _changing(ctx, store, "disable_user" if disabled else "enable_user"):
        user = access.user(name)
        if disabled:
            _keep_a_super_admin(store, user)
            _end_logins(store, user["user_id"])
        else:
            confirm()  # their tokens work again
        store.update_one("users", {"user_id": user["user_id"]}, {"disabled": disabled})
        access.note(
            store,
            f"{'disabled' if disabled else 'enabled'} the user {user['name']}",
            user["user_id"],
        )
    _release_claims(ctx, user["name"])
    return _user(ctx, {**user, "disabled": disabled})


def remove_user(ctx: "AppContext", name: str) -> models.Deleted:
    """Delete a user with their tokens. Raises ``NotFound``, ``Conflict``."""
    _unlimited()
    access = ctx.access
    access.user(name)
    store = access.store(create=True)
    assert store is not None
    with _changing(ctx, store, "remove_user"):
        user = access.user(name)
        _keep_a_super_admin(store, user)
        store.delete("tokens", {"user_id": user["user_id"]})
        _end_logins(store, user["user_id"])
        store.delete("users", {"user_id": user["user_id"]})
        uses.forget(store, user["user_id"])
        access.note(store, f"removed the user {user['name']}")
    _release_claims(ctx, user["name"])
    return models.Deleted(deleted=True)


#: The name of the token that the Studio keeps for the commands of whoever started it
LOCAL_TOKEN = "commands on the server, for"
#: How long it is valid, if the Studio ends without :func:`revoke_local_tokens`
LOCAL_TOKEN_LASTS = timedelta(hours=24)
#: How long the one before goes on: a command may be using it. More than the hour until the next
#: one, as Studios of one PostgreSQL store on several machines can have the same address
LOCAL_TOKEN_GRACE = timedelta(minutes=65)


def renew_local_token(ctx: "AppContext", url: str) -> str:
    """A new token for the commands of whoever runs the server (:func:`local_user`) at ``url``: a
    project may have several. It is in a file, so it is limited to the role admin."""
    user = local_user(ctx)
    store = ctx.access.store(create=True)
    assert user is not None and store is not None
    with store.transaction():
        old = {"user_id": user["user_id"], "name": f"{LOCAL_TOKEN} {url}", "local": True}
        for token in store.find("tokens", old):
            if token["expires_at"] is None or not _is_past(token["expires_at"]):
                soon = min(token["expires_at"] or "9", (now() + LOCAL_TOKEN_GRACE).isoformat())
                store.update_one("tokens", {"token_id": token["token_id"]}, {"expires_at": soon})
            else:
                _bury(store, {"token_id": token["token_id"]})
        expires = now() + LOCAL_TOKEN_LASTS
        made = ctx.access.add_token(store, user, old["name"], expires, max_role=ADMIN, local=True)
        return made.token


def revoke_local_tokens(ctx: "AppContext", tokens: Iterable[str]) -> None:
    """End ``tokens`` of :func:`renew_local_token`, as the Studio that made them stops."""
    access = Access(ctx.access.location)  # its own: the Studio closes ``ctx`` meanwhile
    try:
        if store := access.store():
            with store.transaction():
                for token in tokens:
                    _bury(store, {"hash": digest(token)})
    finally:
        access.close()


def login_link(ctx: "AppContext", name: str) -> models.LoginLink:
    """A link that logs the user in once, e.g. for somebody new. The login by a link that somebody
    makes for themselves ends with the token they made it with.

    Raises:
        NotFound: No such user
        Forbidden: The caller isn't super admin, or has to confirm it: whoever follows the link can
            create tokens
    """
    _unlimited()
    ctx.access.user(name)
    store = ctx.access.store(create=True)
    assert store is not None
    with _changing(ctx, store, "login_link"):  # or they become super admin in between
        confirm()
        user = ctx.access.user(name)
        login = _own_login(store, user)
        made_with = login["token_id"] if login else None
        only_from = login["only_from"] if login else None
        code, until = ctx.access.add_link(user["user_id"], made_with, only_from)
        ctx.access.note(store, f"made a login link for {user['name']}", user["user_id"])
    return models.LoginLink(
        user=user["name"], path=f"#/login/{code}", expires_at=until, made_with=made_with
    )


def local_user(ctx: "AppContext") -> Optional[Dict[str, Any]]:
    """The super admin for whoever starts the Studio: the one made for them, else the oldest
    one, else a new one with the name of their account. None without a place for users."""
    if ctx.access.location is None:
        return None
    store = ctx.access.store(create=True)
    assert store is not None
    with store.transaction():
        found = [u for u in ctx.access.users() if u["super_admin"] and not u["disabled"]]
        if found:
            return min(found, key=lambda u: (not u.get("local"), u["created_at"]))
        own = re.sub(r"[^a-z0-9._@+-]", "", caller().name.lower()).lstrip("._@+-")[:90]
        names = {u["name"] for u in ctx.access.users()}
        name = next(
            n for i in count(1) if (n := (own or "admin") + (str(i) * (i > 1))) not in names
        )
        user = _new_user(name, SUPER_ADMIN, ctx.group)
        store.insert("users", {**user, "local": True})
        ctx.access.note(store, f"added the user {name} as {SUPER_ADMIN}", user["user_id"])
        return user


def access_changes(ctx: "AppContext", limit: int = 100) -> models.AccessChanges:
    """What was changed about users, roles and tokens, and by whom; newest first."""
    return _changes(ctx.access.store(), None, limit)


def _changes(
    store: Optional[NoSQLEngine], query: Optional[Dict[str, Any]], limit: int
) -> models.AccessChanges:
    found = store.find_latest("changes", query, "at", max(limit, 0)) if store else []
    return models.AccessChanges(
        changes=[models.AccessChange(at=c["at"], by=c["by"], change=c["change"]) for c in found],
        total=store.count("changes", query) if store else 0,
    )


# ---------------------------------------------------------------------- a browser's login


def log_in(ctx: "AppContext", asked: models.LoginRequest, replaces: Optional[str]) -> str:
    """Start a session with a personal token, or the code of a one-time link: its random ID.
    Raises ``Unauthorized``, ``BadRequest``."""
    if (asked.token is None) == (asked.code is None):
        raise BadRequest("Send either a token or a code")
    access, expires = ctx.access, None
    if asked.code is not None:
        store = access.store()
        if store is None:
            raise Unauthorized("This link isn't valid")
        access.check_link(asked.code.strip())
        with store.transaction():  # or its user becomes super admin in between
            return access.start_session(access.use_link(asked.code.strip()), replaces, None, True)
    else:
        person = access.authenticate((asked.token or "").strip())
        store = access.store()
        found = store.find_one("tokens", {"token_id": person.token_id}) if store else None
        expires = found["expires_at"] if found else None
    return access.start_session(person, replaces, expires)


def log_out_everywhere(ctx: "AppContext") -> None:
    """End every session of the caller, and their login links; their tokens go on working. Raises
    ``Unauthorized``, ``Forbidden`` with a limited token."""
    person = _unlimited()
    store = ctx.access.store()
    if person.user_id is None or store is None:
        raise Unauthorized("Nobody is logged in")
    with store.transaction():
        _end_logins(store, person.user_id)
        ctx.access.note(store, "logged out everywhere", person.user_id)


def claims_by_default(ctx: "AppContext") -> bool:
    """Whether the caller wants the requests of their runs claimed where they don't say."""
    person = caller()
    return person.user_id is not None and bool(ctx.access.user(person.name).get("claim_requests"))


def set_preferences(ctx: "AppContext", asked: models.PreferencesRequest) -> models.Session:
    """Keep what the caller wants by default. Raises ``Unauthorized`` without a login."""
    person, store = caller(), ctx.access.store()
    if person.user_id is None or store is None:
        raise Unauthorized("Log in first: this is kept with your user")
    if person.limited:
        raise TokenLimited("A limited token can't change what is kept with your user")
    store.update_one("users", {"user_id": person.user_id}, {"claim_requests": asked.claim_requests})
    return whoami(ctx)


def whoami(ctx: "AppContext") -> models.Session:
    """Who is logged in."""
    person = caller()
    if person.user_id is None:
        return models.Session(
            login=ctx.login,
            runs_of_others="act",
            name=None,
            role=None,
            super_admin=False,
            groups={},
            limited=False,
            by_proxy=False,
            claim_requests=False,
        )
    return models.Session(
        login=ctx.login,
        name=person.name,
        role=person.role_in(ctx.group),
        super_admin=person.super_admin and not person.limited,
        groups={n: r for g, n in ctx.groups.names().items() if (r := person.role_in(g))},
        limited=person.limited,
        by_proxy=person.by_proxy,
        claim_requests=claims_by_default(ctx),
        runs_of_others=visibility.rule(ctx),
    )


# ---------------------------------------------------------------------- use cases: tokens


def _max_days(ctx: "AppContext") -> Optional[int]:
    """The setting ``max_token_days``: that of the server's own project counts, for every group,
    as it is kept now. Another settings file beside ``studio.json`` has the same users
    (:func:`location`): the lower limit of the two counts. Raises ``Unavailable`` if it can't be read."""
    project = ctx.groups.default
    path, here = project.settings_path, (project.store, project.run_store)
    read = path  # the file that is to blame if that fails
    try:
        project.refresh_settings(at_once=True)
        limits = [latest_limits(project.settings, path, *here)]
        if path is not None and not is_database(project.store):
            main = path.resolve().parent / SETTINGS_FILE
            if main != path.resolve():
                read = main
                limits.append(latest_limits(StudioSettings(), main, *here))
        return min((s.max_token_days for s in limits if s.max_token_days), default=None)
    except SettingsError as e:
        # Not why: that names a path, which not everybody may see, nor in the log
        raise Unavailable(
            f"The server's settings can't be read: is {read.name if read else 'its file'} valid, "
            "and is the store that it names there?"
        ) from e


def _expiry(expires: Union[str, int, None], most: Optional[int]) -> Optional[datetime]:
    """When a token of ``expires`` days ends (None: the default); None for ``never``.

    Raises:
        BadRequest: That is no number of days, or more than ``most``
    """
    if expires is None:
        expires = min(TOKEN_DAYS, most or TOKEN_DAYS)
    try:
        if isinstance(expires, bool) or expires != NEVER and int(str(expires)) < 1:
            raise ValueError(expires)
        days = None if expires == NEVER else int(str(expires))
        ends = None if days is None else now() + timedelta(days=days)
    except (ValueError, OverflowError):
        raise BadRequest(f"expires: a number of days from 1, or {NEVER}, not {expires!r}") from None
    if most is not None and (days is None or days > most):
        raise BadRequest(
            f"expires: at most {most} days on this server (its setting max_token_days), not {expires}"
        )
    return ends


def _own_login(store: Optional[NoSQLEngine], owner: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The token that ``owner`` is logged in with, if they are the caller: what they make for
    themselves ends with it, so that whoever got hold of it can't stay for longer. None for a login
    without one (a link, a proxy), unless they confirmed the request with one. With both, the one
    that ends first, with the addresses (``only_from``) that both allow.

    Raises:
        Unauthorized: It was revoked, or has expired, since the request came in
    """
    person = caller()
    if store is None or person.user_id != owner["user_id"]:
        return None
    used = []
    for token_id in filter(None, (person.token_id, person.confirmed_with)):
        found = store.find_one("tokens", {"token_id": token_id})
        if found is None or _is_past(found["expires_at"]):
            raise Unauthorized("The token you are logged in with has ended: log in again")
        used.append(found)
    if not used:
        return None
    only_from = person.only_from
    for token in used:
        only_from = addresses.common(only_from, token.get("only_from"))
    return {**min(used, key=lambda t: t["expires_at"] or "9"), "only_from": only_from}


def _maker() -> Optional[Dict[str, Any]]:
    """Who makes a token from where; None on the server itself."""
    person, here = caller(), uses.place()
    if person.user_id is None or here is None:
        return None
    return {
        "name": person.name,
        "address": here.area,
        "program": here.program,
    }


def _with_made(store: NoSQLEngine, user_id: str, token_ids: List[str]) -> List[str]:
    """Tokens of the user, with all that were made with them, also if they have ended."""
    made: Dict[str, List[str]] = {}
    for collection in ("tokens", uses.ENDED):  # those that ended earlier have runs, too
        for token in store.find(collection, {"user_id": user_id}):
            if made_with := token.get("made_with"):
                made.setdefault(made_with, []).append(token["token_id"])
    found, left = [], list(token_ids)
    while left:
        found.append(one := left.pop())
        left += made.pop(one, [])
    return list(dict.fromkeys(found))


def _bury(store: NoSQLEngine, query: Dict[str, Any]) -> int:
    """Delete tokens, and keep for a while whose they were and what they were made with: their runs
    may go on. How many tokens that were."""
    moment = now()
    uses.prune(store)
    ending = store.find("tokens", query)
    for token in ending:
        names = ("token_id", "hash", "name", "user", "user_id", "made_with", "local")
        kept = {name: token.get(name) for name in names}
        store.insert(uses.ENDED, {**kept, "ended_at": moment.isoformat()})
        if token.get("local"):  # each start of the Studio makes one, for this computer
            store.delete(uses.USES, {"login_id": token["token_id"]})
    store.delete("tokens", query)
    return len(ending)


def _end_tokens(store: NoSQLEngine, user_id: str, ending: List[str]) -> List[str]:
    """End tokens of the user and all that was made with them; the IDs of all these tokens, with
    those that had ended before."""
    ended = _with_made(store, user_id, ending)
    for i in range(0, len(ended), 500):  # a store may take only so many values at a time
        some = {"$in": ended[i : i + 500]}
        _bury(store, {"token_id": some})
        store.delete("links", {"made_with": some})
    return ended


def _token(document: Dict[str, Any], names: Dict[str, str]) -> models.Token:
    # get: tokens of an earlier version lack what was added since
    fields: Dict[str, Any] = {name: document.get(name) for name in models.Token.model_fields}
    group_id = document["only_group"]
    return models.Token(**{**fields, "only_group": group_id and names.get(group_id, group_id)})


def _own_or_any(ctx: "AppContext", user: Optional[str]) -> Dict[str, Any]:
    """The user whose tokens are meant: the caller, or for a super admin any."""
    person = _unlimited()
    if user is None and person.user_id is None:
        raise BadRequest("Say whose token: give the user")
    if user is None or str(user).strip().lower() == person.name and person.user_id:
        return ctx.access.user(person.name)
    if not person.super_admin:
        raise Forbidden("Only a super admin can manage the tokens of somebody else")
    return ctx.access.user(user)


def list_tokens(ctx: "AppContext", user: Optional[str] = None) -> models.TokenList:
    """The tokens of ``user`` (default: one's own; on the server: everyone's), without the secrets."""
    query: Dict[str, Any] = {}
    login, store = None, ctx.access.store()
    if user is not None or caller().user_id is not None:
        owner = _own_or_any(ctx, user)
        query, login = {"user_id": owner["user_id"]}, _own_login(store, owner)
    found = store.find("tokens", query) if store else []
    try:
        most = _max_days(ctx)
    except Unavailable:  # they must be able to revoke one all the same
        most = None
    return models.TokenList(
        tokens=[_token(t, ctx.groups.names()) for t in found],
        max_days=most,
        login_ends_at=login["expires_at"] if login else None,
    )


def create_token(
    ctx: "AppContext",
    name: Any,
    user: Optional[str] = None,
    expires: Union[str, int, None] = None,
    only_group: Optional[str] = None,
    max_role: Optional[str] = None,
    only_from: Optional[List[str]] = None,
) -> models.NewToken:
    """Create a personal token, limited to a group, to a highest role, to addresses, if given.

    ``expires``: in how many days, or ``never``; by default in :data:`TOKEN_DAYS`, or earlier if
    ``max_token_days`` says so. One that somebody makes for themselves ends with the token they are
    logged in with, at the latest (``made_with``). ``only_from``: the IP addresses and networks from
    which it works, with what is made or logged in with it; none beyond those of the token they are
    logged in with, which are the default.

    Raises:
        BadRequest: No name; unknown role or group; a limit above what the user may do; it would be
            valid for longer than the server allows; an address that is none, or beyond the limit
        Forbidden: It is for somebody else, and the caller isn't super admin; or they are logged in
            by a session alone and have to confirm it
        NotFound: No such user
        Unauthorized: The token they are logged in with has ended meanwhile
    """
    owner = _own_or_any(ctx, user)
    own_only = not caller().super_admin
    if not isinstance(name, str) or not (
        name.strip() and len(name) <= 100 and name.strip().isprintable()
    ):
        raise BadRequest("Give the token a name of up to 100 characters, such as what it is for")
    expires_at = _expiry(expires, _max_days(ctx))
    only_from = addresses.networks(only_from)
    group_id = None
    if only_group is not None:
        try:
            group_id = ctx.groups.find(only_group)
            if own_only and caller().role_in(group_id) is None:
                raise NotFound("Not found")  # nor do they learn that there is one
        except NotFound:
            raise BadRequest(f"There is no group {only_group!r}") from None
    store = ctx.access.store(create=True)
    assert store is not None
    with _changing(ctx, store, "create_token"):
        if group_id is not None and group_id not in ctx.groups.names():  # deleted meanwhile
            raise BadRequest(f"There is no group {only_group!r}")
        owner = _own_or_any(ctx, user)
        own = Caller(owner["name"], super_admin=owner["super_admin"], groups=owner["groups"])
        roles = [own.role_in(g) for g in ([group_id] if group_id else ctx.groups.names())]
        if only_group is not None and roles == [None]:
            raise BadRequest(f"{owner['name']} has no role in the group {only_group}")
        if max_role is not None and max_role not in GROUP_ROLES:
            raise BadRequest(f"Unknown role {max_role!r}: choose {', '.join(GROUP_ROLES)}")
        if max_role is not None and not any(at_least(role, max_role) for role in roles):
            raise BadRequest(f"{owner['name']} isn't {max_role}: choose a lower role")
        # A proxy's users may have no token to confirm it with. Super admins make one on the server
        if not caller().by_proxy or caller().super_admin:
            confirm_login()
        made_with = None
        if login := _own_login(store, owner):
            made_with = login["token_id"]
            if ends := login["expires_at"]:
                latest = datetime.fromisoformat(ends)
                expires_at = min(expires_at or latest, latest)
            if only_from is None:
                only_from = login["only_from"]
            elif not addresses.within(only_from, login["only_from"]):
                raise BadRequest(
                    "only_from: the token you are logged in with only works from "
                    f"{', '.join(login['only_from'])}, so the new one can't work from elsewhere"
                )
        token = ctx.access.add_token(
            store,
            owner,
            name.strip(),
            expires_at,
            group_id,
            max_role,
            made_with=made_with,
            made_by=_maker(),
            only_from=only_from,
        )
        ctx.access.note(
            store, f"created the token {token.token_id} of {owner['name']}", owner["user_id"]
        )
    return token.model_copy(update={"only_group": only_group})


def _token_of(
    store: Optional[NoSQLEngine], person: Caller, token_id: str, ended: bool = False
) -> Dict[str, Any]:
    """The token, if it is the person's own or they are super admin; ``ended``: also one that was
    revoked. Raises ``NotFound``."""
    found = store.find_one("tokens", {"token_id": token_id}) if store else None
    if found is None and ended and store is not None:
        found = store.find_one(uses.ENDED, {"token_id": token_id})
    if found is None or not person.super_admin and found["user_id"] != person.user_id:
        raise NotFound(f"There is no token {token_id!r}")
    return found


def _runs_with(ctx: "AppContext", token_ids: List[str]) -> Tuple[List[_RunOf], Optional[str]]:
    """The unfinished runs that were started with these tokens, in every group, each with its
    project; and why there may be more."""
    from .runs import _started_with

    found: List[_RunOf] = []
    failed = False
    for group_id in ctx.groups.names():
        try:
            project = ctx.groups.open(group_id)
            found += [(project, run) for run in _started_with(project, token_ids)]
        except Exception as e:  # the others count all the same
            failed = True
            Context().run(logger.error, "The runs of the group %s can't be read: %s", group_id, e)
    # Not of which group: they may not be in it
    return found, "Not all runs could be looked up: ask a super admin" if failed else None


def token_runs(ctx: "AppContext", token_id: str) -> models.TokenRuns:
    """The unfinished runs that were started with a token, or with those made with it: they go on
    when it is revoked, unless they are stopped. Also those of a token that was revoked in the last
    90 days. Raises ``NotFound``, also for the token of somebody else."""
    person, store = _unlimited(), ctx.access.store()
    token = _token_of(store, person, token_id, ended=True)
    assert store is not None
    found, problem = _runs_with(ctx, _with_made(store, token["user_id"], [token_id]))
    names = ctx.groups.names()
    # Nobody learns of a group in which they have no role (any more)
    shown = [(p, run) for p, run in found if p.group in names and person.role_in(p.group)]
    return models.TokenRuns(
        runs=[
            models.TokenRun(
                run_id=run["run_id"],
                group=names[project.group],
                workflow_name=run.get("workflow_name") or run.get("workflow_id"),
                status=run["status"],
                started_at=run.get("started_at"),
            )
            for project, run in shown
        ],
        others=len(found) - len(shown),
        problem=problem,
    )


def revoke_token(ctx: "AppContext", token_id: str, stop_runs: bool = False) -> models.TokenRevoked:
    """Make a token invalid at once, with those that were made with it. The runs that were started
    with them go on, with the rights of their user, unless ``stop_runs``: that also stops those of a
    token that was revoked before.

    Raises:
        BadRequest: ``stop_runs`` is neither true nor false
        NotFound: No such token, or it is somebody else's
    """
    if not isinstance(stop_runs, bool):
        raise BadRequest(f"stop_runs: true or false, not {stop_runs!r}")
    store = ctx.access.store()
    _token_of(store, _unlimited(), token_id, ended=stop_runs)
    assert store is not None
    with _changing(ctx, store, "revoke_token") as person:
        owner = _token_of(store, person, token_id, ended=stop_runs)
        count = store.count("tokens", {"user_id": owner["user_id"]})
        ended = _end_tokens(store, owner["user_id"], [token_id])
        more = count - store.count("tokens", {"user_id": owner["user_id"]}) - 1
        also = f", and {more} made with it" if more > 0 else ""
        if more >= 0:  # else it had ended before
            change = f"revoked the token {token_id} of {owner['user']}{also}"
            ctx.access.note(store, change, owner["user_id"])
    # After it, as nothing can be started with them any more (runs.launch)
    stopped, active, problem = _stop(ctx, ended, person.name if stop_runs else None)
    return models.TokenRevoked(
        deleted=True,
        also_ended=max(more, 0),
        runs_stopped=stopped,
        runs_active=active,
        problem=problem,
    )


def _stop(
    ctx: "AppContext", token_ids: List[str], by: Optional[str]
) -> Tuple[int, int, Optional[str]]:
    """Tell the unfinished runs of these tokens to stop, if ``by`` somebody: how many were told, how
    many go on, and why there may be more."""
    from .runs import _stop_run

    told: Set[str] = set()
    failed: Set[str] = set()
    while True:
        found, problem = _runs_with(ctx, token_ids)
        left = [(p, run) for p, run in found if run["run_id"] not in told | failed]
        if by is None or not left:
            return len(told), len(left) + len(failed), problem
        for project, run in left:
            try:
                if _stop_run(project, run["run_id"], by):
                    told.add(run["run_id"])
            except Exception:  # the others are stopped all the same
                failed.add(run["run_id"])
                with logged_for(project):
                    logger.exception("The run %s can't be stopped", run["run_id"])
        # Again: until it was told, a run could start others. After that, it can't


def token_changes(
    ctx: "AppContext", user: Optional[str] = None, limit: int = 20
) -> models.AccessChanges:
    """What was changed about the access of ``user`` (default: one's own), and by whom: tokens,
    login links and roles; newest first. Raises ``NotFound``, ``Forbidden`` for somebody else."""
    about = {"user_id": _own_or_any(ctx, user)["user_id"]}
    return _changes(ctx.access.store(), about, limit)

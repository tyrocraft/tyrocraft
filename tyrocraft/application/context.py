"""The state the use cases share: the live settings and the stores, assets and loaders."""

import logging
import os
import threading
import time
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    ContextManager,
    Dict,
    Iterator,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    Union,
    cast,
)
from urllib.parse import urlsplit

from ..core.agent_component import ChatCompletionsClient
from ..core.assets import AssetCatalog, StoreAssets, bundled_assets
from ..core.escalations import EscalationStore
from ..core.llm_client import openai_client
from ..core.mcp_tools import MCPServerConfig, load_mcp_config, switch_off
from ..core.nosql_engine import (
    SETTINGS_COLLECTION,
    NoSQLEngine,
    StoreFormatError,
    is_database,
    open_engine,
    open_store,
    same_store,
    store_exists,
    store_file,
    store_problem,
)
from ..core.prompt_loader import PromptLoader
from ..core.schema_loader import SchemaLoader
from ..core.status_logger import WorkflowStatusLogger
from ..core.workflow_validator import WorkflowValidator
from . import token_limits, workflows
from .access import Access
from .access import location as access_location
from .errors import NotFound
from .logs import ProjectLogs, project_context
from .project_settings import (
    OWN_MCP_SERVER,
    SERVER_SETTINGS,
    SettingsError,
    StudioSettings,
    kept_settings,
    load_settings,
    save_server_settings,
    settings_lock,
    store_settings,
    stored_settings,
    usable_changes,
    with_server,
    with_stored,
)
from .roles import DEFAULT_GROUP
from .visibility import for_caller

if TYPE_CHECKING:
    from ..runtime.worker import Worker
    from .groups import Groups

logger = logging.getLogger(__name__)

#: The ``mcp.json`` every project has: the framework's own MCP server and the basic tools
BUNDLED_MCP_CONFIG = Path(__file__).resolve().parent.parent / "mcp.json"
#: The variable in it with the server's URL (default: a Studio at its default address)
MCP_URL_VARIABLE = "TYROCRAFT_MCP_URL"
#: How long closing a context waits for its worker to end
CLOSE_SECONDS = 5.0


def _file_id(store: str) -> Optional[Tuple[int, int]]:
    """Which file is at the store's location now; None for a store in memory, or no file."""
    try:
        found = os.stat(store_file(store))
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _check_store(store: str) -> None:
    """Upgrade the store at a location if need be, or say at once that it can't be used."""
    if store_file(store) != ":memory:":
        try:
            if not store_exists(store):
                return
            open_store(store, auto_create_dir=False).close()
        except StoreFormatError as e:
            raise SettingsError({"store": str(e)}) from e


def _openai_client(settings: StudioSettings, send_key: bool = True) -> ChatCompletionsClient:
    api_key = (send_key and os.environ.get(settings.api_key_env)) or "not-needed"
    return cast(ChatCompletionsClient, openai_client(settings.base_url, api_key))


def _server(base_url: Optional[str]) -> Tuple[str, str]:
    """The scheme and the host with its port that ``base_url`` names."""
    url = urlsplit(base_url or "")
    port = url.port or {"http": 80, "https": 443}.get(url.scheme)
    return url.scheme, f"{url.hostname}:{port}"


def _names(file: StudioSettings, root: Path, location: str) -> bool:
    """Whether the settings file has the store at ``location``, or none of its own."""
    try:
        named = file.resolve_store(root, file.store)
        return named is None or same_store(named, location)
    except (OSError, RuntimeError, ValueError):  # what it names is no location
        return False


def _settings_in_store(
    root: Path,
    file: StudioSettings,
    initial: StudioSettings,
    settings_path: Optional[Path],
    reads: bool,
) -> Optional[StudioSettings]:
    """The settings of a project with ``assets: store``: those in its store, with the server's
    of the file. If there are none yet, those of the ``file`` move there, if it names that store:
    to another one, they would be lost for the project."""
    try:
        location = initial.resolve_store(root, initial.store)
    except (RuntimeError, ValueError):  # StudioSettings.problems names it
        return None
    if location is None or store_file(location) == ":memory:":
        return None
    moves = (
        settings_path is not None
        and settings_path.is_file()
        and not reads
        and _names(file, root, location)
    )
    if store_problem(location, creatable=True) or not (moves or store_exists(location)):
        return None
    with open_store(location, auto_create_dir=False) as store:
        if found := stored_settings(store):
            return with_stored(file, found)
        if not moves or file.assets != "store":  # only for this launch: the file stays
            return None
        assert settings_path is not None
        with settings_lock(settings_path):
            with store.transaction():
                store.refresh()
                if found := stored_settings(store):  # another process has just moved them
                    return with_stored(file, found)
                if load_settings(settings_path) != file:
                    why = f"{settings_path} changed while it was opened: try again"
                    raise SettingsError({"settings": why})
                moved = file.with_mcp_document(root)
                if moved.problems(root):  # stays in the file, where somebody can put it right
                    return None
                store_settings(store, moved)
            save_server_settings(settings_path, file)  # once the others are surely kept
    logger.info("The settings of %s are in the store now", settings_path)
    return moved


class AppContext:
    """The settings in effect and what they give access to.

    A save on the Settings page (:meth:`apply`) applies to the next request. Build
    one with :meth:`from_settings` (Studio, MCP server) or :meth:`from_store`
    (store-only CLI commands).

    Args:
        root: The directory relative paths in the settings are relative to
        settings: The settings in effect
        store: The store location runs write to (read once: a new store applies
            after a restart)
        llm_client: The client for runs; without one it is built from
            ``settings.base_url``, if set
        inline_mcp: MCP servers given as a dict rather than a file
        settings_path: The ``studio.json`` saves go to; None: read-only
        overridden: The settings fields given as arguments (they override the file)
    """

    def __init__(
        self,
        root: Path,
        settings: StudioSettings,
        store: str,
        llm_client: Optional[ChatCompletionsClient] = None,
        inline_mcp: Optional[Dict[str, Any]] = None,
        settings_path: Optional[Path] = None,
        overridden: Optional[List[str]] = None,
    ):

        self.root, self.store, self.settings_path = root, store, settings_path
        self.overridden: List[str] = overridden if overridden is not None else []
        self.llm_client, self._inline_mcp = llm_client, inline_mcp
        #: Whether ``llm_client`` is the one this process was given, not built from the settings
        self.client_given = llm_client is not None
        #: Whether the store has another ``api_key_env``, which isn't for the server of a flag
        self.key_env_withheld = False
        #: Whether the server or its key was changed elsewhere, and nobody here was told or
        #: has saved both since
        self.server_changed = False
        self.settings = StudioSettings()
        #: What the settings file had when this process last read or wrote it, without the flags
        self.settings_seen_in_file = settings
        #: The store that has the settings of this file; None if it is the file, or not known to be
        #: one: those in the store in use may be another project's
        self.settings_kept_in: Optional[str] = None
        #: The servers the API key may go to: what was set on this machine
        self.key_servers: Set[Tuple[str, str]] = set()
        #: The base URL, key variable and whether the key is sent, of ``llm_client``
        self._endpoint: Tuple[Optional[str], str, bool] = (None, StudioSettings().api_key_env, True)
        # The store runs write to: one instance, opened on first use, whose
        # lock serializes all writes of this process
        self._run_stores: List[NoSQLEngine] = []
        self._run_store_file: Optional[Tuple[int, int]] = None  # which file it was when opened
        self._run_stores_guard = threading.Lock()
        #: Held while settings are checked, written and applied
        self.settings_guard = threading.RLock()
        #: Whether queued runs start this process's own worker (:meth:`worker`);
        #: off, runs wait for another process's (``tyrocraft worker``)
        self.run_worker = True
        #: The runs this process's worker executes; None: every queued one, also those a
        #: process that has ended left behind (long-running processes)
        self.own_runs: Optional[Set[str]] = None
        self._worker: Optional[Worker] = None
        #: The settings given as arguments, by name
        self.flags: Dict[str, Any] = {}
        self._settings_seen: Any = None  # the stored settings in effect
        self._settings_damaged: Any = None  # the stored settings that can't be used
        self._settings_checked = 0.0
        #: The ID of the group whose project this is
        self.group = DEFAULT_GROUP
        self._groups: Optional[Groups] = None
        #: Whether the server asks for a login (:class:`~..interfaces.guard.LoginGuard`)
        self.login = False
        #: Hashes of the tokens that work now for the list of MCP servers (:mod:`.run_tokens`)
        self.listing_tokens: Set[str] = set()
        #: The users, their roles and tokens
        self.access = Access(
            access_location(settings_path, store),
            lambda users: token_limits.share(self, users),
        )
        #: Whether the terminal shows the log from the level stored up (else warnings)
        self.terminal_logs = False
        self._logs: Optional[ProjectLogs] = None
        self.apply(settings, keep_client=llm_client is not None)

    @classmethod
    def from_settings(
        cls,
        store_path: Optional[Union[str, Path]] = None,
        workflows_dir: Optional[Path] = None,
        schema_dirs: Optional[Sequence[Path]] = None,
        prompt_dirs: Optional[Sequence[Path]] = None,
        llm_client: Optional[ChatCompletionsClient] = None,
        default_model: Optional[str] = None,
        mcp_servers: Optional[Union[str, Path, Dict[str, Any]]] = None,
        model_registry_path: Optional[Union[str, Path]] = None,
        base_url: Optional[str] = None,
        settings_path: Optional[Path] = None,
        assets: Optional[str] = None,
        *,
        reads: bool = False,
    ) -> "AppContext":
        """The settings file (if any) with the arguments given overriding it.

        The arguments are those of :func:`tyrocraft.studio.create_app`. The settings of a
        project with ``assets: store`` are in its store; those that an earlier version left in
        the file move there, unless the caller only ``reads``.

        Raises:
            SettingsError: The settings file can't be read, or with the
                arguments names paths that don't exist, or no store is given
        """

        def absolute(value: Optional[Union[str, Path]]) -> Optional[str]:
            return str(Path(value).resolve()) if value is not None else None

        def absolute_store(value: Optional[Union[str, Path]]) -> Optional[str]:
            return None if value is None else StudioSettings().resolve_store(Path.cwd(), str(value))

        overrides: Dict[str, Any] = {  # the arguments given, e.g. command-line flags
            "workflows": absolute(workflows_dir),
            "schemas": [absolute(d) for d in schema_dirs or []],
            "prompts": [absolute(d) for d in prompt_dirs or []],
            "mcp": absolute(mcp_servers) if isinstance(mcp_servers, (str, Path)) else None,
            "store": absolute_store(store_path),
            "model_registry": absolute_store(model_registry_path),
            "base_url": base_url,
            "model": default_model,
            "assets": assets,
        }
        # The fields a saved value replaces at once; not the store, which a
        # flag sets again at the restart a new store needs
        overridden = sorted(k for k, v in overrides.items() if v not in (None, []) and k != "store")
        root = settings_path.resolve().parent if settings_path else Path.cwd()
        initial = load_settings(settings_path) if settings_path else StudioSettings()
        directories = [k for k in ("workflows", "schemas", "prompts") if overrides[k]]
        if directories and assets == "store":
            names = " and ".join(directories)
            raise SettingsError({"assets": f"'store' doesn't use the {names} given: leave out one"})
        if directories and initial.assets == "store":
            overrides["assets"] = "files"  # what was given wins over the project's store
        file, initial = initial, initial.merged(overrides)
        if initial.assets == "store":
            try:
                kept = _settings_in_store(root, file, initial, settings_path, reads)
            except StoreFormatError as e:
                raise SettingsError({"store": str(e)}) from e
            initial = kept.merged(overrides) if kept else initial
        problems = initial.problems(root) if settings_path else {}
        if initial.assets == "store" and kept:
            # What is in the store can only be put right with the project open: the Studio shows it
            given = {*SERVER_SETTINGS, *(k for k, v in overrides.items() if v not in (None, []))}
            for name in [name for name in problems if name not in given]:
                logger.warning("The setting %s can't be used: %s", name, problems.pop(name))
        if problems:
            raise SettingsError(problems)
        store = initial.resolve_store(root, initial.store)
        if store is None:
            raise SettingsError({"store": "not set: pass a store or set one in the settings"})
        _check_store(store)
        inline_mcp = mcp_servers if isinstance(mcp_servers, dict) else None
        ctx = cls(root, initial, store, llm_client, inline_mcp, settings_path, overridden)
        ctx.settings_seen_in_file = file
        ctx.settings_kept_in = store if ctx.keeps_here(file) else None
        ctx.flags = {k: v for k, v in overrides.items() if v not in (None, []) and k != "store"}
        if (
            settings_path
            and file.assets == "store" != initial.assets
            and (store_exists(store) or not _names(file, root, store))  # opening would create it
        ):
            # It doesn't use the settings in the store, but a save has to know if they change
            with suppress(SettingsError):  # the save says so
                ctx.settings_seen_in_file = kept_settings(settings_path, store, ctx.run_store)[0]
                if ctx.settings_kept_in is None:
                    ctx.settings_kept_in = file.resolve_store(root, file.store)
        return ctx

    @classmethod
    def from_store(cls, location: Union[str, Path]) -> "AppContext":
        """Default settings on the store at ``location`` (relative to the working directory)."""

        root = Path.cwd()
        store = cast(str, StudioSettings().resolve_store(root, str(location)))
        _check_store(store)
        return cls(root, StudioSettings(store=store), store)

    def keeps_here(self, file: StudioSettings) -> bool:
        """Whether the settings ``file`` says that its settings are in the store in use."""
        return file.assets == "store" and _names(file, self.root, self.store)

    def key_withheld(self) -> bool:
        """Whether the server of the base URL doesn't get the API key, because it was
        set through the API and not confirmed on this machine (:meth:`apply`)."""
        settings = self.settings
        return (
            bool(settings.base_url and os.environ.get(settings.api_key_env))
            and _server(settings.base_url) not in self.key_servers
        )

    def apply(
        self, settings: StudioSettings, keep_client: bool = False, trusted: bool = True
    ) -> None:
        """Make ``settings`` the settings in effect; the LLM client is rebuilt if its
        endpoint changed, unless ``keep_client``. Not ``trusted``: a new server of the
        base URL doesn't get the API key until a restart, or a trusted call."""
        if trusted:
            self.key_servers.add(_server(settings.base_url))
        send_key = _server(settings.base_url) in self.key_servers

        def path(value: Optional[str]) -> Optional[Path]:
            return settings.resolve(self.root, value)

        endpoint = (settings.base_url, settings.api_key_env, send_key)
        if not keep_client and endpoint != self._endpoint:
            self.llm_client = _openai_client(settings, send_key) if settings.base_url else None
            self.client_given = False
        self._endpoint = endpoint
        self.workflows_dir = path(settings.workflows)
        self.schema_dirs: Optional[List[Path]] = [Path(p) for p in map(path, settings.schemas) if p]
        self.prompt_dirs: Optional[List[Path]] = [Path(p) for p in map(path, settings.prompts) if p]
        self.schema_dirs, self.prompt_dirs = self.schema_dirs or None, self.prompt_dirs or None
        document = settings.mcp_document()
        self.mcp_servers: Optional[Union[Path, Dict[str, Any]]] = (
            document or path(settings.mcp)
        ) or self._inline_mcp
        try:
            registry = settings.resolve_store(self.root, settings.model_registry)
        except (RuntimeError, ValueError):  # of a user that only another machine has
            registry = None
        self.model_registry_path = registry
        self.default_model = settings.model
        self.validator = WorkflowValidator(SchemaLoader(self.schema_dirs))
        self.settings = settings
        if self._worker is not None:
            self._worker.max_jobs = settings.max_jobs
            self._worker.wake()
        if self._logs is not None:
            self._logs.set_level(settings.stored_log_level())

    def apply_changed(self, settings: StudioSettings, confirmed: bool = False) -> None:
        """:meth:`apply` what another process or an editor changed. The LLM client stays if its
        server and key do; one that this process was given stays as long as the server does."""
        mine = self.settings
        same = settings.base_url == mine.base_url and (
            settings.api_key_env == mine.api_key_env or self.client_given or not mine.base_url
        )
        if (settings.base_url, settings.api_key_env) != (mine.base_url, mine.api_key_env):
            self.server_changed = True
        newly = confirmed and _server(settings.base_url) not in self.key_servers
        keep = self.llm_client is not None and same and not newly
        self.apply(settings, keep_client=keep, trusted=confirmed)

    def refresh_settings(self, at_once: bool = False) -> None:
        """Take over settings that another process stored, at most a second later. If they are
        damaged, those in effect stay.

        Raises:
            SettingsError: They are damaged, and somebody needs them ``at_once``
        """
        due = time.monotonic() - self._settings_checked >= 1
        if self.settings.assets != "store" or not (due or at_once):
            return
        self._settings_checked = time.monotonic()
        store = self.run_store()
        store.refresh()
        found = store.find_one(SETTINGS_COLLECTION, {})
        if found is None or found == self._settings_seen:
            return
        with self.settings_guard:
            try:
                if not found.get("in_file"):
                    kept = with_stored(self.settings, found)
                    flags = {k: v for k, v in self.flags.items() if k != "assets"}
                    settings = with_server(kept.merged(flags), self.settings, kept, flags)
                    if why := settings.cannot_apply(self.root):
                        raise SettingsError(why)
                elif self.settings_path is not None:
                    kept, settings = self._moved_to_file(load_settings(self.settings_path))
                else:
                    return
            except SettingsError as e:
                if at_once:
                    raise
                if found != self._settings_damaged:  # once, not every second
                    self._settings_damaged = found
                    logger.error(  # not why: that may name a path
                        "The changed settings can't be used, the earlier ones stay: %s",
                        ", ".join(e.errors),
                    )
                return
            # Whether somebody confirmed the server elsewhere
            confirmed = found["send_key"] and settings.base_url == kept.base_url
            newly = confirmed and _server(settings.base_url) not in self.key_servers
            if settings != self.settings or newly:
                self.apply_changed(settings, confirmed)
                if self._settings_seen is not None:
                    logger.info("Settings changed by another process")
            self.key_env_withheld = settings.api_key_env != kept.api_key_env
            # Last: what fails is looked at again
            self._settings_seen = found
            if found.get("in_file"):
                self.settings_seen_in_file = kept
                self.settings_kept_in = self.store if kept.assets == "store" else None

    def _moved_to_file(self, file: StudioSettings) -> Tuple[StudioSettings, StudioSettings]:
        """What the ``file`` has that another process moved the settings to, and the settings to
        put into effect. Where these differ from the file without a flag, as it can't be used, the
        first ones do too: a save names it then. Raises ``SettingsError`` if the move itself can't
        be followed."""
        mine, flags = self.settings, {k: v for k, v in self.flags.items() if k != "assets"}
        values = {
            name: value
            for name, value in file.to_dict().items()
            if name not in flags and value != getattr(mine, name)
        }
        usable = usable_changes(mine, values, self.root)
        settings = with_server(replace(mine, **usable), mine, file, flags)
        bad = [name for name in values if getattr(settings, name) != values[name]]
        if "assets" in bad:
            raise SettingsError(dict.fromkeys(bad, "can't be used"))
        if bad:
            logger.warning("Changed settings that can't be used: %s", ", ".join(bad))
        return replace(file, **{name: getattr(mine, name) for name in bad}), settings

    def key_confirmed(self) -> bool:
        """Whether the API key may go to the server of the base URL, also if there is no key in
        this process: another one that shares the settings may have it."""
        return _server(self.settings.base_url) in self.key_servers

    def mcp_config(self, run_token: Optional[str] = None) -> Dict[str, MCPServerConfig]:
        """The MCP servers runs may use: those of the bundled ``mcp.json`` (the framework's own,
        which the Studio serves unless the setting ``mcp_server`` is off, and the basic tools),
        and those configured, which replace one of the same name. What the setting
        ``mcp_disabled`` names is switched off. The framework's own server gets ``run_token``
        (:mod:`.run_tokens`); one that replaces it doesn't.

        Raises:
            MCPConfigError: The configuration can't be read or is not valid
        """
        bundled = load_mcp_config(BUNDLED_MCP_CONFIG)
        if not self.settings.serves_mcp:
            del bundled[OWN_MCP_SERVER]
        if run_token and OWN_MCP_SERVER in bundled:
            headers = {"Authorization": f"Bearer {run_token}"}
            bundled[OWN_MCP_SERVER] = replace(bundled[OWN_MCP_SERVER], headers=headers)
        configured = load_mcp_config(self.mcp_servers) if self.mcp_servers else {}
        if self.group != DEFAULT_GROUP and OWN_MCP_SERVER in bundled:
            own = bundled[OWN_MCP_SERVER]
            bundled[OWN_MCP_SERVER] = replace(own, url=f"{own.url}&group={self.group}")
        return switch_off({**bundled, **configured}, self.settings.mcp_disabled)

    def run_store(self) -> NoSQLEngine:
        """The store runs write to, opened on first use."""
        with self._run_stores_guard:
            if not self._run_stores:
                if (
                    self.group != DEFAULT_GROUP
                    and is_database(self.store)
                    and not store_exists(self.store)
                ):  # deleted, perhaps by another machine: opening it would make it anew
                    raise NotFound("Not found")
                self._run_stores.append(open_store(self.store, auto_create_dir=False))
                self._run_store_file = _file_id(self.store)
            return self._run_stores[0]

    def check_run_store(self) -> None:
        """Read the store that runs write to; raises if that fails, or if its file was deleted
        or replaced since it was opened: what is written then is lost."""
        self.run_store().list_collections()
        if _file_id(self.store) != self._run_store_file:
            raise FileNotFoundError(f"{self.store} isn't the file that was opened any more")

    @property
    def groups(self) -> "Groups":
        """The groups of the server that this project belongs to."""
        if self._groups is None:
            from .groups import Groups

            self._groups = Groups(self)
        return self._groups

    def join(self, groups: "Groups", group_id: str) -> None:
        """Be the project of a group: with the server's users, not some beside its own files."""
        self._groups, self.group = groups, group_id
        self.access = groups.default.access

    def _keeps_process_log(self) -> bool:
        """Whether what belongs to no project is in its log: as long as it is the only group."""
        return self.group == DEFAULT_GROUP and not self.groups.several

    def active_jobs(self) -> int:
        """How many runs its worker executes that don't wait for a person."""
        from .runs import count_waiting

        worker = self._worker
        run_ids = [job["run_id"] for job, _ in list(worker.jobs.values())] if worker else []
        return len(run_ids) - (count_waiting(self.run_store(), run_ids) if run_ids else 0)

    def start_logs(self) -> None:
        """Store this process's log in the run store (:mod:`.logs`) until :meth:`close`."""
        store = self.run_store()
        with self._run_stores_guard:
            if self._logs is None:
                self._logs = ProjectLogs(
                    self,
                    store,
                    self.settings.stored_log_level(),
                    self.terminal_logs,
                    process=self._keeps_process_log,
                )
            else:
                self._logs.attach()

    def flush_logs(self) -> None:
        """Wait until what this process logged so far is stored."""
        if (logs := self._logs) is not None:
            logs.flush()

    def worker(self, **options: Any) -> "Worker":
        """This process's worker on the run store, started on first use (with
        ``options``: :class:`~tyrocraft.runtime.worker.Worker` arguments; ``max_jobs``
        is the setting's by default, and runs waiting for a person don't count). Its
        maintenance prunes the event log and the log records when due
        (``events.prune_events_due``). Starts the logs too (:meth:`start_logs`).

        The context is the composition root of the in-process worker until
        ``runtime/bootstrap.py`` exists (ADR 0001).
        """
        from ..runtime.worker import Worker
        from .events import prune_events_due
        from .runs import count_waiting, execute_job

        self.start_logs()
        store = self.run_store()
        with self._run_stores_guard:
            if self._worker is None:
                options.setdefault("maintenance", partial(prune_events_due, self))
                options.setdefault("max_jobs", self.settings.max_jobs)
                options.setdefault("waiting", partial(count_waiting, store))
                options.setdefault("run_ids", self.own_runs)
                options.setdefault("full_elsewhere", self.groups.full)
                options.setdefault("context", project_context(self))
                self._worker = Worker(store, partial(execute_job, self), **options)
                self._worker.start()
            return self._worker

    def close_server(self) -> None:
        """:meth:`close` this project, and the others of the server if it is one of its groups."""
        (self._groups.default if self._groups is not None else self).close()

    def hand_back(self) -> None:
        """Give the runs in progress of all groups back to the queue at once: the server is about
        to stop, and would refuse their calls to it. No worker starts from now on."""
        stops = []
        for project in self.groups.opened():
            project.run_worker = False
            if (worker := project._worker) is not None:
                stops.append(threading.Thread(target=worker.stop, args=(True,), daemon=True))
        for stop in stops:
            stop.start()
        for stop in stops:
            stop.join()

    def close(self) -> None:
        """Stop the worker and the logs, and close the run store; they start again on next use.
        Runs in progress go back to the queue: the next worker goes on with them."""
        with self._run_stores_guard:
            worker, self._worker = self._worker, None
        if worker is not None:
            worker.stop(release=True)
            worker.join(CLOSE_SECONDS)  # it uses the store
        with self._run_stores_guard:
            logs, self._logs = self._logs, None
        if logs is not None:
            logs.stop()
        for store in self._run_stores:
            store.close()
        self._run_stores.clear()
        if self.group == DEFAULT_GROUP:  # else they are the server's
            if self._groups is not None:
                self._groups.stop()
            self.access.close()

    @contextmanager
    def status(self, everything: bool = False) -> Iterator[WorkflowStatusLogger]:
        """A status logger on a fresh store, for reads: without the runs of others if the caller
        may not see them (:mod:`.visibility`), unless ``everything``, for totals.

        TinyDB caches query results per instance and would not see runs another
        process records meanwhile, and its reads wait for this process's run writes
        (and these for them), so they never see a half-written file. SQLite reads a
        snapshot: no one waits.
        """
        # That of a deleted group isn't made anew
        create = self.group == DEFAULT_GROUP
        with open_engine(self.store, auto_create_dir=False, create=create) as reading:
            reads: Optional[ContextManager[Any]] = reading.snapshot()
            if reads is None:
                runs = self._run_stores
                reads = runs[0].transaction() if runs else nullcontext()
            with reads:
                shown = reading if everything else for_caller(self, reading)
                yield WorkflowStatusLogger(store=shown)

    @contextmanager
    def escalations(self) -> Iterator[EscalationStore]:
        """The escalation store for changes, on the store runs write to.

        In a transaction, refreshed first, so it sees what other processes
        wrote; waiting runs of this process wake at once.
        """
        store = self.run_store()
        with store.transaction():
            store.refresh()
            yield EscalationStore(store)

    def catalog(self) -> Optional[AssetCatalog]:
        """The project's assets when they live in the store, else None (directories)."""
        if self.settings.assets != "store":
            return None
        engine = self.run_store()
        engine.refresh()  # see what other processes saved
        return AssetCatalog(StoreAssets(engine), [bundled_assets()])

    def schema_loader(self, assets: Optional[AssetCatalog] = None) -> SchemaLoader:
        """A fresh schema loader (files and stored assets may change)."""
        assets = assets or self.catalog()
        return SchemaLoader(assets=assets) if assets else SchemaLoader(self.schema_dirs)

    def prompt_loader(self, assets: Optional[AssetCatalog] = None) -> PromptLoader:
        """A fresh prompt loader (files and stored assets may change)."""
        assets = assets or self.catalog()
        return PromptLoader(assets=assets) if assets else PromptLoader(self.prompt_dirs)

    def workflow_files(self) -> Dict[str, Dict[str, Any]]:
        """The project's workflow files by path, from the directory or the store."""
        return workflows.workflow_files(self.workflows_dir, self.catalog())

    def analytics_options(self, last: Optional[int] = None) -> Dict[str, Any]:
        """The analytics settings as options of workflow_analytics (unset: its defaults)."""
        settings = self.settings
        options: Dict[str, Any] = {
            "last": last or settings.analytics_last_runs,
            "min_executions": settings.degradation_min_executions,
        }
        if settings.degradation_delta is not None:
            options["delta"] = settings.degradation_delta / 100
        return {k: v for k, v in options.items() if v is not None}

    def recommendation_options(self) -> Dict[str, Any]:
        """The thresholds as options of recommendations (unset: their defaults)."""
        options = self.analytics_options()
        options.pop("last", None)  # recommendations look at 200 runs, not the baseline's
        settings = self.settings
        if settings.recommendation_limit_cases is not None:
            options["limit_cases"] = settings.recommendation_limit_cases
        if settings.recommendation_extra_checks_per_week is not None:
            options["extra_checks_per_week"] = settings.recommendation_extra_checks_per_week
        if settings.recommendation_reason_cases is not None:
            options["reason_cases"] = settings.recommendation_reason_cases
        for option, percent in (
            ("certainty", settings.recommendation_certainty),
            ("error_share", settings.recommendation_error_share),
            ("limit_share", settings.recommendation_limit_share),
            ("check_share", settings.recommendation_check_share),
            ("extra_check_share", settings.recommendation_extra_check_share),
            ("reason_share", settings.recommendation_reason_share),
        ):
            if percent is not None:
                options[option] = percent / 100
        return options

    def lessons_options(self) -> Dict[str, Any]:
        """The thresholds that recommendations compare with, as options of whether lessons help."""
        options = self.recommendation_options()
        return {k: options[k] for k in ("delta", "min_executions", "certainty") if k in options}

    def hold_back_options(self) -> Dict[str, Any]:
        """When suggestions are held back, as options of held_back (unset: its defaults)."""
        options: Dict[str, Any] = {}
        if self.settings.hold_back_decisions is not None:
            options["last"] = self.settings.hold_back_decisions
        if self.settings.hold_back_below is not None:
            options["below"] = self.settings.hold_back_below / 100
        return options

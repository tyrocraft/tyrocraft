"""Settings use cases: read and save the project settings, and browse folders for them.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~tyrocraft.application.context.AppContext` first and returns
a model of :mod:`.models`; failures raise :mod:`~tyrocraft.application.errors`. The
settings model and its file live in :mod:`.project_settings`.
"""

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, ContextManager, Dict, List, Optional, Tuple

from ..core.availability import available_tools
from ..core.mcp_tools import MCPConfigError, MCPServerConfig, MCPToolManager, load_mcp_config
from ..core.model_discovery import ModelDiscoveryError, client_endpoint, discover_models
from ..core.model_registry import ModelRegistry
from ..core.nosql_engine import NoSQLEngine, open_store, same_store, store_exists
from . import project_settings, run_tokens, token_limits
from .errors import Conflict, Forbidden, Invalid, NotFound
from .models import (
    Browse,
    BuilderWorkflow,
    BuilderWorkflowList,
    ListedModel,
    ListedTool,
    McpServer,
    McpServerList,
    McpTool,
    ModelList,
    SettingsExport,
    SettingsView,
    ToolList,
)
from .project_settings import (
    ADMIN_SETTINGS,
    OWN_MCP_SERVER,
    SERVER_SETTINGS,
    SERVER_WIDE_SETTINGS,
    SettingsError,
    StudioSettings,
    kept_settings,
    latest_limits,
    leave_store,
    load_settings,
    settings_lock,
    store_settings,
    stored_settings,
    usable_changes,
    with_server,
)
from .roles import ADMIN, DEFAULT_GROUP, at_least, caller, confirm
from .visibility import mark_scheduled

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)


def get_settings(ctx: "AppContext") -> SettingsView:
    """The settings in effect, where they come from and what is wrong with them. Only super
    admins see paths, addresses of servers and the MCP configuration."""
    ctx.refresh_settings()
    settings = ctx.settings
    if not sees_all():
        seen = {name: getattr(settings, name) for name in ADMIN_SETTINGS}
        problems = settings.problems(ctx.root)
        locked = [n for n in settings.to_dict() if n not in ADMIN_SETTINGS]
        if not at_least(caller().role_in(ctx.group), ADMIN):
            locked = list(settings.to_dict())
        return SettingsView(
            file=None,
            editable=ctx.settings_path is not None,
            root=None,
            store=None,
            store_after_restart=None,
            settings=StudioSettings(
                assets=settings.assets,
                **{**seen, "switched_off": _last_values(settings, seen=True)},
            ),
            overridden=[name for name in ctx.overridden if name in seen],
            problems={name: why for name, why in problems.items() if name in seen},
            warnings={},
            api_key_set=bool(os.environ.get(settings.api_key_env)),
            api_key_withheld=False,
            locked=locked,
            version=settings.version(),
        )
    return SettingsView(
        file=str(ctx.settings_path) if ctx.settings_path else None,
        editable=ctx.settings_path is not None,
        root=str(ctx.root),
        store=ctx.store,
        # differs from "store" once another store is saved: it applies after a restart
        store_after_restart=settings.resolve_store(ctx.root, settings.store) or ctx.store,
        settings=settings,
        overridden=list(ctx.overridden),
        problems=settings.problems(ctx.root),
        api_key_set=bool(os.environ.get(settings.api_key_env)),
        api_key_withheld=ctx.key_withheld(),
        locked=[] if ctx.group == DEFAULT_GROUP else list(SERVER_WIDE_SETTINGS),
        warnings=settings.warnings(),
        version=settings.version(),
    )


def list_models(ctx: "AppContext", refresh: bool = False) -> ModelList:
    """The models to choose from: the model registry's, then those the base URL lists.

    The server is asked as ``engine.build()`` asks it (``GET {base_url}/models`` and
    the server's own details; see :mod:`tyrocraft.core.model_discovery`), its
    answer reused for a few minutes unless ``refresh``.
    """
    models: Dict[str, ListedModel] = {}
    if ctx.model_registry_path:
        try:
            with ModelRegistry(db_path=str(ctx.model_registry_path)) as registry:
                for model in registry.list_models_for_recommender():
                    models[model["model_id"]] = _listed(model, "registry")
        except Exception as e:  # the Settings page reports the registry's problems
            logger.info("Model registry unreadable: %s", e)
    endpoint = client_endpoint(ctx.llm_client)
    error = None
    if endpoint:
        try:
            discovered = discover_models(*endpoint, refresh=refresh)
        except ModelDiscoveryError as e:
            discovered, error = [], str(e)
        for model in discovered:
            known = models.get(model["model_id"])
            models[model["model_id"]] = (
                known.model_copy(update={"source": "both", "loaded": _listed(model, "both").loaded})
                if known
                else _listed(model, "discovered")
            )
    return ModelList(
        models=list(models.values()),
        default_model=ctx.default_model,
        discovered_from=endpoint[0] if endpoint and sees_all() else None,
        discovery_error=error if error is None or sees_all() else "The model server can't be asked",
    )


def list_tools(ctx: "AppContext") -> ToolList:
    """The tools of the MCP servers (bundled or of ``--mcp``; not those
    with ``builder: false`` or switched off), as a run that uses them finds them
    (see :func:`tyrocraft.core.availability.available_tools`); none without
    servers, and why when the servers can't be asked."""
    try:
        tools = available_tools(ctx.mcp_config(), schemas=True)
    except Exception as e:  # unreachable or misconfigured servers, too many tools
        return ToolList(tools=[], error=str(e))
    return ToolList(tools=[ListedTool.model_validate(tool) for tool in tools], error=None)


def list_mcp_servers(ctx: "AppContext") -> McpServerList:
    """Every MCP server of the project with its tools and what is switched off, for the
    Settings page. Each that is on is asked by itself, so one that can't be reached doesn't
    hide the others."""
    try:
        configs = ctx.mcp_config()
        own = load_mcp_config(ctx.mcp_servers) if ctx.mcp_servers else {}
    except MCPConfigError as e:
        return McpServerList(servers=[], error=str(e))

    def listed(config: MCPServerConfig) -> McpServer:
        tools: List[McpTool] = []
        error = None
        if not config.disabled:
            asked = replace(config, disabled_tools=frozenset())  # those that are off too
            try:
                with MCPToolManager({config.name: asked}) as manager:
                    tools = [
                        McpTool(
                            tool=spec.name,
                            description=spec.description,
                            side_effects=spec.side_effects,
                            classified=spec.classified,
                            enabled=spec.name not in config.disabled_tools,
                        )
                        for spec in manager.list_tools(config.name)
                    ]
            except Exception as e:  # unreachable or misconfigured
                error = str(e) or type(e).__name__
        return McpServer(
            server=config.name,
            source="yours" if config.name in own else "bundled",
            builder=config.builder,
            timeout_seconds=config.timeout_seconds,
            enabled=not config.disabled,
            tools=tools,
            error=error,
        )

    bundled = None if OWN_MCP_SERVER in own else configs.get(OWN_MCP_SERVER)
    asks_own = bundled is not None and not bundled.disabled  # the Studio's /mcp wants a login
    with (
        run_tokens.for_listing(ctx) if asks_own else nullcontext() as token,
        ThreadPoolExecutor(max_workers=8) as pool,
    ):
        if token:
            headers = {"Authorization": f"Bearer {token}"}
            configs[OWN_MCP_SERVER] = replace(configs[OWN_MCP_SERVER], headers=headers)
        return McpServerList(servers=list(pool.map(listed, configs.values())), error=None)


def list_builder_workflows(ctx: "AppContext") -> BuilderWorkflowList:
    """The workflows that the workflow builder may use as steps or could, for the Settings
    page: every listed one, then those that the setting names but nobody finds."""
    from .runs import engine  # runs imports this module

    checker = engine(ctx, dry_run=True)
    offered = ctx.settings.builder_workflows
    listed = ctx.workflow_files()

    def text(file: str, key: str) -> Optional[str]:
        value = ((listed.get(file) or {}).get("definition") or {}).get(key)
        return value if isinstance(value, str) else None

    return BuilderWorkflowList(
        workflows=[
            BuilderWorkflow(
                file=file,
                workflow_name=text(file, "workflow_name"),
                description=text(file, "description"),
                offered=file in offered,
                problem=checker.offer_problem(file),
            )
            for file in dict.fromkeys([*listed, *offered])
        ]
    )


def _listed(model: Dict[str, Any], source: str) -> ListedModel:
    return ListedModel.model_validate(
        {
            "model_id": model["model_id"],
            "source": source,
            "capabilities": model.get("capabilities") or [],
            "context_window": model.get("context_window"),
            "loaded": (model.get("metadata") or {}).get("loaded"),
        }
    )


def check_editable(ctx: "AppContext") -> None:
    """Raise :class:`Conflict` if there is no settings file to save to."""
    if ctx.settings_path is None:
        raise Conflict("The studio was started without a settings file")


def save_settings(
    ctx: "AppContext", document: Any, send_key: bool = False, replaces: Optional[str] = None
) -> SettingsView:
    """Check the whole settings object, keep it and apply it at once: in the store of a project
    with ``assets: store``, else in its file.

    An admin of the group changes :data:`~.project_settings.ADMIN_SETTINGS`; what they don't see
    stays as it is. The others need a super admin who confirms it (:func:`~.roles.confirm`). A
    new server as ``base_url`` gets the API key only with ``send_key``, or after a restart.
    A limit for the whole server (:data:`~.project_settings.SERVER_WIDE_SETTINGS`) ends only with a
    null, not if it is left out. ``replaces``: the ``version`` of the settings that the change is based on.
    Without it, the change counts as based on those in effect here.

    Raises:
        Conflict: No settings file to save to, or the settings changed since, also in the file.
            Those in effect are the changed ones then
        Invalid: The settings can't be used (``errors`` maps each field to why)
        Forbidden: Only a super admin may change one of them, or has to confirm it
    """
    view, before, saved = _save(ctx, document, send_key, replaces)
    if ctx.group == DEFAULT_GROUP:
        token_limits.after_save(ctx, before, saved, everywhere=False)
    return view


def _save(
    ctx: "AppContext",
    document: Any,
    send_key: bool = False,
    replaces: Optional[str] = None,
    partial: bool = False,
) -> Tuple[SettingsView, Optional[int], Optional[int]]:
    """The settings, with ``max_token_days`` before this save and after it. ``partial``: what
    ``document`` leaves out stays as it is. Reading, checking and writing
    are one step, also for other processes that share the store or the file."""
    check_editable(ctx)
    assert ctx.settings_path is not None
    with (
        ctx.settings_guard,
        settings_lock(ctx.settings_path, make_folder=ctx.group == DEFAULT_GROUP),
        ctx.run_store().transaction() if ctx.settings.assets == "store" else nullcontext(),
    ):
        base = None
        try:
            ctx.refresh_settings(at_once=True)
            # First, as it changes nothing if they can't be read
            limits = latest_limits(ctx.settings, ctx.settings_path, ctx.store, ctx.run_store)
            changed, now, base = _take_over(ctx, ctx.settings_path)
        except SettingsError as e:
            if _readable(ctx.settings_path):  # it is those in the store: saving would abandon them
                raise Invalid("The settings can't be read as they are kept", e.errors) from e
            # Saving replaces a broken file
            logger.warning("The settings file can't be read: the settings known before count")
            _forget_store(ctx)
        else:
            latest = {name: getattr(limits, name) for name in SERVER_WIDE_SETTINGS}
            if any(getattr(ctx.settings, name) != limit for name, limit in latest.items()):
                ctx.apply(replace(ctx.settings, **latest), keep_client=True, trusted=False)
            base = replace(base, **latest)
            saved = base if partial else ctx.settings
            hidden = [name for name in changed if getattr(saved, name) != getattr(now, name)]
            if ctx.key_env_withheld:  # as in the store, which this would replace
                hidden, ctx.key_env_withheld = [*hidden, "api_key_env"], False
            if partial:
                _check_server(ctx, document, changed)
            if hidden or (changed and not partial and replaces is None):
                raise Conflict(
                    f"The settings file changed meanwhile ({', '.join(hidden or changed)}): "
                    + (
                        "this process has another value, or it can't be used. Saving again replaces it"
                        if hidden
                        else "load the settings again"
                    )
                )
        limit = (ctx.settings if not partial else base or ctx.settings).max_token_days
        if not partial:
            view = _save_settings(ctx, document, send_key, replaces)
            ctx.server_changed = ctx.server_changed and not sees_all()
            return view, limit, ctx.settings.max_token_days
        base, names_server = base or ctx.settings, "base_url" in document
        names_both = names_server and "api_key_env" in document and sees_all()
        if isinstance(last := document.get("switched_off"), dict):
            document = {**document, "switched_off": {**base.switched_off, **last}}
        document = {**base.to_dict(), **document}
        view = _save_settings(ctx, document, send_key, replaces, base, names_server)
        ctx.server_changed = ctx.server_changed and not names_both
        return view, limit, ctx.settings.max_token_days


def _check_server(ctx: "AppContext", document: Dict[str, Any], changed: List[str]) -> None:
    """Raise ``Conflict``, once, if some settings are saved with only one of the server and its API
    key, and one of them was changed elsewhere: the two needn't belong together."""
    pair = ("base_url", "api_key_env")
    meanwhile = ctx.server_changed or any(name in changed for name in pair)
    if meanwhile and len([name for name in pair if name in document]) == 1:
        ctx.server_changed = not sees_all()  # others can't save a server: it isn't theirs to know
        raise Conflict(
            "base_url or api_key_env changed meanwhile: load the settings again, and save both, "
            "so that no server gets the key of another"
        )


def _take_over(ctx: "AppContext", path: Path) -> Tuple[List[str], StudioSettings, StudioSettings]:
    """Put into effect what another process or an editor changed in the settings file since this
    one last read it, except where a flag counts or the value can't be used.

    Returns:
        The names of the settings that changed, those that are kept now, and those that a save of
        some settings is based on: those in effect, but in a process started with folders of its
        own, which doesn't use the settings in the store, with these. What it saves replaces them

    Raises:
        SettingsError: The file, or the settings in the store that it points to, can't be read
        Conflict: The settings moved into the store or out of it, which takes a restart
    """
    mine, seen = ctx.settings, ctx.settings_seen_in_file
    if not path.is_file():
        _forget_store(ctx)
        return [], mine, mine
    in_store = mine.assets == "store"  # then they are up to date (AppContext.refresh_settings)
    now, found = kept_settings(path, ctx.store, ctx.run_store)
    if now.assets == "store" and (in_store or not found):  # the file only has the server's
        now = replace(seen, **{name: getattr(now, name) for name in SERVER_SETTINGS})
    moved = (now.assets == "store") != in_store and now.assets != seen.assets
    if moved and "assets" not in ctx.flags:
        raise Conflict(
            f"The settings file says 'assets: {now.assets or 'files'}' now: restart this process "
            "to use the settings from there"
        )
    changed = [name for name, value in now.to_dict().items() if value != getattr(seen, name)]
    in_file = not in_store and "store" not in (now.assets, seen.assets)
    taken = {
        name: value
        for name, value in now.to_dict().items()
        if name not in ctx.flags
        and value != getattr(mine, name)
        and (
            (name in changed and getattr(mine, name) == getattr(seen, name))
            # Also what couldn't be used the last time. That of the flag --store isn't in ctx.flags
            or (in_file and name != "store")
        )
    }
    usable = usable_changes(mine, taken, ctx.root)
    settings = with_server(replace(mine, **usable), mine, now, ctx.flags)
    names = [name for name in taken if getattr(settings, name) != getattr(mine, name)]
    if names:
        # Not trusted: nobody confirmed that a new server gets the API key
        ctx.apply_changed(settings)
        logger.info("Settings changed in the file: %s", ", ".join(names))
    if bad := [name for name in taken if name not in names]:
        logger.warning("Changed settings that can't be used: %s", ", ".join(bad))
    ctx.settings_seen_in_file = now
    if ctx.keeps_here(now):
        ctx.settings_kept_in = ctx.store
    elif now.assets != "store":
        ctx.settings_kept_in = None
    elif not in_store and ctx.settings_kept_in is None:  # else where they were before it changed
        ctx.settings_kept_in = now.resolve_store(ctx.root, now.store)
    if now.assets != "store" or in_store:
        return changed, now, settings
    kept = {
        name: value
        for name, value in now.to_dict().items()
        if name not in SERVER_SETTINGS and name not in ctx.flags
    }
    base = with_server(replace(settings, **kept), settings, now, ctx.flags)
    if base.api_key_env != now.api_key_env:
        logger.warning("The api_key_env in the store isn't for the server of --base-url: left out")
    return changed, now, base


def _forget_store(ctx: "AppContext") -> None:
    """Without a file that says so, the settings in a store that this process doesn't use may be
    another project's by now."""
    if ctx.settings.assets != "store":
        ctx.settings_kept_in = None


def _readable(path: Optional[Path]) -> bool:
    try:
        return path is not None and bool(load_settings(path))
    except SettingsError:
        return False


def _save_settings(
    ctx: "AppContext",
    document: Any,
    send_key: bool,
    replaces: Optional[str],
    base: Optional[StudioSettings] = None,
    names_server: bool = True,
) -> SettingsView:
    """``base``: the settings that ``document`` changes, if they aren't those in effect.
    ``names_server``: whether the caller gave the ``base_url`` in it, not another process."""
    in_effect, in_process = ctx.settings, caller().user_id is None
    before = base or in_effect
    if replaces is not None and replaces != before.version():
        raise Conflict("Somebody else changed the settings meanwhile: load them again")
    try:
        if not sees_all() and isinstance(document, dict):
            document = _with_unseen(before, document)
        if isinstance(document, dict):  # who doesn't know of a limit for all doesn't lift it
            kept = {name: getattr(before, name) for name in SERVER_WIDE_SETTINGS}
            document = {**kept, **document}
        settings = StudioSettings.from_dict(document)
        if before.assets == "store" and settings.assets != "store":
            # Switching to files: default to the folders ``assets export`` writes
            settings = settings.with_asset_folders(ctx.root)
        if ctx.group != DEFAULT_GROUP and (
            misplaced := [
                name
                for name in SERVER_WIDE_SETTINGS
                if getattr(settings, name) not in (None, getattr(before, name))
            ]
        ):
            where = f"set it in the group {DEFAULT_GROUP}: it counts for the whole server"
            raise SettingsError(dict.fromkeys(misplaced, where))
        if settings.assets == "store" and settings.mcp != before.mcp:
            settings = settings.with_mcp_document(ctx.root)
        if any(
            getattr(before, name) != getattr(settings, name)
            for name in before.to_dict()
            if name not in ADMIN_SETTINGS
        ):
            confirm()
        if settings.assets == "store":  # a path that a flag gave
            settings = settings.with_mcp_document(ctx.root)
        if problems := settings.problems(ctx.root):
            raise SettingsError(problems)
        if settings.assets == "store" != before.assets:
            token_limits.before_joining_store(ctx, settings.max_token_days)
    except SettingsError as e:
        raise Invalid(str(e), e.errors) from e
    if settings.runs_of_others not in (None, before.runs_of_others):
        mark_scheduled(ctx.run_store(), "scheduled")
    changed = [k for k, v in settings.to_dict().items() if v != getattr(before, k)]
    client, given, servers = ctx.llm_client, ctx.client_given, set(ctx.key_servers)
    try:
        ctx.apply(settings, trusted=(in_process and names_server) or (send_key and _confirmed()))
        keep_settings(ctx, settings)
    except Exception:
        ctx.key_servers = servers  # the new one isn't confirmed by a save that failed
        ctx.apply(in_effect, trusted=False)
        ctx.llm_client, ctx.client_given = client, given
        raise
    ctx.settings_seen_in_file = settings
    if changed:
        logger.info("Settings changed: %s", ", ".join(changed))  # never their values
    ctx.overridden.clear()  # what is kept now is what is in effect
    ctx.flags.clear()
    return get_settings(ctx)


def _confirmed() -> bool:
    person = caller()
    return person.confirmed and person.super_admin and not person.limited


def _store_at(ctx: "AppContext", location: Optional[str]) -> ContextManager[Optional[NoSQLEngine]]:
    """The store at ``location``, if there is one."""
    if location is not None and same_store(location, ctx.store):
        return nullcontext(ctx.run_store())
    if location is None or not store_exists(location):
        return nullcontext()
    return open_store(location, auto_create_dir=False)


def _move_to_file(ctx: "AppContext", settings: StudioSettings, make_folder: bool) -> None:
    """Write the settings to the file, and end those of this project in the store, for its other
    processes. If it has just moved to another store, both have them."""
    assert ctx.settings_path is not None and ctx.settings_kept_in is not None
    seen = ctx.settings_seen_in_file
    named = seen.resolve_store(ctx.root, seen.store)
    if named is not None and same_store(named, ctx.settings_kept_in):
        named = None
    with _store_at(ctx, ctx.settings_kept_in) as own, _store_at(ctx, named) as new:
        with (
            own.transaction() if own else nullcontext(),
            new.transaction() if new else nullcontext(),
        ):
            project_settings.save_settings(ctx.settings_path, settings, make_folder)
            kept = stored_settings(own) if own else None
            copied = stored_settings(new) if new else None
            if own:
                leave_store(own)
            # Different ones may be another project's: the file may have been changed by hand
            if new and kept and copied and copied["settings"] == kept["settings"]:
                leave_store(new)
    ctx.settings_kept_in = None


def keep_settings(ctx: "AppContext", settings: StudioSettings) -> None:
    """Write the settings where the project keeps them."""
    assert ctx.settings_path is not None
    make_folder = ctx.group == DEFAULT_GROUP
    if settings.assets != "store":
        if ctx.settings_kept_in is not None:
            _move_to_file(ctx, settings, make_folder)
        else:  # those in the store, if any, are another project's
            project_settings.save_settings(ctx.settings_path, settings, make_folder)
        return
    location = settings.resolve_store(ctx.root, settings.store)
    if location is not None and not same_store(location, ctx.store):
        # In use after a restart. First, as this may fail
        with open_store(location, auto_create_dir=False) as new:
            try:  # other projects may use it already
                if settings.store != ctx.settings_seen_in_file.store:  # else an earlier save moved
                    there = token_limits.limit_of(stored_settings(new))
                    token_limits.refuse_higher(ctx, settings.max_token_days, [there])
            except SettingsError as e:
                raise Invalid(str(e), e.errors) from e
            store_settings(new, settings, ctx.key_confirmed())
    store_settings(ctx.run_store(), settings, ctx.key_confirmed())
    project_settings.save_server_settings(ctx.settings_path, settings, make_folder)
    ctx.settings_kept_in = ctx.store


def sees_all() -> bool:
    """Whether the caller sees paths, addresses and the MCP configuration: super admins."""
    person = caller()
    return person.super_admin and not person.limited


def _last_values(settings: StudioSettings, seen: bool) -> Dict[str, int]:
    """The last values of the settings that are off: of those that an admin sees, or the others."""
    last = settings.switched_off.items()
    return {name: value for name, value in last if (name in ADMIN_SETTINGS) is seen}


def _with_unseen(settings: StudioSettings, document: Dict[str, Any]) -> Dict[str, Any]:
    """What an admin sends, with the settings that they don't see as they are.

    Raises:
        Forbidden: They ask to change one of those (``errors`` names it)
    """
    now = settings.to_dict()
    unseen = [name for name in now if name not in ADMIN_SETTINGS]
    shown = StudioSettings().to_dict()  # what they see instead
    if refused := [n for n in unseen if document.get(n) not in (None, "", [], shown[n], now[n])]:
        errors = {name: "only a super admin can change this" for name in refused}
        refusal = f"Only a super admin can change {', '.join(refused)}"
        raise Forbidden(refusal, errors, {"limited": True} if caller().limited else None)
    document = {**document, **{name: now[name] for name in unseen}}
    last = document.get("switched_off") or {}
    if isinstance(last, dict):  # else it is refused as it is
        document["switched_off"] = {
            **{name: value for name, value in last.items() if name not in unseen},
            **_last_values(settings, seen=False),
        }
    return document


def export_settings(ctx: "AppContext") -> SettingsExport:
    """The settings to take to another project: without those of the server (paths, the store,
    what counts for all of it), and with the content of the MCP configuration."""
    settings = ctx.settings.with_mcp_document(ctx.root)
    left = (*SERVER_SETTINGS, *SERVER_WIDE_SETTINGS)
    kept = {k: v for k, v in settings.to_dict().items() if k not in left}
    kept["switched_off"] = {k: v for k, v in settings.switched_off.items() if k not in left}
    return SettingsExport(settings=kept)


def import_settings(ctx: "AppContext", document: Any) -> SettingsView:
    """Take over settings that :func:`export_settings` gave; those it lacks stay as they are.
    A null for ``max_token_days`` lifts the limit for all settings files that share the users in a
    database (:mod:`.token_limits`). Raises as :func:`save_settings`."""
    given = document.get("settings", document) if isinstance(document, dict) else document
    if not isinstance(given, dict):
        raise Invalid("Send the settings as a JSON object")
    if refused := [name for name in given if name in SERVER_SETTINGS]:
        raise Invalid(f"These belong to the server, not to the project: {', '.join(refused)}")
    lifts = given.get("max_token_days", 0) is None and ctx.group == DEFAULT_GROUP and sees_all()
    try:
        everywhere = lifts and token_limits.others_have_one(ctx)
    except SettingsError as e:
        raise Invalid("The settings can't be read as they are kept", e.errors) from e
    if everywhere:
        confirm()
    view, before, saved = _save(ctx, given, partial=True)
    if everywhere:
        token_limits.lift_in_store(ctx)
    if ctx.group == DEFAULT_GROUP:
        token_limits.after_save(ctx, before, saved, everywhere)
    return view


def browse(ctx: "AppContext", path: Optional[str] = None, files: bool = False) -> Browse:
    """The folders (and, with ``files``, files) in ``path``, for the Settings page's picker.

    Names only, never contents; relative paths are relative to ``ctx.root``.

    Raises:
        NotFound: No folder at ``path``
        Forbidden: The folder can't be listed
    """
    try:
        directory = (ctx.root / Path(path or ".").expanduser()).resolve()
        found = directory.is_dir()
    except (OSError, RuntimeError, ValueError):  # a name too long, no such user, a null byte
        raise NotFound("No folder has this path") from None
    if not found:
        raise NotFound(f"No folder at {directory}")
    folders: List[str] = []
    names: List[str] = []
    try:
        for child in sorted(directory.iterdir(), key=lambda c: c.name.lower()):
            if child.name.startswith("."):
                continue
            if child.is_dir():
                folders.append(child.name)
            elif files and child.is_file():
                names.append(child.name)
    except OSError as e:
        raise Forbidden(f"Can't list {directory}: {e.strerror}") from e
    relative = os.path.relpath(directory, ctx.root)
    return Browse(
        path=str(directory),
        relative=None if relative.startswith("..") else relative,
        parent=str(directory.parent) if directory.parent != directory else None,
        home=str(Path.home()),
        folders=folders,
        files=names,
    )

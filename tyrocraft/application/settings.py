"""Settings use cases: read and save the project settings, and browse folders for them.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~tyrocraft.application.context.AppContext` first and returns
a model of :mod:`.models`; failures raise :mod:`~tyrocraft.application.errors`. The
settings model and its file live in :mod:`.project_settings`.
"""

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Literal, Optional

from ..core.availability import available_tools
from ..core.mcp_tools import MCPConfigError, MCPServerConfig, MCPToolManager, load_mcp_config
from ..core.model_discovery import ModelDiscoveryError, client_endpoint, discover_models
from ..core.model_registry import ModelRegistry
from . import project_settings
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
    SettingsView,
    ToolList,
)
from .project_settings import SettingsError, StudioSettings

if TYPE_CHECKING:
    from .context import AppContext

logger = logging.getLogger(__name__)


def get_settings(ctx: "AppContext") -> SettingsView:
    """The settings in effect, where they come from and what is wrong with them."""
    settings = ctx.settings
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
        discovered_from=endpoint[0] if endpoint else None,
        discovery_error=error,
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

    with ThreadPoolExecutor(max_workers=8) as pool:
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


#: Who saves settings: code or a command on the project itself ("process"), or a request to
#: the Studio's API, from this machine or over the network. The API has no logins, so what
#: gives away secrets or switches off approvals depends on it
Origin = Literal["process", "local", "network"]

#: Settings that can't be changed by a request, and those only by one from this machine
FILE_ONLY = ("api_key_env",)
LOCAL_ONLY = ("mcp", "model_registry", "unattended_tools")  # a registry names servers


def _refused(old: StudioSettings, new: StudioSettings, origin: Origin) -> Dict[str, str]:
    """Each setting ``new`` changes that ``origin`` may not, and how to change it."""
    names = {
        "process": (),
        "local": FILE_ONLY,
        "network": (*FILE_ONLY, *LOCAL_ONLY),
    }[origin]
    how = {name: "can only be changed in studio.json, with a restart" for name in FILE_ONLY}
    how.update(
        {name: "can only be changed on the machine the Studio runs on" for name in LOCAL_ONLY}
    )
    return {name: how[name] for name in names if getattr(old, name) != getattr(new, name)}


def save_settings(
    ctx: "AppContext", document: Any, origin: Origin = "process", send_key: bool = False
) -> SettingsView:
    """Check the whole settings object, write it to the file and apply it at once.

    ``origin``: who asks, which decides what they may change (:data:`FILE_ONLY`,
    :data:`LOCAL_ONLY`). A request that names a new server as ``base_url`` doesn't make the
    Studio send it the API key, unless it comes from this machine and confirms it with
    ``send_key``; a restart confirms it too.

    Raises:
        Conflict: No settings file to save to
        Invalid: The settings can't be used (``errors`` maps each field to why)
    """
    with ctx.settings_guard:
        return _save_settings(ctx, document, origin, send_key)


def _save_settings(
    ctx: "AppContext", document: Any, origin: Origin, send_key: bool
) -> SettingsView:
    check_editable(ctx)
    assert ctx.settings_path is not None
    try:
        settings = StudioSettings.from_dict(document)
        if ctx.settings.assets == "store" and settings.assets != "store":
            # Switching to files: default to the folders ``assets export`` writes
            settings = settings.with_asset_folders(ctx.root)
        if problems := settings.problems(ctx.root):
            raise SettingsError(problems)
        if refused := _refused(ctx.settings, settings, origin):
            raise SettingsError(refused)
    except SettingsError as e:
        raise Invalid(str(e), e.errors) from e
    project_settings.save_settings(ctx.settings_path, settings)
    before = ctx.settings.to_dict()
    ctx.apply(settings, trusted=origin == "process" or (origin == "local" and send_key))
    if changed := [name for name, value in settings.to_dict().items() if value != before[name]]:
        logger.info("Settings changed: %s", ", ".join(changed))  # never their values
    ctx.overridden.clear()  # the file now holds what is in effect
    return get_settings(ctx)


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

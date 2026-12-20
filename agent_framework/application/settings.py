"""Settings use cases: read and save the project settings, and browse folders for them.

Shared by the Studio API (and later the CLI and MCP server). Every use case takes
the :class:`~agent_framework.application.context.AppContext` first and returns
a model of :mod:`.models`; failures raise :mod:`~agent_framework.application.errors`. The
settings model and its file live in :mod:`.project_settings`.
"""

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, List, Optional

from . import project_settings
from .errors import Conflict, Forbidden, Invalid, NotFound
from .models import Browse, SettingsView
from .project_settings import SettingsError, StudioSettings

if TYPE_CHECKING:
    from .context import AppContext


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
    )


def check_editable(ctx: "AppContext") -> None:
    """Raise :class:`Conflict` if there is no settings file to save to."""
    if ctx.settings_path is None:
        raise Conflict("The studio was started without a settings file")


def save_settings(ctx: "AppContext", document: Any) -> SettingsView:
    """Check the whole settings object, write it to the file and apply it at once.

    Raises:
        Conflict: No settings file to save to
        Invalid: The settings can't be used (``errors`` maps each field to why)
    """
    check_editable(ctx)
    assert ctx.settings_path is not None
    try:
        settings = StudioSettings.from_dict(document)
        if ctx.settings.assets == "store" and settings.assets != "store":
            # Switching to files: default to the folders ``assets export`` writes
            settings = settings.with_asset_folders(ctx.root)
        if problems := settings.problems(ctx.root):
            raise SettingsError(problems)
    except SettingsError as e:
        raise Invalid(str(e), e.errors) from e
    project_settings.save_settings(ctx.settings_path, settings)
    ctx.apply(settings)
    ctx.overridden.clear()  # the file now holds what is in effect
    return get_settings(ctx)


def browse(ctx: "AppContext", path: Optional[str] = None, files: bool = False) -> Browse:
    """The folders (and, with ``files``, files) in ``path``, for the Settings page's picker.

    Names only, never contents; relative paths are relative to ``ctx.root``.

    Raises:
        NotFound: No folder at ``path``
        Forbidden: The folder can't be listed
    """
    directory = (ctx.root / Path(path or ".").expanduser()).resolve()
    if not directory.is_dir():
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

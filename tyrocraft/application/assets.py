"""Copy use cases: assets between the store and folders, and a whole store to another.

They need only the store and the root relative paths are resolved against, so they
take any :class:`StoreContext` (an :class:`~.context.AppContext` is one): the CLI
runs them without the Studio's settings.
"""

import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Sequence

from ..core.assets import AssetError, DirectoryAssets, StoreAssets
from ..core.assets import copy_assets as _copy
from ..core.nosql_engine import (
    NOT_COPIED,
    NoSQLEngine,
    StoreFormatError,
    StoreNotEmpty,
    check_empty,
    check_not_newer,
    open_engine,
    open_store,
    resolve_store,
    same_store,
    store_exists,
    store_file,
    store_problem,
)
from ..core.nosql_engine import copy_store as _copy_store
from .errors import BadRequest, Invalid
from .models import AssetsCopied, StoreCopied
from .roles import signed

logger = logging.getLogger(__name__)

KINDS = {"workflow": "workflows", "schema": "schemas", "prompt": "prompts"}


class StoreContext(Protocol):
    """What the copy use cases need: the root, the store location and the open store."""

    root: Path
    store: str

    def run_store(self) -> NoSQLEngine: ...


def copy_assets(
    ctx: StoreContext,
    direction: Any,
    workflows: Any = None,
    schemas: Any = None,
    prompts: Any = None,
    dry_run: bool = False,
    author: Optional[str] = None,
    kinds: Optional[Sequence[str]] = None,
) -> AssetsCopied:
    """Copy the latest assets between the store and folders.

    ``direction`` ``export`` writes every stored asset into the folders (created;
    a file at the same path is replaced), ``import`` saves the folders' files in
    the store (a revision only where the content changed), by ``author`` if given.
    ``workflows``, ``schemas`` and ``prompts`` are a path or a list of paths,
    relative to ``ctx.root``; empty ones mean ``workflows``, ``schemas`` and
    ``prompts`` there. Only ``kinds`` (``workflow``, ``schema``, ``prompt``; default
    all) are copied. With ``dry_run`` nothing is
    copied: the counts and the files an export would replace are returned.

    Raises:
        BadRequest: A bad direction or path, or the assets can't be copied
        Invalid: Folders to import from are missing (``errors`` per folder name)
    """
    if direction not in ("export", "import"):
        raise BadRequest('direction must be "export" or "import"')
    kinds = list(KINDS) if kinds is None else kinds
    if not isinstance(kinds, list) or not set(kinds) <= set(KINDS):
        raise BadRequest(f"kinds must be a list of {', '.join(KINDS)}")
    exporting = direction == "export"
    folders: Dict[str, List[Path]] = {}
    for kind, name in KINDS.items():
        value = {"workflow": workflows, "schema": schemas, "prompt": prompts}[kind]
        values = [value] if isinstance(value, str) else value or []
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise BadRequest(f"{name} must be a path or a list of paths")
        folders[kind] = [ctx.root / Path(v).expanduser() for v in values if v.strip()] or [
            ctx.root / name
        ]
    if not exporting:
        missing = {
            KINDS[k]: f"no directory at {d}" for k in kinds for d in folders[k] if not d.is_dir()
        }
        if missing:
            raise Invalid("Missing folders", errors=missing)
    # Counting files needs no store: opening a missing one would create it
    counts_only = dry_run and not exporting and store_problem(ctx.store)
    engine = open_store() if counts_only else ctx.run_store()
    engine.refresh()  # see what other processes saved
    stored = StoreAssets(engine)
    files = DirectoryAssets(
        {k: ds[:1] if exporting else ds for k, ds in folders.items()}, read_only=not exporting
    )
    source, target = (stored, files) if exporting else (files, stored)
    replaced: List[str] = []
    try:
        if dry_run:
            copied = {kind: len(source.list(kind)) for kind in kinds}
            if exporting:
                for kind in kinds:
                    for asset in stored.list(kind):
                        existing = files.get(kind, asset.path)
                        if existing and existing.hash != asset.hash:
                            replaced.append(str(folders[kind][0] / asset.path))
        else:
            if exporting:  # all three, so the settings can name them
                for kind_folders in folders.values():
                    kind_folders[0].mkdir(parents=True, exist_ok=True)
            copied = _copy(source, target, kinds, author=None if exporting else signed(author))
    except AssetError as e:
        raise BadRequest(str(e)) from e
    if not dry_run:
        counts = ", ".join(f"{n} {KINDS[kind]}" for kind, n in copied.items())
        logger.info("Assets %sed: %s", direction, counts)
    return AssetsCopied(
        direction=direction,
        dry_run=bool(dry_run),
        copied=copied,
        replaced=replaced,
        folders={KINDS[k]: [str(d) for d in ds] for k, ds in folders.items()},
        store=ctx.store,
    )


def count_documents(ctx: StoreContext) -> Dict[str, int]:
    """How many documents of each collection a copy of the store would have."""
    source = ctx.run_store()
    source.refresh()  # see what other processes wrote
    with source.transaction():
        return {
            c: n
            for c in source.list_collections()
            if c not in NOT_COPIED and (n := source.count(c))
        }


def copy_store(ctx: StoreContext, target: Any, dry_run: bool = False) -> StoreCopied:
    """Copy everything in the store to ``target``, an empty or new store.

    ``target`` is relative to ``ctx.root``. With ``dry_run`` nothing is copied
    (nor created): the documents per collection are returned.

    Raises:
        BadRequest: ``target`` is not a store location
        Invalid: The target can't be opened, is the store in use or isn't empty
    """
    if not isinstance(target, str) or not target.strip():
        raise BadRequest("target must be a store location")
    location = resolve_store(ctx.root, target.strip())
    assert location is not None
    problem = store_problem(location, creatable=True)
    if not problem and same_store(location, ctx.store):
        problem = "it is the store in use"
    if problem:
        raise Invalid(f"Target store: {problem}")
    source = ctx.run_store()
    source.refresh()  # see what other processes wrote
    try:
        if dry_run:
            copied = count_documents(ctx)
        # Before its format is looked at: a store that isn't copied to mustn't be upgraded
        if store_file(location) != ":memory:" and store_exists(location):
            with open_engine(location, auto_create_dir=False) as existing:
                check_empty(existing)
                check_not_newer(existing)
        if not dry_run:
            with open_store(location, auto_create_dir=False) as new:
                copied = _copy_store(source, new)
    except (StoreNotEmpty, StoreFormatError) as e:
        raise Invalid(str(e)) from e
    if not dry_run:
        logger.info("Store copied to %s: %d documents", location, sum(copied.values()))
    return StoreCopied(
        dry_run=bool(dry_run),
        copied=copied,
        source=ctx.store,
        target=location,
        users=None,
        groups=None,
    )

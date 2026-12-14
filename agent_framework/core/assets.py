"""
User assets: workflows, schemas, prompts and MCP configurations, by path.

An asset is ``(kind, path)`` with text content, kept byte for byte. The path is
the relative path workflows already use to name it (``"common/fields.json"``,
``"task_clarifier/system.md"``). A project keeps its assets in one backend:

- :class:`StoreAssets`: in a :class:`~agent_framework.core.nosql_engine.NoSQLEngine`
  (the same store as the project's runs). Every change is a new, immutable
  revision with its content hash, time and author.
- :class:`DirectoryAssets`: in directories, as files (versions are git's job).

:class:`AssetCatalog` reads the project backend first and then read-only
fallbacks (the assets bundled with the package), and checks on save that
everything an asset references exists.

Example:
    >>> from agent_framework.core import AssetCatalog, StoreAssets, open_store
    >>> catalog = AssetCatalog(StoreAssets(open_store("./data/project.sqlite")))
    >>> catalog.save("schema", "ticket.json", '{"type": "object"}', author="ana").revision
    1
"""

import hashlib
import json
import os
import posixpath
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple, Union

from .nosql_engine import NoSQLEngine

#: The kinds of asset and the file suffixes each may have
KINDS: Dict[str, Tuple[str, ...]] = {
    "workflow": (".json",),
    "schema": (".json",),
    "prompt": (".md", ".txt"),
    "mcp": (".json",),
}
JSON_KINDS = frozenset({"workflow", "schema", "mcp"})
_URI_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


class AssetError(ValueError):
    """An asset that can't be saved as it is."""


class AssetNotFound(KeyError):
    """No asset at that kind and path (or revision)."""


class AssetReferenceError(AssetError):
    """An asset references assets that don't exist; ``missing`` lists ``(kind, name)``."""

    def __init__(self, kind: str, path: str, missing: List[Tuple[str, str]]):
        names = ", ".join(f"{k} {n}" for k, n in missing)
        super().__init__(f"{kind} {path} references what doesn't exist: {names}")
        self.missing = missing


@dataclass(frozen=True)
class Asset:
    """One version of an asset.

    ``revision`` counts the versions in a store (1, 2, ...) and is None for a
    file; ``created_at`` is when this version was saved (a file's modification
    time); ``source`` is where it was found ("store" or the directory).
    """

    kind: str
    path: str
    content: str
    hash: str
    revision: Optional[int] = None
    created_at: Optional[str] = None
    created_by: Optional[str] = None
    source: str = ""

    def json(self) -> Any:
        """The content parsed as JSON (workflows, schemas, MCP configurations)."""
        return json.loads(self.content)


def content_hash(content: str) -> str:
    """The sha256 of the content's UTF-8 bytes, as hex."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def check_path(kind: str, path: str) -> str:
    """``path`` if it is a valid asset path for ``kind``, else AssetError.

    Relative, with forward slashes, no empty, ".", ".." or hidden parts, and a
    suffix the kind allows.
    """
    check_kind(kind)
    if (
        not isinstance(path, str)
        or "\\" in path
        or any(part in ("", ".", "..") or part.startswith(".") for part in path.split("/"))
    ):
        raise AssetError(f"Invalid {kind} path {path!r}: use a relative path like a/b.json")
    if not path.endswith(KINDS[kind]):
        raise AssetError(f"A {kind} path must end in {' or '.join(KINDS[kind])}: {path!r}")
    return path


class AssetBackend(ABC):
    """Where a project's assets are kept."""

    read_only = False

    @abstractmethod
    def get(self, kind: str, path: str, revision: Optional[int] = None) -> Optional[Asset]:
        """The asset's latest version (or the given revision), or None."""

    @abstractmethod
    def list(self, kind: str) -> List[Asset]:
        """The latest version of every asset of a kind, by path."""

    @abstractmethod
    def history(self, kind: str, path: str) -> List[Asset]:
        """Every version of an asset, oldest first (empty if there is none)."""

    @abstractmethod
    def put(self, kind: str, path: str, content: str, author: Optional[str] = None) -> Asset:
        """Save content as the asset's latest version; the version saved is returned."""


class StoreAssets(AssetBackend):
    """Assets in a NoSQLEngine collection, as immutable revisions.

    Saving content that equals the latest version adds no revision. Each
    document holds ``kind``, ``path``, ``revision``, ``hash``, ``content``,
    ``created_by`` and ``latest`` (true for one revision per asset).
    """

    def __init__(self, store: NoSQLEngine, collection: str = "assets"):
        self.store = store
        self.collection = collection

    def _asset(self, document: Dict[str, Any]) -> Asset:
        return Asset(
            kind=document["kind"],
            path=document["path"],
            content=document["content"],
            hash=document["hash"],
            revision=document["revision"],
            created_at=document.get("_created_at"),
            created_by=document.get("created_by"),
            source="store",
        )

    def get(self, kind: str, path: str, revision: Optional[int] = None) -> Optional[Asset]:
        query: Dict[str, Any] = {"kind": kind, "path": path}
        query.update({"revision": revision} if revision is not None else {"latest": True})
        document = self.store.find_one(self.collection, query)
        return self._asset(document) if document else None

    def list(self, kind: str) -> List[Asset]:
        documents = self.store.find(self.collection, {"kind": kind, "latest": True})
        return sorted((self._asset(d) for d in documents), key=lambda a: a.path)

    def history(self, kind: str, path: str) -> List[Asset]:
        documents = self.store.find(self.collection, {"kind": kind, "path": path})
        return sorted((self._asset(d) for d in documents), key=lambda a: a.revision or 0)

    def put(self, kind: str, path: str, content: str, author: Optional[str] = None) -> Asset:
        digest = content_hash(content)
        with self.store.transaction():  # one revision number per version, across processes
            latest = self.get(kind, path)
            if latest is not None and latest.hash == digest:
                return latest
            revision = (latest.revision or 0) + 1 if latest else 1
            if latest is not None:
                self.store.update(
                    self.collection, {"kind": kind, "path": path, "latest": True}, {"latest": False}
                )
            self.store.insert(
                self.collection,
                {
                    "kind": kind,
                    "path": path,
                    "revision": revision,
                    "hash": digest,
                    "content": content,
                    "created_by": author,
                    "latest": True,
                },
            )
            return self.get(kind, path, revision)  # type: ignore[return-value]


class DirectoryAssets(AssetBackend):
    """Assets as files in directories, searched in order per kind.

    ``directories`` maps a kind to its directories; a save writes to the first
    one (atomically), and is refused when ``read_only``.
    """

    def __init__(
        self,
        directories: Mapping[str, Union[str, Path, Sequence[Union[str, Path]]]],
        read_only: bool = False,
    ):
        self.directories: Dict[str, List[Path]] = {}
        for kind, value in directories.items():
            check_kind(kind)
            values = [value] if isinstance(value, (str, Path)) else list(value)
            self.directories[kind] = [Path(v).resolve() for v in values]
        self.read_only = read_only

    def _file(self, root: Path, path: str) -> Optional[Path]:
        """The file at ``path`` in ``root``; AssetError if it leads out of root (a symlink)."""
        file = root / path
        if not file.exists():
            return None
        if not file.resolve().is_relative_to(root):
            raise AssetError(f"{path} is outside {root}")
        return file if file.is_file() else None

    def _asset(self, kind: str, path: str, file: Path, root: Path) -> Asset:
        content = file.read_bytes().decode("utf-8")
        modified = file.stat().st_mtime
        return Asset(
            kind=kind,
            path=path,
            content=content,
            hash=content_hash(content),
            created_at=_iso(modified),
            source=str(root),
        )

    def get(self, kind: str, path: str, revision: Optional[int] = None) -> Optional[Asset]:
        if revision is not None:
            return None  # files have no revisions
        for root in self.directories.get(kind, []):
            if file := self._file(root, path):
                return self._asset(kind, path, file, root)
        return None

    def list(self, kind: str) -> List[Asset]:
        found: Dict[str, Asset] = {}
        for root in self.directories.get(kind, []):
            for path, file in _files(root, KINDS[kind]):
                if path not in found:
                    found[path] = self._asset(kind, path, file, root)
        return [found[p] for p in sorted(found)]

    def history(self, kind: str, path: str) -> List[Asset]:
        asset = self.get(kind, path)
        return [asset] if asset else []

    def put(self, kind: str, path: str, content: str, author: Optional[str] = None) -> Asset:
        if self.read_only or not self.directories.get(kind):
            raise AssetError(f"Can't save a {kind} here: read-only, or no {kind} directory")
        root = self.directories[kind][0]
        file = (root / path).resolve()
        if not file.is_relative_to(root):
            raise AssetError(f"{kind} {path!r} would be outside {root}")
        file.parent.mkdir(parents=True, exist_ok=True)
        temporary = file.with_name(f".{file.name}.tmp")
        temporary.write_bytes(content.encode("utf-8"))  # byte for byte, no newline translation
        os.replace(temporary, file)
        return self._asset(kind, path, file, root)


class AssetCatalog:
    """A project's assets: its backend first, then read-only fallbacks.

    Args:
        backend: Where the project keeps its assets (and saves new ones)
        fallbacks: Read-only sources searched after it, e.g. :func:`bundled_assets`
    """

    def __init__(self, backend: AssetBackend, fallbacks: Sequence[AssetBackend] = ()):
        self.backend = backend
        self.sources = [backend, *fallbacks]

    def find(self, kind: str, path: str, revision: Optional[int] = None) -> Optional[Asset]:
        """The asset at exactly ``path`` (the first source that has it), or None."""
        check_path(kind, path)
        if revision is not None:
            return self.backend.get(kind, path, revision)
        for source in self.sources:
            if asset := source.get(kind, path):
                return asset
        return None

    def get(self, kind: str, path: str, revision: Optional[int] = None) -> Asset:
        """The asset at ``path``; raises AssetNotFound."""
        asset = self.find(kind, path, revision)
        if asset is None:
            at = f" revision {revision}" if revision is not None else ""
            raise AssetNotFound(f"No {kind} at {path}{at}")
        return asset

    def resolve(self, kind: str, name: str) -> Optional[Asset]:
        """The asset a reference names, looked up as the loaders do.

        A schema name may leave out ".json"; a prompt name is
        ``component/type`` (or just ``component``, meaning its ``system``
        prompt), tried as .md, then .txt.
        """
        for path in _candidates(kind, name):
            try:
                if asset := self.find(kind, path):
                    return asset
            except AssetError:
                return None
        return None

    def list(self, kind: str) -> List[Asset]:
        """Every asset of a kind; one the backend has hides a fallback's at the same path."""
        found: Dict[str, Asset] = {}
        for source in self.sources:
            for asset in source.list(kind):
                found.setdefault(asset.path, asset)
        return [found[p] for p in sorted(found)]

    def history(self, kind: str, path: str) -> List[Asset]:
        """Every version of a project asset, oldest first."""
        return self.backend.history(kind, check_path(kind, path))

    def missing_references(self, kind: str, path: str, content: str) -> List[Tuple[str, str]]:
        """The ``(kind, name)`` references of an asset that resolve to nothing."""
        return [
            (ref_kind, name)
            for ref_kind, name in references(kind, path, content)
            if self.resolve(ref_kind, name) is None
        ]

    def save(
        self,
        kind: str,
        path: str,
        content: str,
        author: Optional[str] = None,
        check_references: bool = True,
    ) -> Asset:
        """Save an asset to the project backend, as a new version.

        Raises:
            AssetError: Invalid path or suffix, or content that isn't valid JSON
            AssetReferenceError: It references assets that don't exist
        """
        check_path(kind, path)
        if not isinstance(content, str):
            raise AssetError(f"{kind} content must be text, got {type(content).__name__}")
        if kind in JSON_KINDS:
            try:
                json.loads(content)
            except ValueError as e:
                raise AssetError(f"{kind} {path} is not valid JSON: {e}") from None
        if check_references and (missing := self.missing_references(kind, path, content)):
            raise AssetReferenceError(kind, path, missing)
        return self.backend.put(kind, path, content, author)


def bundled_assets() -> DirectoryAssets:
    """The schemas, prompts and prebuilt workflows shipped with the package (read-only)."""
    package = Path(__file__).resolve().parent.parent
    return DirectoryAssets(
        {
            "schema": package / "schemas",
            "prompt": package / "prompts",
            "workflow": package / "workflows",
        },
        read_only=True,
    )


def references(kind: str, path: str, content: str) -> List[Tuple[str, str]]:
    """The ``(kind, name)`` of every asset an asset references, as resolve() takes them.

    A workflow references schemas (``file`` and ``reference`` sources) and
    prompts (``file`` and ``component`` sources). A schema references the
    schemas of its relative ``$ref`` URIs, resolved against its own path.
    """
    if kind not in ("workflow", "schema"):
        return []
    try:
        document = json.loads(content)
    except ValueError:
        return []
    found: List[Tuple[str, str]] = []
    if kind == "schema":
        for ref in _walk_refs(document):
            target = ref.split("#", 1)[0]
            if target and not _URI_SCHEME.match(target) and not target.startswith("/"):
                found.append(
                    ("schema", posixpath.normpath(posixpath.join(posixpath.dirname(path), target)))
                )
    else:
        for source in _sources(document):
            source_type = source.get("source_type")
            if source_type == "component" and isinstance(source.get("component"), str):
                prompt_type = source.get("prompt_type", "system")
                found.append(("prompt", f"{source['component']}/{prompt_type}"))
            elif source_type == "reference" and isinstance(source.get("reference"), str):
                found.append(("schema", source["reference"].split("#", 1)[0]))
            elif source_type == "file" and isinstance(source.get("file_path"), str):
                file_path = source["file_path"]
                found.append(
                    ("schema", file_path)
                    if file_path.endswith(".json")
                    else ("prompt", _prompt_name(file_path))
                )
    return list(dict.fromkeys(found))  # each once, in order


def copy_assets(
    source: AssetBackend,
    target: AssetBackend,
    kinds: Sequence[str] = ("workflow", "schema", "prompt"),
    author: Optional[str] = None,
) -> Dict[str, int]:
    """Copy the latest version of every asset of ``kinds`` from source to target.

    Imports directories into a store (``StoreAssets``: unchanged content adds
    no revision) or exports a store to directories (``DirectoryAssets``: files
    of the same path are replaced). References are not checked, so assets that
    refer to each other can be copied in any order. Returns the count per kind.
    """
    copied: Dict[str, int] = {}
    for kind in kinds:
        assets = source.list(check_kind(kind))
        for asset in assets:
            target.put(kind, asset.path, asset.content, author or asset.created_by)
        copied[kind] = len(assets)
    return copied


def used_assets(
    workflow_definition: Dict[str, Any], schemas: AssetCatalog, prompts: AssetCatalog
) -> List[Asset]:
    """The workflow and every schema and prompt it references, transitively.

    The workflow comes first, as kind ``workflow`` at its ``workflow_id``
    (its content is the definition as canonical JSON); schemas are resolved
    in ``schemas`` and prompts in ``prompts``, as the loaders resolve them.
    A reference that resolves to nothing is left out.
    """
    content = json.dumps(workflow_definition, sort_keys=True, ensure_ascii=False, default=str)
    workflow = Asset(
        kind="workflow",
        path=str(workflow_definition.get("workflow_id", "unknown")),
        content=content,
        hash=content_hash(content),
        source="definition",
    )
    found: Dict[Tuple[str, str], Asset] = {}
    pending = references("workflow", workflow.path, content)
    while pending:
        kind, name = pending.pop(0)
        asset = (schemas if kind == "schema" else prompts).resolve(kind, name)
        if asset is None or (kind, asset.path) in found:
            continue
        found[(kind, asset.path)] = asset
        pending.extend(references(kind, asset.path, asset.content))
    return [workflow, *found.values()]


def check_kind(kind: str) -> str:
    """``kind`` if it is a kind of asset, else AssetError."""
    if kind not in KINDS:
        raise AssetError(f"Unknown asset kind {kind!r}; one of {', '.join(KINDS)}")
    return kind


def _candidates(kind: str, name: str) -> List[str]:
    name = name.removeprefix("./")
    if kind == "schema":
        return [name if name.endswith(".json") else f"{name}.json"]
    if kind == "prompt":
        return [f"{name}.md", f"{name}.txt"]
    return [name]


def _prompt_name(file_path: str) -> str:
    """``component/type`` for a prompt file_path, as the schema resolver reads it.

    The extension is dropped (.md is tried before .txt either way), and a
    name without a directory is a component's ``system`` prompt.
    """
    stem = posixpath.splitext(file_path.removeprefix("./"))[0]
    return stem if "/" in stem else f"{stem}/system"


def _sources(value: Any) -> Iterator[Dict[str, Any]]:
    """Every object with a ``source_type`` (schema and prompt sources) in a workflow."""
    if isinstance(value, list):
        for item in value:
            yield from _sources(item)
    elif isinstance(value, dict):
        if isinstance(value.get("source_type"), str):
            yield value
        for item in value.values():
            yield from _sources(item)


def _walk_refs(value: Any) -> Iterator[str]:
    if isinstance(value, list):
        for item in value:
            yield from _walk_refs(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            if key == "$ref" and isinstance(item, str):
                yield item
            else:
                yield from _walk_refs(item)


def _files(root: Path, suffixes: Tuple[str, ...]) -> Iterator[Tuple[str, Path]]:
    """``(relative path, file)`` for each visible file with one of the suffixes under root."""
    if not root.is_dir():
        return
    for file in sorted(root.rglob("*")):
        relative = file.relative_to(root)
        if (
            file.is_file()
            and file.suffix in suffixes
            and not any(p.startswith(".") for p in relative.parts)
            and file.resolve().is_relative_to(root)
        ):
            yield relative.as_posix(), file


def _iso(timestamp: float) -> str:
    """A modification time in the format NoSQLEngine timestamps use (naive UTC ISO)."""
    return datetime.fromtimestamp(timestamp, UTC).replace(tzinfo=None).isoformat()

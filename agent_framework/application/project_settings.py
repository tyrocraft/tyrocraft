"""The studio's project settings, kept in a JSON file (``studio.json``).

Shared settings live in the file: the directories and files the studio reads
and the model endpoint for runs started in it. Relative paths are relative to
the file's directory, so the file can be checked in next to the workflows.
Personal preferences (your name, theme, refresh rate) stay in the browser.
"""

import json
import os
import re
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlsplit

from .. import __version__
from ..core.builder_workflows import MAX_BUILDER_WORKFLOWS
from ..core.nosql_engine import resolve_store, store_problem

SETTINGS_FILE = "studio.json"
#: The folder in the home directory the studio uses when given no store or settings
HOME_FOLDER = ".agent-framework"
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


#: Where a project's workflows, schemas and prompts live: "files" (directories)
#: or "store" (the status store, versioned)
ASSET_MODES = ("files", "store")
#: The levels ``log_level`` takes: the project's log is stored from it up
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
#: The ``log_level`` that stores nothing, and the one used when it is unset
LOG_OFF, DEFAULT_LOG_LEVEL = "OFF", "INFO"
#: Integer settings and their largest value (unset: their defaults)
INT_SETTINGS = {
    "max_builder_workflows": None,
    "max_jobs": None,
    "analytics_last_runs": None,
    "degradation_delta": 100,  # percentage points
    "degradation_min_executions": None,
    "hold_back_decisions": None,
    "hold_back_below": 100,  # percent
    "event_retention_days": None,
    "log_retention_days": None,
    "checkpoint_retention_days": None,
    "workflow_timeout_seconds": None,
    "node_timeout_seconds": None,
    "workflow_timeout_override_seconds": None,
    "node_timeout_override_seconds": None,
    "default_max_tokens": None,
    "max_tokens_override": None,
    "default_token_budget": None,
    "token_budget_override": None,
}


class SettingsError(ValueError):
    """Settings that can't be used; ``errors`` maps each field to why."""

    def __init__(self, errors: Dict[str, str]):
        super().__init__("; ".join(f"{name}: {why}" for name, why in errors.items()))
        self.errors = errors


#: The framework's own MCP server in the bundled ``mcp.json``
OWN_MCP_SERVER = "agent-framework"


@dataclass
class StudioSettings:
    """What ``studio.json`` holds; each field up to ``api_key_env`` has a matching command-line flag."""

    store: Optional[str] = None  # --store (read at start: a change applies after a restart)
    assets: Optional[str] = None  # --assets: "files" (the directories below; default) or "store"
    workflows: Optional[str] = None  # --workflows
    schemas: List[str] = field(default_factory=list)  # --schemas (searched in order)
    prompts: List[str] = field(default_factory=list)  # --prompts (searched in order)
    mcp: Optional[str] = None  # --mcp (added to the bundled mcp.json)
    model_registry: Optional[str] = None  # --model-registry
    base_url: Optional[str] = None  # --base-url
    model: Optional[str] = None  # --model
    api_key_env: str = "OPENAI_API_KEY"  # the variable the API key is read from, never the key
    # Whether the Studio serves the framework's MCP server at /mcp, for MCP clients and for
    # workflows that name the server "agent-framework": "on" (default) or "off" (no flag)
    mcp_server: Optional[str] = None
    # MCP servers ("crm") and tools ("crm/lookup_customer") workflows can't use, bundled ones
    # included (no flag); names of what isn't configured have no effect
    mcp_disabled: List[str] = field(default_factory=list)
    # Tools with side effects ("ledger/book") that tool nodes may call without asking anyone (no
    # flag). Only here, never in a workflow: an imported one could allow itself the call
    unattended_tools: List[str] = field(default_factory=list)
    # The workflows ("clarify.json", "prebuilt:<file>") that the workflow builder may use as
    # steps, and the most it takes (no flags)
    builder_workflows: List[str] = field(default_factory=list)
    max_builder_workflows: Optional[int] = None  # default 100
    # The Studio and workers store their log from this level up, or "OFF" (no flag); default INFO
    log_level: Optional[str] = None
    log_retention_days: Optional[int] = None  # days log records are kept (no flag); default 30
    # Most runs a worker process executes at a time, those waiting for a person not counted
    # (agent-framework worker --max-jobs); default no limit
    max_jobs: Optional[int] = None
    # Analytics on run pages (no flags): the last N finished runs, and how much a rate must
    # move between the newest 10 runs and the rest, with how many executions, to be a trend
    analytics_last_runs: Optional[int] = None  # default 50
    degradation_delta: Optional[int] = None  # percentage points; default 10
    degradation_min_executions: Optional[int] = None  # default 10
    # The Inbox holds back a source's suggestions of one kind when, of its last N decisions in
    # the workflow, less than this percentage was accepted (no flags)
    hold_back_decisions: Optional[int] = None  # default 10
    hold_back_below: Optional[int] = None  # percent; default 10
    # Days the event log keeps the events of finished runs (no flag); default 30
    event_retention_days: Optional[int] = None
    # Days the checkpoints of a run that didn't succeed are kept to resume it (no flag); default 30
    checkpoint_retention_days: Optional[int] = None
    # Time limits of runs (no flags). The defaults apply where a workflow or task node sets
    # none; the overrides replace what they set
    workflow_timeout_seconds: Optional[int] = None  # default 1800
    node_timeout_seconds: Optional[int] = None  # per attempt of a task node; default no limit
    workflow_timeout_override_seconds: Optional[int] = None
    node_timeout_override_seconds: Optional[int] = None
    # Token limits of runs (no flags), likewise: per LLM request of a task node, and per run
    default_max_tokens: Optional[int] = None  # default not sent: the server decides
    max_tokens_override: Optional[int] = None
    default_token_budget: Optional[int] = None  # default no limit
    token_budget_override: Optional[int] = None

    @property
    def serves_mcp(self) -> bool:
        """Whether the Studio serves the framework's MCP server."""
        return self.mcp_server != "off"

    def stored_log_level(self) -> Optional[str]:
        """The level the log is stored from, None if it isn't stored."""
        level = self.log_level or DEFAULT_LOG_LEVEL
        return None if level == LOG_OFF else level

    def run_limits(self) -> Dict[str, Any]:
        """The time and token limits that are set, as ``WorkflowEngine`` arguments."""
        limits = {
            "default_timeout_seconds": self.workflow_timeout_seconds,
            "default_node_timeout_seconds": self.node_timeout_seconds,
            "timeout_override_seconds": self.workflow_timeout_override_seconds,
            "node_timeout_override_seconds": self.node_timeout_override_seconds,
            "default_max_tokens": self.default_max_tokens,
            "max_tokens_override": self.max_tokens_override,
            "default_token_budget": self.default_token_budget,
            "token_budget_override": self.token_budget_override,
        }
        return {name: limit for name, limit in limits.items() if limit is not None}

    @classmethod
    def from_dict(cls, document: Any) -> "StudioSettings":
        """Settings from JSON; raises ``SettingsError`` on unknown fields or wrong types."""
        if not isinstance(document, dict):
            raise SettingsError({"settings": "must be a JSON object"})
        known = {f.name for f in fields(cls)}
        errors = {
            name: f"unknown setting: a version newer than {__version__} may have written it"
            for name in document
            if name not in known
        }
        for name, value in document.items():
            if name in ("schemas", "prompts"):
                if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    errors[name] = "must be a list of paths"
            elif name == "mcp_disabled":
                if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    errors[name] = "must be a list of <server> or <server>/<tool> names"
            elif name == "builder_workflows":
                if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    errors[name] = "must be a list of workflow files"
            elif name == "unattended_tools":
                if not (
                    isinstance(value, list)
                    and all(isinstance(v, str) and all(v.partition("/")) for v in value)
                ):
                    errors[name] = "must be a list of <server>/<tool> names"
            elif name == "api_key_env":
                if value not in (None, "") and not (
                    isinstance(value, str) and _ENV_NAME.match(value)
                ):
                    errors[name] = "must be an environment variable name"
            elif name in INT_SETTINGS:
                limit = INT_SETTINGS[name]
                if value is not None and not (
                    type(value) is int and value >= 1 and (limit is None or value <= limit)
                ):
                    upper = f" up to {limit}" if limit is not None else ""
                    errors[name] = f"must be a whole number from 1{upper}, or null"
            elif name in known and value is not None and not isinstance(value, str):
                errors[name] = "must be a string or null"
        if errors:
            raise SettingsError(errors)
        # Blank strings mean "not set", as an emptied form field does
        cleaned: Dict[str, Any] = {
            k: (
                [p for p in v if p.strip()]
                if isinstance(v, list)
                else v
                if k in INT_SETTINGS
                else (v or None)
            )
            for k, v in document.items()
        }
        if not cleaned.get("api_key_env"):
            cleaned.pop("api_key_env", None)
        return cls(**cleaned)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def merged(self, overrides: Mapping[str, Any]) -> "StudioSettings":
        """These settings with every override that is set (not ``None`` or empty)."""
        return replace(self, **{k: v for k, v in overrides.items() if v not in (None, [])})

    def resolve(self, root: Path, value: Optional[str]) -> Optional[Path]:
        """A path setting as a path, relative ones relative to ``root``."""
        return None if value is None else root / Path(value).expanduser()

    def resolve_store(self, root: Path, value: Optional[str]) -> Optional[str]:
        """A store location (``store``, ``model_registry``) with its path resolved against
        ``root``; ``sqlite:///`` is kept, as ``Path`` would fold its slashes."""
        return resolve_store(root, value)

    def with_asset_folders(self, root: Path) -> "StudioSettings":
        """These settings with ``workflows``, ``schemas`` and ``prompts`` folders beside the
        settings file (``root``) where unset, created if missing: the layout ``assets export``
        writes, for a switch from the store to files."""
        defaults: Dict[str, Any] = {
            "workflows": "workflows",
            "schemas": ["schemas"],
            "prompts": ["prompts"],
        }
        unset = {k: v for k, v in defaults.items() if not getattr(self, k)}
        for folder in unset.values():
            (root / (folder if isinstance(folder, str) else folder[0])).mkdir(exist_ok=True)
        return replace(self, **unset)

    def problems(self, root: Path) -> Dict[str, str]:
        """Each field that can't be used as it is, and why (missing paths, ...)."""
        errors: Dict[str, str] = {}
        for name in ("store", "model_registry"):
            location = self.resolve_store(root, getattr(self, name))
            if location is not None and (problem := store_problem(location, name == "store")):
                errors[name] = problem
        checks = [("workflows", self.workflows, Path.is_dir, "directory")]
        checks += [("mcp", self.mcp, Path.is_file, "file")]
        for name, value, exists, kind in checks:
            path = self.resolve(root, value)
            if path is not None and not exists(path):
                errors[name] = f"no {kind} at {path}"
        for name in ("schemas", "prompts"):
            missing = [
                str(p)
                for v in getattr(self, name)
                if not (p := root / Path(v).expanduser()).is_dir()
            ]
            if missing:
                errors[name] = f"no directory at {', '.join(missing)}"
        if self.assets not in (None, *ASSET_MODES):
            errors["assets"] = f"must be one of {', '.join(ASSET_MODES)}"
        limit = self.max_builder_workflows or MAX_BUILDER_WORKFLOWS
        if len(set(self.builder_workflows)) > limit:
            errors["builder_workflows"] = (
                f"{len(set(self.builder_workflows))} workflows, but at most {limit}: offer fewer "
                "or raise the maximum"
            )
        if self.mcp_server not in (None, "on", "off"):
            errors["mcp_server"] = "must be on or off"
        if self.log_level not in (None, LOG_OFF, *LOG_LEVELS):
            errors["log_level"] = f"must be one of {', '.join((LOG_OFF, *LOG_LEVELS))}"
        if self.model and not self.base_url:
            errors["model"] = "needs a base URL"
        if self.base_url:
            try:
                url = urlsplit(self.base_url)
                valid = url.scheme in ("http", "https") and url.hostname and url.port != 0
            except ValueError:  # e.g. brackets that aren't closed, a port that is no number
                valid = False
            if not valid:
                errors["base_url"] = "must be an address that starts with http:// or https://"
        return errors


def load_settings(path: Path) -> StudioSettings:
    """The settings in ``path``; defaults when there is no such file."""
    if not path.is_file():
        return StudioSettings()
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SettingsError({"settings": f"can't read {path}: {e}"}) from e
    return StudioSettings.from_dict(document)


def save_settings(path: Path, settings: StudioSettings) -> None:
    """Write ``settings`` to ``path`` atomically (a reader never sees half a file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(settings.to_dict(), indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def home_settings() -> Path:
    """``~/.agent-framework/studio.json``, created on first use with a SQLite store
    (``workflow_status.sqlite``) that keeps the assets too (``assets: store``); an
    existing file is kept as it is."""
    path = Path.home() / HOME_FOLDER / SETTINGS_FILE
    if not path.is_file():
        save_settings(
            path, StudioSettings(store="sqlite:///workflow_status.sqlite", assets="store")
        )
    return path

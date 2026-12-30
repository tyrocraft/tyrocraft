"""The studio's project settings, kept in a JSON file (``studio.json``).

Shared settings live in the file: the directories and files the studio reads
and the model endpoint for runs started in it. Relative paths are relative to
the file's directory, so the file can be checked in next to the workflows.
Personal preferences (your name, theme, refresh rate) stay in the browser.
"""

import contextlib
import hashlib
import json
import os
import re
import uuid
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional, Set, Tuple
from urllib.parse import urlsplit

import httpx

from .. import __version__
from ..core.analytics import DEFAULT_DELTA, DEFAULT_MIN_EXECUTIONS
from ..core.builder_workflows import MAX_BUILDER_WORKFLOWS
from ..core.decision_limits import (
    DEFAULT_CHECK_SHARE,
    DEFAULT_EXTRA_CHECKS,
    DEFAULT_LIMIT_CASES,
    DEFAULT_LIMIT_SHARE,
)
from ..core.decisions import HOLD_BACK_BELOW, HOLD_BACK_DECISIONS
from ..core.limits import RunLimits
from ..core.mcp_tools import MCPConfigError, load_mcp_config
from ..core.nosql_engine import (
    SETTINGS_COLLECTION,
    SQLCIPHER_SCHEME,
    SQLITE_SCHEME,
    NoSQLEngine,
    is_sqlite_store,
    open_engine,
    resolve_store,
    same_store,
    store_exists,
    store_file,
    store_problem,
)
from ..core.recommendations import DEFAULT_CERTAINTY, DEFAULT_ERROR_SHARE
from ..core.rejection_reasons import DEFAULT_REASON_CASES, DEFAULT_REASON_SHARE
from ..core.sqlcipher_engine import ensure_key, key_place, store_key
from ..core.user_folder import folder_lock

SETTINGS_FILE = "studio.json"
#: The folder in the home directory the studio uses when given no store or settings
HOME_FOLDER = ".tyrocraft"
_SECRET = re.compile(r"auth|token|secret|passw|key|credential", re.IGNORECASE)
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
    "recommendation_certainty": 99,  # percent; at 100 nothing would ever be certain enough
    "recommendation_error_share": 100,  # percent
    "recommendation_limit_cases": None,
    "recommendation_limit_share": 100,  # percent
    "recommendation_check_share": 100,  # percent
    "recommendation_extra_check_share": 100,  # percent
    "recommendation_extra_checks_per_week": None,
    "recommendation_reason_cases": None,
    "recommendation_reason_share": 100,  # percent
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
    "max_token_days": None,
}

#: Those of them that can be off, which is how they are when they are unset (or 0)
SWITCHABLE_SETTINGS = (
    "max_jobs",
    "recommendation_extra_check_share",
    "node_timeout_seconds",
    "workflow_timeout_override_seconds",
    "node_timeout_override_seconds",
    "max_tokens_override",
    "default_token_budget",
    "token_budget_override",
    "max_token_days",
)


#: What the server needs to open a project: always in its settings file. The others are kept
#: in the store of a project with ``assets: store`` (:func:`stored_settings`)
SERVER_SETTINGS = ("store", "assets", "workflows", "schemas", "prompts")
#: The settings that an admin of the group changes. Every other one, also a new one, can start
#: programs, read files, send secrets or switch off approvals: super admins only
ADMIN_SETTINGS = frozenset(
    {
        *(set(INT_SETTINGS) - {"max_token_days"}),
        *("model", "log_level", "mcp_server", "mcp_tools", "mcp_workflows", "mcp_disabled"),
        *("builder_workflows", "runs_of_others", "switched_off"),
    }
)
#: What counts for the whole server, thus only in its own project, the group ``default``. It
#: doesn't move to another project with ``settings export``
SERVER_WIDE_SETTINGS = ("max_token_days",)
#: What the settings file says once they are in the store
IN_STORE_NOTE = "The other settings are in the store: tyrocraft settings get, or the Studio"


class SettingsError(ValueError):
    """Settings that can't be used; ``errors`` maps each field to why."""

    def __init__(self, errors: Dict[str, str]):
        super().__init__("; ".join(f"{name}: {why}" for name, why in errors.items()))
        self.errors = errors


#: The framework's own MCP server in the bundled ``mcp.json``
OWN_MCP_SERVER = "tyrocraft"


# Each field's ``metadata`` (``help``, and ``default_text`` and ``flag`` where they can't be
# derived) makes the settings table of ``docs/guide/studio.md``; links in ``help`` are relative
# to that page. Pydantic reads metadata keys named as ``Field`` arguments, so don't use those.
@dataclass
class StudioSettings:
    """What ``studio.json`` holds."""

    store: Optional[str] = field(
        default=None,
        metadata={"help": "The status store, as for `--store`; read only when the studio starts"},
    )
    assets: Optional[str] = field(
        default=None,
        metadata={
            "help": "Where your [workflows, schemas and prompts](project-assets.md) live: `files` (the directories of the next three settings) or `store` (in the status store, versioned)",
            "default_text": "`files`",
        },
    )
    workflows: Optional[str] = field(
        default=None, metadata={"help": "Directory with your workflow definitions"}
    )
    schemas: List[str] = field(
        default_factory=list,
        metadata={"help": "Your schema directories, searched in order, before the bundled schemas"},
    )
    prompts: List[str] = field(
        default_factory=list,
        metadata={"help": "Your prompt directories, searched in order, before the bundled prompts"},
    )
    mcp: Optional[str] = field(
        default=None,
        metadata={"help": "`mcp.json` with MCP servers that runs may use, beside the bundled ones"},
    )
    model_registry: Optional[str] = field(
        default=None,
        metadata={"help": "Model registry that the workflow builder chooses models from"},
    )
    base_url: Optional[str] = field(
        default=None, metadata={"help": "OpenAI-compatible endpoint for runs started in the studio"}
    )
    model: Optional[str] = field(
        default=None, metadata={"help": "The default model, for task nodes that choose none"}
    )
    api_key_env: str = field(
        default="OPENAI_API_KEY",
        metadata={
            "help": "Name of the environment variable that holds the API key; the key itself is never stored"
        },
    )
    mcp_server: Optional[str] = field(
        default=None,
        metadata={
            "help": "Whether the Studio serves its [MCP server](mcp.md#mcp-server) at `/mcp`, for MCP clients and for workflows that name the server `tyrocraft`: `on` or `off`",
            "default_text": "`on`",
        },
    )
    mcp_tools: List[str] = field(
        default_factory=list,
        metadata={
            "help": "What the Studio's MCP server offers its clients: `run`, `author` and `improve` ([tool sets](mcp.md#tool-sets)), and `read-only` to leave out tools that change something. Not a login: workflows that name the server `tyrocraft` get every tool",
            "default_text": "all tools",
        },
    )
    mcp_workflows: List[str] = field(
        default_factory=list,
        metadata={
            "help": "Workflows (files as in the list) that the Studio's MCP server offers as [tools of their own](mcp.md#workflows-as-tools)",
        },
    )
    mcp_disabled: List[str] = field(
        default_factory=list,
        metadata={
            "help": "[MCP servers and tools](mcp.md#mcp-tools) switched off, so workflows can't use them, bundled ones included: `crm` (a server) or `crm/lookup_customer` (a tool); names of what isn't configured have no effect"
        },
    )
    unattended_tools: List[str] = field(
        default_factory=list,
        metadata={
            "help": "Tools with side effects (`ledger/book`) that tool nodes call [without a question](mcp.md#mcp-tools). Set only here, never in a workflow: an imported one could allow itself the call"
        },
    )
    builder_workflows: List[str] = field(
        default_factory=list,
        metadata={
            "help": "Workflows (`clarify.json`, `prebuilt:<file>`) that the workflow builder may [use as steps](building-workflows.md#existing-workflows-as-steps)"
        },
    )
    max_builder_workflows: Optional[int] = field(
        default=None,
        metadata={
            "help": "The most workflows `builder_workflows` takes",
            "default_text": str(MAX_BUILDER_WORKFLOWS),
        },
    )
    runs_of_others: Optional[str] = field(
        default=None,
        metadata={
            "help": "What viewers and runners may do with [runs that others started](access.md#runs-of-others): `act` as their role allows, only `view` them, or `hidden`. Creators and admins are exempt",
            "default_text": "`act`",
        },
    )
    log_level: Optional[str] = field(
        default=None,
        metadata={
            "help": "What the Studio and workers [store of their log](status-logging.md) and show on their terminal, from this level up: `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` or `OFF`; a run's page shows its part",
            "default_text": f"`{DEFAULT_LOG_LEVEL}`",
        },
    )
    log_retention_days: Optional[int] = field(
        default=None, metadata={"help": "Days log records are kept", "default_text": "30"}
    )
    max_jobs: Optional[int] = field(
        default=None,
        metadata={
            "help": "Most runs a [worker](#workflow-studio) process executes at a time, those waiting for a person not counted",
            "default_text": "no limit",
            "flag": "`--max-jobs` (`tyrocraft worker` only)",
        },
    )
    analytics_last_runs: Optional[int] = field(
        default=None,
        metadata={
            "help": "[Analytics](analytics.md): the last N finished runs they cover",
            "default_text": "50",
        },
    )
    # Thresholds of trends and recommendations. The names of the ``recommendation_`` settings
    # are those of the options of ``core.recommendations.recommendations``
    degradation_delta: Optional[int] = field(
        default=None,
        metadata={
            "help": "Trends and [recommendations](analytics.md#thresholds): how much a rate must differ, in percentage points: between the newest 10 runs and the rest for a trend, between two groups of executions for a recommendation",
            "default_text": f"{DEFAULT_DELTA * 100:.0f}",
        },
    )
    degradation_min_executions: Optional[int] = field(
        default=None,
        metadata={
            "help": "Trends and recommendations: how many executions each side of such a comparison needs",
            "default_text": f"{DEFAULT_MIN_EXECUTIONS}",
        },
    )
    recommendation_certainty: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations that compare models, versions, prompts, tool definitions or token budgets: how certain, in percent (1 to 99), it must be that a difference isn't chance. Higher: fewer false alarms, but it takes more runs to notice a real difference",
            "default_text": f"{DEFAULT_CERTAINTY * 100:.0f}",
        },
    )
    recommendation_error_share: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from validation errors and failed tool calls: the percentage of a node's executions that must get the same error",
            "default_text": f"{DEFAULT_ERROR_SHARE * 100:.0f}",
        },
    )
    recommendation_limit_cases: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from people's decisions ([decision limits](analytics.md#decision-limits)): how many decisions a new limit needs, or the recommendation to stop asking about a [category](analytics.md#categories)",
            "default_text": f"{DEFAULT_LIMIT_CASES}",
        },
    )
    recommendation_limit_share: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from people's decisions: the percentage of these decisions that must be approvals",
            "default_text": f"{DEFAULT_LIMIT_SHARE * 100:.0f}",
        },
    )
    recommendation_check_share: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from people's decisions: the percentage of the cases that a recommended change spares people (beyond a new limit, of a category that nobody is asked about, or rejected without asking) which still goes to a person, as random checks. A recommended change sets it; workflows changed before keep theirs",
            "default_text": f"{DEFAULT_CHECK_SHARE * 100:.0f}",
        },
    )
    recommendation_extra_check_share: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from people's decisions: the percentage of the cases that a limit asks nobody about today which goes to a person all the same, picked at random, to learn whether the limit should be [stricter](analytics.md#stricter-limits); unset or 0: none. Applies to all workflows, from their next run; the run waits for the answer",
            "default_text": "0",
        },
    )
    recommendation_extra_checks_per_week: Optional[int] = field(
        default=None,
        metadata={
            "help": "The most of these extra questions in seven days, in all workflows together",
            "default_text": f"{DEFAULT_EXTRA_CHECKS}",
        },
    )
    recommendation_reason_cases: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from people's decisions ([reasons for rejection](analytics.md#reasons-for-rejection)): how many rejections must have the same reason",
            "default_text": f"{DEFAULT_REASON_CASES}",
        },
    )
    recommendation_reason_share: Optional[int] = field(
        default=None,
        metadata={
            "help": "Recommendations from people's decisions: the percentage of all decisions at the step that these rejections must be",
            "default_text": f"{DEFAULT_REASON_SHARE * 100:.0f}",
        },
    )
    hold_back_decisions: Optional[int] = field(
        default=None,
        metadata={
            "help": "The Inbox [holds back](analytics.md#recommendations) suggestions that people keep declining: it looks at the last N decisions on a source's suggestions of one kind in the workflow",
            "default_text": f"{HOLD_BACK_DECISIONS}",
        },
    )
    hold_back_below: Optional[int] = field(
        default=None,
        metadata={
            "help": "It holds them back when less than this percentage of those decisions accepted",
            "default_text": f"{HOLD_BACK_BELOW * 100:.0f}",
        },
    )
    event_retention_days: Optional[int] = field(
        default=None,
        metadata={
            "help": "Days the event log keeps the events of finished runs",
            "default_text": "30",
        },
    )
    checkpoint_retention_days: Optional[int] = field(
        default=None,
        metadata={
            "help": "Days a run that didn't succeed can be resumed: its checkpoints are kept that long",
            "default_text": "30",
        },
    )
    # Time limits of runs
    workflow_timeout_seconds: Optional[int] = field(
        default=None,
        metadata={
            "help": "Time limit of a run, in seconds, where the workflow sets none",
            "default_text": "1800",
        },
    )
    node_timeout_seconds: Optional[int] = field(
        default=None,
        metadata={
            "help": "Time limit per attempt of a task node, in seconds, where the node sets none",
            "default_text": "no limit",
        },
    )
    workflow_timeout_override_seconds: Optional[int] = field(
        default=None,
        metadata={
            "help": "Replaces the time limit that workflows set, prebuilt workflows included, in seconds"
        },
    )
    node_timeout_override_seconds: Optional[int] = field(
        default=None,
        metadata={
            "help": "Replaces the time limit that task nodes set, prebuilt workflows included, in seconds"
        },
    )
    # Token limits of runs
    default_max_tokens: Optional[int] = field(
        default=None,
        metadata={
            "help": "Token limit per LLM request of a task node, where the node sets none",
            "default_text": "not sent: the server decides",
        },
    )
    max_tokens_override: Optional[int] = field(
        default=None,
        metadata={
            "help": "Replaces the token limit per LLM request that task nodes set, prebuilt workflows included"
        },
    )
    default_token_budget: Optional[int] = field(
        default=None,
        metadata={
            "help": "Token budget of a run, where the workflow sets none",
            "default_text": "no limit",
        },
    )
    token_budget_override: Optional[int] = field(
        default=None,
        metadata={
            "help": "Replaces the token budget that workflows set, prebuilt workflows included"
        },
    )
    max_token_days: Optional[int] = field(
        default=None,
        metadata={
            "help": "The most days for which a new [personal token](access.md#tokens) can be valid, in all groups; `never` is refused then. Those that exist keep their end. Set in the group `default` only, by super admins",
            "default_text": "no limit",
        },
    )
    switched_off: Dict[str, int] = field(
        default_factory=dict,
        metadata={
            "help": 'The last value of each setting that is switched off on the Settings page, which shows it there: `{"max_jobs": 4}`. It has no effect; that of a setting that is on is left out',
            "default_text": "none",
        },
    )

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
        limits = RunLimits(
            default_node_timeout_seconds=self.node_timeout_seconds,
            timeout_override_seconds=self.workflow_timeout_override_seconds,
            node_timeout_override_seconds=self.node_timeout_override_seconds,
            default_max_tokens=self.default_max_tokens,
            max_tokens_override=self.max_tokens_override,
            default_token_budget=self.default_token_budget,
            token_budget_override=self.token_budget_override,
        )
        default = self.workflow_timeout_seconds
        return {"limits": limits, **({"default_timeout_seconds": default} if default else {})}

    @classmethod
    def from_dict(cls, document: Any) -> "StudioSettings":
        """Settings from JSON; raises ``SettingsError`` on unknown fields or wrong types."""
        if not isinstance(document, dict):
            raise SettingsError({"settings": "must be a JSON object"})
        document = {k: v for k, v in document.items() if k != "note"}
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
            elif name == "mcp_tools":
                if not (isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    errors[name] = "must be a list of tool sets"
            elif name in ("builder_workflows", "mcp_workflows"):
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
                least = 0 if name == "recommendation_extra_check_share" else 1
                if value is not None and not (
                    type(value) is int and value >= least and (limit is None or value <= limit)
                ):
                    upper = f" up to {limit}" if limit is not None else ""
                    errors[name] = f"must be a whole number from {least}{upper}, or null"
            elif name == "switched_off":
                if why := _switched_off_problem(value):
                    errors[name] = why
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
        last = cleaned.get("switched_off") or {}
        cleaned["switched_off"] = {k: v for k, v in last.items() if not cleaned.get(k)}
        return cls(**cleaned)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def merged(self, overrides: Mapping[str, Any]) -> "StudioSettings":
        """These settings with every override that is set (not ``None`` or empty)."""
        return replace(self, **{k: v for k, v in overrides.items() if v not in (None, [])})

    def mcp_document(self) -> Optional[Dict[str, Any]]:
        """The MCP configuration, if the setting is one and not the path of a file."""
        if not self.mcp or not self.mcp.lstrip().startswith("{"):
            return None
        document: Dict[str, Any] = json.loads(self.mcp)
        return document

    def with_mcp_document(self, root: Path) -> "StudioSettings":
        """These settings with the content of the MCP configuration instead of its path."""
        path = self.resolve(root, self.mcp)
        inline = (self.mcp or "").lstrip().startswith("{")
        if path is None or inline or not _holds(Path.is_file, path):
            return self
        try:
            return replace(self, mcp=path.read_text(encoding="utf-8").strip() or None)
        except (OSError, ValueError) as e:
            raise SettingsError({"mcp": f"can't read {path}: {e}"}) from e

    def warnings(self) -> Dict[str, str]:
        """What works but shouldn't stay so, by setting."""
        try:
            servers = (self.mcp_document() or {}).get("mcpServers", {}).items()
            literal = [
                f"{server}: {key}"
                for server, entry in servers
                for part in ("env", "headers")
                for key, value in (entry.get(part) or {}).items()
                if _SECRET.search(key) and "${" not in str(value)
            ]
        except (AttributeError, ValueError):  # not a configuration: problems() says so
            return {}
        if not literal:
            return {}
        return {
            "mcp": f"{', '.join(literal)} looks like a secret: write ${{VARIABLE}}, and give the "
            "value to the server's environment"
        }

    def version(self) -> str:
        """Changes with every change of a setting."""
        text = json.dumps(self.to_dict(), sort_keys=True)
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def resolve(self, root: Path, value: Optional[str]) -> Optional[Path]:
        """A path setting as a path, relative ones relative to ``root``. One of a user that this
        machine doesn't have stays as it is: there is nothing at it."""
        if value is None:
            return None
        try:
            return root / Path(value).expanduser()
        except (RuntimeError, ValueError):
            return root / value

    def resolve_store(self, root: Path, value: Optional[str]) -> Optional[str]:
        """A store location (``store``, ``model_registry``) with its path resolved against
        ``root``; ``sqlite:///`` is kept, as ``Path`` would fold its slashes. Raises for one that
        can't be expanded: taken as it is, a store would be created there."""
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

    def cannot_apply(self, root: Path) -> Dict[str, str]:
        """The :meth:`problems` with which no process could go on: those of files and folders that
        are missing only on this machine aren't among them."""
        try:
            self.mcp_document()
        except ValueError as e:
            return {"mcp": f"not a valid MCP configuration: {e}"}
        return {k: why for k, why in self.problems(root).items() if k == "base_url"}

    def _path_problems(self, root: Path) -> Dict[str, str]:
        """The part of :meth:`problems` about stores, files and folders."""
        errors: Dict[str, str] = {}
        for name in ("store", "model_registry"):
            try:
                location = self.resolve_store(root, getattr(self, name))
                problem = location and store_problem(location, name == "store")
            except (OSError, RuntimeError, ValueError):  # no such user, a null byte
                problem = "not a path that can be used: is there such a user?"
            if problem:
                errors[name] = problem
        checks = [("workflows", self.workflows, Path.is_dir, "directory")]
        if self.mcp and self.mcp.lstrip().startswith("{"):
            if self.assets != "store":
                errors["mcp"] = "a project with files names a file here: save this as mcp.json"
            else:
                try:
                    load_mcp_config(self.mcp_document() or {})
                except (MCPConfigError, ValueError) as e:
                    errors["mcp"] = f"not a valid MCP configuration: {e}"
        else:
            checks += [("mcp", self.mcp, Path.is_file, "file")]
        for name, value, exists, kind in checks:
            path = self.resolve(root, value)
            if path is not None and not _holds(exists, path):
                errors[name] = f"no {kind} at {path}"
        for name in ("schemas", "prompts"):
            paths = [p for v in getattr(self, name) if (p := self.resolve(root, v))]
            missing = [str(p) for p in paths if not _holds(Path.is_dir, p)]
            if missing:
                errors[name] = f"no directory at {', '.join(missing)}"
        return errors

    def problems(self, root: Path) -> Dict[str, str]:
        """Each field that can't be used as it is, and why (missing paths, ...)."""
        errors = self._path_problems(root)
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
        known_sets = ("run", "author", "improve", "read-only")
        if unknown := [name for name in self.mcp_tools if name not in known_sets]:
            errors["mcp_tools"] = f"{', '.join(unknown)}: must be of {', '.join(known_sets)}"
        if self.runs_of_others not in (None, "act", "view", "hidden"):
            errors["runs_of_others"] = "must be act, view or hidden"
        if self.log_level not in (None, LOG_OFF, *LOG_LEVELS):
            errors["log_level"] = f"must be one of {', '.join((LOG_OFF, *LOG_LEVELS))}"
        if self.model and not self.base_url:
            errors["model"] = "needs a base URL"
        if self.base_url:
            try:
                url = urlsplit(self.base_url)
                valid = url.scheme in ("http", "https") and url.hostname and url.port != 0
                httpx.URL(self.base_url)  # the client is stricter
            except (ValueError, httpx.InvalidURL):  # e.g. open brackets, a port that is no number
                valid = False
            if not valid:
                errors["base_url"] = "must be an address that starts with http:// or https://"
        return errors


def _switched_off_problem(value: Any) -> Optional[str]:
    """Why ``value`` can't be the last values of settings that are off, None if it can."""
    if value is None:
        return None
    if not isinstance(value, dict):
        return "must be an object with the last value of each setting that is off"
    for name, last in value.items():
        if name not in SWITCHABLE_SETTINGS:
            return f"{name} can't be switched off"
        limit = INT_SETTINGS[name]
        if type(last) is not int or last < 1 or (limit is not None and last > limit):
            upper = f" up to {limit}" if limit is not None else ""
            return f"{name} must be a whole number from 1{upper}"
    return None


def _holds(check: Callable[[Path], bool], path: Path) -> bool:
    """``check(path)``, False for what can't be a path (a name too long, a null byte)."""
    try:
        return check(path)
    except (OSError, ValueError):
        return False


def usable_changes(mine: StudioSettings, values: Dict[str, Any], root: Path) -> Dict[str, Any]:
    """Those of ``values`` that can be put into ``mine`` without a new problem, also with another
    setting: a model needs its base URL."""
    known = set(mine.problems(root))

    def new_problems(some: Dict[str, Any]) -> Set[str]:
        return set(replace(mine, **some).problems(root)) - (known - set(some))

    if not (blamed := new_problems(values)):
        return values
    usable = {name: value for name, value in values.items() if name not in blamed}
    if new_problems(usable):  # with other settings: one by one, as one may need another
        rest, usable = usable, {}
        while more := next(
            (n for n in rest if n not in usable and not new_problems({**usable, n: rest[n]})), None
        ):
            usable[more] = rest[more]
    return usable


def with_server(
    settings: StudioSettings, mine: StudioSettings, kept: StudioSettings, flags: Mapping[str, Any]
) -> StudioSettings:
    """``settings``, made of those in effect (``mine``) and those that are ``kept``, with a server
    and an API key that belong together: both as they are kept, or both as in effect. Else a server
    would get the key of another one. Where a flag gives the server, the kept model still counts."""
    if (settings.base_url, settings.api_key_env) == (kept.base_url, kept.api_key_env):
        return settings
    model = settings.model if "base_url" in flags else mine.model
    return replace(settings, base_url=mine.base_url, api_key_env=mine.api_key_env, model=model)


def load_settings(path: Path) -> StudioSettings:
    """The settings in ``path``; defaults when there is no such file."""
    if not path.is_file():
        return StudioSettings()
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise SettingsError({"settings": f"can't read {path}: {e}"}) from e
    return StudioSettings.from_dict(document)


@contextlib.contextmanager
def settings_lock(path: Path, make_folder: bool = True) -> Iterator[None]:
    """A block that reads the settings file and replaces it: other processes that do so wait. Take
    it before a transaction of the store, never inside one. ``make_folder`` as in
    :func:`save_settings`."""
    if make_folder:
        path.parent.mkdir(parents=True, exist_ok=True)
    with folder_lock(path.parent):
        yield


def kept_settings(
    path: Path, location: str, store: Callable[[], NoSQLEngine]
) -> Tuple[StudioSettings, bool]:
    """The settings of the project of the file at ``path`` as they are kept now: in the file, or in
    the store that it names, and whether that store has some. That isn't always the ``store`` of
    this process, at ``location``: it may have been started with another one, or before the project
    moved.

    Raises:
        SettingsError: The file, or the store that it names, can't be read or is missing
    """
    kept, found = load_settings(path), None
    if kept.assets == "store":
        try:
            named = kept.resolve_store(path.resolve().parent, kept.store)
            if named is None or same_store(named, location):
                found = stored_settings(store())
            elif store_exists(named):
                with open_engine(named, auto_create_dir=False) as other:  # only read: no upgrade
                    found = stored_settings(other)
            elif store_file(named) != ":memory:" and all(
                getattr(kept, name) is None for name in SERVER_WIDE_SETTINGS
            ):  # a volume that isn't mounted, or the store was moved by hand
                why = "there is none where the settings file says: bring it back, or put the file right"
                raise SettingsError({"store": why})
            kept = with_stored(kept, found) if found else kept
        except SettingsError:
            raise
        except Exception as e:  # each kind of store, and of location, has errors of its own
            # Not which one: not everybody may see its path
            why = "the one that the settings file names can't be read: put it right, or the file"
            raise SettingsError({"store": why}) from e
    return kept, found is not None


def latest_limits(
    settings: StudioSettings,
    path: Optional[Path],
    location: str,
    store: Callable[[], NoSQLEngine],
) -> StudioSettings:
    """``settings`` with the :data:`SERVER_WIDE_SETTINGS` as they are kept now for the project of the
    file at ``path`` (:func:`kept_settings`). Where none are kept, those of ``settings`` count.

    Raises:
        SettingsError: The file, or the store that it names, can't be read or is missing: nobody
            knows them
    """
    if path is None or not path.is_file():
        return settings
    kept, found = kept_settings(path, location, store)
    limits = {name: getattr(kept, name) for name in SERVER_WIDE_SETTINGS}
    if kept.assets == "store" and not found:
        limits = {name: limit for name, limit in limits.items() if limit is not None}
    return replace(settings, **limits)


def stored_settings(store: NoSQLEngine) -> Optional[Dict[str, Any]]:
    """The settings kept in a project's store, with ``send_key``: whether the API key may go to
    the server of ``base_url``. None if there are none, or none any more (:func:`leave_store`)."""
    found = store.find_one(SETTINGS_COLLECTION, {})
    return None if found is None or found.get("in_file") else found


def store_settings(store: NoSQLEngine, settings: StudioSettings, send_key: bool = True) -> None:
    """Keep all but the :data:`SERVER_SETTINGS` in the project's store."""
    kept = {k: v for k, v in settings.to_dict().items() if k not in SERVER_SETTINGS}
    _keep(store, {"settings": json.dumps(kept), "send_key": send_key, "in_file": False})


def leave_store(store: NoSQLEngine) -> None:
    """Note in the store that the settings are in the file again, for processes that go on."""
    if store.find_one(SETTINGS_COLLECTION, {}) is not None:
        _keep(store, {"settings": "", "send_key": False, "in_file": True})


def _keep(store: NoSQLEngine, document: Dict[str, Any]) -> None:
    with store.transaction():
        if not store.update(SETTINGS_COLLECTION, {}, document):
            store.insert(SETTINGS_COLLECTION, document)


def with_stored(settings: StudioSettings, stored: Dict[str, Any]) -> StudioSettings:
    """The stored settings, with the server's from ``settings``. Raises ``SettingsError``."""
    own = {name: getattr(settings, name) for name in SERVER_SETTINGS}
    try:
        document = json.loads(stored["settings"])
    except (KeyError, TypeError, ValueError) as e:
        raise SettingsError({"settings": f"those in the store are damaged: {e}"}) from e
    return replace(StudioSettings.from_dict(document), **own)


def save_server_settings(path: Path, settings: StudioSettings, make_folder: bool = True) -> None:
    """Leave only the server's settings in the file, with a note on where the others are.
    ``make_folder`` as in :func:`save_settings`."""
    kept = {name: getattr(settings, name) for name in SERVER_SETTINGS}
    _write(path, {"note": IN_STORE_NOTE, **{k: v for k, v in kept.items() if v}}, make_folder)


def save_settings(path: Path, settings: StudioSettings, make_folder: bool = True) -> None:
    """Write ``settings`` to ``path`` atomically (a reader never sees half a file). Without
    ``make_folder``, a missing folder is an ``OSError``: a deleted group's doesn't come back."""
    _write(path, settings.to_dict(), make_folder)


def _write(path: Path, document: Dict[str, Any], make_folder: bool) -> None:
    if make_folder:
        path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    temporary.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def home_settings() -> Path:
    """``~/.tyrocraft/studio.json``: the project that is used where no other one is named."""
    return Path.home() / HOME_FOLDER / SETTINGS_FILE


def create_served_project(path: Path, store: str = "studio.sqlite") -> Optional[str]:
    """Create the project of the settings file ``path``, unless it names a store already: with an
    encrypted store that keeps the workflows, prompts and settings too. What to tell whoever does
    it, None if nothing was made. A ``store`` of an earlier version beside it is taken as it is.

    Raises:
        StoreKeyError: The package for encrypted stores is missing, or the key can't be used
        SettingsError: The file can't be read
        OSError: The folder can't be written
    """
    if load_settings(path).store is not None:
        return None
    with settings_lock(path):
        return _create_served_project(path, store)


def _create_served_project(path: Path, store: str) -> Optional[str]:
    settings = load_settings(path)
    if settings.store is not None:  # another process was faster
        return None
    file = path.parent / store
    earlier = file.is_file() and file.stat().st_size > 0 and is_sqlite_store(file)
    settings.store = f"{SQLITE_SCHEME if earlier else SQLCIPHER_SCHEME}{store}"
    settings.assets = settings.assets or "store"
    if earlier:
        save_settings(path, settings)
        return None
    if (
        file.exists() and file.stat().st_size
    ):  # encrypted: its key is somewhere, a new one would only hide that
        store_key()
        made = False
    else:
        made = ensure_key()
    save_settings(path, settings)
    return (
        f"Created an encrypted project in {path.parent.resolve()}. "
        f"Its key is {'now ' if made else ''}in {key_place()}: without it, nobody can read the "
        "data any more or restore it. Keep a copy of the key, but not with the project"
    )

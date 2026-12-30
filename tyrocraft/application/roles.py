"""Who may do what: the roles, the one table of operations, and the caller of a use case."""

import getpass
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Mapping, Optional

from .errors import Forbidden, NotFound

#: Roles from the lowest to the highest; each may do what those before it may.
#: ``super_admin`` is for the whole server, the others are for one group.
VIEWER, RUNNER, CREATOR, ADMIN, SUPER_ADMIN = "viewer", "runner", "creator", "admin", "super_admin"
GROUP_ROLES = (VIEWER, RUNNER, CREATOR, ADMIN)
#: In :data:`OPERATIONS`: everyone who is logged in, without a role in the group
ANYONE = "anyone"
_RANK = {role: rank for rank, role in enumerate((ANYONE, *GROUP_ROLES, SUPER_ADMIN))}

#: The group whose project is the server's own
DEFAULT_GROUP = "default"

_BY_ROLE: Dict[str, str] = {
    # Personal tokens; what the caller may do with them, the use cases check
    ANYONE: "list_tokens create_token revoke_token token_runs token_changes list_groups "
    "login_activity activity_seen end_login",
    VIEWER: """
        copy_workflow list_workflows get_workflow export_workflow list_schemas get_schema asset_history
        list_runs get_run get_node_run resume_plan
        events run_events all_events event_log run_event_log
        analytics_overview workflow_analytics workflow_history node_analysis
        learning_report
        workflow_recommendations list_recommendations list_decisions
        list_improvement_targets improvement_evidence
        list_escalations get_escalation list_schedules get_schedule check_schedule
        list_lessons get_settings list_models list_tools list_builder_workflows extra_checks""",
    RUNNER: "start_run start_draft_run resume_run cancel_run act_on_escalation validate_workflow",
    CREATOR: """
        save_workflow start_build build_bpmn read_bpmn
        create_schedule update_schedule delete_schedule
        propose_lesson review_lesson propose_lesson_change review_lesson_change change_lesson
        delete_lesson delete_old_lessons
        acknowledge dismiss mark_applied apply_prompt propose_recommendation
        recommendation_action show_again record_improvement_review
        logs list_mcp_servers take_over_claim""",
    ADMIN: """
        save_settings list_members set_role
        list_evaluations get_evaluation start_evaluation continue_evaluation cancel_evaluation
        delete_evaluation""",
    SUPER_ADMIN: """
        list_users add_user disable_user enable_user remove_user login_link access_changes
        browse copy_assets copy_store export_settings import_settings
        create_group rename_group delete_group server_log""",
}
#: Routes that nobody needs to be logged in for: those of the login itself
WITHOUT_LOGIN = frozenset({"whoami", "log_in", "log_out", "set_preferences"})
#: The lowest role for each operation of ``Operations`` (``interfaces/client/protocol.py``), and
#: for API routes with a name of their own. What isn't listed needs :data:`SUPER_ADMIN`.
OPERATIONS: Dict[str, str] = {
    name: role for role, names in _BY_ROLE.items() for name in names.split()
}


#: What no run may do through the MCP server, whoever started it
NOT_FOR_RUNS = frozenset({"act_on_escalation"})


def at_least(role: Optional[str], needed: str) -> bool:
    """Whether ``role`` (None: no role) may do what ``needed`` may."""
    return needed == ANYONE or (role is not None and _RANK[role] >= _RANK[needed])


def needed_role(operation: str) -> str:
    """The lowest role that may use ``operation``."""
    return OPERATIONS.get(operation, SUPER_ADMIN)


@dataclass(frozen=True)
class Caller:
    """Who calls a use case: a user as they are now, with the limits of the token they use.

    ``only_group`` and ``max_role``: the token's limits. A limited one never counts as super admin.
    """

    name: str
    user_id: Optional[str] = None  # None: whoever runs this process
    super_admin: bool = False
    groups: Mapping[str, str] = field(default_factory=dict)
    only_group: Optional[str] = None
    max_role: Optional[str] = None
    token_id: Optional[str] = None
    only_from: Optional[List[str]] = None  # the addresses that the login is limited to
    login_id: Optional[str] = None  # a browser's session, by the name that people see
    run_id: Optional[str] = None  # a run calls, for the person who started it
    mcp: bool = False  # through the MCP server
    by_proxy: bool = False  # a trusted proxy logged them in
    confirmed: bool = False  # proved with this very request who they are, not by a session
    confirmed_with: Optional[str] = None  # the ID of the token that they sent for that
    #: Finds them once more, as they are now: a request can take as long as its sender wants
    again: Optional[Callable[[], "Caller"]] = field(default=None, compare=False, repr=False)

    @property
    def limited(self) -> bool:
        return self.only_group is not None or self.max_role is not None

    def role_in(self, group: str) -> Optional[str]:
        """What the caller is in ``group``: the lower of the user's role and the token's limit."""
        if self.only_group not in (None, group):
            return None
        role = SUPER_ADMIN if self.super_admin else self.groups.get(group)
        if role is None or not self.limited:
            return role
        return min(role, self.max_role or ADMIN, key=_RANK.__getitem__)

    def check(self, operation: str, group: str) -> None:
        """Raise unless the caller may use ``operation`` in ``group``.

        Raises:
            NotFound: They have no role there, so they don't learn whether the group exists
            Forbidden: Their role is too low
        """
        role, needed = self.role_in(group), needed_role(operation)
        if self.run_id is not None and operation in NOT_FOR_RUNS:
            raise Forbidden("A run can't answer what runs ask a person")
        if at_least(role, needed):
            return
        if self.run_id is not None:  # it says why it fails, and knows its own group
            has = f"has the role {role}" if role else "has no role in the group (any more)"
            raise Forbidden(f"This needs the role {needed}, and {self.name}, who started it, {has}")
        if role is None:
            raise NotFound("Not found")
        if self.limited:
            raise TokenLimited(f"This needs the role {needed}; yours with this token is {role}")
        raise Forbidden(f"This needs the role {needed}; yours is {role}")


class TokenLimited(Forbidden):
    """The caller's token is limited: another one of theirs may do more."""

    def __init__(self, message: str) -> None:
        super().__init__(message, details={"limited": True})


class ConfirmationNeeded(Forbidden):
    """The caller has to send a personal token with the request, although they are logged in."""

    def __init__(self, message: str) -> None:
        super().__init__(message, details={"confirm": True})


def confirm() -> None:
    """Raise unless a super admin calls who confirmed it: for what can start programs, write
    files or send secrets. So a session somebody else got hold of isn't enough.

    Raises:
        Forbidden: Not a super admin, or with a limited token
        ConfirmationNeeded: By a session alone
    """
    person = caller()
    if not person.super_admin or person.limited:
        refused = TokenLimited if person.limited else Forbidden
        raise refused("Only a super admin can do this, with a token that isn't limited")
    confirm_login()


def confirm_login() -> None:
    """Raise ``ConfirmationNeeded`` if a session alone says who calls."""
    if not caller().confirmed:
        raise ConfirmationNeeded("Enter your personal token again to do this")


def signed(name: Any, proposal: bool = False) -> Any:
    """Under which name something is recorded: that of the login. ``name`` is what the request
    says; without a login that counts. A ``proposal`` by way of the MCP server keeps the name of
    the assistant (``mcp``, ``mcp:...``), which its record is about.

    Raises:
        Forbidden: The request names somebody else
    """
    person = caller()
    if person.user_id is None:
        return name
    if isinstance(name, str) and (given := name.strip()):
        if person.mcp and (given == "mcp" or given.startswith("mcp:")):
            return given if proposal else person.name
        if given.lower() != person.name:
            raise Forbidden(f"You are logged in as {person.name} and can't act as {given}")
    return person.name


_caller: ContextVar[Optional[Caller]] = ContextVar("tyrocraft_caller", default=None)


def caller() -> Caller:
    """Who calls: whom the server's login found (:func:`acting_as`), else whoever runs this
    process. They can read its files, so they may do everything."""
    found = _caller.get()
    if found is not None:
        return found
    try:
        name = getpass.getuser()
    except (KeyError, OSError):  # an account without a name, as in a container
        name = "local"
    return Caller(name, super_admin=True, confirmed=True)


def act_as(person: Caller) -> None:
    """``person`` calls from here on, until the block of :func:`acting_as` around it ends."""
    _caller.set(person)


@contextmanager
def acting_as(person: Caller) -> Iterator[None]:
    """A block whose use cases ``person`` calls (also in threads that take over the context)."""
    token = _caller.set(person)
    try:
        yield
    finally:
        _caller.reset(token)

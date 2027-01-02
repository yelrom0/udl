"""
------------
- tokens.py -
------------

An agent's token: what an agent sends to call udl as itself (27.2). Its access roles are what
the permission engine checks (57.4).

A token is `udl_agent_<random>`; only its SHA-256 is kept (orch.records.AgentToken), and the
token itself is in udl's secret store at `apps/orch/agents/<name>/token`, where the dispatcher
reads it to hand it to the agent's runner. The role table says what each role may call: an
implementer the handful of operations that are its work, a manager the same (27.8 adds the
powers it switches on), a reviewer every orch_* operation that is not admin. Everything else —
and every operation that is not orch's — is refused, whatever its hints.

udl.interfaces.security asks a book (OrchTokens) who a token belongs to; udl.core.service
checks the agent's statements and its owner's ceiling before it runs an operation an agent
called.
"""

# System Imports
import contextlib
import functools
import logging
import secrets
from datetime import timedelta
from typing import TYPE_CHECKING, Final

# Package Imports
from pydantic import BaseModel, ConfigDict, SecretStr

# Local Imports
from udl.clock import Clock, SystemClock
from udl.core.operations import Operation
from udl.db.records import Name
from udl.errors import DoesNotExist, NotAllowed, PluginError, UDLError, Unauthorized
from udl.interfaces.security import AGENT_PREFIX, credentialless_is_owner
from udl.people.access_changes import notify_access_changed
from udl.people.policy import Statement
from udl.people.principals import OWNER, Principal, PrincipalKind
from udl.people.records import UserStatus
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import name_rewrite, names
from udl.plugins.apps.orch.agents import AgentRole, ManagerPowers, SessionState
from udl.plugins.apps.orch.chat import chat_secret_ref
from udl.plugins.apps.orch.models import MentionState
from udl.plugins.apps.orch.records import (
    AgentRecords,
    AgentToken,
    AgentTokenRecords,
    ChatRecords,
    ChatToken,
    ChatTokenRecords,
    MentionRunRecords,
    MentionTokenRecords,
    hash_token,
)
from udl.plugins.secrets.base import SecretRef

if TYPE_CHECKING:
    from udl.core.service import UDLService

__all__ = [
    "AGENT_PREFIX",
    "IssueTokenRequest",
    "IssueTokenResponse",
    "OrchTokens",
    "allowed",
    "issue_token",
    "refused",
    "refused_for",
    "tokens_for",
]

_SECRET_PATH: Final = "apps/orch/agents"  # noqa: S105 - (a path, not a key)
"""Where an agent's token is kept in udl's secret store (under its name)."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


# ---------------------------------------------------------------------------------------------
# What a role may call
# ---------------------------------------------------------------------------------------------


CHAT_REFUSED: Final = frozenset(
    {
        # (A chat is the person's own work, done through udl: it may do what they may, but not
        # hand out tokens, change auto merge, or write the secret store. Every admin operation
        # is refused with them — a chat has no business changing accounts, agents or settings —
        # and the two named here are the ones a chat might otherwise reach by not being admin.)
        "orch_issue_token",
        "orch_set_auto_merge",
        "set_onepassword_token",
    }
)
"""What a chat's token is refused, whatever else it may do (27.11)."""

CHAT_ALWAYS: Final = frozenset({"orch_chat_ask_permission"})
"""The one chat operation a chat's token may call: its harness's own permission prompt (27.11).
Every other `orch_chat_*` is the person's, so a chat cannot start, read, stop or answer one —
its own included: it cannot answer its own prompts."""


def agent_roles(role: AgentRole, powers: ManagerPowers | None = None) -> tuple[str, ...]:
    """The built-in permission roles an agent of `role` with `powers` holds (57.4)."""
    from udl.people.permissions import agent_access_roles

    given: tuple[str, ...] = ()
    if powers is not None:
        given = tuple(
            power
            for power in ("assign", "answer", "review", "plan", "agents")
            if getattr(powers, power)
        )
    return agent_access_roles(str(role), given)


def agent_statements(role: AgentRole, powers: ManagerPowers | None = None) -> tuple[Statement, ...]:
    """The statements an agent's roles give it (57.4), read by the permission engine."""
    from udl.people.permissions import workspace_statements

    statements: list[Statement] = []
    for name in agent_roles(role, powers):
        statements.extend(workspace_statements(name))
    return tuple(statements)


@functools.cache
def _builtin_operations() -> dict[str, Operation | None]:
    """udl's built-in operations by name, for the agent role check (57.4)."""
    from udl.core.operations import OperationRegistry
    from udl.plugins.registry import PluginRegistry

    found = OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
    return {name: found.get(name) for name in found.names()}


def _op_allows(statements: tuple[Statement, ...] | None, name: str, admin: bool) -> bool:
    if statements is None:
        return False
    op = _builtin_operations().get(name)
    return op is not None and _allows(statements, op)


def _allows(statements: tuple[Statement, ...], op: Operation) -> bool:
    """Whether `statements` allow `op`, or could for something addressed to the agent (45.55:
    a question asked of it is its to answer; the operation's own check knows which are)."""
    from udl.people.permissions import evaluate_for, evaluate_read, required_permission
    from udl.people.policy import WORKSPACE

    if op.hints.theirs is not None and evaluate_read(statements, WORKSPACE).allowed:
        return True
    return evaluate_for(statements, required_permission(op), op.hints.narrow, WORKSPACE).allowed


def agent_allowed(
    role: AgentRole,
    name: str,
    *,
    admin: bool = False,
    powers: ManagerPowers | None = None,
    operations: dict[str, Operation] | None = None,
) -> bool:
    """Whether the statements of an agent's roles allow the operation `name` (57.4)."""
    if admin and role is AgentRole.REVIEWER:
        return False
    if operations is not None:
        op = operations.get(name)
        return op is not None and _allows(agent_statements(role, powers), op)
    return _op_allows(agent_statements(role, powers), name, admin)


def allowed(
    role: AgentRole, name: str, *, admin: bool, powers: ManagerPowers | None = None
) -> bool:
    """Whether an agent with `role` may call the operation called `name` (its hints' admin).

    A manager's `powers` switch on more (27.8): `assign`, `answer`, `review` and `plan`, each over
    its own subtree (which the operation itself checks)."""
    return agent_allowed(role, name, admin=admin, powers=powers)


def refused(
    principal: Principal, name: str, *, admin: bool, powers: ManagerPowers | None = None
) -> None:
    """Raise NotAllowed when `principal` (an agent) may not call `name` (kept for the
    operations' own calls and the 27.2/27.8 tests; the service checks the same roles through
    the one permission engine)."""
    role = AgentRole(principal.role) if principal.role in tuple(AgentRole) else None
    if role is not None and allowed(role, name, admin=admin, powers=powers):
        return
    named = principal.role or "agent"
    hint = "An agent's role decides which operations it may call (udl's role table, 27.2)."
    if role is AgentRole.MANAGER:
        hint = (
            "A manager's role and its powers decide which operations it may call (udl's role "
            "table, 27.2, and 27.8's powers)."
        )
    raise NotAllowed(f"{name} is not one of the operations a {named} agent may call", hint=hint)


async def refused_for(service: UDLService, principal: Principal, name: str, *, admin: bool) -> None:
    """Refuse a chat's token what it may not call (27.11). An agent's access roles are checked
    by the permission engine (57.4), with its owner's ceiling."""
    if not principal.is_chat:
        return
    if name in CHAT_ALWAYS:
        return
    if admin or name in CHAT_REFUSED or name.startswith("orch_chat_"):
        raise NotAllowed(
            f"{name} is not one of the operations a chat's token may call",
            hint="A chat's token does the person's work through udl; it cannot hand out "
            "tokens, change auto merge, write the secret store, change an account or an "
            "agent, or manage a chat (27.11).",
        )


# ---------------------------------------------------------------------------------------------
# The token
# ---------------------------------------------------------------------------------------------


class IssueTokenRequest(_Model):
    """Ask for an agent's token (a new one: the old one stops working at once)."""

    agent: Name
    """The agent to issue it for."""


class IssueTokenResponse(_Model):
    """An agent's new token. It is given here, once, and kept in udl's secret store."""

    agent: Name
    """The agent it belongs to."""
    token: str
    """The token itself (what the agent sends)."""


log = logging.getLogger(__name__)

CHAT_IDLE: Final = timedelta(hours=24)
"""How long a chat's token keeps working with its chat untouched, unless the settings say
otherwise (`[apps.orch] chat_idle`, 27.11)."""


class OrchTokens:
    """The book of agent tokens: what udl.interfaces.security asks when a request comes with one.
    It hashes the token and looks the hash up in orch's AgentToken records."""

    def __init__(
        self,
        records: AppRecords,
        *,
        service: UDLService | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._records = records
        self._agents = AgentRecords(records)
        self._tokens = AgentTokenRecords(records)
        self._chats = ChatTokenRecords(records)
        self._chat_records = ChatRecords(records)
        self._service = service
        self._clock: Clock = clock or SystemClock()
        self._idle: timedelta | None = None
        """How long a chat's token outlives its chat being untouched (worked out once: the
        settings do not change while a server runs without being asked to)."""

    async def _chat_idle(self) -> timedelta:
        """How long a chat's token keeps working with its chat untouched: `chat_idle` hours from
        the settings, or 24."""
        if self._idle is None:
            hours = CHAT_IDLE.total_seconds() / 3600
            if self._service is not None:
                try:
                    app = await self._service.apps.get("orch")
                except UDLError:
                    app = None  # (a broken app's settings must not stop authentication)
                found = getattr(app, "settings", None)
                given = getattr(found, "chat_idle", None)
                if isinstance(given, int) and given > 0:
                    hours = given
            self._idle = timedelta(hours=hours)
        return self._idle

    async def _person(self, handle: str, *, subject: str) -> Principal:
        """The person `handle`, as a principal for this workspace, read now (32.8): the server's
        owner for `owner`, otherwise the hub user, active and a member of this workspace (or a
        hub admin). Raises Unauthorized with the reason when they are gone, disabled or no
        longer a member."""
        if handle == "owner":
            return OWNER
        service = self._service
        hub = service.hub_db if service is not None else None
        if hub is None:
            return OWNER
        workspace = service.workspace if service is not None else None
        user, role = await name_rewrite.member_of(hub, workspace or "default", handle)
        if user is None:
            raise Unauthorized(
                f"{subject} {handle!r} is no longer on this hub",
                hint="Have a hub admin set the agent's owner to an active member.",
            )
        if user.status is not UserStatus.ACTIVE:
            reason = (
                "is disabled"
                if user.status is UserStatus.DISABLED
                else (f"is not active ({user.status})")
            )
            raise Unauthorized(
                f"{subject} {handle!r} {reason}",
                hint="Have a hub admin activate the account, or set the agent's owner.",
            )
        if not name_rewrite.may_act(user, role):
            raise Unauthorized(
                f"{subject} {handle!r} is not a member of workspace {workspace or 'default'!r}",
                hint="Have a workspace admin invite them, or set the agent's owner.",
            )
        return Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            hub_admin=user.hub_admin,
            role=role,
            workspace=workspace,
        )

    async def principal_for(self, token: str, *, touch: bool = True) -> Principal | None:
        """Who the token belongs to, or None when no token has that hash (it was rotated, or udl
        never issued it). Using one notes when it was last used (unless `touch` is False).

        A chat's token (27.11) is its own chat and nothing else: it is the person the chat is,
        and the chat it is for."""
        digest = hash_token(token)
        found = await self._tokens.by_hash(digest)
        if found is None:
            kept = await self._chats.by_hash(digest)
            if kept is None:
                mention = await MentionTokenRecords(self._records).by_hash(digest)
                if mention is None:
                    return None
                run = await MentionRunRecords(self._records).get(mention.run)
                if run is None or run.state is not MentionState.ANSWERING:
                    await MentionTokenRecords(self._records).delete_for(mention.run)
                    return None
                from udl.plugins.apps.orch import reading

                person = None
                if self._service is not None:
                    person = await reading.principal_for(self._service, self._records, run.asked_by)
                    if person is None:
                        return None
                    from udl.plugins.apps.orch import mentions as spoken

                    if not await spoken.may_run(self._service, self._records, run):
                        await MentionTokenRecords(self._records).delete_for(mention.run)
                        return None
                return Principal(
                    kind=PrincipalKind.CHAT,
                    name=run.asked_by,
                    # (Its service's: the workspace may have been renamed since it was asked.)
                    workspace=self._service.workspace if self._service else run.workspace,
                    read_only_project=run.project,
                    on_behalf_of=person,
                    credential=str(mention.id),
                )
            chat = await self._chat_records.by_id(kept.chat)
            if chat is None:
                await self._records.delete(ChatToken, kept.id)  # (the chat went: so does it)
                notify_access_changed(credential=str(kept.id))
                return None
            idle = await self._chat_idle()
            if self._clock.now() - chat.updated_at > idle:
                # (27.11: a token outlives its chat being untouched by `chat_idle` hours. The
                # chat is over then — its harness is told so, its token goes with the secret
                # that carried it, and a person who comes back starts a chat again.)
                await self._records.save(
                    chat.model_copy(
                        update={
                            "state": SessionState.ENDED,
                            "last_error": (
                                f"Untouched for {idle.total_seconds() / 3600:g} hours, so udl "
                                "ended it."
                            ),
                        }
                    )
                )
                await self._records.delete(ChatToken, kept.id)
                notify_access_changed(credential=str(kept.id))
                if self._service is not None:
                    with contextlib.suppress(UDLError, PluginError):
                        await self._service.secrets.delete(chat_secret_ref(chat.id))
                log.info("ended the chat %s: untouched since %s", chat.id, chat.updated_at)
                return None
            log.info("a call with the chat %s's token, for %s", chat.id, chat.owner)
            handle = names.handle(chat.owner)
            hub = self._service.hub_db if self._service is not None else None
            if hub is not None and (handle is None or chat.owner != names.make(handle)):
                raise Unauthorized(
                    f"the person of chat {chat.id} ({chat.owner!r}) cannot be read",
                    hint="Sign in again and start a new chat.",
                )
            if handle is None:
                handle = "owner"
            person = await self._person(handle, subject=f"the person of chat {chat.id}")
            return Principal(
                kind=PrincipalKind.CHAT,
                name=kept.owner,
                chat=kept.chat,
                on_behalf_of=person,
                credential=str(kept.id),
            )
        agent = await self._agents.agent(found.agent)
        if agent is None:
            return None  # (the agent is gone: its token goes with it)
        person = await self._person(agent.owner or "owner", subject=f"the owner of {agent.name!r}")
        if touch:
            await self._tokens.touch(found)
        return Principal(
            kind=PrincipalKind.AGENT,
            name=agent.name,
            role=str(agent.role),
            roles=agent.access_roles(),
            on_behalf_of=person,
            credential=str(found.id),
        )

    async def issue(self, agent: str, token: str) -> AgentToken:
        """Keep `token`'s hash for `agent`, replacing any it had (rotating)."""
        return await self._tokens.issue(agent, token)


def tokens_for(service: UDLService) -> OrchTokens:
    """The book of the agents on `service`'s database (and of the chats', 27.11: its `chat_idle`
    comes from the app's settings)."""
    return OrchTokens(AppRecords(service.db), service=service, clock=service.clock)


async def issue_token(service: UDLService, agent: str) -> str:
    """Issue a new token for the agent called `agent`, rotating the one it had: the token is
    kept in udl's secret store, and given out here, once.

    Raises DoesNotExist for an agent that is not there, and NotAllowed on a standalone udl with no
    `api.api_key`: a token only means something on a server that needs a key, since without one
    every request is the owner's — an agent could drop its token and be the owner, with every
    operation and no limit."""
    if credentialless_is_owner(service.settings):
        raise NotAllowed(
            f"This udl has no api.api_key, so a {AGENT_PREFIX}… token would limit nothing",
            hint="Set api.api_key in the server's config (and give it to the agents' clients): "
            "without it every request is the owner's, so an agent could drop its token and be "
            "the owner.",
        )
    agents = AgentRecords(AppRecords(service.db))
    found = await agents.agent(agent)
    if found is None:
        raise DoesNotExist(f"There is no agent called {agent!r}")
    token = f"{AGENT_PREFIX}{secrets.token_urlsafe(32)}"
    await agents.tokens.issue(found.name, token)
    await service.secrets.set(secret_ref(found.name), SecretStr(token))
    return token


def secret_ref(agent: str) -> SecretRef:
    """Where an agent's token is kept in the secret store."""
    return SecretRef.of(_SECRET_PATH, agent, "token")

"""
----------------
- principals.py -
----------------

Who a caller is (32.6): the server's owner, a signed-in person, an agent, a device, a chat, the
public or udl itself. Who a request is is set in current_principal, beside current_caller, and
udl.core.service holds an agent to its role's operations.
"""

from __future__ import annotations

# System Imports
from contextvars import ContextVar
from enum import StrEnum
from typing import Final
from uuid import UUID

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.core.operations import Caller


class PrincipalKind(StrEnum):
    """What kind of caller udl is answering."""

    OWNER = "owner"  # (the person: the API key, or a request on localhost with no key set)
    USER = "user"  # (a person signed in to the hub's web UI with their own account)
    AGENT = "agent"  # (an agent with its own token)
    CHAT = "chat"  # (a chat's own token: one chat, and nothing else)
    DEVICE = "device"  # (a device linked to the hub: Phase 34)
    PUBLIC = "public"  # (no credential, where a route allows the public)
    SYSTEM = "system"  # (udl itself, or a system task)


def browser_caller(who: Principal | None) -> bool:
    """Whether `who` is a signed-in browser session or the server's own key."""
    if who is None or who.kind is PrincipalKind.OWNER:
        return True
    return who.kind is PrincipalKind.USER and who.scopes is None


class Principal(BaseModel):
    """Who an operation is being run for: the server's owner, a person, an agent, or a chat.

    An owner may call anything; an agent only what its role allows (udl.plugins.apps.orch.tokens
    has the table), and its name is the agent it is."""

    model_config = ConfigDict(frozen=True)

    kind: PrincipalKind
    name: str
    role: str | None = None
    """The agent's role (implementer, manager or reviewer), or a person's role in the workspace;
    an owner has none."""
    roles: tuple[str, ...] | None = None
    """The built-in roles an agent (its `access`) or an automation runs with (57.4); None is
    the old agent shape, read from `role` and its powers."""
    chat: UUID | None = None
    """The chat a chat's token is for (None for an owner and for an agent)."""
    user_id: UUID | None = None
    """The hub user's id for a person signed in to the web UI (None for other kinds)."""
    hub_admin: bool = False
    """Whether a signed-in hub user is a hub admin (always False for other kinds)."""
    scopes: frozenset[str] | None = None
    """What the credential may do: a personal token's scopes; None is not limited (the key, a
    session, an agent or a chat), and an empty set allows nothing."""
    workspaces: frozenset[str] | None = None
    """The workspaces a personal token is limited to; None is not limited (the key, a session,
    an agent or a chat, or a token for all of its user's workspaces)."""
    workspace: str | None = None
    """The workspace the request is for (None for a standalone udl)."""
    via: Caller | None = None
    """Which interface the request came through."""
    credential: str | None = None
    """What proved who the caller is, for audit: a token's prefix, a session's id, an OAuth
    client's id or a device's id. Never the secret itself."""
    on_behalf_of: Principal | None = None
    """Who this caller acts for: an agent's owner, a device's owner, or the user who last saved
    an automation (None when the caller is the person themselves)."""
    read_only_project: str | None = None
    """When set, this caller may only read this project (a mention run's own token, 66.2)."""

    @property
    def is_owner(self) -> bool:
        """Whether this is udl's owner (the person, with the server's API key)."""
        return self.kind is PrincipalKind.OWNER

    @property
    def is_user(self) -> bool:
        """Whether this is a person signed in with their own hub account."""
        return self.kind is PrincipalKind.USER

    @property
    def is_hub_admin(self) -> bool:
        """Whether this is a hub admin (the server's owner or a signed-in admin user)."""
        return self.kind is PrincipalKind.OWNER or (
            self.kind is PrincipalKind.USER and self.hub_admin
        )

    @property
    def is_agent(self) -> bool:
        """Whether this is an agent rather than udl's owner."""
        return self.kind is PrincipalKind.AGENT

    @property
    def is_chat(self) -> bool:
        """Whether this is a chat's own token rather than a person or an agent."""
        return self.kind is PrincipalKind.CHAT


OWNER: Final = Principal(kind=PrincipalKind.OWNER, name="owner")
"""The server's owner: whoever holds its API key, or anyone on localhost when it has none."""

Principal.model_rebuild()

current_principal: ContextVar[Principal | None] = ContextVar("udl_current_principal", default=None)
"""Who the operation that runs is for: set by each interface; None for udl's own Python."""

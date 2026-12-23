"""
-------------
- config.py -
-------------

The [hub] table: whether this node is a hub, the hub's own database, its public URL, and where
each workspace keeps its database
"""

from __future__ import annotations

import ipaddress
from enum import StrEnum
from typing import TYPE_CHECKING, Annotated, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    PositiveInt,
    field_validator,
    model_validator,
)

from udl.errors import DoesNotExist

if TYPE_CHECKING:
    from udl.config import DBConnectionConfig


class OAuthRegistration(StrEnum):
    """How a stranger may register an OAuth client on this hub."""

    OPEN = "open"
    ADMIN_APPROVAL = "admin_approval"
    CLOSED = "closed"


class OAuthSettings(BaseModel):
    """The `[hub.oauth]` table: whether remote MCP authorization is on, and how clients may
    register."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    enabled: bool = False
    """Whether the hub's remote MCP OAuth authorization server is on (off by default)."""
    registration: OAuthRegistration = OAuthRegistration.OPEN
    """Whether registration is open, needs an admin's approval, or is closed."""


class NodeRole(StrEnum):
    """What a node is: a standalone udl, or a hub serving workspaces."""

    STANDALONE = "standalone"
    HUB = "hub"


def _default_hub_connections() -> list[DBConnectionConfig]:
    from udl.config import DBConnectionConfig, data_dir

    return [
        DBConnectionConfig(
            name="hub",
            plugin="sqlite",
            url=f"sqlite:///{data_dir() / 'hub.db'}",
            primary=True,
        )
    ]


def _default_workspace_db() -> str:
    from udl.config import data_dir

    return f"sqlite:///{data_dir() / 'workspaces' / '{workspace}.db'}"


def not_a_hub(name: str) -> DoesNotExist:
    """The error for asking a standalone udl for a workspace other than `default`."""
    return DoesNotExist(
        f"This udl isn't a hub, so it has no workspace called {name!r}",
        hint="A standalone udl has only the default workspace.",
    )


def _default_auth_settings() -> AuthSettings:
    return AuthSettings()


def schema_name(workspace: str) -> str:
    """A workspace's name as a PostgreSQL schema name: `-` becomes `_`. A workspace's name has
    no `_` of its own, so two names never meet."""
    return workspace.replace("-", "_")


def workspace_url(template: str, workspace: str) -> str:
    """The URL of `workspace`'s database from the `workspace_db` template: `{workspace}` is the
    workspace's name, except in the `udl_schema` query parameter, where it is the schema name
    (`-` becomes `_`)."""
    base, mark, query = template.partition("?")
    rendered = base.replace("{workspace}", workspace)
    if not mark:
        return rendered
    pairs: list[str] = []
    for pair in query.split("&"):
        key, equals, value = pair.partition("=")
        name = schema_name(workspace) if key == "udl_schema" else workspace
        pairs.append(f"{key}{equals}{value.replace('{workspace}', name)}")
    return f"{rendered}?{'&'.join(pairs)}"


class WorkspaceSettings(BaseModel):
    """A workspace's own settings: `[hub.workspaces.<name>]`."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    local: Annotated[bool, FileOnly()] = False
    """Whether operations that run on this machine are allowed in the workspace (the config file
    only sets it)."""

    onepassword: WorkspaceOnePasswordSettings = Field(
        default_factory=lambda: WorkspaceOnePasswordSettings()
    )
    """The workspace's 1Password resolver: its own vault allow-list and service account token."""


class HubSettings(BaseModel):
    """The [hub] table: whether this node is a hub, its own database, and workspace URLs."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    enabled: bool = False
    """Whether this node is a hub, serving workspaces."""

    db: Annotated[list[DBConnectionConfig], Field(min_length=1)] = Field(
        default_factory=_default_hub_connections
    )
    """The hub's own database connections, shaped like [db.connections]."""

    public_url: Annotated[HttpUrl | None, FileOnly()] = None
    """The URL other machines reach this hub at (devices, OAuth and passkeys)."""

    trusted_proxies: Annotated[list[str], FileOnly()] = Field(default_factory=list)
    """The CIDRs of the reverse proxies whose X-Forwarded-For and X-Forwarded-Proto are
    believed. Empty trusts nobody, loopback included."""

    @field_validator("trusted_proxies")
    @classmethod
    def _check_trusted_proxies(cls, values: list[str]) -> list[str]:
        for value in values:
            try:
                network = ipaddress.ip_network(value, strict=False)
            except ValueError as error:
                raise ValueError(f"trusted_proxies entry {value!r} is not a CIDR") from error
            if network.prefixlen == 0:
                raise ValueError(
                    f"trusted_proxies entry {value!r} trusts every address; name the proxy's "
                    "network instead"
                )
        return values

    workspace_db: str = Field(default_factory=_default_workspace_db)
    """The URL template of each workspace's database, with `{workspace}` in it."""

    max_active_runtimes: PositiveInt = 50
    """How many workspaces' runtimes `udl serve` runs at once. Past it, a workspace with no
    subscriptions, schedules or apps has its runtime started only when one appears."""

    workspaces: dict[str, WorkspaceSettings] = Field(default_factory=dict)
    """Each workspace's own settings, by name."""

    auth: AuthSettings = Field(default_factory=_default_auth_settings)
    """Failed sign-in lockout settings."""

    oauth: OAuthSettings = Field(default_factory=OAuthSettings)
    """OAuth client registration settings."""

    @model_validator(mode="after")
    def _check(self) -> Self:
        from udl.config import DBSettings

        DBSettings(connections=self.db)  # (the [db] rules: names, one primary...)
        if "{workspace}" not in self.workspace_db:
            raise ValueError("workspace_db must contain {workspace}")
        return self

    @property
    def role(self) -> NodeRole:
        """Whether this node is standalone or a hub."""
        return NodeRole.HUB if self.enabled else NodeRole.STANDALONE


# (Imported here, after HubSettings is defined: udl.config imports HubSettings at the bottom of
# its module, so either module may be imported first.)
from udl.config import (  # noqa: E402
    AuthSettings,
    DBConnectionConfig,
    DBSettings,
    OnePasswordSettings,
    Settings,
)
from udl.plugins.settings import FileOnly  # noqa: E402


class WorkspaceOnePasswordSettings(OnePasswordSettings):
    """A workspace's `[hub.workspaces.<name>.onepassword]` table: which vaults its 1Password
    resolver may read (file-only: the hub's admin decides), and the rest of the resolver's
    settings. Listing `vaults` turns the resolver on for the workspace unless `enabled = false`
    says otherwise."""

    vaults: Annotated[list[str], FileOnly()] = Field(default_factory=list[str])


WorkspaceOnePasswordSettings.model_rebuild(_types_namespace={"FileOnly": FileOnly})
WorkspaceSettings.model_rebuild(
    _types_namespace={
        "FileOnly": FileOnly,
        "WorkspaceOnePasswordSettings": WorkspaceOnePasswordSettings,
    }
)
HubSettings.model_rebuild(
    _types_namespace={
        "AuthSettings": AuthSettings,
        "OAuthSettings": OAuthSettings,
        "DBConnectionConfig": DBConnectionConfig,
        "DBSettings": DBSettings,
        "FileOnly": FileOnly,
        "WorkspaceSettings": WorkspaceSettings,
    }
)
Settings.model_rebuild(_types_namespace={"HubSettings": HubSettings})

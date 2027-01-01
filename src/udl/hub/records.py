"""
--------------
- records.py -
--------------

Hub-level records (RecordScope.HUB): udl's own kinds kept in the hub's database, never in a
workspace's. Workspaces themselves are here too: each is a workspace of the hub, with its own
database (explicit connections, or from the hub's `workspace_db` template).
"""

# System Imports
from enum import StrEnum
from typing import Annotated, Self

# Package Imports
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# Local Imports
from udl.config import DBConnectionConfig
from udl.db.records import Record, RecordScope
from udl.errors import DoesNotExist

WORKSPACE_NAME_PATTERN = r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$"
"""A workspace's name: 1 to 40 lowercase letters, digits and inner hyphens (it lands in database
names, schema names and URLs)."""

type WorkspaceName = Annotated[str, StringConstraints(pattern=WORKSPACE_NAME_PATTERN)]


class WorkspaceStatus(StrEnum):
    """Where a workspace is: serving, paused, or on its way out."""

    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELETING = "deleting"


class Workspace(Record):
    """A workspace of a hub: its own database and its own UDLService. `db` names its explicit
    connections; when None, they come from the hub's `workspace_db` template."""

    kind = "workspace"
    indexed = ("name", "status")
    unique = (("name",),)
    scope = RecordScope.HUB

    name: WorkspaceName
    title: str = ""
    status: WorkspaceStatus = WorkspaceStatus.ACTIVE
    db: list[DBConnectionConfig] | None = None
    node_db: bool = False
    """Whether this workspace uses the node's own [db] connections, read from the config at each
    start, in place of a copy."""
    created_by: str | None = None
    former_names: list[WorkspaceName] = Field(default_factory=list[WorkspaceName])
    """The names it had before it was renamed, oldest first. Each still leads to it, and no other
    workspace can take one."""
    storage: WorkspaceName | None = None
    """The name its database, secrets, browser profile and lock are kept under, once it was
    renamed (None: its name). Renaming a workspace moves none of them."""

    @property
    def stored_as(self) -> str:
        """The name its database, secrets, browser profile and lock are kept under."""
        return self.storage or self.name

    def called(self, name: str) -> Self:
        """This workspace under another name, remembering the one it has."""
        former = [one for one in self.former_names if one != name]
        return self.model_copy(
            update={"name": name, "former_names": [*former, self.name], "storage": self.stored_as}
        )

    @model_validator(mode="after")
    def _check_db(self) -> Self:
        if self.db is not None:
            from udl.config import DBSettings

            DBSettings(connections=self.db)  # (the [db] rules: names, one primary...)
            for connection in self.db:
                try:
                    url = make_url(connection.url)
                except ArgumentError:
                    continue
                if url.password is not None:
                    raise ValueError(
                        "A workspace's db cannot hold a URL with a password; use the "
                        "workspace_db template or an environment variable (UDL_*) to supply it"
                    )
        return self

    @classmethod
    def example(cls) -> Self:
        return cls(name="acme", title="Acme", created_by="admin")


def workspace_not_found(name: str) -> DoesNotExist:
    """The one answer for a workspace that does not exist (or that a person is not in)."""
    return DoesNotExist(
        f"No workspace called {name!r}",
        hint="List the workspaces with `udl workspaces` (or GET /hub/workspaces).",
    )

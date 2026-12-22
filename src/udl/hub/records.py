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
from pydantic import StringConstraints, model_validator

# Local Imports
from udl.config import DBConnectionConfig
from udl.db.records import Record, RecordScope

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
    created_by: str | None = None

    @model_validator(mode="after")
    def _check_db(self) -> Self:
        if self.db is not None:
            from udl.config import DBSettings

            DBSettings(connections=self.db)  # (the [db] rules: names, one primary...)
        return self

    @classmethod
    def example(cls) -> Self:
        return cls(name="acme", title="Acme", created_by="admin")

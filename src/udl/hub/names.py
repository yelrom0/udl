"""
------------
- names.py -
------------

Which workspace a name leads to: the one called that, or the one that was called that before it
was renamed (57.10).
"""

# System Imports
import re

# Local Imports
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.hub.records import WORKSPACE_NAME_PATTERN, Workspace


async def workspace_called(hub: DBManager, name: str) -> Workspace | None:
    """The workspace called `name`, else the one that was called that before it was renamed."""
    if re.fullmatch(WORKSPACE_NAME_PATTERN, name) is None:
        return None
    found = await hub.list_records(Workspace, RecordQuery(where={"name": name}, limit=1))
    if found:
        return found[0]
    workspaces = await hub.list_records(Workspace, RecordQuery())
    return next((one for one in workspaces if name in one.former_names), None)


async def current_name(hub: DBManager, name: str) -> str:
    """What the workspace once called `name` is called now (`name` itself when none was)."""
    found = await workspace_called(hub, name)
    return found.name if found is not None else name

"""
-------------
- contracts.py -
-------------

Small structural types shared between udl's core and its permission checks, so neither has to
import the other's concrete classes.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from udl.automations.apps import AppSupervisor
    from udl.db.manager import DBManager
    from udl.plugins.registry import PluginRegistry


class PermissionService(Protocol):
    """What a permission check needs from a service: its workspace, its databases and registry."""

    workspace: str | None
    hub_db: DBManager | None
    db: DBManager
    registry: PluginRegistry

    @property
    def apps(self) -> AppSupervisor | None: ...

"""57.4 review: no `default` fallback on a hub app service with no workspace."""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.groups import Groups
from udl.plugins.registry import PluginRegistry


@pytest.fixture
def registry() -> PluginRegistry:
    return PluginRegistry.discover(builtin_only=True)


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


async def no_agents(name: str) -> bool:
    return False


async def test_a_hub_service_without_a_workspace_neither_reads_nor_writes_default(
    tmp_path: Path, registry: PluginRegistry
) -> None:
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace=None, hub_db=hub) as service,
    ):
        groups = Groups(hub, hub=True, workspace="default", agent_exists=no_agents)
        await groups.set("hidden")
        with pytest.raises(NotAllowed):
            service.groups()
        with pytest.raises(NotAllowed):
            service.roles()
        with pytest.raises(NotAllowed):
            await service.call("list_groups", {})
        with pytest.raises(NotAllowed):
            await service.call("list_roles", {})
        with pytest.raises(NotAllowed):
            await service.call("set_group", {"name": "made"})
        assert [one.name for one in await groups.list()] == ["hidden"]


async def test_a_standalone_service_still_uses_default(
    tmp_path: Path, registry: PluginRegistry
) -> None:
    async with UDLService(settings(tmp_path), registry=registry, workspace=None) as service:
        assert service.groups().workspace == "default"
        assert await service.roles().list_bindings() == []

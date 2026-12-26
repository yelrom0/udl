"""
----------
- orch.py -
----------

The orch app's tests' own registry: the memory database and the secret store, with orch
registered (what a test that runs its operations needs).
"""

# Local Imports
from support.engine import registry
from udl.core.service import UDLService
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import APPS, PluginRegistry


def orch_registry() -> PluginRegistry:
    """The memory database and the secret store, and the orch app (which the tests are of)."""
    plugins = registry()
    plugins.register(APPS, Orch)
    return plugins


async def roomy_health(service: UDLService) -> None:
    """Make this test service's host roomy: a check of the machine running the test must not
    hold a turn or a gate the test is about (27.13's own tests read a host's real numbers)."""
    await service.call(
        "set_plugin_settings",
        {
            "name": "orch",
            "values": {
                "health": {
                    "memory_min": 1,
                    "swap_max_ratio": 1.0,
                    "disk_min": 1,
                    "btrfs_unallocated_min": 1,
                    "btrfs_metadata_max_ratio": 1.0,
                    "io_pressure_max": 100.0,
                    "on_breach": "tell",
                }
            },
            "reset": [],
        },
    )

"""
--------------------------
- test_resource_hints.py -
--------------------------

The generated resource-hint check for 57.3: every operation whose request names a project,
agent, host, account, feature, key or session says what resource it touches. An operation whose
field does not name a single resource is listed below with its reason.
"""

# System Imports
from typing import Final

# Local Imports
from udl.core.operations import Operation, OperationRegistry
from udl.plugins.registry import PluginRegistry

# Operations that name one of the fields without touching one resource of that kind: each has a
# reason here, so a new operation cannot quietly say nothing.
EXCEPTIONS: Final[dict[str, str]] = {}


def _operations() -> list[Operation]:
    return list(OperationRegistry.discover(PluginRegistry.discover(builtin_only=True)))


def test_every_operation_that_names_a_resource_declares_it() -> None:
    missing: list[str] = []
    for op in _operations():
        fields = set(op.request.model_fields) & {
            "project",
            "agent",
            "host",
            "account",
            "feature",
            "key",
            "session",
        }
        if not fields or op.name in EXCEPTIONS:
            continue
        if op.hints.resource is None and op.hints.resource_async is None:
            missing.append(op.name)
    assert not missing, (
        "Operations whose request names a resource but declares no resource rule "
        f"(add a resource rule, or an entry in EXCEPTIONS with its reason): {sorted(missing)}"
    )

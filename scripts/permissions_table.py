#!/usr/bin/env python
"""Write the built-in roles' permission table fixture (tests/unit/people/test_permissions.py
checks it). Run from the repository root: `uv run python scripts/permissions_table.py`.
"""

# System Imports
import sys
from pathlib import Path

# Local Imports
from udl.core.operations import OperationRegistry
from udl.people.permissions import BUILT_IN_ROLES, project_roles, required_permission
from udl.people.policy import evaluate
from udl.plugins.registry import PluginRegistry


def table_lines() -> list[str]:
    registry = OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
    lines: list[str] = []
    roles = {**BUILT_IN_ROLES, **project_roles("demo")}
    for role, statements in roles.items():
        for op in sorted(registry, key=lambda one: one.name):
            permission = required_permission(op)
            resource = "project:demo" if op.hints.resource is not None else "workspace"
            allowed = evaluate(statements, permission, resource).allowed
            lines.append(f"{role}\t{op.name}\t{permission}\t{resource}\t{allowed}")
    return lines


def main() -> None:
    target = (
        Path(sys.argv[1]) if len(sys.argv) > 1 else Path("tests/fixtures/permissions_table.txt")
    )
    target.write_text("\n".join(table_lines()) + "\n")
    sys.stdout.write(f"Wrote {target}\n")


if __name__ == "__main__":
    main()

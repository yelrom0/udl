#!/usr/bin/env python
"""Write the built-in roles' permission table fixture (tests/unit/people/test_permissions.py
checks it). Run from the repository root: `uv run python scripts/permissions_table.py`.
"""

# System Imports
import sys
from pathlib import Path

# Local Imports
from udl.core.operations import OperationRegistry
from udl.hub.operations import hub_operations
from udl.people.permissions import BUILT_IN_ROLES, project_statements, required_permission
from udl.people.policy import evaluate
from udl.plugins.registry import PluginRegistry


def table_lines() -> list[str]:
    registry = OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
    hub_ops = hub_operations()
    ops = {**{op.name: op for op in registry}, **hub_ops}
    roles = [
        ("owner", BUILT_IN_ROLES["owner"]),
        ("admin", BUILT_IN_ROLES["admin"]),
        ("member", BUILT_IN_ROLES["member"]),
        ("guest", BUILT_IN_ROLES["guest"]),
        ("guest (project demo)", project_statements("guest", "demo")),
        ("maintainer (project demo)", project_statements("maintainer", "demo")),
        ("contributor (project demo)", project_statements("contributor", "demo")),
        ("viewer (project demo)", project_statements("viewer", "demo")),
    ]
    lines: list[str] = []
    for role, statements in roles:
        for name in sorted(ops):
            op = ops[name]
            permission = required_permission(op)
            if name in hub_ops:
                resources = ["hub"]
            elif op.hints.resource is not None:
                resources = ["project:demo", "project:other"]
            else:
                resources = ["workspace"]
            for resource in resources:
                allowed = evaluate(statements, permission, resource).allowed
                lines.append(f"{role}\t{name}\t{permission}\t{resource}\t{allowed}")
    return lines


def main() -> None:
    target = (
        Path(sys.argv[1]) if len(sys.argv) > 1 else Path("tests/fixtures/permissions_table.txt")
    )
    target.write_text("\n".join(table_lines()) + "\n")
    sys.stdout.write(f"Wrote {target}\n")


if __name__ == "__main__":
    main()

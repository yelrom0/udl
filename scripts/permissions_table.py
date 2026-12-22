#!/usr/bin/env python
"""Write the built-in roles' permission table fixture (tests/unit/people/test_permissions.py
checks it). Run from the repository root: `uv run python scripts/permissions_table.py`.
"""

# System Imports
import sys
from pathlib import Path

# Local Imports
from udl.core.operations import OperationRegistry
from udl.people.permissions import role_table_lines
from udl.plugins.registry import PluginRegistry


def table_lines() -> list[str]:
    registry = OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
    return role_table_lines(registry)


def main() -> None:
    target = (
        Path(sys.argv[1]) if len(sys.argv) > 1 else Path("tests/fixtures/permissions_table.txt")
    )
    target.write_text("\n".join(table_lines()) + "\n")
    sys.stdout.write(f"Wrote {target}\n")


if __name__ == "__main__":
    main()

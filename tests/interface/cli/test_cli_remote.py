"""
----------------------
- test_cli_remote.py -
----------------------

The CLI tests run in process and through RemoteService (the `cli` fixture's two forms); the tests
that cannot run through RemoteService are listed, with why, and the list must not go stale.
"""

# System Imports
import re
from pathlib import Path

# Local Imports
from support.cli import REMOTE_SKIPS


def test_every_remote_skip_names_a_real_test_with_a_reason() -> None:
    directory = Path(__file__).parent
    found: set[str] = set()
    for path in directory.glob("test_*.py"):
        for match in re.finditer(r"^(?:async )?def (test_\w+)\(", path.read_text(), re.MULTILINE):
            found.add(f"{path.name}::{match.group(1)}")
    stale = sorted(key for key in REMOTE_SKIPS if key not in found)
    assert stale == [], f"stale remote skip entries: {stale}"
    assert all(reason.strip() for reason in REMOTE_SKIPS.values())

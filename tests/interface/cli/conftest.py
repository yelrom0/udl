"""
---------------
- conftest.py -
---------------

The CLI's tests run `udl` on a Harness's fakes (support.cli)
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.cli import CLI, REMOTE_SKIPS
from support.interfaces import Harness


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


@pytest.fixture(params=["local", "remote"])
def cli(request: pytest.FixtureRequest, harness: Harness) -> CLI:
    if request.param == "remote":
        key = f"{request.path.name}::{request.function.__name__}"
        reason = REMOTE_SKIPS.get(key)
        if reason is not None:
            pytest.skip(reason)
        return CLI(harness, remote=True)
    return CLI(harness)

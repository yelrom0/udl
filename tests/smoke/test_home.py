"""
----------------
- test_home.py -
----------------

A smoke test keeps the real `$HOME`: the harnesses the other smoke tests run read their sign-ins
from it. tests/conftest.py marks every test here `network` as it collects them, and that marker,
not only one written on a test, is what keeps the home (on 30 Nov every smoke test got the
temporary home, and each skipped with its harness signed out).
"""

# System Imports
import os
from pathlib import Path
from typing import Final

STARTED_HOME: Final = Path(os.environ["HOME"])
"""The `$HOME` the run started with, read as this module is collected: before any fixture runs."""


def test_a_smoke_test_sees_the_real_home() -> None:
    assert Path.home() == STARTED_HOME

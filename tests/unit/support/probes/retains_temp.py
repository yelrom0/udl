"""
--------------------
- retains_temp.py -
--------------------

A probe for test_conftest.py, never collected on its own: a passed test's folder and a failed
test's folder, each with a file in it, for what pytest's retention policy keeps.
"""

# System Imports
import os
from pathlib import Path

SAID = os.environ["PROBE_SAID"]


def test_a_passed_test_leaves_no_folder(tmp_path: Path) -> None:
    Path(f"{SAID}-passed").write_text(str(tmp_path))
    (tmp_path / "work.txt").write_text("the work")


def test_a_failed_test_keeps_its_folder(tmp_path: Path) -> None:
    Path(f"{SAID}-failed").write_text(str(tmp_path))
    (tmp_path / "work.txt").write_text("the work")
    raise AssertionError("this test fails on purpose")

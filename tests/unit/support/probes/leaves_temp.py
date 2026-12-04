"""
------------------
- leaves_temp.py -
------------------

A probe for test_conftest.py, never collected on its own: a test that makes a temporary folder
with `tempfile`, and one in a child process (which finds the folder through `TMPDIR`), and
removes neither, as test_hosts.py's folder strategy did.
"""

# System Imports
import subprocess
import sys
import tempfile

MADE = "import tempfile; tempfile.mkdtemp(prefix='udl-probe-left-child-')"
"""What the child process runs: a folder of its own, left behind."""


def test_temporary_folders_are_left() -> None:
    """(Both are left: where they land is what test_conftest.py checks.)"""
    tempfile.mkdtemp(prefix="udl-probe-left-")
    subprocess.run([sys.executable, "-c", MADE], check=True)  # noqa: S603 - (this Python)

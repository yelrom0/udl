"""
--------------
- e2e_tmp.py -
--------------

The e2e server's temporary homes (`udl-e2e-*`): a run records its pid and its pid namespace in
the folder, and as a server starts it reaps the folders of runs that are gone (a live pid in this
namespace keeps its folder whatever its age; otherwise, older than a day, or a pid dead in the
same namespace), the way `tests/support/servers.py` reaps dead runs' containers. Best effort: a
folder another server is removing, a symlink or one this user cannot touch never stops a server
from starting.
"""

# System Imports
import os
import shutil
import time
from pathlib import Path

__all__ = ["PID_FILE", "alive", "old", "reap", "record"]

PID_FILE = "pid"
"""The file in a run's folder that holds its pid."""
_NS_FILE = "ns"
"""The file that says which pid namespace the run was in: a pid only means one there."""


def old(folder: Path, *, now: float, day: float = 86_400) -> bool:
    """Whether `folder` is older than a day (an unreadable one counts as old). `lstat`, so a
    symlink is read as itself rather than followed."""
    try:
        return now - folder.lstat().st_mtime > day
    except OSError:
        return True


def alive(pid: int) -> bool:
    """Whether a process `pid` is running in this namespace (signal 0 says; a pid this user may
    not signal is alive, not dead)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap(temp: Path, *, now: float | None = None) -> list[Path]:
    """Remove the `udl-e2e-*` folders in `temp` whose run is gone: a live pid in this namespace
    keeps its folder whatever its age; otherwise, older than a day, or a pid dead in the same
    namespace. Returns what it removed."""
    now = time.time() if now is None else now
    removed: list[Path] = []
    for folder in temp.glob("udl-e2e-*"):
        if folder.is_symlink() or not folder.is_dir():
            continue
        if _gone(folder, now=now):
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                removed.append(folder)
    return removed


def _gone(folder: Path, *, now: float) -> bool:
    """Whether the run that made `folder` is gone. A pid means one only in the namespace that
    wrote it: a live pid here keeps the folder whatever its age, a dead one here loses it; when
    liveness can't be told (no or unreadable pid, or another namespace) age is the only tell."""
    pid = _pid(folder)
    if pid is not None and _ns(folder) == _mine():
        return not alive(pid)
    return old(folder, now=now)


def _pid(folder: Path) -> int | None:
    """The pid the run recorded, or None when it did not (or the file is unreadable)."""
    try:
        return int((folder / PID_FILE).read_text().strip())
    except OSError, ValueError:
        return None


def _ns(folder: Path) -> str | None:
    """The pid namespace the run was in, or None when it did not say."""
    try:
        return (folder / _NS_FILE).read_text().strip()
    except OSError:
        return None


def _mine() -> str:
    """This process's pid namespace (the hostname where that is not readable)."""
    try:
        return str(Path("/proc/self/ns/pid").readlink())
    except OSError:
        return os.uname().nodename


def record(folder: Path) -> None:
    """Record this run's pid and namespace in `folder`, so a later server knows whether it is
    still alive here."""
    (folder / PID_FILE).write_text(str(os.getpid()))
    (folder / _NS_FILE).write_text(_mine())

"""
-------------------
- test_e2e_tmp.py -
-------------------

The e2e server's temporary homes: a run records its pid and its pid namespace, and a server reaps
the folders of runs that are gone as it starts.
"""

# System Imports
import os
import shutil
import time
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support import e2e_tmp
from support.e2e_tmp import reap, record


def _home(temp: Path, name: str, *, age: float, pid: int | None) -> Path:
    """A run's folder in `temp`, with the age and pid it was left with."""
    folder = temp / name
    folder.mkdir()
    (folder / "file.txt").write_text("x")
    if pid is not None:
        record(folder)
        (folder / "pid").write_text(str(pid))
    old = time.time() - age
    os.utime(folder, (old, old))
    return folder


def test_an_old_folder_goes_a_live_runs_stays_and_a_fresh_one_stays(tmp_path: Path) -> None:
    """(A folder older than a day is a leftover; a live run's and a fresh one are not.)"""
    old = _home(tmp_path, "udl-e2e-old", age=2 * 86_400, pid=None)
    live = _home(tmp_path, "udl-e2e-live", age=0, pid=os.getpid())
    fresh = _home(tmp_path, "udl-e2e-fresh", age=0, pid=None)

    removed = reap(tmp_path)

    assert removed == [old]
    assert not old.exists()
    assert live.exists()
    assert fresh.exists()


def test_an_old_folder_whose_pid_is_live_stays(tmp_path: Path) -> None:
    """(A run up for more than a day has a folder whose mtime is old — nothing is added to it day
    to day — but its pid is alive here, so it is not a leftover: it stays.)"""
    live = _home(tmp_path, "udl-e2e-live-old", age=2 * 86_400, pid=os.getpid())

    removed = reap(tmp_path)

    assert removed == []
    assert live.exists()


def test_a_folder_whose_pid_is_dead_goes(tmp_path: Path) -> None:
    """(A run that was killed never reaches its cleanup: its pid is dead, so its folder goes,
    however fresh it is.)"""
    dead = _home(tmp_path, "udl-e2e-dead", age=0, pid=2**30)

    removed = reap(tmp_path)

    assert removed == [dead]
    assert not dead.exists()


def test_a_folder_from_another_namespace_is_left_alone(tmp_path: Path) -> None:
    """(A pid only means one in the namespace that wrote it: another namespace's live run is not
    this one's to reap.)"""
    other = _home(tmp_path, "udl-e2e-other", age=0, pid=2**30)
    (other / "ns").write_text("pid:[9999999]")

    assert reap(tmp_path) == []
    assert other.exists()


def test_a_symlink_and_a_file_and_a_garbage_pid_never_stop_a_reap(tmp_path: Path) -> None:
    """(Best effort: a symlink to a directory, a plain file of that name, and a folder whose pid
    file is garbage are skipped, not raised — another server may be removing the same one.)"""
    target = tmp_path / "target"
    target.mkdir()
    (tmp_path / "udl-e2e-link").symlink_to(target, target_is_directory=True)
    old = time.time() - 2 * 86_400
    os.utime(target, (old, old))
    (tmp_path / "udl-e2e-file").write_text("x")
    junk = _home(tmp_path, "udl-e2e-junk", age=0, pid=None)
    (junk / "pid").write_text("not a pid")
    kept = _home(tmp_path, "udl-e2e-kept", age=0, pid=os.getpid())

    removed = reap(tmp_path)

    link = tmp_path / "udl-e2e-link"
    assert target.exists()
    assert link.is_symlink()
    assert (tmp_path / "udl-e2e-file").exists()
    assert link not in removed
    assert kept.exists()
    assert junk.exists()


def test_a_removed_folder_counts_as_old(tmp_path: Path) -> None:
    """(`old` on a folder it cannot stat — one already removed: a leftover, not a crash.)"""
    folder = tmp_path / "udl-e2e-gone"
    folder.mkdir()

    assert e2e_tmp.old(folder, now=time.time()) is False
    shutil.rmtree(folder)
    assert e2e_tmp.old(folder, now=time.time()) is True


def test_a_permission_error_means_alive() -> None:
    """(`alive` on a pid this user may not signal: alive, not dead. Root may signal anything, so
    there is nothing to check there.)"""
    if os.geteuid() == 0:
        pytest.skip("root may signal any process")
    assert e2e_tmp.alive(1) is True


def test_record_writes_this_runs_pid_and_namespace(tmp_path: Path) -> None:
    """(What a later server reads to know whether the run is still alive here.)"""
    record(tmp_path)

    assert (tmp_path / "pid").read_text() == str(os.getpid())
    assert (tmp_path / "ns").read_text()

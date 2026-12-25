"""Temporary folders for udl's own gate, check and test jobs (63.9).

Each job gets a `TMPDIR` of its own under the worktree's `.udl/tmp/<job id>`, with a marker file
naming the job. A passing, stopped or cancelled job's folder is removed when it ends; a failed
job's folder stays until the next job of the same task (or at most a day). Only a real folder
whose name and marker both name the job is ever removed: a symlink, a folder without a marker or
another job's folder is left alone.
"""

# System Imports
from __future__ import annotations

import contextlib
import shutil
from collections.abc import Collection
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final
from uuid import UUID

# Local Imports
from udl.errors import NotAllowed
from udl.hosts.shell import HostShell, HostTransport

STATE_FOLDER: Final = ".udl"
TEMP_FOLDER: Final = "tmp"
MARKER: Final = ".job.json"
MAX_AGE: Final = timedelta(days=1)


def _short(job_id: str) -> str:
    """The job's id as its folder is named: the first eight hex digits of the UUID."""
    return UUID(job_id).hex[:8]


def _root(worktree: Path) -> Path:
    return worktree / STATE_FOLDER / TEMP_FOLDER


def folder_for(worktree: str, job_id: UUID) -> str:
    """The path of `job_id`'s temporary folder under `worktree`."""
    return f"{worktree}/{STATE_FOLDER}/{TEMP_FOLDER}/{job_id.hex[:8]}"


def _marker_of(folder: Path) -> dict[str, str] | None:
    """The marker of `folder`, only when it is a real folder whose name and marker agree."""
    if folder.is_symlink() or not folder.is_dir():
        return None
    marker = folder / MARKER
    if marker.is_symlink() or not marker.is_file():
        return None
    try:
        text = marker.read_text()
    except OSError:
        return None
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key] = value
    job = fields.get("job")
    if job is None:
        return None
    try:
        if folder.name != _short(job):
            return None
    except ValueError:
        return None
    return fields


def _created(data: dict[str, str]) -> datetime | None:
    raw = data.get("created_at")
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None


def _marker_text(*, job_id: UUID, project: str, task: str, now: datetime) -> str:
    return f"job={job_id}\nproject={project}\ntask={task}\ncreated_at={now.isoformat()}\n"


def _ensure_excluded(worktree: Path) -> None:
    """List `/.udl/` in the worktree's own `info/exclude`, once, so it is never committed."""
    git = worktree / ".git"
    if git.is_dir():
        common = git
    elif git.is_file():
        text = git.read_text().strip()
        if not text.startswith("gitdir:"):
            return
        gitdir = (worktree / text.partition(":")[2].strip()).resolve()
        commondir = gitdir / "commondir"
        if commondir.is_file():
            common = (gitdir / commondir.read_text().strip()).resolve()
        else:
            common = gitdir
    else:
        return
    exclude = common / "info" / "exclude"
    try:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        lines = exclude.read_text().splitlines() if exclude.exists() else []
        if "/.udl/" not in lines:
            lines.append("/.udl/")
            exclude.write_text("\n".join(lines) + "\n")
    except OSError:
        return


def _create_local(
    *,
    worktree: Path,
    job_id: UUID,
    project: str,
    task: str,
    now: datetime,
    keep_job_ids: set[str],
    same_task_cleanup: bool,
) -> str:
    _ensure_excluded(worktree)
    state = worktree / STATE_FOLDER
    root = _root(worktree)
    if state.is_symlink() or root.is_symlink():
        raise NotAllowed("the worktree's temporary folder is a symbolic link")
    root.mkdir(parents=True, exist_ok=True)
    if same_task_cleanup:
        _clean_local(
            worktree,
            now=now,
            keep_job_ids=keep_job_ids,
            project=project,
            task=task,
            same_task=True,
        )
    folder = root / job_id.hex[:8]
    if folder.is_symlink():
        raise NotAllowed(f"the job's temporary folder {folder} is a symbolic link")
    if folder.exists():
        data = _marker_of(folder)
        if data is None or data.get("job") != str(job_id):
            raise NotAllowed(f"the job's temporary folder {folder} is not udl's own")
        shutil.rmtree(folder)
    folder.mkdir(mode=0o700)
    marker_file = folder / MARKER
    marker_file.write_text(_marker_text(job_id=job_id, project=project, task=task, now=now))
    marker_file.chmod(0o600)
    return str(folder)


def _clean_local(
    worktree: Path,
    *,
    now: datetime,
    keep_job_ids: set[str],
    project: str | None = None,
    task: str | None = None,
    same_task: bool = False,
) -> None:
    root = _root(worktree)
    if root.is_symlink() or not root.is_dir():
        return
    for folder in root.iterdir():
        data = _marker_of(folder)
        if data is None:
            continue
        job = data["job"]
        if job in keep_job_ids:
            continue
        created = _created(data)
        expired = created is not None and now - created > MAX_AGE
        same = (
            same_task
            and project is not None
            and task is not None
            and data.get("project") == project
            and data.get("task") == task
        )
        if expired or same:
            with contextlib.suppress(OSError):
                shutil.rmtree(folder)


async def create(
    shell: HostShell,
    *,
    worktree: str,
    job_id: UUID,
    project: str,
    task: str,
    now: datetime,
    keep_job_ids: Collection[str | UUID] | None = None,
    same_task_cleanup: bool = True,
) -> str | None:
    """Make the job's own temporary folder, remove old ones of the task, and answer its path."""
    if not worktree:
        return None
    keep: set[str] = set() if keep_job_ids is None else {str(one) for one in keep_job_ids}
    if shell.host.transport is HostTransport.LOCAL:
        return _create_local(
            worktree=Path(worktree),
            job_id=job_id,
            project=project,
            task=task,
            now=now,
            keep_job_ids=keep,
            same_task_cleanup=same_task_cleanup,
        )
    return await _create_remote(
        shell,
        worktree=worktree,
        job_id=job_id,
        project=project,
        task=task,
        now=now,
    )


async def _create_remote(
    shell: HostShell,
    *,
    worktree: str,
    job_id: UUID,
    project: str,
    task: str,
    now: datetime,
) -> str:
    folder = folder_for(worktree, job_id)
    marker = _marker_text(job_id=job_id, project=project, task=task, now=now)
    script = (
        'set -e; [ -L "$1/.udl" ] && exit 4; [ -L "$1/.udl/tmp" ] && exit 4; '
        'mkdir -p "$1/.udl/tmp"; [ -L "$2" ] && exit 4; '
        'if [ -e "$2" ]; then exit 5; fi; mkdir "$2"; '
        'umask 077; cat > "$2/.job.json"'
    )
    made = await shell.run(["sh", "-c", script, "sh", worktree, folder], stdin=marker.encode())
    if made.returncode != 0:
        raise NotAllowed(f"could not make the job's temporary folder {folder}")
    return folder


async def remove(shell: HostShell, path: str, job_id: UUID | None = None) -> bool:
    """Remove one job's temporary folder, only when it is udl's own for that job."""
    if not path:
        return False
    if shell.host.transport is HostTransport.LOCAL:
        return _remove_local(Path(path), job_id)
    script = (
        'p="$1"; [ -L "$p" ] && exit 0; [ -d "$p" ] || exit 0; '
        '[ -f "$p/.job.json" ] || exit 0; [ -L "$p/.job.json" ] && exit 0; rm -rf "$p"'
    )
    done = await shell.run(["sh", "-c", script, "sh", path], check=False)
    return done.returncode == 0


def _remove_local(folder: Path, job_id: UUID | None = None) -> bool:
    data = _marker_of(folder)
    if data is None:
        return False
    if job_id is not None and data.get("job") != str(job_id):
        return False
    try:
        shutil.rmtree(folder)
    except OSError:
        return False
    return True


def clean_expired(
    shell: HostShell, *, worktree: str, now: datetime, keep_job_ids: Collection[str | UUID]
) -> None:
    """Remove expired job folders under `worktree` (local only; a best-effort tidy-up)."""
    if not worktree or shell.host.transport is not HostTransport.LOCAL:
        return
    keep = {str(one) for one in keep_job_ids}
    _clean_local(Path(worktree), now=now, keep_job_ids=keep)


def clean_task(
    shell: HostShell,
    *,
    worktree: str,
    now: datetime,
    project: str,
    task: str,
    keep_job_ids: Collection[str | UUID],
) -> None:
    """Remove old job folders of `task` and expired ones (local only; best effort)."""
    if not worktree or shell.host.transport is not HostTransport.LOCAL:
        return
    keep = {str(one) for one in keep_job_ids}
    _clean_local(
        Path(worktree),
        now=now,
        keep_job_ids=keep,
        project=project,
        task=task,
        same_task=True,
    )

"""Temporary folders for udl's own gate, check and test jobs (63.9).

Each job gets a `TMPDIR` of its own under `$XDG_CACHE_HOME/udl/jobs/<job id>` (or
`$HOME/.cache/udl/jobs/<job id>`), with a marker file naming the job. A passing, stopped or
cancelled job's folder is removed when it ends; a failed job's folder stays until the next job of
the same task (or at most a day). Only a real folder whose name and marker both name the job is
ever removed: a symlink, a folder without a marker or another job's folder is left alone.
"""

# System Imports
from __future__ import annotations

import contextlib
import os
from collections.abc import Collection
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final
from uuid import UUID

# Local Imports
from udl.errors import NotAllowed
from udl.hosts.shell import HostShell, HostTransport

CACHE_FOLDER: Final = "udl"
JOBS_FOLDER: Final = "jobs"
MARKER: Final = ".job.json"
MAX_AGE: Final = timedelta(days=1)


def _short(job_id: str) -> str:
    """The job's id as its folder is named: the first eight hex digits of the UUID."""
    return UUID(job_id).hex[:8]


def _local_root() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / CACHE_FOLDER / JOBS_FOLDER


async def _remote_root(shell: HostShell) -> str:
    done = await shell.run(
        ["sh", "-c", 'printf "%s" "${XDG_CACHE_HOME:-$HOME/.cache}/udl/jobs"'],
        check=False,
    )
    if done.returncode != 0 or not done.stdout.strip():
        raise NotAllowed("could not find the job's cache folder on its host")
    return done.stdout.strip()


async def root_for(shell: HostShell) -> str:
    """The one folder per host under which job folders live."""
    if shell.host.transport is HostTransport.LOCAL:
        return str(_local_root())
    return await _remote_root(shell)


async def folder_for(shell: HostShell, job_id: UUID) -> str:
    """The path of `job_id`'s temporary folder on its host."""
    return f"{await root_for(shell)}/{job_id.hex[:8]}"


def _parse_marker(text: str, folder_name: str) -> dict[str, str] | None:
    """The marker fields, only when the folder's name and marker agree."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key] = value
    job = fields.get("job")
    if job is None:
        return None
    try:
        if folder_name != _short(job):
            return None
    except ValueError:
        return None
    return fields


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
    return _parse_marker(text, folder.name)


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


def _keep(data: dict[str, str], keep_job_ids: set[str]) -> bool:
    return data.get("job") in keep_job_ids


def _expired(data: dict[str, str], now: datetime) -> bool:
    created = _created(data)
    return created is not None and now - created > MAX_AGE


def _same_task(
    data: dict[str, str],
    *,
    same_task: bool,
    project: str | None,
    task: str | None,
    known_job_ids: set[str],
) -> bool:
    return (
        same_task
        and data.get("job") in known_job_ids
        and project is not None
        and task is not None
        and data.get("project") == project
        and data.get("task") == task
    )


def _create_local(
    *,
    job_id: UUID,
    project: str,
    task: str,
    now: datetime,
    keep_job_ids: set[str],
    known_job_ids: set[str],
    same_task_cleanup: bool,
) -> str:
    root = _local_root()
    if root.is_symlink():
        raise NotAllowed("the job's cache folder is a symbolic link")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    _clean_local(
        root,
        now=now,
        keep_job_ids=keep_job_ids,
        known_job_ids=known_job_ids,
        project=project,
        task=task,
        same_task=same_task_cleanup,
    )
    folder = root / job_id.hex[:8]
    if folder.is_symlink():
        raise NotAllowed(f"the job's temporary folder {folder} is a symbolic link")
    if folder.exists():
        data = _marker_of(folder)
        if data is None or data.get("job") != str(job_id):
            raise NotAllowed(f"the job's temporary folder {folder} is not udl's own")
        from udl.hosts.container import remove_local_tree

        remove_local_tree(str(folder))
    folder.mkdir(mode=0o700)
    marker_file = folder / MARKER
    marker_file.write_text(_marker_text(job_id=job_id, project=project, task=task, now=now))
    marker_file.chmod(0o600)
    return str(folder)


def _clean_local(
    root: Path,
    *,
    now: datetime,
    keep_job_ids: set[str],
    known_job_ids: set[str],
    project: str | None = None,
    task: str | None = None,
    same_task: bool = False,
) -> None:
    if root.is_symlink() or not root.is_dir():
        return
    for folder in root.iterdir():
        data = _marker_of(folder)
        if data is None or _keep(data, keep_job_ids):
            continue
        if _expired(data, now) or _same_task(
            data,
            same_task=same_task,
            project=project,
            task=task,
            known_job_ids=known_job_ids,
        ):
            with contextlib.suppress(OSError):
                from udl.hosts.container import remove_local_tree

                remove_local_tree(str(folder))


async def _remote_markers(shell: HostShell, root: str) -> list[tuple[str, dict[str, str]]]:
    script = (
        'root=$1; [ -L "$root" ] && exit 0; [ -d "$root" ] || exit 0; '
        'for d in "$root"/*; do [ -L "$d" ] && continue; [ -d "$d" ] || continue; '
        'm="$d/.job.json"; [ -L "$m" ] && continue; [ -f "$m" ] || continue; '
        'printf "%s\\0" "$d"; cat "$m"; printf "\\0"; done'
    )
    done = await shell.run(["sh", "-c", script, "sh", root], check=False)
    if done.returncode != 0:
        return []
    parts = done.stdout.split("\0")
    found: list[tuple[str, dict[str, str]]] = []
    for index in range(0, len(parts) - 1, 2):
        path = parts[index]
        text = parts[index + 1]
        if not path:
            continue
        data = _parse_marker(text, Path(path).name)
        if data is not None:
            found.append((path, data))
    return found


async def _remove_remote_paths(shell: HostShell, paths: list[str]) -> None:
    if not paths:
        return
    script = 'for p in "$@"; do [ -L "$p" ] && continue; rm -rf -- "$p"; done'
    await shell.run(["sh", "-c", script, "sh", *paths], check=False)


async def _clean_remote(
    shell: HostShell,
    *,
    now: datetime,
    keep_job_ids: set[str],
    known_job_ids: set[str],
    project: str | None = None,
    task: str | None = None,
    same_task: bool = False,
    root: str | None = None,
) -> None:
    if root is None:
        try:
            root = await _remote_root(shell)
        except NotAllowed:
            return
    found = await _remote_markers(shell, root)
    chosen = [
        path
        for path, data in found
        if not _keep(data, keep_job_ids)
        and (
            _expired(data, now)
            or _same_task(
                data,
                same_task=same_task,
                project=project,
                task=task,
                known_job_ids=known_job_ids,
            )
        )
    ]
    await _remove_remote_paths(shell, chosen)


async def create(
    shell: HostShell,
    *,
    job_id: UUID,
    project: str,
    task: str,
    now: datetime,
    keep_job_ids: Collection[str | UUID] | None = None,
    known_job_ids: Collection[str | UUID] | None = None,
    same_task_cleanup: bool = True,
) -> str:
    """Make the job's own temporary folder, remove old ones of the task, and answer its path."""
    keep: set[str] = set() if keep_job_ids is None else {str(one) for one in keep_job_ids}
    known: set[str] = set() if known_job_ids is None else {str(one) for one in known_job_ids}
    if shell.host.transport is HostTransport.LOCAL:
        return _create_local(
            job_id=job_id,
            project=project,
            task=task,
            now=now,
            keep_job_ids=keep,
            known_job_ids=known,
            same_task_cleanup=same_task_cleanup,
        )
    return await _create_remote(
        shell,
        job_id=job_id,
        project=project,
        task=task,
        now=now,
        keep_job_ids=keep,
        known_job_ids=known,
        same_task_cleanup=same_task_cleanup,
    )


async def _create_remote(
    shell: HostShell,
    *,
    job_id: UUID,
    project: str,
    task: str,
    now: datetime,
    keep_job_ids: set[str],
    known_job_ids: set[str],
    same_task_cleanup: bool,
) -> str:
    root = await _remote_root(shell)
    await _clean_remote(
        shell,
        now=now,
        keep_job_ids=keep_job_ids,
        known_job_ids=known_job_ids,
        project=project,
        task=task,
        same_task=same_task_cleanup,
        root=root,
    )
    folder = f"{root}/{job_id.hex[:8]}"
    marker = _marker_text(job_id=job_id, project=project, task=task, now=now)
    script = (
        "set -e; umask 077; root=$1; folder=$2; expected=$3; "
        '[ -L "$root" ] && exit 4; mkdir -p "$root"; [ -L "$folder" ] && exit 4; '
        'if [ -e "$folder" ]; then '
        '[ -d "$folder" ] || exit 5; [ -f "$folder/.job.json" ] || exit 5; '
        '[ -L "$folder/.job.json" ] && exit 5; '
        'grep -qx "job=$expected" "$folder/.job.json" || exit 5; rm -rf -- "$folder"; fi; '
        'mkdir "$folder"; cat > "$folder/.job.json"'
    )
    made = await shell.run(
        ["sh", "-c", script, "sh", root, folder, str(job_id)],
        stdin=marker.encode(),
        check=False,
    )
    if made.returncode == 4:
        raise NotAllowed(f"the job's temporary folder {folder} is a symbolic link")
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
        'p="$1"; expected="$2"; [ -L "$p" ] && exit 1; [ -d "$p" ] || exit 1; '
        'm="$p/.job.json"; [ -L "$m" ] && exit 1; [ -f "$m" ] || exit 1; '
        'if [ -n "$expected" ]; then grep -qx "job=$expected" "$m" || exit 1; fi; '
        'rm -rf -- "$p"'
    )
    done = await shell.run(
        ["sh", "-c", script, "sh", path, "" if job_id is None else str(job_id)],
        check=False,
    )
    return done.returncode == 0


def _remove_local(folder: Path, job_id: UUID | None = None) -> bool:
    data = _marker_of(folder)
    if data is None:
        return False
    if job_id is not None and data.get("job") != str(job_id):
        return False
    try:
        from udl.hosts.container import remove_local_tree

        remove_local_tree(str(folder))
    except OSError:
        return False
    return not folder.exists()


async def clean_task(
    shell: HostShell,
    *,
    now: datetime,
    project: str,
    task: str,
    keep_job_ids: Collection[str | UUID],
    known_job_ids: Collection[str | UUID] | None = None,
) -> None:
    """Remove old job folders of `task` and expired ones on the job's host (best effort)."""
    keep: set[str] = {str(one) for one in keep_job_ids}
    known: set[str] = set() if known_job_ids is None else {str(one) for one in known_job_ids}
    if shell.host.transport is HostTransport.LOCAL:
        _clean_local(
            _local_root(),
            now=now,
            keep_job_ids=keep,
            known_job_ids=known,
            project=project,
            task=task,
            same_task=True,
        )
        return
    await _clean_remote(
        shell,
        now=now,
        keep_job_ids=keep,
        known_job_ids=known,
        project=project,
        task=task,
        same_task=True,
    )

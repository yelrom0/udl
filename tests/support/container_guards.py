"""Helpers for the real-Docker container-guard tests (62.5)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from support.git import git
from udl.core.service import UDLService
from udl.hosts.container import udl_id
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import GateState, Guard
from udl.plugins.apps.orch.records import GateJob, GateJobRecords, RepoRecords

IMAGE = "python:3.12-slim"
ENDED = (GateState.PASSED, GateState.FAILED, GateState.STOPPED, GateState.VOID)


def docker(*args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=False,
    )
    return (done.stdout + done.stderr).strip()


def ours(owner: str) -> list[str]:
    return docker(
        "ps", "-a", "--filter", f"label=udl-owner={owner}", "--format", "{{.Names}} {{.Status}}"
    ).splitlines()


_SERVICE_VOLUMES: dict[str, set[str]] = {}


async def _watch_service_volumes(foreign_name: str, owner: str) -> None:
    """Remember the volumes our service containers mount while they run."""
    seen = _SERVICE_VOLUMES.setdefault(foreign_name, set())
    while True:
        names = docker(
            "ps", "-a", "--filter", f"label=udl-owner={owner}", "--format", "{{.Names}}"
        ).splitlines()
        for name in names:
            if not name.strip():
                continue
            mounts = docker("inspect", "--format", "{{json .Mounts}}", name.strip())
            try:
                parsed = json.loads(mounts)
            except ValueError:
                continue
            if isinstance(parsed, list):
                for mount in parsed:
                    if isinstance(mount, dict) and mount.get("Type") == "volume":
                        volume = mount.get("Name")
                        if isinstance(volume, str) and volume:
                            seen.add(volume)
        await asyncio.sleep(0.05)


@pytest.fixture
async def foreign() -> AsyncIterator[str]:
    """Somebody else's container, which must never be touched; and all of ours gone after."""
    name = f"udl-foreign-{uuid4().hex[:8]}"
    docker("run", "-d", "--rm", "--name", name, "--label", "udl-tests", IMAGE, "sleep", "600")
    owner = udl_id()
    _SERVICE_VOLUMES[name] = set()
    watcher = asyncio.create_task(_watch_service_volumes(name, owner))
    try:
        yield name
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher
        docker("rm", "-f", name)
        for one in ours(owner):
            docker("rm", "-f", "-v", one.split()[0])
        for volume in _SERVICE_VOLUMES.pop(name, set()):
            docker("volume", "rm", "-f", volume)
        found = docker("volume", "ls", "-q", "--filter", f"label=udl-owner={owner}")
        for volume in found.split():
            docker("volume", "rm", "-f", volume)
        nets = docker("network", "ls", "-q", "--filter", f"label=udl-owner={owner}")
        for net in nets.split():
            docker("network", "rm", net)


async def in_container(service: UDLService, worktree: Path, script: str, **more: object) -> None:
    """The repo's one guard is `script`, a file of the commit, and runs in a container."""
    (worktree / "guard.sh").write_text(script + "\n")
    git("add", "guard.sh", cwd=worktree)
    git("commit", "-m", "test: the guard", cwd=worktree)
    repos = RepoRecords(AppRecords(service.db))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    guard = Guard.model_validate(
        {
            "command": ["sh", "guard.sh"],
            "title": "gate",
            "on": "push",
            "run_in": "container",
            "image": IMAGE,
            **more,
        }
    )
    await repos.save_repo(repo.model_copy(update={"guards": {"gate": guard}}))
    host = await service.hosts.get("local")
    await service.db.upsert_record(host.model_copy(update={"container_engine": "docker"}))


async def last(service: UDLService, states: tuple[GateState, ...], seconds: float = 60) -> GateJob:
    records = GateJobRecords(AppRecords(service.db))
    found: list[GateJob] = []
    for _ in range(int(seconds / 0.05)):
        found = await records.jobs()
        if found and found[-1].state in states:
            return found[-1]
        await asyncio.sleep(0.05)
    raise AssertionError(f"no job reached {states}: {found}")


async def clean(foreign_name: str, *jobs: GateJob) -> None:
    """Nothing of the jobs is left, and somebody else's container still runs."""
    del jobs
    for _ in range(200):
        if not ours(udl_id()):
            break
        await asyncio.sleep(0.05)
    assert ours(udl_id()) == []
    left: list[str] = []
    for _ in range(100):
        left = [str(p) for p in Path(os.environ["XDG_CACHE_HOME"]).glob("udl/jobs/*/copy*")]  # noqa: ASYNC240
        if not left:
            break
        await asyncio.sleep(0.05)
    assert left == []
    nets = docker("network", "ls", "-q", "--filter", f"label=udl-owner={udl_id()}").split()
    for net in nets:
        docker("network", "rm", net)
    assert docker("network", "ls", "-q", "--filter", f"label=udl-owner={udl_id()}") == ""
    nets = docker("network", "ls", "-q", "--filter", f"label=udl-owner={udl_id()}")
    assert nets == ""
    recorded = _SERVICE_VOLUMES.get(foreign_name, set())
    left_volumes = [one for one in recorded if docker("volume", "ls", "-q", one).strip() == one]
    assert left_volumes == []
    assert docker("inspect", "--format", "{{.State.Running}}", foreign_name) == "true"


def wrapper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    waits_on: str,
    missing: bool,
    seconds: int = 120,
) -> Path:
    """A `docker` first in PATH that marks and waits when its words hold `waits_on`."""
    real = shutil.which("docker")
    assert real is not None
    folder = tmp_path / "bin"
    folder.mkdir()
    mark = tmp_path / "reached"
    wait_cmd = "exec sleep 120" if seconds > 9 else f"sleep {seconds}"
    script = "#!/bin/sh\n"
    if missing:
        script += 'case "$*" in "image inspect"*) exit 1;; esac\n'
    script += f'case "$*" in {waits_on}) echo $$ > {mark}; {wait_cmd};; esac\nexec {real} "$@"\n'
    (folder / "docker").write_text(script)
    (folder / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
    return mark

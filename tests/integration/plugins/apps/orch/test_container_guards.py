"""Container guards through the real GateJobs and real Docker (62.5)."""

# ruff: noqa: ASYNC110, ASYNC240, I001, PT018

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from support.container_guards import (
    ENDED,
    IMAGE,
    clean,
    docker,
    foreign,
    in_container,
    last,
    ours,
    wrapper,
)
from support.git import git
from test_gate_jobs import _gates, as_agent, home, service, serving, worktree  # pyright: ignore[reportPrivateUsage]
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hosts.container import udl_id, remember_container_host
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import GateState
from udl.plugins.apps.orch.records import RepoRecords, TaskRecords
from udl.plugins.apps.orch.models import GateRun
from udl.plugins.apps.orch.workspace import run_gate
from udl.plugins.requirements import Requirement

__all__ = ["as_agent", "foreign", "home", "service", "serving", "worktree"]

pytestmark = pytest.mark.skipif(
    not Requirement.binary("docker").met(), reason="docker is not installed"
)


async def test_a_passes(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(
        service, worktree, "cat work.txt; id -u; touch /cache/x made-here && echo wrote; env | sort"
    )
    await service.call("orch_run_checks", {"key": "F-1.1"})
    job = await last(service, ENDED)
    assert job.state is GateState.PASSED
    assert not (worktree / "made-here").exists()
    await clean(foreign, job)


async def test_b_fails_with_its_output(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(service, worktree, "echo what went wrong; exit 3")
    with contextlib.suppress(NotAllowed):
        await service.call("orch_run_checks", {"key": "F-1.1"})
    job = await last(service, ENDED)
    assert job.state is GateState.FAILED
    assert "what went wrong" in job.output + "".join(g.output for g in job.guards)
    await clean(foreign, job)


async def test_c_the_memory_cap(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(
        service,
        worktree,
        "python -c 'x = bytearray(300 * 1024 * 1024); print(len(x))'",
        memory=64 * 1024**2,
    )
    with contextlib.suppress(NotAllowed):
        await service.call("orch_run_checks", {"key": "F-1.1"})
    job = await last(service, ENDED)
    assert job.state is not GateState.PASSED
    said = f"{job.why} {job.output} " + " ".join(f"{g.why} {g.output}" for g in job.guards)
    assert "memory cap" in said
    await clean(foreign, job)


async def test_d_stopped_while_it_runs(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(service, worktree, "echo started; sleep 300")
    asked = asyncio.ensure_future(service.call("orch_run_checks", {"key": "F-1.1", "wait": False}))
    for _ in range(600):
        if any("udl-guard-" in one and "Up" in one for one in ours(udl_id())):
            break
        await asyncio.sleep(0.05)
    running = await last(service, (GateState.RUNNING,))
    await service.call("orch_stop_gate", {"job": str(running.id), "reason": "enough"})
    job = await last(service, ENDED)
    with contextlib.suppress(Exception):
        await asked
    assert job.state is GateState.STOPPED
    await clean(foreign, job)


async def test_g_the_agent_goes_on_meanwhile(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(service, worktree, "sleep 3; cat work.txt")
    asked = asyncio.ensure_future(service.call("orch_run_checks", {"key": "F-1.1", "wait": False}))
    for _ in range(600):
        if any("udl-guard-" in one and "Up" in one for one in ours(udl_id())):
            break
        await asyncio.sleep(0.05)
    (worktree / "work.txt").unlink()
    git("commit", "-am", "chore: gone", cwd=worktree)
    job = await last(service, ENDED)
    with contextlib.suppress(Exception):
        await asked
    assert job.state is GateState.PASSED
    await clean(foreign, job)


@pytest.mark.parametrize(
    ("waits_on", "missing"),
    [
        ("pull*", True),
        ("*attach*udl-cache-fill*", False),
        ("*attach*udl-cache-prep*", False),
        ("create*udl-guard-*", False),
    ],
)
async def test_e_stopped_at_each_moment(
    service: UDLService,
    worktree: Path,
    as_agent: None,
    serving: None,
    foreign: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    waits_on: str,
    missing: bool,
) -> None:
    slow = 3 if waits_on.startswith("create") else 120
    mark = wrapper(tmp_path, monkeypatch, waits_on, missing, slow)
    await in_container(service, worktree, "echo ran")
    asked = asyncio.ensure_future(service.call("orch_run_checks", {"key": "F-1.1", "wait": False}))
    for _ in range(400):
        if mark.exists():
            break
        await asyncio.sleep(0.05)
    assert mark.exists(), "never reached"
    running = await last(service, (GateState.RUNNING,))
    before = time.monotonic()
    await service.call("orch_stop_gate", {"job": str(running.id), "reason": "enough"})
    job = await last(service, ENDED, 150)
    with contextlib.suppress(Exception):
        await asked
    pid = int(mark.read_text())
    while time.monotonic() - before < 15 and (Path(f"/proc/{pid}").exists() or ours(udl_id())):
        await asyncio.sleep(0.1)
    settled = time.monotonic() - before
    await clean(foreign, job)
    assert job.state is GateState.STOPPED
    assert settled < 15
    assert not Path(f"/proc/{pid}").exists(), "the engine's client still runs"


async def test_h_left_by_a_udl_that_was_ended_hard(
    service: UDLService, worktree: Path, as_agent: None, foreign: str
) -> None:
    await in_container(service, worktree, "true")
    remember_container_host("local")
    owner = udl_id()
    docker(
        "run",
        "-d",
        "--name",
        f"udl-guard-left-{owner[:6]}",
        "--label",
        f"udl-owner={owner}",
        "--label",
        f"udl-guard={uuid4()}",
        IMAGE,
        "sleep",
        "600",
    )
    other = docker(
        "run",
        "-d",
        "--label",
        "udl-tests",
        "--label",
        "udl-owner=another",
        "--label",
        f"udl-guard={uuid4()}",
        IMAGE,
        "sleep",
        "600",
    )
    try:
        assert len(ours(owner)) == 1
        await _gates(service)._remove_stale_containers()  # pyright: ignore[reportPrivateUsage]
        await clean(foreign)
        assert docker("inspect", "--format", "{{.State.Running}}", other) == "true"
    finally:
        docker("rm", "-f", other)


async def test_f_two_tasks_at_once(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(service, worktree, "ls -ld /cache; touch /cache/mine; sleep 1; cat work.txt")
    records = AppRecords(service.db)
    first = await TaskRecords(records).task("udl", "F-1.1")
    repo = await RepoRecords(records).repo("udl", "udl")
    assert first is not None and repo is not None
    sha = git("rev-parse", "HEAD", cwd=worktree).strip()
    host = await service.hosts.get("local")
    shell = await service.hosts.shell("local")
    results = await asyncio.gather(
        *(
            run_gate(
                first.model_copy(update={"key": key}),
                repo=repo,
                host=host,
                shell=shell,
                service=service,
                within=timedelta(minutes=2),
                sha=sha,
                slots=4,
                run_in="container",
                image=IMAGE,
                argv=["sh", "guard.sh"],
            )
            for key in ("F-1.1", "F-1.2", "F-1.1", "F-1.3")
        ),
        return_exceptions=True,
    )
    assert all(getattr(one, "exit_code", 1) == 0 for one in results)
    assert all("cache not ready" not in getattr(one, "output", "") for one in results)
    await clean(foreign)


async def test_two_container_guards_of_one_step_each_have_their_own_copy(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str, tmp_path: Path
) -> None:
    await in_container(service, worktree, "true")
    (worktree / "short.sh").write_text("sleep 1; cat work.txt >/dev/null; echo short\n")
    (worktree / "long.sh").write_text("sleep 4; cat work.txt >/dev/null; echo long\n")
    git("add", "short.sh", "long.sh", cwd=worktree)
    git("commit", "-m", "test: two guards", cwd=worktree)
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "F-1.1")
    repo = await RepoRecords(records).repo("udl", "udl")
    assert task is not None and repo is not None
    sha = git("rev-parse", "HEAD", cwd=worktree).strip()
    host = await service.hosts.get("local")
    shell = await service.hosts.shell("local")
    shared = str(tmp_path / "job")
    Path(shared).mkdir()
    results = await asyncio.gather(
        *(
            run_gate(
                task,
                repo=repo,
                host=host,
                shell=shell,
                service=service,
                within=timedelta(minutes=2),
                sha=sha,
                slots=4,
                run_in="container",
                image=IMAGE,
                argv=["sh", script],
                tmp_dir=shared,
            )
            for script in ("short.sh", "long.sh")
        ),
        return_exceptions=True,
    )
    for one in results:
        assert isinstance(one, GateRun), one
        assert one.exit_code == 0, one
    assert [one.output.strip() for one in results if isinstance(one, GateRun)] == [
        "short",
        "long",
    ]
    assert not list(Path(shared).glob("copy*"))
    for one in ours(udl_id()):
        docker("rm", "-f", one.split()[0])
    assert docker("inspect", "--format", "{{.State.Running}}", foreign) == "true"

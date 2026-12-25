# ruff: noqa: ASYNC240, ASYNC110
"""Guard helper services with real Docker (62.6)."""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from test_container_guards import as_agent, home, service, serving, worktree

from support.container_guards import (
    ENDED,
    IMAGE,
    clean,
    foreign,
    in_container,
    last,
    wrapper,
)
from support.servers import MONGODB, POSTGRES
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import GateRun, GateState, Service
from udl.plugins.apps.orch.records import RepoRecords, TaskRecords
from udl.plugins.apps.orch.workspace import run_gate
from udl.plugins.requirements import Requirement

__all__ = ["as_agent", "foreign", "home", "service", "serving", "worktree"]

pytestmark = pytest.mark.skipif(
    not Requirement.binary("docker").met(), reason="docker is not installed"
)

POSTGRES_SERVICE: dict[str, object] = {
    "image": POSTGRES.image,
    "env": {"POSTGRES_HOST_AUTH_METHOD": "trust"},
    "port": 5432,
    "ready": ["pg_isready", "-h", "127.0.0.1"],
    "memory": 512 * 1024 * 1024,
}
MONGO_SERVICE: dict[str, object] = {
    "image": MONGODB.image,
    "env": {},
    "port": 27017,
    "ready": ["mongosh", "--quiet", "--eval", "1"],
    "memory": 1024 * 1024 * 1024,
}
CONNECT_BOTH = """python - <<'EOF'
import os, socket
for name in ("POSTGRES", "MONGO"):
    host = os.environ[f"UDL_SERVICE_{name}_HOST"]
    port = int(os.environ[f"UDL_SERVICE_{name}_PORT"])
    socket.create_connection((host, port), 5).close()
print("connected both")
EOF
"""


async def test_a_guard_reaches_both_services(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    await in_container(
        service,
        worktree,
        CONNECT_BOTH,
        services={"postgres": POSTGRES_SERVICE, "mongo": MONGO_SERVICE},
    )
    await service.call("orch_run_checks", {"key": "F-1.1"})
    job = await last(service, ENDED)
    assert job.state is GateState.PASSED, job.output
    assert "connected both" in job.output
    await clean(foreign, job)


async def test_b_network_none_services_answer_and_internet_does_not(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    script = (
        CONNECT_BOTH
        + """python - <<'EOF'
import socket
try:
    socket.create_connection(("1.1.1.1", 80), 2).close()
    print("internet!")
except OSError:
    print("no internet")
EOF
"""
    )
    await in_container(
        service,
        worktree,
        script,
        network="none",
        services={"postgres": POSTGRES_SERVICE},
    )
    await service.call("orch_run_checks", {"key": "F-1.1"})
    job = await last(service, ENDED)
    assert job.state is GateState.PASSED, job.output
    assert "no internet" in job.output
    await clean(foreign, job)


async def test_c_two_service_guards_at_once(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str, tmp_path: Path
) -> None:
    await in_container(service, worktree, "true")
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "F-1.1")
    repo = await RepoRecords(records).repo("udl", "udl")
    assert task is not None
    assert repo is not None
    from support.git import git

    sha = git("rev-parse", "HEAD", cwd=worktree).strip()
    host = await service.hosts.get("local")
    shell = await service.hosts.shell("local")
    shared = str(tmp_path / "job")
    Path(shared).mkdir()
    (worktree / "connect.sh").write_text(CONNECT_BOTH)
    git("add", "connect.sh", cwd=worktree)
    git("commit", "-m", "test: connect", cwd=worktree)
    sha = git("rev-parse", "HEAD", cwd=worktree).strip()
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
                argv=["sh", "connect.sh"],
                tmp_dir=shared,
                services={
                    "postgres": Service.model_validate(POSTGRES_SERVICE),
                    "mongo": Service.model_validate(MONGO_SERVICE),
                },
            )
            for _ in range(2)
        ),
        return_exceptions=True,
    )
    for one in results:
        assert isinstance(one, GateRun), one
        assert one.exit_code == 0, one
    for one in results:
        assert isinstance(one, GateRun)
        assert "connected both" in one.output
    await clean(foreign)


async def test_d_a_service_that_ends_at_once_says_so(
    service: UDLService, worktree: Path, as_agent: None, serving: None, foreign: str
) -> None:
    bad: dict[str, object] = {**POSTGRES_SERVICE, "env": {}}
    await in_container(service, worktree, "true", services={"postgres": bad})
    began = time.monotonic()
    with contextlib.suppress(NotAllowed):
        await service.call("orch_run_checks", {"key": "F-1.1"})
    job = await last(service, ENDED)
    elapsed = time.monotonic() - began
    assert job.state is GateState.FAILED
    text = job.output + "".join(one.output + (one.why or "") for one in job.guards)
    assert any(
        word in text for word in ("Database is uninitialized", "POSTGRES_PASSWORD", "password")
    )
    assert elapsed < 30
    await clean(foreign, job)


@pytest.mark.parametrize("waits_on", ["network*create*", "start*udl-svc-*", "exec*udl-svc-*"])
async def test_e_stopped_at_each_service_moment(
    service: UDLService,
    worktree: Path,
    as_agent: None,
    serving: None,
    foreign: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    waits_on: str,
) -> None:
    mark = wrapper(tmp_path, monkeypatch, waits_on, False, 120)
    await in_container(service, worktree, "echo ran", services={"postgres": POSTGRES_SERVICE})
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
    from support.container_guards import ours
    from udl.hosts.container import udl_id

    while time.monotonic() - before < 15 and (Path(f"/proc/{pid}").exists() or ours(udl_id())):
        await asyncio.sleep(0.1)
    settled = time.monotonic() - before
    await clean(foreign, job)
    assert job.state is GateState.STOPPED
    assert settled < 15
    assert not Path(f"/proc/{pid}").exists()

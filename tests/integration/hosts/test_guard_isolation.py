"""What a guard cannot reach inside its container (62.5): real Docker, skipped without it."""

from __future__ import annotations

import asyncio
import os
import subprocess
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from udl.config import data_dir
from udl.hosts.container import ContainerShell, host_user, make_copy
from udl.hosts.shell import Host, LocalShell
from udl.plugins.requirements import Requirement

pytestmark = pytest.mark.skipif(
    not Requirement.binary("docker").met(), reason="docker is not installed"
)


def _docker_ok() -> bool:
    done = subprocess.run(
        ["docker", "info"],  # noqa: S607
        capture_output=True,
        check=False,
    )
    return done.returncode == 0


@pytest.fixture
async def docker_ok() -> None:
    if not _docker_ok():
        pytest.skip("docker daemon is not reachable")


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )
    return done.stdout.strip()


async def _shell(tmp_path: Path, copy: Path, job: str) -> ContainerShell:
    base = LocalShell(Host.local(str(tmp_path)))
    return ContainerShell(
        base,
        engine="docker",
        engine_name="docker",
        image="python:3.12-slim",
        job_id=job,
        copy=str(copy),
        env={},
        user=await host_user(base),
        labels=["udl-tests"],
        network="none",
    )


@pytest.mark.parametrize(
    "probe",
    [
        "home",
        "udl",
        "other-task",
        "socket",
        "proc",
        "sys",
        "devices",
        "processes",
        "outside",
        "rights",
        "network",
    ],
)
async def test_what_must_fail_inside(docker_ok: None, tmp_path: Path, probe: str) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (other / "secret.txt").write_text("another task\n")
    import base64

    host_pid1 = base64.b64encode(
        await asyncio.to_thread(Path("/proc/1/cmdline").read_bytes)
    ).decode()
    commands = {
        "home": f"test -e {Path.home()}/.ssh/id_rsa",
        "udl": f"test -e {data_dir()}",
        "other-task": f"test -e {other}/secret.txt",
        "socket": "test -e /var/run/docker.sock",
        "proc": (
            'python -c "import base64,pathlib,sys; '
            "assert pathlib.Path('/proc/1/cmdline').read_bytes() == "
            f"base64.b64decode('{host_pid1}')\""
        ),
        "sys": "touch /sys/udl-escape",
        "devices": "test -e /dev/sda",
        "processes": f"test -d /proc/{os.getpid()}",
        "outside": "touch /etc/udl-escape",
        "rights": "python -c 'import os; os.setuid(0)'",
        "network": "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 1)\"",
    }
    shell = await _shell(tmp_path, copy, uuid4().hex)
    done = await shell.run(["sh", "-c", commands[probe]], cwd=str(copy), check=False)
    assert done.returncode != 0


async def test_a_process_cannot_stay_alive_after_the_container_ends(
    docker_ok: None, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    job = uuid4().hex
    shell = await _shell(tmp_path, copy, job)
    done = await shell.run(
        ["sh", "-c", "setsid sleep 30 >/dev/null 2>&1 & echo started"],
        cwd=str(copy),
    )
    assert done.returncode == 0
    listed = await LocalShell(Host.local(str(tmp_path))).run(
        ["docker", "ps", "-aq", "--filter", f"label=udl-guard={job}"], check=False
    )
    assert listed.stdout.strip() == ""


async def test_the_guard_sees_the_jobs_old_commit_while_the_agent_commits(
    docker_ok: None, tmp_path: Path
) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "main")
    (source / "value.txt").write_text("old\n")
    _git(source, "add", ".")
    _git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "old")
    old_sha = _git(source, "rev-parse", "HEAD")
    copy = tmp_path / "copy"
    base = LocalShell(Host.local(str(tmp_path)))
    await make_copy(base, source=str(source), sha=old_sha, dest=str(copy))
    shell = await _shell(tmp_path, copy, uuid4().hex)
    run = asyncio.create_task(
        shell.run(
            ["sh", "-c", "sleep 1; cat value.txt"], cwd=str(copy), within=timedelta(seconds=30)
        )
    )
    _git(
        source,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "--allow-empty",
        "-q",
        "-m",
        "new",
    )
    (source / "value.txt").write_text("new\n")
    _git(source, "add", ".")
    _git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "newer")
    done = await run
    assert done.returncode == 0
    assert done.stdout.strip() == "old"

"""ContainerShell against real Docker (62.5): skipped when Docker is not there."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest

from udl.hosts.container import ContainerShell, host_user
from udl.hosts.shell import Host, LocalShell
from udl.plugins.requirements import Requirement

pytestmark = pytest.mark.skipif(
    not Requirement.binary("docker").met(), reason="docker is not installed"
)


async def _docker() -> bool:
    shell = LocalShell(Host.local(str(Path.cwd())))
    done = await shell.run(["docker", "info"], check=False)
    return done.returncode == 0


@pytest.fixture
async def docker_ok() -> None:
    if not await _docker():
        pytest.skip("docker daemon is not reachable")


def _shell(
    base: LocalShell,
    copy: Path,
    job_id: str,
    *,
    user: str | None = None,
    network: Literal["open", "none"] = "open",
) -> ContainerShell:
    return ContainerShell(
        base,
        engine="docker",
        engine_name="docker",
        image="python:3.12-slim",
        job_id=job_id,
        copy=str(copy),
        env={},
        labels=["udl-tests"],
        user=user,
        network=network,
    )


async def test_docker_runs_a_command_in_the_clean_copy_with_its_own_env(
    docker_ok: None, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "file.txt").write_text("hello\n")
    base = LocalShell(Host.local(str(tmp_path)))
    job = uuid4().hex
    shell = _shell(base, copy, job, user=await host_user(base))
    done = await shell.run(
        ["sh", "-c", "cat file.txt; echo $CI; echo $FOO"],
        cwd=str(copy),
        env={"FOO": "bar"},
    )
    assert done.returncode == 0
    assert "hello" in done.stdout
    assert "1" in done.stdout
    assert "bar" in done.stdout


async def test_docker_container_is_read_only_and_has_no_network_with_none(
    docker_ok: None, tmp_path: Path
) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    base = LocalShell(Host.local(str(tmp_path)))
    job = uuid4().hex
    shell = _shell(base, copy, job, user=await host_user(base), network="none")
    write = await shell.run(["sh", "-c", "echo x > /outside"], cwd=str(copy), check=False)
    assert write.returncode != 0
    net = await shell.run(
        ["sh", "-c", "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), 1)\""],
        cwd=str(copy),
        check=False,
    )
    assert net.returncode != 0


async def test_docker_timeout_ends_the_container(docker_ok: None, tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    base = LocalShell(Host.local(str(tmp_path)))
    job = uuid4().hex
    shell = _shell(base, copy, job, user=await host_user(base))
    with pytest.raises(TimeoutError):
        await shell.run(["sh", "-c", "sleep 30"], cwd=str(copy), within=timedelta(seconds=0.5))
    listed = await base.run(
        ["docker", "ps", "-aq", "--filter", f"name=udl-guard-{job}"], check=False
    )
    assert listed.stdout.strip() == ""

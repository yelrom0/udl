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


async def test_cache_volume_is_a_volume_owned_by_the_guard_and_a_task_gets_a_copy(
    docker_ok: None, tmp_path: Path
) -> None:
    from udl.hosts.container import cache_mounts, cache_volume

    base = LocalShell(Host.local(str(tmp_path)))
    user = await host_user(base)
    project = f"p{uuid4().hex[:8]}"
    repo_name = f"r{uuid4().hex[:8]}"
    task = f"T-{uuid4().hex[:8]}"
    repo_volume = cache_volume("repo", project, repo_name)
    task_volume = cache_volume("task", project, task)
    job = uuid4().hex
    job2 = uuid4().hex
    try:
        mounts = await cache_mounts(
            base,
            engine="docker",
            image="python:3.12-slim",
            project=project,
            repo_name=repo_name,
            task=task,
            branch="main",
            base_branch="main",
            owner=user,
            labels=["udl-tests"],
            job_id=job,
        )
        assert mounts[0].kind == "volume"
        copy = tmp_path / "copy"
        copy.mkdir()
        shell = ContainerShell(
            base,
            engine="docker",
            engine_name="docker",
            image="python:3.12-slim",
            job_id=job,
            copy=str(copy),
            mounts=mounts,
            env={},
            labels=["udl-tests"],
            user=user,
            network="none",
        )
        wrote = await shell.run(
            ["sh", "-c", "echo base > /cache/file.txt && cat /cache/file.txt"], cwd=str(copy)
        )
        assert wrote.returncode == 0
        assert "base" in wrote.stdout
        task_mounts = await cache_mounts(
            base,
            engine="docker",
            image="python:3.12-slim",
            project=project,
            repo_name=repo_name,
            task=task,
            branch="feat",
            base_branch="main",
            owner=user,
            labels=["udl-tests"],
            job_id=job2,
        )
        shell2 = ContainerShell(
            base,
            engine="docker",
            engine_name="docker",
            image="python:3.12-slim",
            job_id=job2,
            copy=str(copy),
            mounts=task_mounts,
            env={},
            labels=["udl-tests"],
            user=user,
            network="none",
        )
        seen = await shell2.run(
            ["sh", "-c", "cat /cache/file.txt; echo task > /cache/file.txt"], cwd=str(copy)
        )
        assert "base" in seen.stdout
        again = await shell.run(["sh", "-c", "cat /cache/file.txt"], cwd=str(copy))
        assert "base" in again.stdout
        assert "task" not in again.stdout
        for made in (job, job2):
            listed = await base.run(
                [
                    "docker",
                    "ps",
                    "-a",
                    "--filter",
                    f"label=udl-guard={made}",
                    "--format",
                    "{{.ID}}",
                ],
                check=False,
            )
            assert listed.stdout.strip() == ""
    finally:
        for volume in (repo_volume, task_volume):
            await base.run(["docker", "volume", "rm", "-f", volume], check=False)

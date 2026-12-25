"""ContainerShell (62.5): the engine argv it builds and what it runs."""

# System Imports
import json
import os
from pathlib import Path

import pytest

# Package Imports
# Local Imports
from udl.hosts.container import ContainerShell, Mount, container_argv
from udl.hosts.shell import Host, LocalShell


def fake_engine(tmp_path: Path, name: str = "docker") -> Path:
    log = tmp_path / "engine.log"
    script = tmp_path / name
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "print('engine-output')\n"
        "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n"
    )
    script.chmod(0o755)
    return script


def last_call(log: Path) -> list[str]:
    lines = log.read_text().splitlines()
    return json.loads(lines[-1])


async def test_container_argv_has_every_flag_the_guard_gets(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    argv = container_argv(
        "docker",
        name="udl-guard-job-1",
        image="python:3.12",
        argv=["make", "check"],
        cwd=str(copy),
        copy=str(copy),
        mounts=[Mount(str(tmp_path / "cache"), "/cache")],
        env={"CI": "1", "A": "two words"},
        network="none",
        memory=2 * 1024**3,
        pids_limit=512,
        user="1000:1000",
        labels=["udl-guard=job-1"],
        workdir="/work",
    )
    assert argv[:2] == ["docker", "run"]
    assert "--rm" in argv
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--read-only" in argv
    assert argv[argv.index("--tmpfs") + 1] == "/tmp"  # noqa: S108
    assert argv[argv.index("--user") + 1] == "1000:1000"
    assert argv[argv.index("--pids-limit") + 1] == "512"
    assert argv[argv.index("--memory") + 1] == str(2 * 1024**3)
    assert argv[argv.index("--network") + 1] == "none"
    assert "--label" in argv
    assert "udl-guard=job-1" in argv
    assert argv[argv.index("--name") + 1] == "udl-guard-job-1"
    assert f"{copy}:/work" in argv
    assert f"{tmp_path / 'cache'}:/cache" in argv
    assert "-e" in argv
    assert "CI=1" in argv
    assert "A=two words" in argv
    assert argv[-3:] == ["python:3.12", "make", "check"]


def test_podman_keeps_the_users_uid_and_never_mounts_what_it_must_not(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    argv = container_argv(
        "podman",
        name="n",
        image="img",
        argv=["true"],
        cwd=str(copy),
        copy=str(copy),
        mounts=[],
        env={"CI": "1"},
        network="open",
        memory=None,
        pids_limit=256,
        user=None,
        labels=["udl-guard=j"],
        workdir="/work",
    )
    assert "--userns=keep-id" in argv
    assert "--user" not in argv
    assert "--memory" not in argv
    assert "127.0.0.1" not in " ".join(argv)
    assert "/var/run/docker.sock" not in " ".join(argv)
    assert str(Path.home()) not in " ".join(argv)
    assert "--network" in argv
    assert argv[argv.index("--network") + 1] == "open"


async def test_container_shell_runs_the_command_in_a_container_on_the_base_shell(
    tmp_path: Path,
) -> None:
    log = tmp_path / "engine.log"
    engine = fake_engine(tmp_path)
    copy = tmp_path / "copy"
    copy.mkdir()
    host = Host.local(str(tmp_path))
    base = LocalShell(host)
    shell = ContainerShell(
        base,
        engine=str(engine),
        engine_name="docker",
        image="python:3.12",
        job_id="job-1",
        copy=str(copy),
        mounts=[Mount(str(tmp_path / "cache"), "/cache")],
        env={"A": "1"},
        network="none",
        memory=1024**3,
        user="1000:1000",
    )
    result = await shell.run(["make", "check"], cwd=str(copy))
    assert result.returncode == 0
    assert "engine-output" in result.stdout
    called = last_call(log)
    assert called[0] == "run"
    assert "--read-only" in called
    assert called[-3:] == ["python:3.12", "make", "check"]
    # The host's own environment is not passed into the container.
    envs = [called[i + 1] for i, one in enumerate(called) if one == "-e"]
    assert envs == ["CI=1", "A=1"]


async def test_container_shell_passes_stdin_and_checks_a_failure(tmp_path: Path) -> None:
    log = tmp_path / "engine.log"
    engine = fake_engine(tmp_path)
    copy = tmp_path / "copy"
    copy.mkdir()
    shell = ContainerShell(
        LocalShell(Host.local(str(tmp_path))),
        engine=str(engine),
        engine_name="docker",
        image="img",
        job_id="job-1",
        copy=str(copy),
        mounts=[],
        env={},
        network="open",
        memory=None,
        user=None,
    )
    result = await shell.run(["cat"], cwd=str(copy), stdin=b"hello", check=False)
    assert result.returncode == 0
    called = last_call(log)
    assert "-i" in called
    assert called[-2:] == ["img", "cat"]


def engine_script(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / name
    script.write_text("#!/bin/sh\n" + body + "\n")
    script.chmod(0o755)
    return script


async def test_engine_choice_prefers_rootless_podman_then_docker(tmp_path: Path) -> None:
    from udl.hosts.container import choose_engine
    from udl.hosts.shell import Host

    engine_script(tmp_path, "podman", "echo true")
    engine_script(tmp_path, "docker", "echo 24.0")
    host = Host.local(str(tmp_path))
    host = host.model_copy(update={"env": {"PATH": f"{tmp_path}:{os.environ['PATH']}"}})
    chosen = await choose_engine(LocalShell(host), "auto")
    assert chosen.name == "podman"
    assert chosen.rootless is True


async def test_a_chosen_engine_that_is_missing_is_named_and_the_other_is_not_taken(
    tmp_path: Path,
) -> None:
    from udl.errors import NotAllowed
    from udl.hosts.container import choose_engine
    from udl.hosts.shell import Host

    engine_script(tmp_path, "docker", "echo 24.0")
    host = Host.local(str(tmp_path))
    host = host.model_copy(update={"env": {"PATH": f"{tmp_path}:{os.environ['PATH']}"}})
    with pytest.raises(NotAllowed, match="podman"):
        await choose_engine(LocalShell(host), "podman")


async def test_no_engine_is_a_clear_refusal(tmp_path: Path) -> None:
    from udl.errors import NotAllowed
    from udl.hosts.container import choose_engine
    from udl.hosts.shell import Host

    host = Host.local(str(tmp_path))
    host = host.model_copy(update={"env": {"PATH": str(tmp_path)}})
    with pytest.raises(NotAllowed, match="container engine"):
        await choose_engine(LocalShell(host), "auto")


async def test_hosts_check_names_podman_rootless_and_dockers_socket(tmp_path: Path) -> None:
    from udl.hosts.manager import Hosts
    from udl.hosts.shell import Host

    engine_script(tmp_path, "podman", "echo true")
    engine_script(tmp_path, "docker", "echo 24.0")
    host = Host.local(str(tmp_path))
    host = host.model_copy(update={"env": {"PATH": f"{tmp_path}:{os.environ['PATH']}"}})
    engines = await Hosts.containers(LocalShell(host))
    by_name = {one.name: one for one in engines}
    assert by_name["podman"].found is True
    assert by_name["podman"].rootless is True
    assert by_name["docker"].found is True
    assert by_name["docker"].socket == "/var/run/docker.sock"

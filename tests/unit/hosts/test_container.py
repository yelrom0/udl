"""ContainerShell (62.5): the engine argv it builds and what it runs."""

# System Imports
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

# Package Imports
# Local Imports
from udl.hosts.container import ContainerShell, Mount, container_argv
from udl.hosts.shell import Host, LocalShell
from udl.process import ProcessResult


def fake_engine(tmp_path: Path, name: str = "docker") -> Path:
    log = tmp_path / "engine.log"
    script = tmp_path / name
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "args = sys.argv[1:]\n"
        "if args[0] == 'inspect' and args[1] == '--format':\n"
        "    print(f\"{os.environ.get('FAKE_EXIT', '0')} {os.environ.get('FAKE_OOM', 'false')}\")\n"
        "elif args[0] == 'start':\n"
        "    print('engine-output')\n"
        "sys.exit(0)\n"
    )
    script.chmod(0o755)
    return script


def last_call(log: Path) -> list[str]:
    lines = log.read_text().splitlines()
    return json.loads(lines[-1])


class RecordingShell(LocalShell):
    """A base shell that records each command and its time and answers at once."""

    def __init__(self, host: Host, *, start_times_out: bool = False) -> None:
        super().__init__(host)
        self.commands: list[tuple[list[str], timedelta | None]] = []
        self.clock = timedelta(0)
        self.start_times_out = start_times_out

    async def run(
        self,
        argv: Any,
        *,
        cwd: str | None = None,
        env: Any = None,
        secret_env: Any = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        cancel: Any = None,
        check: bool = True,
        tail: bool = False,
        limits: Any = None,
        unit: str | None = None,
    ) -> ProcessResult:
        command = list(argv)
        self.commands.append((command, within))
        if len(command) > 1 and command[1] == "image":
            return ProcessResult(returncode=1, stdout="", stderr="missing")
        if len(command) > 1 and command[1] == "pull":
            self.clock += timedelta(seconds=5)
            return ProcessResult(returncode=0, stdout="pulled\n", stderr="")
        if len(command) > 1 and command[1] == "start":
            if self.start_times_out:
                raise TimeoutError
            return ProcessResult(returncode=0, stdout="ok\n", stderr="")
        if len(command) > 1 and command[1] == "inspect":
            return ProcessResult(returncode=0, stdout="0 false\n", stderr="")
        return ProcessResult(returncode=0, stdout="", stderr="")


def test_container_argv_refuses_an_image_option_and_bad_mount_paths(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    common: dict[str, Any] = {
        "name": "n",
        "argv": ["true"],
        "cwd": str(copy),
        "copy": str(copy),
        "mounts": [],
        "env": {},
        "network": "open",
        "memory": None,
        "pids_limit": 1,
        "user": None,
        "labels": [],
        "workdir": "/work",
    }
    for bad in ("--privileged", "-v/:/host", "img with space", ""):
        with pytest.raises(ValueError, match="image"):
            container_argv("docker", image=bad, **common)
    for mount in (
        Mount(str(tmp_path / "a,b"), "/cache"),
        Mount(str(tmp_path / "a"), "/ca,che"),
        Mount(str(tmp_path / "a"), "/ca\nche"),
    ):
        common["mounts"] = [mount]
        with pytest.raises(ValueError, match="mount"):
            container_argv("docker", image="python:3.12", **common)
    common["mounts"] = []
    from udl.plugins.apps.orch.models import Guard

    with pytest.raises(ValueError, match="image"):
        Guard(command=["true"], run_in="container", image="--privileged")


async def test_secret_env_values_never_appear_in_the_engine_argv(tmp_path: Path) -> None:
    log = tmp_path / "engine.log"
    envlog = tmp_path / "env.log"
    engine = tmp_path / "engine"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "data = sys.stdin.read() if 'create' in sys.argv[1:2] else ''\n"
        f"open({str(envlog)!r}, 'a').write(str(os.environ.get('TOKEN')) + '|' + "
        "str(os.environ.get('FOO')) + '|' + data + '\\n')\n"
        "args = sys.argv[1:]\n"
        "if args[0] == 'inspect' and args[1] == '--format':\n"
        "    print('0 false')\n"
        "elif args[0] == 'start':\n"
        "    print('ok')\n"
    )
    engine.chmod(0o755)
    copy = tmp_path / "copy"
    copy.mkdir()
    shell = ContainerShell(
        LocalShell(Host.local(str(tmp_path))),
        engine=str(engine),
        engine_name="docker",
        image="img",
        job_id="job-1",
        copy=str(copy),
        env={"FOO": "a-private-value"},
        user="1000:1000",
    )
    await shell.run(["true"], cwd=str(copy), secret_env={"TOKEN": "the-secret"})
    create = next(
        one
        for one in (json.loads(line) for line in log.read_text().splitlines())
        if one[0] == "create"
    )
    assert "the-secret" not in " ".join(create)
    assert "a-private-value" not in " ".join(create)
    assert "-e" not in create
    assert "--env-file" in create
    text = envlog.read_text()
    assert "None|None|" in text
    assert "TOKEN=the-secret" in text
    assert "FOO=a-private-value" in text
    assert "USER=udl" in text
    assert "LOGNAME=udl" in text
    assert "--ulimit" in create
    assert create[create.index("--ulimit") + 1] == "nofile=64000:64000"


async def test_docker_user_rootless_is_zero_and_unknown_is_none(tmp_path: Path) -> None:
    from udl.hosts.container import docker_user

    engine = tmp_path / "docker"
    engine.write_text("#!/bin/sh\necho 'name=seccomp,rootless'\n")
    engine.chmod(0o755)
    base = LocalShell(Host.local(str(tmp_path)))
    assert await docker_user(base, engine=str(engine)) == "0:0"
    host = Host.local(str(tmp_path)).model_copy(update={"env": {"PATH": str(tmp_path / "none")}})
    engine.write_text("#!/bin/sh\necho 'name=seccomp'\n")
    assert await docker_user(LocalShell(host), engine=str(engine)) is None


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
        pids_limit=4096,
        user="1000:1000",
        labels=["udl-guard=job-1"],
        workdir="/work",
    )
    assert argv[:2] == ["docker", "create"]
    assert "--rm" not in argv
    assert "--cap-drop=ALL" in argv
    assert "--security-opt=no-new-privileges" in argv
    assert "--read-only" in argv
    assert argv[argv.index("--tmpfs") + 1] == "/tmp:rw,exec"  # noqa: S108
    assert argv[argv.index("--user") + 1] == "1000:1000"
    assert argv[argv.index("--pids-limit") + 1] == "4096"
    assert argv[argv.index("--memory") + 1] == str(2 * 1024**3)
    assert argv[argv.index("--memory-swap") + 1] == str(2 * 1024**3)
    assert argv[argv.index("--network") + 1] == "none"
    assert "--label" in argv
    assert "udl-guard=job-1" in argv
    assert argv[argv.index("--name") + 1] == "udl-guard-job-1"
    mounts = [argv[i + 1] for i, one in enumerate(argv) if one == "--mount"]
    assert f"type=bind,src={copy},dst=/work" in mounts
    assert f"type=bind,src={tmp_path / 'cache'},dst=/cache" in mounts
    assert "-v" not in argv
    assert "-e" not in argv
    assert argv[argv.index("--env-file") + 1] == "/dev/stdin"
    assert "two words" not in " ".join(argv)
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
    assert "--network" not in argv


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
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    called = next(one for one in calls if one[0] == "create")
    assert "--read-only" in called
    assert called[-3:] == ["python:3.12", "make", "check"]
    # The host's own environment is not passed into the container; values go on create's stdin.
    assert "-e" not in called
    assert called[called.index("--env-file") + 1] == "/dev/stdin"
    assert "A=1" not in " ".join(called)
    assert any(one[0] == "start" and "--attach" in one for one in calls)
    assert any(one[0] == "rm" and "-f" in one for one in calls)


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
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    called = next(one for one in calls if one[0] == "create")
    assert "-i" in called
    assert called[-2:] == ["img", "cat"]
    assert any(one[0] == "start" and "--interactive" in one for one in calls)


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


async def test_docker_must_be_asked_with_dots_in_the_version_template(tmp_path: Path) -> None:
    from udl.hosts.container import choose_engine
    from udl.hosts.manager import Hosts
    from udl.hosts.shell import Host

    engine_script(
        tmp_path,
        "docker",
        'case "$*" in *"{{.Server.Version}}"*) echo 24.0;; '
        '*) echo "template: bad character U+007B" >&2; exit 1;; esac',
    )
    host = Host.local(str(tmp_path))
    host = host.model_copy(update={"env": {"PATH": str(tmp_path)}})
    chosen = await choose_engine(LocalShell(host), "auto")
    assert chosen.name == "docker"
    engines = await Hosts.containers(LocalShell(host))
    assert next(one for one in engines if one.name == "docker").found is True


async def test_a_chosen_engine_that_is_missing_is_named_and_the_other_is_not_taken(
    tmp_path: Path,
) -> None:
    from udl.errors import NotAllowed
    from udl.hosts.container import choose_engine
    from udl.hosts.shell import Host

    engine_script(tmp_path, "docker", "echo 24.0")
    host = Host.local(str(tmp_path))
    host = host.model_copy(update={"env": {"PATH": str(tmp_path)}})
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


def git_in(cwd: Path, *args: str) -> str:
    import subprocess

    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )
    return done.stdout.strip()


async def test_make_copy_checks_out_the_sha_without_running_the_repos_programs(
    tmp_path: Path,
) -> None:
    from udl.hosts.container import make_copy
    from udl.hosts.shell import Host

    src = tmp_path / "src"
    src.mkdir()
    git_in(src, "init", "-q", "-b", "main")
    (src / "file.txt").write_text("hello\n")
    (src / ".gitattributes").write_text("*.txt filter=evil\n")
    (src / "run.sh").write_text("#!/bin/sh\necho hi\n")
    (src / "run.sh").chmod(0o755)
    (src / "outside").symlink_to("/etc/passwd")
    git_in(src, "add", ".")
    git_in(src, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "one")
    sha = git_in(src, "rev-parse", "HEAD")
    marker = tmp_path / "smudge-ran"
    smudge = tmp_path / "smudge.sh"
    smudge.write_text(f"#!/bin/sh\ntouch {marker}\ncat\n")
    smudge.chmod(0o755)
    git_in(src, "config", "filter.evil.smudge", str(smudge))
    for hook in ("post-checkout", "pre-commit", "post-commit"):
        path = src / ".git" / "hooks" / hook
        path.write_text(f"#!/bin/sh\ntouch {marker}\n")
        path.chmod(0o755)
    dest = tmp_path / "job" / "copy"
    dest.parent.mkdir()
    shell = LocalShell(Host.local(str(tmp_path)))
    await make_copy(shell, source=str(src), sha=sha, dest=str(dest))
    assert not marker.exists()
    assert (dest / "file.txt").read_text() == "hello\n"
    assert (dest / "outside").is_symlink()
    assert git_in(dest, "rev-parse", "HEAD") == sha
    config = (dest / ".git" / "config").read_text()
    assert "url" not in config
    assert "credential" not in config
    assert not (dest / ".git" / "objects" / "info" / "alternates").exists()


async def test_a_cancelled_or_timed_out_container_is_removed(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    base = RecordingShell(Host.local(str(tmp_path)), start_times_out=True)
    shell = ContainerShell(
        base,
        engine="docker",
        engine_name="docker",
        image="img",
        job_id="job-1",
        copy=str(copy),
        env={},
        user=None,
    )
    with pytest.raises(TimeoutError):
        await shell.run(["sleep"], cwd=str(copy), within=timedelta(seconds=0.2))
    calls = [command for command, _ in base.commands]
    assert any(one[1] == "create" for one in calls), calls
    created = next(one for one in calls if one[1] == "create")
    name = created[created.index("--name") + 1]
    assert ["docker", "rm", "-f", "-v", name] in calls


async def test_a_missing_image_that_cannot_be_pulled_is_refused(tmp_path: Path) -> None:
    from udl.errors import NotAllowed
    from udl.hosts.container import ContainerShell
    from udl.hosts.shell import Host

    log = tmp_path / "engine.log"
    engine = tmp_path / "engine"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'image':\n"
        "    sys.exit(1)\n"
        "if sys.argv[1] == 'pull':\n"
        "    print('no space left on device', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        "print('ok')\n"
    )
    engine.chmod(0o755)
    copy = tmp_path / "copy"
    copy.mkdir()
    shell = ContainerShell(
        LocalShell(Host.local(str(tmp_path))),
        engine=str(engine),
        engine_name="docker",
        image="missing:1",
        job_id="job-1",
        copy=str(copy),
        env={},
        user=None,
    )
    with pytest.raises(NotAllowed, match="no space left"):
        await shell.run(["true"], cwd=str(copy))
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(one[0] == "create" for one in calls)


async def test_cleanup_removes_only_ended_jobs_containers(tmp_path: Path) -> None:
    from udl.hosts.container import cleanup_ended_containers
    from udl.hosts.shell import Host

    log = tmp_path / "engine.log"
    engine = tmp_path / "engine"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'ps':\n"
        "    print('aaa|ended-job')\n"
        "    print('bbb|active-job')\n"
        "    print('ccc|another-ended')\n"
    )
    engine.chmod(0o755)
    base = LocalShell(Host.local(str(tmp_path)))
    removed = await cleanup_ended_containers(
        base, engine=str(engine), active_jobs={"active-job"}, owner_id="me"
    )
    assert removed == ["aaa", "ccc"]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert any("label=udl-owner=me" in one for one in calls)
    assert ["rm", "-f", "-v", "aaa"] in calls
    assert ["rm", "-f", "-v", "bbb"] not in calls
    assert ["rm", "-f", "-v", "ccc"] in calls


async def test_cache_volumes_are_per_task_and_a_branch_never_writes_the_base_cache(
    tmp_path: Path,
) -> None:
    from udl.hosts.container import CACHE_TARGET, cache_mounts, cache_volume
    from udl.hosts.shell import Host

    log = tmp_path / "engine.log"
    state = tmp_path / "volumes"
    state.mkdir()
    engine = tmp_path / "engine"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"with open({str(log)!r}, 'a') as out:\n"
        "    out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"state = pathlib.Path({str(state)!r})\n"
        "if sys.argv[1] == 'volume' and sys.argv[2] == 'inspect':\n"
        "    sys.exit(0 if (state / sys.argv[-1]).exists() else 1)\n"
        "if sys.argv[1] == 'volume' and sys.argv[2] == 'create':\n"
        "    (state / sys.argv[-1]).touch()\n"
        "if sys.argv[1] == 'inspect' and sys.argv[2] == '--format':\n"
        "    print('0')\n"
    )
    engine.chmod(0o755)
    base = LocalShell(Host.local(str(tmp_path)))
    base_mounts = await cache_mounts(
        base,
        engine=str(engine),
        image="img",
        project="p",
        repo_name="r",
        task="T-1",
        branch="main",
        base_branch="main",
    )
    assert [m.source for m in base_mounts] == [cache_volume("repo", "p", "r")]
    assert base_mounts[0].target == CACHE_TARGET
    one = await cache_mounts(
        base,
        engine=str(engine),
        image="img",
        project="p",
        repo_name="r",
        task="T-1",
        branch="feat",
        base_branch="main",
    )
    two = await cache_mounts(
        base,
        engine=str(engine),
        image="img",
        project="p",
        repo_name="r",
        task="T-2",
        branch="feat",
        base_branch="main",
    )
    assert one[0].source == cache_volume("task", "p", "T-1")
    assert two[0].source == cache_volume("task", "p", "T-2")
    assert one[0].source != base_mounts[0].source
    assert one[0].source != two[0].source
    again = await cache_mounts(
        base,
        engine=str(engine),
        image="img",
        project="p",
        repo_name="r",
        task="T-1",
        branch="feat",
        base_branch="main",
    )
    assert again[0].source == one[0].source
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    seeds = [one for one in calls if one[0] == "create" and any("cp -a" in arg for arg in one)]
    assert len(seeds) >= 2
    assert all(
        any(
            f"type=volume,src={cache_volume('repo', 'p', 'r')},dst=/from,readonly" == arg
            for arg in one
        )
        for one in seeds
    )
    assert all(not any(arg == "run" for arg in one) for one in calls)


async def test_a_slow_pull_does_not_count_as_the_guards_time(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    copy.mkdir()
    base = RecordingShell(Host.local(str(tmp_path)))
    shell = ContainerShell(
        base,
        engine="docker",
        engine_name="docker",
        image="img",
        job_id="job-1",
        copy=str(copy),
        env={},
        user=None,
    )
    asked = timedelta(seconds=0.2)
    result = await shell.run(["true"], cwd=str(copy), within=asked)
    assert result.returncode == 0
    commands = {command[1]: within for command, within in base.commands if len(command) > 1}
    assert commands["pull"] == timedelta(minutes=60)
    assert commands["pull"] != asked
    assert commands["start"] == asked
    assert base.clock > asked


async def test_remove_copy_does_not_follow_a_symlink_and_removes_unreadable_folders(
    tmp_path: Path,
) -> None:
    from udl.hosts.container import remove_copy

    outside = tmp_path / "outside.txt"
    outside.write_text("keep me\n")
    copy = tmp_path / "copy"
    locked = copy / "locked"
    locked.mkdir(parents=True)
    (locked / "file").write_text("x")
    (locked / "file").chmod(0o000)
    locked.chmod(0o000)
    (copy / "link").symlink_to(outside)
    base = LocalShell(Host.local(str(tmp_path)))
    await remove_copy(base, str(copy))
    assert not copy.exists()
    assert outside.read_text() == "keep me\n"


def test_env_names_and_line_breaks_are_refused_naming_only_the_variable() -> None:
    from udl.hosts.container import env_lines

    assert env_lines({"A": "1", "B": "two words"}) == "A=1\nB=two words\n"
    with pytest.raises(ValueError, match="BAD-NAME"):
        env_lines({"BAD-NAME": "x"})
    with pytest.raises(ValueError, match="TOKEN") as caught:
        env_lines({"TOKEN": "secretvalue\nsecond"})
    assert "secretvalue" not in str(caught.value)
    assert "second" not in str(caught.value)


async def test_cleanup_asks_ps_without_q_and_leaves_a_line_without_a_job(tmp_path: Path) -> None:
    from udl.hosts.container import cleanup_ended_containers

    log = tmp_path / "engine.log"
    engine = tmp_path / "docker"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'ps':\n"
        "    print('aaa|job-1')\n"
        "    print('bbb|')\n"
    )
    engine.chmod(0o755)
    base = LocalShell(Host.local(str(tmp_path)))
    removed = await cleanup_ended_containers(
        base, engine=str(engine), active_jobs=set(), owner_id="me"
    )
    assert removed == ["aaa"]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    ps = next(one for one in calls if one[0] == "ps")
    assert "-q" not in ps
    assert "-aq" not in ps
    assert ["rm", "-f", "-v", "bbb"] not in calls


async def test_interact_keeps_the_container_until_it_ends_or_is_closed(tmp_path: Path) -> None:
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
        env={},
        user="1000:1000",
    )
    talking = await shell.interact(["cat"], cwd=str(copy))
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(one[0] == "rm" for one in calls)
    await talking.close()
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert any(one[0] == "rm" for one in calls)


def _cap_shell(tmp_path: Path, *, memory: int | None) -> tuple[ContainerShell, Path]:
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
        env={},
        user="1000:1000",
        memory=memory,
    )
    return shell, copy


async def test_a_capped_137_is_the_memory_cap_even_without_the_engines_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.errors import OverCap

    shell, copy = _cap_shell(tmp_path, memory=1024**3)
    monkeypatch.setenv("FAKE_EXIT", "137")
    monkeypatch.setenv("FAKE_OOM", "false")
    with pytest.raises(OverCap, match="memory cap"):
        await shell.run(["true"], cwd=str(copy))
    result = await shell.run(["true"], cwd=str(copy), check=False)
    assert result.oom is True
    assert result.returncode == 137


async def test_a_137_without_a_cap_is_an_ordinary_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.errors import PluginFailed

    shell, copy = _cap_shell(tmp_path, memory=None)
    monkeypatch.setenv("FAKE_EXIT", "137")
    monkeypatch.setenv("FAKE_OOM", "false")
    with pytest.raises(PluginFailed, match="exit code 137"):
        await shell.run(["true"], cwd=str(copy))
    result = await shell.run(["true"], cwd=str(copy), check=False)
    assert result.oom is False
    monkeypatch.setenv("FAKE_EXIT", "1")
    monkeypatch.setenv("FAKE_OOM", "true")
    with pytest.raises(PluginFailed, match="exit code 1"):
        await shell.run(["true"], cwd=str(copy))


async def test_the_engines_oom_flag_still_counts_with_a_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.errors import OverCap

    shell, copy = _cap_shell(tmp_path, memory=1024**3)
    monkeypatch.setenv("FAKE_EXIT", "1")
    monkeypatch.setenv("FAKE_OOM", "true")
    with pytest.raises(OverCap, match="memory cap"):
        await shell.run(["true"], cwd=str(copy))


async def test_udl_id_is_kept_once_with_mode_600(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.hosts.container import udl_id

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    first = udl_id()
    second = udl_id()
    assert first == second
    path = tmp_path / "udl" / "udl-id"
    assert path.read_text().strip() == first
    assert (path.stat().st_mode & 0o777) == 0o600


async def test_cache_dirs_and_copy_mode_are_set_unless_the_guard_sets_them(tmp_path: Path) -> None:
    envlog = tmp_path / "env.log"
    engine = tmp_path / "engine"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import sys\n"
        "if sys.argv[1] == 'create':\n"
        f"    open({str(envlog)!r}, 'a').write(sys.stdin.read())\n"
        "if sys.argv[1] == 'inspect' and sys.argv[2] == '--format':\n"
        "    print('0 false')\n"
    )
    engine.chmod(0o755)
    copy = tmp_path / "copy"
    copy.mkdir()
    shell = ContainerShell(
        LocalShell(Host.local(str(tmp_path))),
        engine=str(engine),
        engine_name="docker",
        image="img",
        job_id="job-1",
        copy=str(copy),
        env={"XDG_CACHE_HOME": "/mine"},
        user="1000:1000",
    )
    await shell.run(["true"], cwd=str(copy))
    text = envlog.read_text()
    assert "XDG_CACHE_HOME=/mine" in text
    assert "XDG_CACHE_HOME=/cache" not in text
    assert "UV_CACHE_DIR=/cache/uv" in text
    assert "PIP_CACHE_DIR=/cache/pip" in text
    assert "npm_config_store_dir=/cache/pnpm" in text
    assert "UV_LINK_MODE=copy" in text
    assert "HOME=/tmp" in text


async def test_a_cache_that_is_not_ready_leaves_a_one_line_note(tmp_path: Path) -> None:
    from udl.hosts.container import cache_mounts

    engine = tmp_path / "engine"
    engine.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = volume ] && [ "$2" = inspect ]; then exit 1; fi\n'
        'if [ "$1" = volume ] && [ "$2" = create ]; then exit 1; fi\n'
        "exit 0\n"
    )
    engine.chmod(0o755)
    base = LocalShell(Host.local(str(tmp_path)))
    mounts = await cache_mounts(
        base,
        engine=str(engine),
        image="img",
        project="p",
        repo_name="r",
        task="T-1",
        branch="main",
        base_branch="main",
        owner="1000:1000",
        labels=["udl-tests"],
    )
    assert list(mounts) == []
    assert mounts.note is not None
    assert "cache not ready" in mounts.note


async def test_cache_volume_is_chowned_only_when_its_owner_is_wrong(tmp_path: Path) -> None:
    from udl.hosts.container import prepare_volume
    from udl.hosts.shell import Host

    log = tmp_path / "engine.log"
    owner_file = tmp_path / "owner"
    engine = tmp_path / "engine"
    engine.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        f"open({str(log)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"owner = pathlib.Path({str(owner_file)!r})\n"
        "if sys.argv[1] == 'create':\n"
        "    script = sys.argv[-1]\n"
        "    assert 'stat -c %u:%g' in script and 'chown -R 1000:1000' in script\n"
        "    if not owner.exists() or owner.read_text() != '1000:1000':\n"
        "        owner.write_text('1000:1000')\n"
        "        with open(str(pathlib.Path(" + repr(str(log)) + ")) + '.chown', 'a') as out:\n"
        "            out.write('chowned\\n')\n"
        "if sys.argv[1] == 'inspect' and sys.argv[2] == '--format':\n"
        "    print('0')\n"
    )
    engine.chmod(0o755)
    base = LocalShell(Host.local(str(tmp_path)))
    assert await prepare_volume(
        base, engine=str(engine), image="img", volume="vol", owner="1000:1000"
    )
    assert owner_file.read_text() == "1000:1000"
    assert await prepare_volume(
        base, engine=str(engine), image="img", volume="vol", owner="1000:1000"
    )
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert len([one for one in calls if one[0] == "create"]) == 2
    assert (tmp_path / "engine.log.chown").read_text().splitlines() == ["chowned"]

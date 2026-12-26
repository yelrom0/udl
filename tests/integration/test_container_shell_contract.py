"""The HostShell contract over ContainerShell: real Docker locally, fake docker over SSH."""

# ruff: noqa: I001

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from support.ssh_server import sshd
from test_host_shell import (
    test_a_program_that_is_not_on_the_host_is_tool_unavailable,
    test_a_secret_and_stdin_do_not_mix,
    test_a_secret_reaches_a_program_that_is_talked_to,
    test_a_secret_reaches_a_streaming_program,
    test_a_stopped_program_whose_child_holds_its_output_leaves_no_pipe_open,
    test_both_shells_cancel_a_running_program,
    test_both_shells_fail_when_the_program_fails,
    test_both_shells_give_a_failure_back_when_it_is_not_an_error,
    test_both_shells_give_a_programs_environment,
    test_both_shells_give_a_programs_input,
    test_both_shells_interact_with_a_program,
    test_both_shells_keep_the_end_of_a_program_that_prints_too_much,
    test_both_shells_run_a_program_and_give_its_output,
    test_both_shells_stop_a_program_that_runs_too_long,
    test_both_shells_stop_a_stream_that_runs_too_long,
    test_both_shells_stream_a_programs_output,
)
import test_host_shell as suite
from udl.hosts import SSH_CONFIG, Host, HostShell, HostTransport, shell_for
from udl.hosts.container import ContainerShell, host_user
from udl.hosts.shell import LocalShell
from udl.plugins.requirements import Requirement

__all__ = [
    "test_a_program_that_is_not_on_the_host_is_tool_unavailable",
    "test_a_secret_and_stdin_do_not_mix",
    "test_a_secret_reaches_a_program_that_is_talked_to",
    "test_a_secret_reaches_a_streaming_program",
    "test_a_stopped_program_whose_child_holds_its_output_leaves_no_pipe_open",
    "test_both_shells_cancel_a_running_program",
    "test_both_shells_fail_when_the_program_fails",
    "test_both_shells_give_a_failure_back_when_it_is_not_an_error",
    "test_both_shells_give_a_programs_environment",
    "test_both_shells_give_a_programs_input",
    "test_both_shells_interact_with_a_program",
    "test_both_shells_keep_the_end_of_a_program_that_prints_too_much",
    "test_both_shells_run_a_program_and_give_its_output",
    "test_both_shells_stop_a_program_that_runs_too_long",
    "test_both_shells_stop_a_stream_that_runs_too_long",
    "test_both_shells_stream_a_programs_output",
]

pytestmark = pytest.mark.integration

_FAKE_DOCKER = r"""#!{python}
import contextlib, json, os, subprocess, sys
from pathlib import Path

STATE = Path('/tmp/udl-fake-docker')
STATE.mkdir(parents=True, exist_ok=True)
args = sys.argv[1:]
if not args:
    sys.exit(1)
cmd = args[0]
if cmd == 'image':
    sys.exit(1)
if cmd in ('pull', 'volume', 'ps'):
    sys.exit(0)
if cmd == 'create':
    name = None
    workdir = '/work'
    copy = None
    envfile = None
    interactive = False
    i = 1
    while i < len(args):
        a = args[i]
        if a == '--name':
            name = args[i + 1]; i += 2
        elif a == '--workdir':
            workdir = args[i + 1]; i += 2
        elif a == '--mount':
            spec = args[i + 1]
            parts = dict(one.split('=', 1) for one in spec.split(',') if '=' in one)
            if parts.get('type') == 'bind' and parts.get('dst') == workdir:
                copy = parts.get('src')
            i += 2
        elif a == '--env-file':
            envfile = args[i + 1]; i += 2
        elif a in ('--user', '--memory', '--memory-swap', '--network',
                   '--network-alias', '--pids-limit', '--label', '--tmpfs',
                   '--ulimit'):
            i += 2
        elif a == '-i':
            interactive = True; i += 1
        elif a.startswith('-'):
            i += 1
        else:
            image = a; i += 1; break
    child = args[i:]
    env = {}
    if envfile == '/dev/stdin':
        for line in sys.stdin.read().splitlines():
            key, sep, value = line.partition('=')
            if sep:
                env[key] = value
    Path(STATE / (name + '.json')).write_text(
        json.dumps({'argv': child, 'cwd': copy, 'env': env, 'interactive': interactive})
    )
    print(name)
    sys.exit(0)
if cmd == 'start':
    name = args[-1]
    meta_path = STATE / (name + '.json')
    meta = json.loads(meta_path.read_text())
    env = dict(os.environ)
    env.update(meta['env'])
    env.setdefault('PATH', '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin')
    try:
        done = subprocess.run(
            meta['argv'],
            cwd=meta['cwd'] or '/',
            env=env,
            stdin=(sys.stdin.buffer if meta['interactive'] else subprocess.DEVNULL),
        )
        code = done.returncode
    except FileNotFoundError:
        print('executable file not found in $PATH', file=sys.stderr)
        code = 127
    meta['exit'] = code
    meta_path.write_text(json.dumps(meta))
    sys.exit(code)
if cmd == 'inspect':
    name = args[-1]
    meta_path = STATE / (name + '.json')
    code = 1
    if meta_path.exists():
        code = json.loads(meta_path.read_text()).get('exit', 1)
    print(f'{code} false')
    sys.exit(0)
if cmd == 'rm':
    name = args[-1]
    with contextlib.suppress(FileNotFoundError):
        (STATE / (name + '.json')).unlink()
    sys.exit(0)
sys.exit(0)
"""


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "ssh-home"
    root.mkdir()
    monkeypatch.setenv("HOME", str(root))
    return root


@pytest.fixture
async def both(
    home: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> AsyncIterator[list[tuple[str, HostShell]]]:
    if shutil.which("ssh") is None:
        pytest.skip("ssh is not installed")
    if not Requirement.binary("docker").met():
        pytest.skip("docker is not installed")
    local_base = LocalShell(Host.local(str(home)))
    info = await local_base.run(["docker", "info"], check=False)
    if info.returncode != 0:
        pytest.skip("docker daemon is not reachable")

    def container_python(code: str) -> list[str]:
        return ["python", "-c", code]

    monkeypatch.setattr(suite, "_python", container_python)
    copy = tmp_path / "copy"
    copy.mkdir()
    user = await host_user(local_base)
    made: list[tuple[str, HostShell]] = [
        (
            "container-local",
            ContainerShell(
                local_base,
                engine="docker",
                engine_name="docker",
                image="python:3.12-slim",
                job_id="contract-local",
                copy=str(copy),
                env={},
                labels=["udl-tests"],
                user=user,
                network="none",
            ),
        )
    ]
    bin_dir = home / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    fake = bin_dir / "docker"
    fake.write_text(_FAKE_DOCKER.replace("{python}", sys.executable))
    fake.chmod(0o755)
    (home / ".profile").write_text('PATH="$HOME/.local/bin:$PATH"\nexport PATH\n')
    monkeypatch.setenv("PATH", f"{os.defpath}:/usr/local/bin:{os.environ.get('PATH', '')}")
    async with sshd(home) as name:
        monkeypatch.setenv(SSH_CONFIG, str(home / ".ssh" / "config"))
        host = Host(name=name, transport=HostTransport.SSH, ssh=name, work_dir=str(home))
        made.append(
            (
                "container-ssh",
                ContainerShell(
                    shell_for(host),
                    engine="docker",
                    engine_name="docker",
                    image="python:3.12-slim",
                    job_id="contract-ssh",
                    copy=str(copy),
                    env={},
                    labels=["udl-tests"],
                    user="0:0",
                    network="none",
                ),
            )
        )
        yield made


async def test_both_shells_run_a_program_in_the_folder_it_was_given(
    both: list[tuple[str, HostShell]], tmp_path: Path
) -> None:
    pytest.skip("a container has only its clean copy; a folder outside it cannot be given")


async def test_a_missing_folder_is_an_error_on_both_shells(
    both: list[tuple[str, HostShell]],
) -> None:
    pytest.skip("a folder outside the copy does not exist inside the container")


async def test_a_tunnel_leaves_no_pipe_open(both: list[tuple[str, HostShell]]) -> None:
    pytest.skip("a container is per command and has no loopback port to forward")


async def test_both_shells_forward_a_loopback_port(both: list[tuple[str, HostShell]]) -> None:
    pytest.skip("a container is per command and has no loopback port to forward")

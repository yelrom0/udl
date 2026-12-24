"""Real systemd units (63.7): udl ends only its own unit, by that unit's invocation."""

# System Imports
import asyncio
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from udl.hosts.shell import Host, LocalShell, ResourceLimits
from udl.plugins.apps.orch import reaper
from udl.plugins.apps.orch.models import GatePurpose, GateState
from udl.plugins.apps.orch.records import GateJob
from udl.process import ProcessResult

pytestmark = pytest.mark.host


async def unit_shell(tmp_path: Path) -> LocalShell:
    shell = LocalShell(Host.local(str(tmp_path)))
    if not await shell.probe.there():
        pytest.skip("this machine has no user systemd")
    return shell


async def invocation_of(shell: LocalShell, unit: str) -> str:
    for _ in range(50):
        shown = await shell.run(
            [
                "systemctl",
                "--user",
                "show",
                "--property=InvocationID",
                "--value",
                f"{unit}.scope",
            ],
            within=timedelta(seconds=5),
            check=False,
        )
        invocation = (shown.stdout or "").strip()
        if invocation:
            return invocation
        await asyncio.sleep(0.1)
    raise AssertionError(f"no invocation for {unit}")


def job_for(unit: str, invocation: str) -> GateJob:
    now = datetime.now(UTC)
    return GateJob(
        project="udl",
        task="63.7",
        agent="deepseek-a",
        host="local",
        purpose=GatePurpose.TEST,
        check="py",
        sha="",
        queued_at=now,
        started_at=now,
        state=GateState.RUNNING,
        minutes=10,
        unit=unit,
        invocation=invocation,
    )


async def start_in_unit(
    shell: LocalShell, unit: str, argv: list[str]
) -> tuple[asyncio.Task[ProcessResult], str]:
    task = asyncio.ensure_future(
        shell.run(
            argv,
            limits=ResourceLimits(memory=None, runtime_max=120),
            unit=unit,
            within=timedelta(seconds=120),
            check=False,
        )
    )
    invocation = await invocation_of(shell, unit)
    return task, invocation


@pytest.mark.parametrize(
    "argv",
    [
        [sys.executable, "-c", "import time; time.sleep(60)"],
        [sys.executable, "-c", "while True: pass"],
    ],
    ids=["sleeping", "spinning"],
)
async def test_a_sleeping_or_spinning_unit_is_ended_by_its_invocation(
    tmp_path: Path, argv: list[str]
) -> None:
    shell = await unit_shell(tmp_path)
    unit = f"udl-test-udl-63.7-{datetime.now(UTC).microsecond:08x}"
    task, invocation = await start_in_unit(shell, unit, argv)
    try:
        assert await reaper.end_run(shell, job_for(unit, invocation))
        result = await asyncio.wait_for(task, timeout=20)
        assert result.returncode != 0
    finally:
        if not task.done():
            task.cancel()


async def test_children_that_ignore_sigterm_end_with_the_unit(tmp_path: Path) -> None:
    shell = await unit_shell(tmp_path)
    unit = f"udl-test-udl-63.7-{datetime.now(UTC).microsecond:08x}"
    child = (
        "import signal, subprocess, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "subprocess.Popen([sys.executable, '-c', "
        '"import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"]); '
        "time.sleep(60)"
    )
    task, invocation = await start_in_unit(shell, unit, [sys.executable, "-c", child])
    try:
        assert await reaper.end_run(shell, job_for(unit, invocation))
        result = await asyncio.wait_for(task, timeout=30)
        assert result.returncode != 0
    finally:
        if not task.done():
            task.cancel()


async def test_the_same_command_started_outside_udl_still_runs(tmp_path: Path) -> None:
    shell = await unit_shell(tmp_path)
    code = "import time; time.sleep(60)"
    external = await asyncio.create_subprocess_exec(sys.executable, "-c", code)
    unit = f"udl-test-udl-63.7-{datetime.now(UTC).microsecond:08x}"
    task, invocation = await start_in_unit(shell, unit, [sys.executable, "-c", code])
    try:
        assert await reaper.end_run(shell, job_for(unit, invocation))
        await asyncio.wait_for(task, timeout=20)
        assert external.returncode is None
    finally:
        external.kill()
        await external.wait()
        if not task.done():
            task.cancel()

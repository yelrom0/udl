"""Found tests an agent of udl started in its terminal (63.8)."""

# System Imports
import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

# Local Imports
from udl.plugins.apps.orch import reaper
from udl.plugins.apps.orch.records import FoundTest


def _record(pid: int, start: int, worktree: Path, unit: str = "") -> FoundTest:
    return FoundTest(
        host="local",
        agent="deepseek-b",
        project="udl",
        task="63.8",
        name="unit",
        command="sleep 60",
        argv=["sleep", "60"],
        first_seen=datetime.now(UTC),
        pids=[pid],
        starts=[start],
        worktree=str(worktree),
        unit=unit,
        uid=os.getuid(),
    )


async def test_end_found_ends_a_matching_process_and_refuses_a_reused_pid(tmp_path: Path) -> None:
    process = await asyncio.create_subprocess_exec("sleep", "60", cwd=tmp_path)
    try:
        await asyncio.sleep(0.1)
        start = reaper.start_ticks(process.pid, Path("/proc"))
        assert start is not None
        stale = _record(process.pid, start + 1, tmp_path)
        assert not await reaper.end_found(stale)
        assert process.returncode is None
        good = _record(process.pid, start, tmp_path)
        assert await reaper.end_found(good)
        await asyncio.wait_for(process.wait(), timeout=5)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()

"""The reaper's pure rules and its one ending function (63.7)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from udl.errors import NotAllowed
from udl.plugins.apps.orch import reaper
from udl.plugins.apps.orch.models import GatePurpose, GateState
from udl.plugins.apps.orch.records import GateJob


def job(**changes: object) -> GateJob:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    base = GateJob(
        project="udl",
        task="63.7",
        agent="deepseek-a",
        host="local",
        purpose=GatePurpose.TEST,
        check="py",
        sha="abc",
        queued_at=now,
        started_at=now,
        state=GateState.RUNNING,
        minutes=10,
        invocation="inv-1",
    )
    return base.model_copy(update=changes)


@pytest.mark.parametrize(
    ("changes", "measures", "seconds", "expected"),
    [
        ({}, reaper.Measures(), 60, None),
        ({}, reaper.Measures(memory_hit=True), 60, "memory"),
        ({}, reaper.Measures(task_state="cancelled"), 60, "task"),
        ({}, reaper.Measures(task_state="blocked"), 60, "task"),
        ({}, reaper.Measures(task_assignee="other"), 60, "task"),
        (
            {"waited_at": datetime(2026, 12, 24, 11, 59, 59, tzinfo=UTC)},
            reaper.Measures(),
            60,
            "left",
        ),
        (
            {"waited": False, "waited_at": datetime(2026, 12, 24, 11, 59, 59, tzinfo=UTC)},
            reaper.Measures(),
            60,
            None,
        ),
        (
            {"waited_at": datetime(2026, 12, 24, 12, 0, 30, tzinfo=UTC)},
            reaper.Measures(),
            60,
            None,
        ),
        ({}, reaper.Measures(), 601, "time"),
        ({}, reaper.Measures(cpu_seconds=0.1), 600, "quiet"),
        ({}, reaper.Measures(cpu_seconds=60.0), 600, None),
    ],
)
def test_due(
    changes: dict[str, object], measures: reaper.Measures, seconds: int, expected: str | None
) -> None:
    found = job(**changes)
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC) + timedelta(seconds=seconds)
    assert reaper.due(found, measures, now) == expected


class _Shell:
    def __init__(self, shown: str = "inv-1") -> None:
        self.commands: list[list[str]] = []
        self.shown = shown

    async def run(self, argv: list[str], **_: object) -> object:
        self.commands.append(list(argv))

        class _Result:
            stdout = self.shown
            stderr = ""
            returncode = 0

        return _Result()


@pytest.mark.parametrize(
    "unit",
    [
        "udl-gate-udl-63.7-00000000",
        "udl-test-udl-63.7-*",
        "udl-test-udl-63.7 with space",
        "udl-test-udl-63.7-ffffffff",
    ],
)
async def test_end_run_refuses_bad_units_without_a_command(unit: str) -> None:
    shell = _Shell()
    found = job(unit=unit)
    if unit.startswith("udl-test-udl-63.7-") and not unit.endswith(found.id.hex[:8]):
        with pytest.raises(NotAllowed):
            await reaper.end_run(shell, found)  # pyright: ignore[reportArgumentType]
    elif unit.startswith("udl-test-udl-63.7-") and unit.endswith(found.id.hex[:8]):
        assert await reaper.end_run(shell, found)  # pyright: ignore[reportArgumentType]
        return
    else:
        with pytest.raises(NotAllowed):
            await reaper.end_run(shell, found)  # pyright: ignore[reportArgumentType]
    assert shell.commands == []


async def test_end_run_refuses_a_changed_invocation() -> None:
    shell = _Shell(shown="inv-2")
    found = job(unit=f"udl-test-udl-63.7-{uuid4().hex[:8]}")
    # (The unit must still end with the job's own id; make one that does.)
    found = found.model_copy(update={"unit": f"udl-test-udl-63.7-{found.id.hex[:8]}"})
    assert not await reaper.end_run(shell, found)  # pyright: ignore[reportArgumentType]
    assert all("stop" not in command for command in shell.commands)


def test_only_end_run_stops_a_unit() -> None:
    from pathlib import Path

    root = Path(__file__).resolve().parents[5] / "src" / "udl" / "plugins" / "apps" / "orch"
    offenders: list[str] = []
    for path in sorted(root.glob("*.py")):
        if path.name == "reaper.py":
            continue
        text = path.read_text()
        for line in text.splitlines():
            if "systemctl" in line and '"stop"' in line:
                offenders.append(f"{path.name}: {line.strip()}")
    assert offenders == []


async def test_end_run_without_an_invocation_runs_nothing() -> None:
    shell = _Shell()
    found = job(invocation="")
    assert not await reaper.end_run(shell, found)  # pyright: ignore[reportArgumentType]
    assert shell.commands == []

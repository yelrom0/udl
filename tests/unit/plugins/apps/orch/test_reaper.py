"""The reaper's pure rules and its one ending function (63.7)."""

import ast
import asyncio
import os
import sys
from collections.abc import AsyncIterator, Awaitable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hosts.shell import Host, Interaction, LocalShell, Probe, ResourceLimits
from udl.plugins.apps.orch import reaper
from udl.plugins.apps.orch.guard_runs import GuardResult, GuardState
from udl.plugins.apps.orch.models import GatePurpose, GateState
from udl.plugins.apps.orch.records import GateJob
from udl.process import CancelToken, ProcessResult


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
    """A host shell whose only answer is a scripted InvocationID."""

    def __init__(self, shown: str = "inv-1") -> None:
        self.commands: list[list[str]] = []
        self.shown = shown
        self.host = Host.example()

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        cancel: CancelToken | None = None,
        check: bool = True,
        tail: bool = False,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> ProcessResult:
        self.commands.append(list(argv))
        return ProcessResult(returncode=0, stdout=self.shown, stderr="")

    def stream(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> AsyncIterator[bytes]:
        raise NotImplementedError

    def interact(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        within: timedelta | None = None,
    ) -> Awaitable[Interaction]:
        raise NotImplementedError

    def forward(self, port: int) -> AbstractAsyncContextManager[str]:
        raise NotImplementedError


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
    with pytest.raises(NotAllowed):
        await reaper.end_run(shell, found)
    assert shell.commands == []


async def test_end_run_stops_the_job_own_unit_when_the_invocation_matches() -> None:
    shell = _Shell("inv-1")
    found = job()
    assert await reaper.end_run(shell, found)
    assert shell.commands == [
        [
            "systemctl",
            "--user",
            "show",
            "--property=InvocationID",
            "--value",
            f"{reaper.unit_for(found)}.scope",
        ],
        ["systemctl", "--user", "stop", f"{reaper.unit_for(found)}.scope"],
    ]


async def test_end_run_refuses_a_changed_invocation() -> None:
    shell = _Shell(shown="inv-2")
    found = job(unit=f"udl-test-udl-63.7-{uuid4().hex[:8]}")
    # (The unit must still end with the job's own id; make one that does.)
    found = found.model_copy(update={"unit": f"udl-test-udl-63.7-{found.id.hex[:8]}"})
    assert not await reaper.end_run(shell, found)
    assert all("stop" not in command for command in shell.commands)


async def test_end_run_without_an_invocation_runs_nothing() -> None:
    shell = _Shell()
    found = job(invocation="")
    assert not await reaper.end_run(shell, found)
    assert shell.commands == []


async def test_end_run_answers_true_when_the_unit_is_gone() -> None:
    shell = _Shell(shown="")
    found = job()
    assert await reaper.end_run(shell, found)
    assert all("stop" not in command for command in shell.commands)


async def test_end_run_answers_false_when_the_query_failed() -> None:
    class Failing(_Shell):
        async def run(
            self,
            argv: Sequence[str],
            *,
            cwd: str | None = None,
            env: Mapping[str, str] | None = None,
            secret_env: Mapping[str, str] | None = None,
            stdin: bytes | None = None,
            within: timedelta | None = None,
            cancel: CancelToken | None = None,
            check: bool = True,
            tail: bool = False,
            limits: ResourceLimits | None = None,
            unit: str | None = None,
        ) -> ProcessResult:
            self.commands.append(list(argv))
            return ProcessResult(returncode=1, stdout="", stderr="no bus")

    shell = Failing()
    found = job()
    assert not await reaper.end_run(shell, found)
    assert all("stop" not in command for command in shell.commands)


async def test_watch_invocation_backs_off_and_gives_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from udl.plugins.apps.orch import workspace

    shell = _Shell(shown="")
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    seen: list[str] = []

    async def remember(value: str) -> None:
        seen.append(value)

    unit = "udl-test-udl-1.1-aaaaaaaa"
    await workspace.watch_invocation(shell, unit, remember)
    assert seen == []
    assert len(shell.commands) == workspace.INVOCATION_WATCH_ATTEMPTS
    assert shell.commands[0][-1] == f"{unit}.scope"
    assert delays[0] == 0.1
    assert delays[1] == 0.2
    assert max(delays) == workspace.INVOCATION_WATCH_MAX_DELAY


async def test_watch_invocation_keeps_asking_until_it_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from udl.plugins.apps.orch import workspace

    class SlowShell(_Shell):
        calls = 0

        async def run(self, argv: Sequence[str], **kwargs: object) -> ProcessResult:
            SlowShell.calls += 1
            self.commands.append(list(argv))
            return ProcessResult(
                returncode=0, stdout="inv-1" if SlowShell.calls > 55 else "", stderr=""
            )

    async def no_wait(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", no_wait)
    seen: list[str] = []

    async def remember(value: str) -> None:
        seen.append(value)

    await workspace.watch_invocation(SlowShell(), "udl-test-udl-1.1-aaaaaaaa", remember)
    assert seen == ["inv-1"]


def _stop_calls(tree: ast.AST) -> list[str | None]:
    found: list[str | None] = []

    class Visit(ast.NodeVisitor):
        def __init__(self) -> None:
            self.functions: list[str] = []

        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            self._function(node)

        def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
            self._function(node)

        def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
            self.functions.append(node.name)
            self.generic_visit(node)
            self.functions.pop()

        def visit_Call(self, node: ast.Call) -> None:
            name = ast.unparse(node.func)
            stopping = name in {"os.kill", "os.killpg", "signal.pidfd_send_signal"}
            for arg in node.args:
                if not isinstance(arg, ast.List):
                    continue
                parts = [
                    elt.value
                    for elt in arg.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                ]
                if "stop" in parts and "systemctl" in parts:
                    stopping = True
            if stopping:
                found.append(self.functions[-1] if self.functions else None)
            self.generic_visit(node)

    Visit().visit(tree)
    return found


def test_only_end_run_stops_a_unit() -> None:
    folder = Path(reaper.__file__).parent
    for path in sorted(folder.glob("*.py")):
        calls = _stop_calls(ast.parse(path.read_text()))
        if path.name == "reaper.py":
            assert calls
            assert set(calls) == {"end_run", "end_found"}
        else:
            assert calls == [], (path.name, calls)


class _Never(Probe):
    async def there(self) -> bool:
        return False


class NoSystemd(LocalShell):
    def __init__(self, host: Host) -> None:
        super().__init__(host)
        self.probe = _Never(self)


async def test_end_run_without_a_process_group_handle_signals_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    shell = NoSystemd(Host.local(str(tmp_path)))
    found = job(unit=f"udl-test-udl-63.7-{uuid4().hex[:8]}")
    found = found.model_copy(update={"unit": f"udl-test-udl-63.7-{found.id.hex[:8]}"})
    with caplog.at_level("WARNING", logger=reaper.__name__):
        assert not await reaper.end_run(shell, found)
    assert "no longer holds its process group" in caplog.text


async def test_hosts_shares_process_groups_between_shells(
    service: UDLService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never_there(self: Probe) -> bool:
        return False

    monkeypatch.setattr(Probe, "there", never_there)
    first = await service.hosts.shell("local")
    second = await service.hosts.shell("local")
    assert first is not second
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(p.pid)); time.sleep(60)"
    )
    base = job()
    unit = f"udl-test-udl-63.7-{base.id.hex[:8]}"
    task = asyncio.ensure_future(
        first.run(
            [sys.executable, "-c", script],
            limits=ResourceLimits(memory=None, runtime_max=60),
            unit=unit,
            within=timedelta(seconds=60),
            check=False,
        )
    )
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    try:
        assert await reaper.end_run(second, base.model_copy(update={"unit": unit}))
        await asyncio.wait_for(task, timeout=15)
        child = int(pid_file.read_text())
        await asyncio.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
    finally:
        if not task.done():
            task.cancel()


async def test_without_systemd_ending_a_run_signals_its_process_group_only(tmp_path: Path) -> None:
    shell = NoSystemd(Host.local(str(tmp_path)))
    pid_file = tmp_path / "child.pid"
    script = (
        "import subprocess, sys, time; "
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(p.pid)); time.sleep(60)"
    )
    base = job()
    unit = f"udl-test-udl-63.7-{base.id.hex[:8]}"
    task = asyncio.ensure_future(
        shell.run(
            [sys.executable, "-c", script],
            limits=ResourceLimits(memory=None, runtime_max=60),
            unit=unit,
            within=timedelta(seconds=60),
            check=False,
        )
    )
    for _ in range(100):
        if pid_file.exists() and pid_file.read_text():
            break
        await asyncio.sleep(0.05)
    outside = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import time; time.sleep(60)"
    )
    try:
        assert await reaper.end_run(shell, base.model_copy(update={"unit": unit}))
        await asyncio.wait_for(task, timeout=15)
        child = int(pid_file.read_text())
        await asyncio.sleep(0.2)
        with pytest.raises(ProcessLookupError):
            os.kill(child, 0)
        assert outside.returncode is None
    finally:
        outside.kill()
        await outside.wait()
        if not task.done():
            task.cancel()


def test_runs_of_gives_a_job_without_guards_itself() -> None:
    old = job()
    assert reaper.runs_of(old) == [old]


def test_runs_of_views_each_running_guard_with_its_own_unit_and_limit() -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    first, second, third = uuid4(), uuid4(), uuid4()
    found = job(
        started_at=now,
        guards=[
            GuardResult(
                name="lint",
                state=GuardState.RUNNING,
                run_id=first,
                unit=f"udl-gate-udl-63.7-{first.hex[:8]}",
                invocation="inv-a",
                started_at=now,
                within=3,
            ),
            GuardResult(
                name="test",
                state=GuardState.RUNNING,
                run_id=second,
                unit=f"udl-gate-udl-63.7-{second.hex[:8]}",
                invocation="inv-b",
                started_at=now,
                within=7,
            ),
            GuardResult(name="done", state=GuardState.PASSED, run_id=third),
        ],
    )
    views = reaper.runs_of(found)
    assert [one.id for one in views] == [first, second]
    assert [one.unit for one in views] == [
        f"udl-gate-udl-63.7-{first.hex[:8]}",
        f"udl-gate-udl-63.7-{second.hex[:8]}",
    ]
    assert [one.invocation for one in views] == ["inv-a", "inv-b"]
    assert [one.minutes for one in views] == [3, 7]
    assert all(one.project == "udl" and one.task == "63.7" for one in views)


def test_a_guard_uses_its_own_limit_when_the_gate_limit_is_longer_or_shorter() -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    long_id, short_id = uuid4(), uuid4()
    found = job(
        purpose=GatePurpose.PUSH,
        started_at=now,
        minutes=10,
        guards=[
            GuardResult(
                name="long",
                state=GuardState.RUNNING,
                run_id=long_id,
                unit=f"udl-gate-udl-63.7-{long_id.hex[:8]}",
                invocation="inv-a",
                started_at=now,
                within=45,
            ),
            GuardResult(
                name="short",
                state=GuardState.RUNNING,
                run_id=short_id,
                unit=f"udl-gate-udl-63.7-{short_id.hex[:8]}",
                invocation="inv-b",
                started_at=now,
                within=3,
            ),
        ],
    )
    views = {one.id: one for one in reaper.runs_of(found)}
    later = now + timedelta(minutes=11)
    assert reaper.due(views[long_id], reaper.Measures(gate_minutes=None), later) is None
    assert reaper.due(views[short_id], reaper.Measures(gate_minutes=None), later) == "time"


async def test_end_run_leaves_a_guard_unit_of_another_invocation_alone() -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    run_id = uuid4()
    found = job(
        started_at=now,
        guards=[
            GuardResult(
                name="lint",
                state=GuardState.RUNNING,
                run_id=run_id,
                unit=f"udl-gate-udl-63.7-{run_id.hex[:8]}",
                invocation="inv-1",
                started_at=now,
                within=3,
            )
        ],
    )
    view = reaper.runs_of(found)[0]
    shell = _Shell("inv-2")
    assert not await reaper.end_run(shell, view)
    assert all("stop" not in command for command in shell.commands)

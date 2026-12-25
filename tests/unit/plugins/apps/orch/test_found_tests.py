"""Found tests an agent of udl started in its terminal (63.8)."""

# System Imports
import asyncio
import os
import signal
from collections.abc import Awaitable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

# Local Imports
from support.clock import FakeClock
from udl.core.service import UDLService
from udl.errors import NotAllowed, ToolUnavailable
from udl.hosts.shell import Host, LocalShell, Probe, ResourceLimits
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import reaper
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.gate_jobs import GateJobs
from udl.plugins.apps.orch.models import (
    FoundTests,
    FoundTestSummary,
    GatePurpose,
    GateState,
)
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    FoundTest,
    FoundTestRecords,
    GateJob,
    GateJobRecords,
    Repo,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.runners.base import SessionRef
from udl.process import CancelToken, ProcessResult


def _current_unit() -> str:
    text = Path("/proc/self/cgroup").read_text().strip()
    return text.split("/")[-1].split(":")[-1] if "/" in text else ""


needs_unit = pytest.mark.skipif(
    not _current_unit(), reason="needs a systemd unit in /proc/self/cgroup"
)


def _record(pid: int, start: int, worktree: Path, unit: str | None = None) -> FoundTest:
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
        unit=unit if unit is not None else _current_unit(),
        uid=os.getuid(),
    )


@needs_unit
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


@needs_unit
async def test_end_found_opens_every_pidfd_before_signalling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = await asyncio.create_subprocess_exec("sh", "-c", "sleep 60 & wait", cwd=tmp_path)
    try:
        pids: list[int] = []
        for _ in range(50):
            pids = reaper.descendants(process.pid, Path("/proc"))
            if len(pids) >= 2:
                break
            await asyncio.sleep(0.05)
        assert len(pids) >= 2
        record = FoundTest(
            host="local",
            agent="deepseek-b",
            project="udl",
            task="63.8",
            name="unit",
            command="sh -c 'sleep 60 & wait'",
            argv=["sh", "-c", "sleep 60 & wait"],
            first_seen=datetime.now(UTC),
            pids=pids,
            starts=[reaper.start_ticks(pid, Path("/proc")) or 0 for pid in pids],
            worktree=str(tmp_path),
            unit=_current_unit(),
            uid=os.getuid(),
        )
        events: list[tuple[str, int]] = []
        real_open = os.pidfd_open
        real_send = signal.pidfd_send_signal

        def open_(pid: int) -> int:
            events.append(("open", pid))
            return real_open(pid)

        def send(fd: int, sig: int) -> None:
            events.append(("signal", sig))
            real_send(fd, sig)

        monkeypatch.setattr(os, "pidfd_open", open_)
        monkeypatch.setattr(signal, "pidfd_send_signal", send)
        assert await reaper.end_found(record)
        first_signal = next(i for i, one in enumerate(events) if one[0] == "signal")
        opens = [i for i, one in enumerate(events) if one[0] == "open"]
        assert len(opens) == len(pids)
        assert max(opens) < first_signal
        await asyncio.wait_for(process.wait(), timeout=5)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_end_found_rechecks_after_opening_before_signalling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    process = await asyncio.create_subprocess_exec("sleep", "60", cwd=tmp_path)
    try:
        await asyncio.sleep(0.1)
        start = reaper.start_ticks(process.pid, Path("/proc"))
        assert start is not None
        record = _record(process.pid, start, tmp_path)
        events: list[int] = []
        real_open = os.pidfd_open

        def changed(_pid: int, _proc: Path) -> int:
            return start + 1

        def open_(pid: int) -> int:
            fd = real_open(pid)
            monkeypatch.setattr(reaper, "start_ticks", changed)
            return fd

        def record_signal(_fd: int, sig: int) -> None:
            events.append(sig)

        monkeypatch.setattr(os, "pidfd_open", open_)
        monkeypatch.setattr(signal, "pidfd_send_signal", record_signal)
        assert not await reaper.end_found(record)
        assert events == []
        assert process.returncode is None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def test_found_due_uses_cpu_quiet_time_and_session(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    base = _record(1, 1, tmp_path)
    old = base.model_copy(update={"first_seen": now - timedelta(minutes=30), "minutes": 60})
    active = reaper.due(
        reaper.FoundJob(old, waited=False),
        reaper.Measures(cpu_ns=10_000_000_000, window_seconds=600, quiet_minutes=10),
        now,
    )
    assert active is None
    quiet = reaper.due(
        reaper.FoundJob(old, waited=False),
        reaper.Measures(cpu_ns=0, window_seconds=600, quiet_minutes=10),
        now,
    )
    assert quiet == "quiet"
    unknown = reaper.due(
        reaper.FoundJob(old, waited=False),
        reaper.Measures(cpu_ns=None, quiet_minutes=10),
        now,
    )
    assert unknown is None
    timed = reaper.due(
        reaper.FoundJob(
            base.model_copy(update={"first_seen": now - timedelta(minutes=61)}), waited=False
        ),
        reaper.Measures(cpu_ns=None, quiet_minutes=10),
        now,
    )
    assert timed == "time"


def test_found_unit_is_a_whole_cgroup_segment() -> None:
    assert not reaper.segment_in_unit(
        "0::/user.slice/udl-session-a-10.service\n", "udl-session-a-1"
    )
    assert reaper.segment_in_unit("0::/user.slice/udl-session-a-1.service\n", "udl-session-a-1")


@needs_unit
async def test_end_found_kills_descendants_that_ignore_sigterm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reaper, "FOUND_KILL_AFTER", 0.3)
    command = ["sh", "-c", "trap '' TERM; sleep 60 & wait"]
    process = await asyncio.create_subprocess_exec(*command, cwd=tmp_path)
    try:
        await asyncio.sleep(0.2)
        start = reaper.start_ticks(process.pid, Path("/proc"))
        assert start is not None
        pids = reaper.descendants(process.pid, Path("/proc"))
        assert len(pids) >= 2
        record = FoundTest(
            host="local",
            agent="deepseek-b",
            project="udl",
            task="63.8",
            name="unit",
            command=" ".join(command),
            argv=command,
            first_seen=datetime.now(UTC),
            pids=pids,
            starts=[reaper.start_ticks(pid, Path("/proc")) or 0 for pid in pids],
            worktree=str(tmp_path),
            unit=_current_unit(),
            uid=os.getuid(),
        )
        assert await reaper.end_found(record)
        await asyncio.wait_for(process.wait(), timeout=5)
        await asyncio.sleep(0.2)
        for pid in pids:
            assert reaper.start_ticks(pid, Path("/proc")) is None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@needs_unit
async def test_ending_a_test_that_ignores_sigterm_does_not_block_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reaper, "FOUND_KILL_AFTER", 1.0)
    command = ["sh", "-c", "trap '' TERM; while true; do sleep 0.1; done"]
    process = await asyncio.create_subprocess_exec(*command, cwd=tmp_path)
    try:
        await asyncio.sleep(0.2)
        start = reaper.start_ticks(process.pid, Path("/proc"))
        assert start is not None
        record = FoundTest(
            host="local",
            agent="deepseek-b",
            project="udl",
            task="63.8",
            name="unit",
            command=" ".join(command),
            argv=command,
            first_seen=datetime.now(UTC),
            pids=[process.pid],
            starts=[start],
            worktree=str(tmp_path),
            unit=_current_unit(),
            uid=os.getuid(),
        )
        ticked = asyncio.Event()

        async def tick() -> None:
            await asyncio.sleep(0.05)
            ticked.set()

        ending = asyncio.create_task(reaper.end_found(record))
        ticker = asyncio.create_task(tick())
        await asyncio.wait_for(ticked.wait(), timeout=0.4)
        assert not ending.done()
        assert await ending
        await ticker
        await asyncio.wait_for(process.wait(), timeout=5)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


@needs_unit
async def test_end_found_removes_each_reader_once_its_process_ends(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reaper, "FOUND_KILL_AFTER", 0.5)
    script = "sleep 60 & sh -c \"trap '' TERM; exec sleep 60\" & wait"
    process = await asyncio.create_subprocess_exec("sh", "-c", script, cwd=tmp_path)
    try:
        pids: list[int] = []
        for _ in range(50):
            pids = reaper.descendants(process.pid, Path("/proc"))
            if len(pids) >= 3:
                break
            await asyncio.sleep(0.05)
        assert len(pids) >= 3
        record = FoundTest(
            host="local",
            agent="deepseek-b",
            project="udl",
            task="63.8",
            name="unit",
            command=" ".join(["sh", "-c", script]),
            argv=["sh", "-c", script],
            first_seen=datetime.now(UTC),
            pids=pids,
            starts=[reaper.start_ticks(pid, Path("/proc")) or 0 for pid in pids],
            worktree=str(tmp_path),
            unit=_current_unit(),
            uid=os.getuid(),
        )
        loop = asyncio.get_running_loop()
        counts: dict[int, int] = {}
        original = loop.add_reader

        def counting(fd: int, callback: object, *args: object) -> None:
            assert callable(callback)

            def wrapped(*a: object) -> None:
                counts[fd] = counts.get(fd, 0) + 1
                callback(*a)

            original(fd, wrapped, *args)

        monkeypatch.setattr(loop, "add_reader", counting)
        assert await reaper.end_found(record)
        await asyncio.wait_for(process.wait(), timeout=5)
        assert len(counts) == 2
        assert sum(counts.values()) == 2
        assert all(count == 1 for count in counts.values())
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


def test_found_unit_is_never_empty_and_left_counts_from_first_seen_gone(tmp_path: Path) -> None:
    assert not reaper.segment_in_unit("0::/user.slice/udl-session-a-1.service\n", "")
    now = datetime.now(UTC)
    old = _record(1, 1, tmp_path).model_copy(
        update={"first_seen": now - timedelta(minutes=30), "minutes": 60}
    )
    job = reaper.FoundJob(old, waited=True, waited_at=now - timedelta(seconds=30))
    assert reaper.due(job, reaper.Measures(cpu_ns=None, quiet_minutes=10), now) is None
    job_late = reaper.FoundJob(old, waited=True, waited_at=now - timedelta(minutes=2))
    assert reaper.due(job_late, reaper.Measures(cpu_ns=None, quiet_minutes=10), now) == "left"


def test_cpu_ns_counts_ended_children(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    pid = proc / "42"
    pid.mkdir(parents=True)
    fields = ["0"] * 20
    fields[10] = "2"
    fields[11] = "3"
    fields[12] = "5"
    fields[13] = "7"
    (pid / "stat").write_text("42 (sh) S " + " ".join(fields) + "\n")
    expected = int(17 * 1_000_000_000 / os.sysconf("SC_CLK_TCK"))
    assert reaper.cpu_ns(42, proc) == expected


async def test_telling_the_agent_writes_an_ended_test_job_with_why_and_output(
    service: UDLService, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    record = _record(1, 1, tmp_path)
    records = AppRecords(service.db)
    clock = FakeClock(now)

    async def repo_of(_task: Task) -> Repo:
        raise AssertionError("not needed")

    reaper_settings = OrchSettings()
    gates = GateJobs(
        records, service=service, clock=clock, settings=reaper_settings, repo_of=repo_of
    )
    instance = reaper.Reaper(
        records=records,
        clock=clock,
        settings=reaper_settings,
        service=service,
        gates=gates,
    )
    await instance._tell_found(record, "quiet")  # pyright: ignore[reportPrivateUsage]
    latest = await GateJobRecords(AppRecords(service.db)).latest("udl", "63.8")
    assert latest is not None
    assert latest.purpose is GatePurpose.TEST
    assert latest.state is GateState.STOPPED
    assert "unit" in latest.why
    assert "quiet" in latest.why
    assert "orch_run_test keeps the output" in latest.why


async def test_stopping_a_found_test_that_is_already_gone_answers_not_ended(
    service: UDLService, tmp_path: Path
) -> None:
    record = _record(999999, 1, tmp_path)
    await FoundTestRecords(AppRecords(service.db)).save(record)
    answer = await service.call("orch_stop_test", {"test": str(record.id)})
    assert isinstance(answer, FoundTestSummary)
    assert answer.ended is False


async def test_tick_keeps_found_samples_and_ends_an_idle_test_after_quiet_minutes(
    service: UDLService, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    clock = FakeClock(now)
    records = AppRecords(service.db)
    await AgentRecords(records).save_agent(
        Agent(name="deepseek-b", title="deepseek-b", runner="fake")
    )
    await TaskRecords(records).save_task(
        Task(project="udl", feature="26", key="63.8", title="It", assignee="deepseek-b")
    )
    await SessionRecords(records).save_session(
        AgentSession(
            agent="deepseek-b",
            project="udl",
            task="63.8",
            ref=SessionRef(runner="fake", id="ses_1", cwd="/work", host="local"),
            state=SessionState.RUNNING,
        )
    )
    record = _record(1, 1, tmp_path).model_copy(
        update={"first_seen": now, "minutes": 60, "pids": [1], "starts": [1]}
    )
    await FoundTestRecords(records).save(record)

    async def fake_find(*_args: object, **_kwargs: object) -> list[FoundTest]:
        return [record]

    monkeypatch.setattr(reaper, "find_found", fake_find)

    def fake_cpu(pid: int, proc: Path = Path("/proc")) -> int:
        return 0

    monkeypatch.setattr(reaper, "cpu_ns", fake_cpu)
    ended: list[object] = []

    async def fake_end(one: FoundTest) -> bool:
        ended.append(one.id)
        return True

    monkeypatch.setattr(reaper, "end_found", fake_end)
    reaper_settings = OrchSettings(test_quiet_minutes=10)

    async def repo_of(_task: Task) -> Repo:
        raise AssertionError("not needed")

    gates = GateJobs(
        records, service=service, clock=clock, settings=reaper_settings, repo_of=repo_of
    )
    instance = reaper.Reaper(
        records=records,
        clock=clock,
        settings=reaper_settings,
        service=service,
        gates=gates,
    )
    await instance.tick()
    assert ended == []
    await clock.jump(timedelta(minutes=10))
    await instance.tick()
    assert ended == [record.id]


async def test_tick_without_systemd_still_ends_a_timed_out_gate_and_warns_once(
    service: UDLService,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    clock = FakeClock(now)
    records = AppRecords(service.db)
    jobs = GateJobRecords(records)
    due_job = GateJob(
        project="udl",
        task="26.1",
        agent="deepseek-a",
        host="local",
        purpose=GatePurpose.PUSH,
        check="gate",
        sha="a" * 40,
        state=GateState.RUNNING,
        queued_at=now - timedelta(minutes=3),
        started_at=now - timedelta(minutes=2),
        minutes=1,
        invocation="inv-1",
        unit=f"udl-gate-udl-26.1-{uuid4().hex[:8]}",
    )
    due_job = due_job.model_copy(update={"unit": f"udl-gate-udl-26.1-{due_job.id.hex[:8]}"})
    long_job = GateJob(
        project="udl",
        task="26.2",
        agent="deepseek-a",
        host="local",
        purpose=GatePurpose.PUSH,
        check="gate",
        sha="a" * 40,
        state=GateState.RUNNING,
        queued_at=now,
        started_at=now,
        minutes=10,
        invocation="inv-2",
        unit=f"udl-gate-udl-26.2-{uuid4().hex[:8]}",
    )
    long_job = long_job.model_copy(update={"unit": f"udl-gate-udl-26.2-{long_job.id.hex[:8]}"})
    await jobs.save(due_job)
    await jobs.save(long_job)

    class Never(Probe):
        async def there(self) -> bool:
            return False

    class NoSystemd(LocalShell):
        def __init__(self, host: Host) -> None:
            super().__init__(host)
            self.probe = Never(self)

    shell = NoSystemd(Host.local(str(tmp_path)))

    async def shell_for(_name: str) -> LocalShell:
        return shell

    monkeypatch.setattr(service.hosts, "shell", shell_for)
    reaper_settings = OrchSettings(test_quiet_minutes=10, gate_minutes=1)

    async def repo_of(_task: Task) -> Repo:
        raise AssertionError("not needed")

    gates = GateJobs(
        records, service=service, clock=clock, settings=reaper_settings, repo_of=repo_of
    )
    instance = reaper.Reaper(
        records=records,
        clock=clock,
        settings=reaper_settings,
        service=service,
        gates=gates,
    )
    with caplog.at_level("WARNING", logger=reaper.__name__):
        await instance.tick()
        await clock.jump(timedelta(minutes=1))
        await instance.tick()
    ended = await jobs.job(due_job.id)
    assert ended is not None
    assert ended.state is GateState.STOPPED
    assert ended.why == "time"
    warnings = [one for one in caplog.records if "systemd" in one.getMessage()]
    assert len(warnings) == 1


async def test_tick_with_a_failed_cpu_read_still_ends_a_timed_out_gate_and_warns_once(
    service: UDLService,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    clock = FakeClock(now)
    records = AppRecords(service.db)
    jobs = GateJobRecords(records)
    due_job = GateJob(
        project="udl",
        task="26.1",
        agent="deepseek-a",
        host="local",
        purpose=GatePurpose.PUSH,
        check="gate",
        sha="a" * 40,
        state=GateState.RUNNING,
        queued_at=now - timedelta(minutes=3),
        started_at=now - timedelta(minutes=2),
        minutes=1,
        invocation="inv-1",
    )
    due_job = due_job.model_copy(update={"unit": f"udl-gate-udl-26.1-{due_job.id.hex[:8]}"})
    await jobs.save(due_job)

    class Broken(LocalShell):
        def run(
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
        ) -> Awaitable[ProcessResult]:
            raise ToolUnavailable("systemctl is missing")

    shell = Broken(Host.local(str(tmp_path)))

    class Present(Probe):
        async def there(self) -> bool:
            return True

    shell.probe = Present(shell)

    async def shell_for(_name: str) -> LocalShell:
        return shell

    monkeypatch.setattr(service.hosts, "shell", shell_for)
    reaper_settings = OrchSettings(test_quiet_minutes=10, gate_minutes=1)

    async def repo_of(_task: Task) -> Repo:
        raise AssertionError("not needed")

    gates = GateJobs(
        records, service=service, clock=clock, settings=reaper_settings, repo_of=repo_of
    )
    instance = reaper.Reaper(
        records=records,
        clock=clock,
        settings=reaper_settings,
        service=service,
        gates=gates,
    )
    with caplog.at_level("WARNING", logger=reaper.__name__):
        await instance.tick()
    ended = await jobs.job(due_job.id)
    assert ended is not None
    assert ended.state is GateState.STOPPED
    assert ended.why == "time"
    warnings = [one for one in caplog.records if "CPU" in one.getMessage()]
    assert len(warnings) == 1


async def test_recover_logs_a_failing_reaper_and_still_recovers_jobs(
    service: UDLService, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    records = AppRecords(service.db)
    clock = FakeClock(now)

    async def repo_of(_task: Task) -> Repo:
        raise AssertionError("not needed")

    gates = GateJobs(
        records, service=service, clock=clock, settings=OrchSettings(), repo_of=repo_of
    )

    async def broken(_self: reaper.Reaper) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(reaper.Reaper, "recover", broken)
    with caplog.at_level("WARNING", logger="udl.plugins.apps.orch.gate_jobs"):
        await gates.recover()
    assert "recovering gate jobs" in caplog.text


async def test_list_tests_returns_the_newest_first_before_the_limit(
    service: UDLService, tmp_path: Path
) -> None:
    records = AppRecords(service.db)
    older = _record(1, 1, tmp_path).model_copy(
        update={"first_seen": datetime(2026, 12, 24, 11, 0, tzinfo=UTC), "task": "26.1"}
    )
    newer = _record(2, 2, tmp_path).model_copy(
        update={"first_seen": datetime(2026, 12, 24, 12, 0, tzinfo=UTC), "task": "26.2"}
    )
    await FoundTestRecords(records).save(older)
    await FoundTestRecords(records).save(newer)
    listed = await service.call("orch_list_tests", {"project": "udl", "limit": 1})
    assert isinstance(listed, FoundTests)
    assert [one.first_seen for one in listed.items] == [newer.first_seen]


async def test_two_test_runs_for_one_agent_at_once_queue_only_one(service: UDLService) -> None:
    now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
    records = AppRecords(service.db)
    clock = FakeClock(now)

    async def repo_of(_task: Task) -> Repo:
        raise AssertionError("not needed")

    gates = GateJobs(
        records,
        service=service,
        clock=clock,
        settings=OrchSettings(tests_per_agent=1),
        repo_of=repo_of,
    )

    async def submit(task: str) -> GateJob:
        return await gates.submit(
            project="udl",
            task=task,
            agent="deepseek-a",
            host="local",
            purpose=GatePurpose.TEST,
            check="unit",
            sha="a" * 40,
            origin_sha="b" * 40,
            title="It",
            body="",
        )

    results = await asyncio.gather(submit("26.1"), submit("26.2"), return_exceptions=True)
    queued = [one for one in results if isinstance(one, GateJob)]
    refused = [one for one in results if isinstance(one, NotAllowed)]
    assert len(queued) == 1
    assert len(refused) == 1
    assert "already has 1 test running" in str(refused[0])
    assert "the test job" in (refused[0].hint or "")

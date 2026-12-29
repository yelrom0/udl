"""
-------------------
- test_manage.py -
-------------------

Managing harnesses on every host (25.11): what each runner is and whether it is signed in, its
install (its own fixed argv, a version checked first, never while a session runs), its setup (the
deny policies and the agent files), a sign-in relayed end to end and ended after ten minutes, and a
sign-out that names what it signs out.

Every test drives `Harnesses` on a real service whose hosts answer through a `ScriptedShell`, so
nothing here runs a harness: the tests say what it prints.
"""

# System Imports
import asyncio
import json
import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.cli import CLI
from support.clock import FakeClock
from support.engine import settings
from support.harnesses import ScriptedShell
from support.interfaces import Harness
from udl.core.operations import Operation, OperationRegistry
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed, PluginError, ToolUnavailable
from udl.hosts.shell import Host, HostTransport
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import APPS, PluginRegistry
from udl.plugins.runners.base import AnAgentRunner, RunnerHealth, RunnerModel
from udl.plugins.runners.manage import (
    TAIL,
    AddSignInRequest,
    Harnesses,
    InstallRunnerRequest,
    ListRunnersRequest,
    ListSignInsRequest,
    LoginReplyRequest,
    LoginStatusRequest,
    LogoutRunnerRequest,
    RemoveSignInRequest,
    RenameSignInRequest,
    SetupRunnerRequest,
    StartLoginRequest,
)

HOSTS: tuple[str, ...] = ("local", "thevault")
"""The hosts every test's service has."""

CLAUDE_STATUS: str = '{"loggedIn": true, "email": "me@example.com", "subscriptionType": "max"}'
"""What `claude auth status` prints."""

OPENCODE_AUTHS: str = '[{"provider": "openrouter", "account": "me@example.com"}]'
"""What `opencode auth list --format json` prints."""

LIMIT: datetime = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
"""When a quota is back, in a test."""


class Hosts:
    """A started service with two hosts, and the shell each answers through."""

    def __init__(self, service: UDLService, shells: dict[str, ScriptedShell]) -> None:
        self.service = service
        self.shells = shells

    @property
    def harnesses(self) -> Harnesses:
        return Harnesses(self.service)

    def shell(self, host: str) -> ScriptedShell:
        return self.shells[host]


def host(name: str) -> Host:
    """One of the two hosts every test has."""
    if name == "local":
        return Host.local("/w")
    return Host(name=name, transport=HostTransport.SSH, ssh=name, work_dir="/w")


@pytest.fixture
async def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Hosts]:
    """A started service with `local` and `thevault`, each answering through a script."""
    shells = {name: ScriptedShell(host(name)) for name in HOSTS}

    def shell_for(found: Host, *_args: object) -> ScriptedShell:
        return shells[found.name]

    monkeypatch.setattr("udl.hosts.manager.shell_for", shell_for)
    service = UDLService(
        settings(tmp_path, integrations={"command": {"argv": ["my-harness", "--chat"]}}),
        registry=PluginRegistry.discover(builtin_only=True),
        clock=FakeClock(),
    )
    async with service:
        for name in HOSTS:
            await service.db.upsert_record(host(name))
        yield Hosts(service, shells)


def script_claude(shell: ScriptedShell, *, version: str = "2.0.1 (Claude Code)") -> None:
    """A host whose `claude` answers as a signed-in one."""
    shell.answer(["claude", "--version"], version)
    shell.answer(["claude", "auth", "status"], CLAUDE_STATUS)
    shell.answer(["claude", "doctor"], "All good\n")


def script_opencode(shell: ScriptedShell, *, version: str = "2.1.4") -> None:
    """A host whose `opencode` is installed and signed in, with the deny policies in place."""
    shell.answer(["opencode", "--version"], version)
    shell.answer(["opencode", "auth", "list", "--format", "json"], OPENCODE_AUTHS)


# ---------------------------------------------------------------------------------------------
# What each harness is
# ---------------------------------------------------------------------------------------------


async def test_every_host_s_harnesses_are_listed(hosts: Hosts) -> None:
    for name in HOSTS:
        script_claude(hosts.shell(name))

    listed = await hosts.harnesses.all(ListRunnersRequest())

    claude = [
        item for item in listed.items if item.runner == "claude-code" and item.host == "local"
    ]
    assert len(claude) == 1
    health = claude[0].health
    assert health.installed is True
    assert health.version == "2.0.1 (Claude Code)"
    assert health.signed_in is True
    assert health.account == "me@example.com"
    assert health.plan == "max"
    assert health.guards is True  # (its deny list is a settings file per session)
    assert health.problems == []
    # (opencode was not scripted, so it cannot be asked: its row stays, saying so.)
    opencode = [item for item in listed.items if item.runner == "opencode" and item.host == "local"]
    assert len(opencode) == 1
    assert opencode[0].health.problems
    assert listed.problems == []


async def test_a_harness_that_is_not_there_says_so(hosts: Hosts) -> None:
    listed = await hosts.harnesses.all(ListRunnersRequest(host="local"))

    assert [item.health.installed for item in listed.items if item.runner == "claude-code"] == [
        False
    ]


async def test_only_one_host_s_harnesses_are_listed(hosts: Hosts) -> None:
    for name in HOSTS:
        script_claude(hosts.shell(name))

    listed = await hosts.harnesses.all(ListRunnersRequest(host="thevault"))

    assert {item.host for item in listed.items} == {"thevault"}


async def test_an_unknown_host_is_refused(hosts: Hosts) -> None:
    with pytest.raises(DoesNotExist):
        await hosts.harnesses.all(ListRunnersRequest(host="nowhere"))


async def test_a_harness_that_cannot_be_asked_keeps_its_row(hosts: Hosts) -> None:
    """opencode is there but its service is not: its row stays, and its health says what could
    not be asked — a listing that dropped it would hide a harness that is installed."""
    shell = hosts.shell("local")
    shell.answer(["opencode", "--version"], "2.1.4")

    listed = await hosts.harnesses.all(ListRunnersRequest(host="local"))

    [opencode] = [item for item in listed.items if item.runner == "opencode"]
    assert opencode.health.installed is True
    assert opencode.models == []
    assert any("models" in problem for problem in opencode.health.problems)
    assert listed.problems == []


async def test_a_quota_is_what_the_dispatcher_saw(hosts: Hosts) -> None:
    script_claude(hosts.shell("local"))
    harnesses = hosts.harnesses
    harnesses.limited("local", "claude-code", LIMIT)

    listed = await harnesses.all(ListRunnersRequest(host="local"))

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert claude.health.limited_until == LIMIT


# ---------------------------------------------------------------------------------------------
# Installing
# ---------------------------------------------------------------------------------------------


async def test_an_install_runs_the_runner_s_own_argv(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    shell.answer(["claude", "install", "2.0.2"], "installed 2.0.2\n")
    shell.answer(["claude", "--version"], "2.0.2 (Claude Code)")

    installed = await hosts.harnesses.install(
        InstallRunnerRequest(host="local", runner="claude-code", version="2.0.2")
    )

    assert ["claude", "install", "2.0.2"] in shell.runs
    assert installed.version == "2.0.2 (Claude Code)"
    assert "installed 2.0.2" in installed.output


async def test_an_update_without_a_version_updates(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)

    await hosts.harnesses.install(InstallRunnerRequest(host="local", runner="claude-code"))

    assert ["claude", "update"] in shell.runs


async def test_opencode_s_install_restarts_its_service(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_opencode(shell)

    await hosts.harnesses.install(
        InstallRunnerRequest(host="local", runner="opencode", version="2.1.5")
    )

    assert ["opencode", "upgrade", "2.1.5"] in shell.runs
    assert ["opencode", "service", "restart"] in shell.runs


@pytest.mark.parametrize(
    "version", ["1.2; rm -rf /", "--help", "--version", "-rf", "-x", "--", "1.2 3", ""]
)
async def test_a_bad_version_is_refused_before_anything_runs(hosts: Hosts, version: str) -> None:
    """A version is letters, digits, dots and dashes, and it starts with one of the first two: a
    leading dash is an option to the harness's own program, never a version."""
    shell = hosts.shell("local")
    script_claude(shell)

    with pytest.raises(NotAllowed):
        await hosts.harnesses.install(
            InstallRunnerRequest(host="local", runner="claude-code", version=version)
        )

    assert shell.runs == []


async def test_an_update_is_refused_while_a_session_runs(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    harnesses = hosts.harnesses
    harnesses.started("local", "claude-code", "s-1")

    with pytest.raises(NotAllowed):
        await harnesses.install(InstallRunnerRequest(host="local", runner="claude-code"))

    assert harnesses.running("local", "claude-code") == 1
    harnesses.ended("local", "claude-code", "s-1")
    assert harnesses.running("local", "claude-code") == 0
    await harnesses.install(InstallRunnerRequest(host="local", runner="claude-code"))
    assert ["claude", "update"] in shell.runs


async def test_an_install_s_output_is_kept_by_characters(hosts: Hosts) -> None:
    """A long install streams thousands of chunks: the tail is the end of what it said, not the
    last few chunks of it."""
    shell = hosts.shell("local")
    script_claude(shell)
    said = "x" * (TAIL * 2) + "done\n"
    shell.answer(["claude", "install", "2.0.2"], said)

    installed = await hosts.harnesses.install(
        InstallRunnerRequest(host="local", runner="claude-code", version="2.0.2")
    )

    assert len(installed.output) == TAIL
    assert installed.output.endswith("done\n")


async def test_a_runner_udl_cannot_make_is_a_problem_not_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runner whose settings do not fit it is listed as a problem, and the others are still
    listed."""
    shells = {name: ScriptedShell(host(name)) for name in HOSTS}

    def shell_for(found: Host, *_args: object) -> ScriptedShell:
        return shells[found.name]

    monkeypatch.setattr("udl.hosts.manager.shell_for", shell_for)
    service = UDLService(
        settings(tmp_path, integrations={"claude-code": {"no_such_option": 1}}),
        registry=PluginRegistry.discover(builtin_only=True),
        clock=FakeClock(),
    )
    async with service:
        await service.db.upsert_record(host("local"))

        listed = await Harnesses(service).all(ListRunnersRequest(host="local"))

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert claude.health.installed is False
    assert any("no_such_option" in problem for problem in claude.health.problems)
    assert len(claude.health.problems) == 1
    assert listed.problems == []
    assert any(item.runner == "command" for item in listed.items)


async def test_a_runner_that_cannot_answer_is_a_problem_in_its_row(
    hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`models()` may raise ToolUnavailable (opencode's API is not up): the row stays, with its
    health's problems saying what failed — not a crash, and not a gap in the listing."""
    script_claude(hosts.shell("local"))
    runner = await hosts.harnesses.runner("local", "claude-code")

    async def unavailable(_: AnAgentRunner) -> list[RunnerModel]:
        raise ToolUnavailable("its service is not running")

    monkeypatch.setattr(type(runner), "models", unavailable)

    listed = await hosts.harnesses.all(ListRunnersRequest(host="local"))

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert claude.models == []
    assert any("its service is not running" in problem for problem in claude.health.problems)
    assert listed.problems == []


async def test_harness_health_and_models_are_remembered_until_fresh(hosts: Hosts) -> None:
    """45.38: a harness is not asked again while its answer is remembered; `fresh` asks anew."""
    shell = hosts.shell("local")
    script_claude(shell)
    await hosts.harnesses.all(ListRunnersRequest(host="local"))
    asked = len(shell.runs)
    await hosts.harnesses.all(ListRunnersRequest(host="local"))
    assert len(shell.runs) == asked
    await hosts.harnesses.all(ListRunnersRequest(host="local", fresh=True))
    assert len(shell.runs) > asked


async def test_a_slow_first_read_is_still_being_read_not_a_problem(
    hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """45.38: waiting past the five seconds says it is still being read, with `renewing`."""
    script_claude(hosts.shell("local"))

    clock = hosts.service.clock
    assert isinstance(clock, FakeClock)

    async def slow(self: Harnesses, host: str, name: str, sign_in: str) -> RunnerHealth:
        if name == "claude-code":
            await clock.sleep(timedelta(seconds=60))
        return await Harnesses._load_health(  # pyright: ignore[reportPrivateUsage]
            self, host, name, sign_in
        )

    monkeypatch.setattr(Harnesses, "_load_health", slow)
    waiting = asyncio.create_task(hosts.harnesses.all(ListRunnersRequest(host="local")))
    await clock.asleep(1)
    await clock.advance(timedelta(seconds=5))
    await clock.asleep(1)
    await clock.advance(timedelta(seconds=5))
    listed = await asyncio.wait_for(waiting, timeout=5)

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert claude.health.installed is False
    assert claude.health.detail == "still being read"
    assert claude.health.problems == []
    assert listed.renewing is True


async def test_changes_forget_only_their_own_harness(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """45.38: installing or changing a sign-in forgets that harness, and leaves the others."""
    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    script_claude(hosts.shell("thevault"))
    script_opencode(hosts.shell("local"))
    memory = hosts.service.memory

    async def seed(*keys: tuple[str, ...]) -> None:
        async def answer_models() -> list[RunnerModel]:
            return []

        async def answer_health() -> RunnerHealth:
            return RunnerHealth(installed=True, signed_in=True, version="x")

        for key in keys:
            if key[3] == "models":
                await memory.runner_models.read(key, answer_models, ttl=timedelta(minutes=10))
            else:
                await memory.runner_health.read(key, answer_health, ttl=timedelta(minutes=10))

    local_claude = ("runner", "local", "claude-code")
    local_opencode = ("runner", "local", "opencode")
    remote_claude = ("runner", "thevault", "claude-code")

    await seed(
        (*local_claude, "health", "Default"),
        (*local_claude, "models"),
        (*local_opencode, "health", "Default"),
        (*remote_claude, "health", "Default"),
    )
    await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    left = set(memory.runner_health._entries) | set(memory.runner_models._entries)  # pyright: ignore[reportPrivateUsage]
    assert not any(key[:3] == local_claude for key in left)
    assert any(key[:3] == local_opencode for key in left)
    assert any(key[:3] == remote_claude for key in left)

    await seed((*local_claude, "health", "Work"), (*local_claude, "models"))
    await hosts.harnesses.rename_sign_in(
        RenameSignInRequest(host="local", runner="claude-code", name="Work", new_name="Office")
    )
    left = set(memory.runner_health._entries) | set(memory.runner_models._entries)  # pyright: ignore[reportPrivateUsage]
    assert not any(key[:3] == local_claude for key in left)
    assert any(key[:3] == local_opencode for key in left)

    await seed((*local_claude, "health", "Office"), (*local_claude, "models"))
    await hosts.harnesses.remove_sign_in(
        RemoveSignInRequest(host="local", runner="claude-code", name="Office")
    )
    left = set(memory.runner_health._entries) | set(memory.runner_models._entries)  # pyright: ignore[reportPrivateUsage]
    assert not any(key[:3] == local_claude for key in left)
    assert any(key[:3] == local_opencode for key in left)

    await seed((*local_claude, "health", "Default"), (*local_claude, "models"))
    await hosts.harnesses.install(InstallRunnerRequest(host="local", runner="claude-code"))
    left = set(memory.runner_health._entries) | set(memory.runner_models._entries)  # pyright: ignore[reportPrivateUsage]
    assert not any(key[:3] == local_claude for key in left)
    assert any(key[:3] == local_opencode for key in left)

    await seed((*local_claude, "health", "Default"), (*local_claude, "models"))
    await hosts.harnesses.logout(
        LogoutRunnerRequest(host="local", runner="claude-code", confirm="local/claude-code")
    )
    left = set(memory.runner_health._entries) | set(memory.runner_models._entries)  # pyright: ignore[reportPrivateUsage]
    assert not any(key[:3] == local_claude for key in left)
    assert any(key[:3] == local_opencode for key in left)


async def test_two_people_with_different_sign_in_rights_ask_only_for_what_they_may_see(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """45.38: the person with fewer rights asking first does not read or keep a hidden sign-in."""
    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    memory = hosts.service.memory
    work_key = ("runner", "local", "claude-code", "health", "Work")

    fewer, _ = await hosts.harnesses._sign_ins_for(  # pyright: ignore[reportPrivateUsage]
        "local",
        "claude-code",
        allowed=frozenset({"sign_in:local/claude-code/Default"}),
        checked=True,
    )
    assert [one.name for one in fewer] == ["Default"]
    assert work_key not in memory.runner_health._entries  # pyright: ignore[reportPrivateUsage]

    both, _ = await hosts.harnesses._sign_ins_for(  # pyright: ignore[reportPrivateUsage]
        "local",
        "claude-code",
        allowed=frozenset({"sign_in:local/claude-code/Default", "sign_in:local/claude-code/Work"}),
        checked=True,
    )
    assert [one.name for one in both] == ["Default", "Work"]
    assert work_key in memory.runner_health._entries  # pyright: ignore[reportPrivateUsage]


async def test_a_harness_that_never_answers_keeps_its_row(hosts: Hosts) -> None:
    """A harness that runs past its timeout costs only its own row: the listing says it could not
    be asked, and every other harness is still listed."""
    shell = hosts.shell("local")
    script_claude(shell)
    shell.never(["claude", "--version"])

    listed = await hosts.harnesses.all(ListRunnersRequest(host="local"))

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert claude.health.installed is False
    assert any("did not answer in 30s" in problem for problem in claude.health.problems)
    assert any(item.runner == "command" for item in listed.items)


async def test_a_runner_whose_health_fails_keeps_its_row(
    hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A health check that cannot answer at all is the row's problem, not a vanished harness."""
    script_claude(hosts.shell("local"))
    runner = await hosts.harnesses.runner("local", "claude-code")

    async def broken(_: AnAgentRunner) -> RunnerHealth:
        raise PluginError("its doctor crashed")

    monkeypatch.setattr(type(runner), "health", broken)

    listed = await hosts.harnesses.all(ListRunnersRequest(host="local"))

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert claude.health.installed is False
    assert any("its doctor crashed" in problem for problem in claude.health.problems)
    assert listed.problems == []


async def test_a_failure_with_no_message_says_so(
    hosts: Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure that says nothing is still a problem a person can read."""
    script_claude(hosts.shell("local"))
    runner = await hosts.harnesses.runner("local", "claude-code")

    async def silent(_: AnAgentRunner) -> RunnerHealth:
        raise PluginError("")

    monkeypatch.setattr(type(runner), "health", silent)

    listed = await hosts.harnesses.all(ListRunnersRequest(host="local"))

    [claude] = [item for item in listed.items if item.runner == "claude-code"]
    assert any("it failed without saying why" in problem for problem in claude.health.problems)


# ---------------------------------------------------------------------------------------------
# Setting up
# ---------------------------------------------------------------------------------------------


async def test_a_setup_writes_the_policies_and_the_agent_files(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_opencode(shell)

    setup = await hosts.harnesses.setup(
        SetupRunnerRequest(host="local", runner="opencode"), roles=["implementer", "reviewer"]
    )

    policies = shell.files["$HOME/.config/opencode/opencode.json"]
    assert "shell:git push *" in policies
    assert "shell:gh pr merge *" in policies
    assert set(setup.files) == {
        "$HOME/.config/opencode/opencode.json",
        "$HOME/.config/opencode/agents/udl-implementer.md",
        "$HOME/.config/opencode/agents/udl-reviewer.md",
    }
    assert (
        "udl's implementer agent" in shell.files["$HOME/.config/opencode/agents/udl-implementer.md"]
    )


async def test_a_setup_keeps_a_provider_key_out_of_every_argv(hosts: Hosts) -> None:
    """A key goes to the service's own credential store, so no command on the host carries it: not
    even when the service cannot be reached and the setup fails."""
    shell = hosts.shell("local")
    script_opencode(shell)

    with pytest.raises(ToolUnavailable, match="service is not running"):
        await hosts.harnesses.setup(
            SetupRunnerRequest(host="local", runner="opencode"),
            env={"OPENROUTER_API_KEY": "sk-secret"},
        )

    assert shell.runs  # (the files were written before the key was tried)
    assert all("sk-secret" not in " ".join(argv) for argv in shell.runs)
    assert all(not secrets for secrets in shell.secret_envs)  # (no key is handed to a command)


async def test_a_harness_that_enforces_its_own_guards_needs_no_files(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)

    setup = await hosts.harnesses.setup(
        SetupRunnerRequest(host="local", runner="claude-code"), roles=["implementer"]
    )

    assert setup.files == []
    assert setup.guards is True


async def test_a_setup_says_whether_the_guards_are_in_place(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_opencode(shell)

    before = await hosts.harnesses.setup(SetupRunnerRequest(host="local", runner="opencode"))

    assert before.guards is True  # (the file it wrote is what `guards()` reads)


# ---------------------------------------------------------------------------------------------
# Signing in
# ---------------------------------------------------------------------------------------------


async def test_a_sign_in_is_relayed_end_to_end(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    shell.says = ("Open https://claude.ai/oauth?code=abc and paste the code\n",)

    harnesses = hosts.harnesses  # (one manager: an attempt outlives the call that started it)
    started = await harnesses.login(StartLoginRequest(host="local", runner="claude-code"))

    assert shell.starts == [["claude", "auth", "login"]]
    assert "https://claude.ai/oauth" in started.prompt
    assert started.expects == "code"
    assert started.done is False
    answered = await harnesses.reply(LoginReplyRequest(id=started.id, text="abc-123"))
    assert shell.interactions[0].written == ["abc-123"]
    assert answered.done is False  # (it is still waiting for the harness to end)
    await asyncio.sleep(0)  # (the watcher ends it: the script's exit code is 0)
    await asyncio.sleep(0)
    status = await harnesses.status(LoginStatusRequest(id=started.id))
    assert status.attempt.done is True
    assert status.attempt.ok is True


async def test_a_sign_in_that_is_not_driven_says_the_command(hosts: Hosts) -> None:
    """A CLI udl does not know signs in its own way: the answer is the exact command, not a
    failure (and not a substring of the runner's name)."""
    started = await hosts.harnesses.login(StartLoginRequest(host="local", runner="command"))

    assert started.done is True
    assert started.ok is False
    assert started.command == "my-harness"
    assert "my-harness" in started.prompt


async def test_one_sign_in_runs_per_host_and_runner(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    shell.says = ("Open https://claude.ai/oauth and paste the code\n",)
    harnesses = hosts.harnesses
    await harnesses.login(StartLoginRequest(host="local", runner="claude-code"))

    with pytest.raises(NotAllowed):
        await harnesses.login(StartLoginRequest(host="local", runner="claude-code"))

    await harnesses.stop()


async def test_a_sign_in_that_times_out_is_ended(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    shell.says = ("Open https://claude.ai/oauth and paste the code\n",)
    harnesses = hosts.harnesses
    started = await harnesses.login(StartLoginRequest(host="local", runner="claude-code"))
    clock = hosts.service.clock
    assert isinstance(clock, FakeClock)

    await clock.advance(timedelta(minutes=11))
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert shell.interactions[0].closed is True
    status = await harnesses.status(LoginStatusRequest(id=started.id))
    assert status.attempt.done is True
    assert status.attempt.ok is False


async def test_a_finished_attempt_is_forgotten_when_the_next_starts(hosts: Hosts) -> None:
    """An attempt ends after ten minutes, and is forgotten: a host can be signed in again
    without the ended attempt holding its place."""
    shell = hosts.shell("local")
    script_claude(shell)
    harnesses = hosts.harnesses
    first = await harnesses.login(StartLoginRequest(host="local", runner="claude-code"))
    shell.interactions[0].exit_code = 0
    await shell.interactions[0].close()  # (the script ends)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert (await harnesses.status(LoginStatusRequest(id=first.id))).attempt.done is True

    second = await harnesses.login(StartLoginRequest(host="local", runner="claude-code"))

    assert second.id != first.id
    with pytest.raises(DoesNotExist):
        await harnesses.status(LoginStatusRequest(id=first.id))


@pytest.mark.parametrize(
    "said",
    [
        "Claude Code is ready. No errors found.\n",
        "Claude Code \u2014 sign in here:\n",
        "opencode 2.1.4: signed in.\n",
    ],
)
async def test_a_prompt_that_names_the_harness_is_not_asking_for_a_code(
    hosts: Hosts, said: str
) -> None:
    """`opencode` and `Claude Code` are not a code: only a harness asking for one says so."""
    shell = hosts.shell("local")
    script_claude(shell)
    shell.says = (said,)

    started = await hosts.harnesses.login(StartLoginRequest(host="local", runner="claude-code"))

    assert started.expects == "none"
    await hosts.harnesses.stop()


@pytest.mark.parametrize(
    "said",
    [
        "Paste the code here:\n",
        "Enter code: ",
        "your code: ",
        "Code: ",
    ],
)
async def test_a_harness_asking_for_a_code_says_so(hosts: Hosts, said: str) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    shell.says = (said,)

    started = await hosts.harnesses.login(StartLoginRequest(host="local", runner="claude-code"))

    assert started.expects == "code"
    await hosts.harnesses.stop()


async def test_an_unknown_sign_in_is_refused(hosts: Hosts) -> None:
    with pytest.raises(DoesNotExist):
        await hosts.harnesses.status(LoginStatusRequest(id="nope"))


# ---------------------------------------------------------------------------------------------
# Signing out
# ---------------------------------------------------------------------------------------------


async def test_a_sign_out_needs_the_host_and_runner(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_claude(shell)
    harnesses = hosts.harnesses

    with pytest.raises(NotAllowed):
        await harnesses.logout(
            LogoutRunnerRequest(host="local", runner="claude-code", confirm="local")
        )
    assert ["claude", "auth", "logout"] not in shell.runs

    signed_out = await harnesses.logout(
        LogoutRunnerRequest(host="local", runner="claude-code", confirm="local/claude-code")
    )
    assert signed_out.signed_out is True
    assert ["claude", "auth", "logout"] in shell.runs


async def test_opencode_s_sign_out_names_every_account(hosts: Hosts) -> None:
    shell = hosts.shell("local")
    script_opencode(shell)

    await hosts.harnesses.logout(
        LogoutRunnerRequest(host="local", runner="opencode", confirm="local/opencode")
    )

    assert ["opencode", "auth", "logout", "openrouter", "me@example.com"] in shell.runs


# ---------------------------------------------------------------------------------------------
# The operations orch offers
# ---------------------------------------------------------------------------------------------


def orch_operations() -> dict[str, Operation]:
    """The operations orch adds, as the registry offers them (by their full names)."""
    plugins = PluginRegistry()
    plugins.register(APPS, Orch)
    found = OperationRegistry.discover(plugins)
    return {operation.name: operation for operation in found.in_namespace("orch")}


def test_orch_offers_the_harness_operations() -> None:
    # (Not that they are the last ones: orch's catalogue (26.6) comes after them.)
    offered = [name for name in orch_operations() if "runner" in name]
    assert offered == [
        "orch_list_runners",
        "orch_runner_install",
        "orch_runner_setup",
        "orch_runner_login",
        "orch_runner_login_reply",
        "orch_runner_login_status",
        "orch_runner_logout",
    ]


def test_a_harness_s_operations_are_udl_orch_runners_commands() -> None:
    paths = {
        name: operation.cli.path if operation.cli is not None else None
        for name, operation in orch_operations().items()
    }

    assert paths["orch_list_runners"] == ("orch", "runners")
    assert paths["orch_runner_install"] == ("orch", "runners", "install")
    assert paths["orch_runner_logout"] == ("orch", "runners", "logout")


def test_the_runners_command_lists_them_rather_than_showing_its_group_help(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`udl orch runners` and `udl orch runners --host local` both print the table: the listing
    sits at the group's own path, which is also where its install, setup and sign-in live."""
    shells = {name: ScriptedShell(host(name)) for name in HOSTS}

    def shell_for(found: Host, *_args: object) -> ScriptedShell:
        return shells[found.name]

    monkeypatch.setattr("udl.hosts.manager.shell_for", shell_for)
    script_claude(shells["local"])
    harness = Harness(tmp_path)
    harness.registry = PluginRegistry.discover(builtin_only=True)
    harness.registry.register(APPS, Orch)

    async def seed() -> None:
        async with harness.service() as service:
            for name in HOSTS:
                await service.db.upsert_record(host(name))

    asyncio.run(seed())

    everyone = CLI(harness)("orch", "runners")
    local = CLI(harness)("orch", "runners", "--host", "local")
    local_json = CLI(harness)("orch", "runners", "--host", "local", "--json")

    for listed_table in (everyone, local):
        assert listed_table.exit_code == 0, listed_table.output
        assert "Usage:" not in listed_table.stdout  # (it is the listing, not the group's help)
        assert "claude-code" in listed_table.stdout
    assert {name for name in HOSTS if name in everyone.stdout} == set(HOSTS)
    assert {name for name in HOSTS if name in local.stdout} == {"local"}
    assert local_json.exit_code == 0, local_json.output
    listed = json.loads(local_json.stdout)
    assert {item["host"] for item in listed["items"]} == {"local"}
    assert {item["runner"] for item in listed["items"]} >= {"claude-code", "command", "opencode"}
    assert listed["problems"] == []


def test_a_sign_in_is_never_an_mcp_tool() -> None:
    hints = {name: operation.hints for name, operation in orch_operations().items()}

    assert hints["orch_runner_login"].mcp is False
    assert hints["orch_runner_login_reply"].mcp is False
    assert hints["orch_runner_logout"].mcp is True
    assert hints["orch_runner_logout"].destructive is True


# ---------------------------------------------------------------------------------------------
# Named sign-ins (62.12)
# ---------------------------------------------------------------------------------------------


def _use_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Make `Path.home()` answer `home` in a test."""

    def fake_home() -> Path:
        return home

    monkeypatch.setattr(Path, "home", fake_home)


async def test_a_named_sign_in_gets_its_own_folder_and_variables(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work Plan")
    )
    assert Path(made.folder).parent == (
        tmp_path / ".local" / "share" / "udl" / "sign-ins" / "claude-code"
    )
    assert re.fullmatch(r"s-[0-9a-f]{8}", Path(made.folder).name)
    folder = Path(made.folder)
    assert await asyncio.to_thread(folder.is_dir)
    mode = await asyncio.to_thread(lambda: folder.stat().st_mode & 0o777)
    assert mode == 0o700
    # Two named sign-ins, each with its own folder, and no variable of one reaching the other.
    await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Personal")
    )
    work = await hosts.harnesses.runner("local", "claude-code", "Work Plan")
    personal = await hosts.harnesses.runner("local", "claude-code", "Personal")
    await work.health()
    assert hosts.shell("local").envs[-1] == {"CLAUDE_CONFIG_DIR": made.folder}
    await personal.health()
    assert (
        hosts.shell("local")
        .envs[-1]["CLAUDE_CONFIG_DIR"]
        .startswith(str(tmp_path / ".local" / "share" / "udl" / "sign-ins" / "claude-code" / "s-"))
    )
    assert hosts.shell("local").envs[-1]["CLAUDE_CONFIG_DIR"] != made.folder


async def test_a_named_sign_in_missing_is_refused_not_default(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    with pytest.raises(DoesNotExist):
        await hosts.harnesses.runner("local", "claude-code", "Gone")


async def test_names_with_spaces_work_and_dotdot_slash_and_long_are_refused(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work Plan")
    )
    assert made.name == "Work Plan"
    from pydantic import ValidationError

    for bad in ("..", "a/b", "x" * 200):
        with pytest.raises(ValidationError, match=r"String should|sign-in"):
            AddSignInRequest(host="local", runner="claude-code", name=bad)
    with pytest.raises(NotAllowed):
        await hosts.harnesses.add_sign_in(
            AddSignInRequest(host="local", runner="claude-code", name="Default")
        )


async def test_a_runner_without_the_capability_keeps_its_one(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_home(monkeypatch, tmp_path)
    with pytest.raises(NotAllowed):
        await hosts.harnesses.add_sign_in(
            AddSignInRequest(host="local", runner="command", name="Work")
        )


async def test_rename_keeps_the_folder_and_follows_agents(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.db.records import RecordQuery
    from udl.plugins.apps.orch import records as orch_records

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    agent = orch_records.Agent(name="a1", title="A1", runner="claude-code", sign_ins=["Work"])
    await hosts.service.db.upsert_record(agent)
    renamed = await hosts.harnesses.rename_sign_in(
        RenameSignInRequest(host="local", runner="claude-code", name="Work", new_name="Office")
    )
    assert renamed.folder == made.folder
    assert await asyncio.to_thread(Path(renamed.folder).is_dir)
    saved = await hosts.service.db.list_records(
        orch_records.Agent, RecordQuery(where={"name": "a1"})
    )
    assert saved[0].sign_ins == ["Office"]


async def test_remove_refuses_while_an_agent_uses_it_and_force_removes(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import records as orch_records

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    await hosts.service.db.upsert_record(
        orch_records.Agent(name="a1", title="A1", runner="claude-code", sign_ins=["Work"])
    )
    with pytest.raises(NotAllowed) as refused:
        await hosts.harnesses.remove_sign_in(
            RemoveSignInRequest(host="local", runner="claude-code", name="Work")
        )
    assert "a1" in str(refused.value)
    assert await asyncio.to_thread(Path(made.folder).is_dir)
    removed = await hosts.harnesses.remove_sign_in(
        RemoveSignInRequest(host="local", runner="claude-code", name="Work", force=True)
    )
    assert removed.removed
    assert not await asyncio.to_thread(Path(made.folder).exists)


async def test_logout_keeps_the_folder_and_sign_in_uses_its_variables(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    attempt = await hosts.harnesses.login(
        StartLoginRequest(host="local", runner="claude-code", sign_in="Work")
    )
    assert attempt.sign_in == "Work"
    assert hosts.shell("local").envs[-1] == {"CLAUDE_CONFIG_DIR": made.folder}
    await hosts.harnesses.logout(
        LogoutRunnerRequest(
            host="local", runner="claude-code", confirm="local/claude-code/Work", sign_in="Work"
        )
    )
    assert await asyncio.to_thread(Path(made.folder).is_dir)
    listed = await hosts.harnesses.list_sign_ins(
        ListSignInsRequest(host="local", runner="claude-code")
    )
    assert [one.name for one in listed.items] == ["Default", "Work"]


async def test_the_harness_auth_variables_are_dropped_for_a_named_sign_in(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.runners.base import signed_in_shell

    _use_home(monkeypatch, tmp_path)
    shell = hosts.shell("local")
    wrapped = signed_in_shell(
        shell,
        variable="CLAUDE_CONFIG_DIR",
        folder=str(tmp_path / "folder"),
        drop=frozenset({"ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"}),
    )
    await wrapped.run(
        ["claude", "--version"],
        env={"ANTHROPIC_API_KEY": "inherited", "CLAUDE_CODE_OAUTH_TOKEN": "inherited"},
    )
    assert shell.envs[-1]["CLAUDE_CONFIG_DIR"] == str(tmp_path / "folder")
    assert "ANTHROPIC_API_KEY" not in shell.envs[-1]
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in shell.envs[-1]


async def test_a_sign_in_folder_with_a_tilde_is_expanded_and_a_bad_one_is_refused(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.runners.records import SignIn

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    folder = tmp_path / "expanded"
    folder.mkdir()
    await hosts.service.db.upsert_record(
        SignIn(machine="local", harness="claude-code", name="Old", folder="~/expanded")
    )
    runner = await hosts.harnesses.runner("local", "claude-code", "Old")
    await runner.health()
    assert hosts.shell("local").envs[-1]["CLAUDE_CONFIG_DIR"] == str(folder)
    with pytest.raises(ValueError, match="absolute path"):
        SignIn(machine="local", harness="claude-code", name="Bad", folder="relative")


async def test_sign_ins_are_listed_by_how_few_agents_use_them(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import records as orch_records

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    for name in ("Used", "Free"):
        await hosts.harnesses.add_sign_in(
            AddSignInRequest(host="local", runner="claude-code", name=name)
        )
    await hosts.service.db.upsert_record(
        orch_records.Agent(name="a1", title="A1", runner="claude-code", sign_ins=["Used", "Free"])
    )
    listed = await hosts.harnesses.list_sign_ins(
        ListSignInsRequest(host="local", runner="claude-code")
    )
    assert [one.name for one in listed.items] == ["Default", "Free", "Used"]


async def test_a_folder_through_a_link_is_refused_and_left_alone(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets as secrets_module

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    target = tmp_path / "target"
    base = tmp_path / ".local" / "share" / "udl" / "sign-ins" / "claude-code"
    base.mkdir(parents=True)
    link = base / "s-12345678"
    link.symlink_to(target, target_is_directory=True)

    def _token_hex(_size: int) -> str:
        return "12345678"

    monkeypatch.setattr(secrets_module, "token_hex", _token_hex)
    with pytest.raises(NotAllowed, match="link"):
        await hosts.harnesses.add_sign_in(
            AddSignInRequest(host="local", runner="claude-code", name="Work")
        )
    assert not target.exists()


async def test_rename_follows_sessions_and_remove_refuses_a_running_one(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import records as orch_records
    from udl.plugins.apps.orch.agents import SessionState

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    await hosts.service.db.upsert_record(
        orch_records.Agent(name="a1", title="A1", runner="claude-code", sign_ins=["Work"])
    )
    from udl.plugins.runners.base import SessionRef

    session = await hosts.service.db.upsert_record(
        orch_records.AgentSession(
            agent="a1",
            project="udl",
            ref=SessionRef(runner="claude-code", id="s1", cwd="/w", host="local"),
            sign_in="Work",
            state=SessionState.RUNNING,
        )
    )
    await hosts.harnesses.rename_sign_in(
        RenameSignInRequest(host="local", runner="claude-code", name="Work", new_name="Office")
    )
    from udl.db.records import RecordQuery

    found = await hosts.service.db.list_records(
        orch_records.AgentSession, RecordQuery(where={"agent": "a1"})
    )
    assert [one.sign_in for one in found if one.id == session.id] == ["Office"]
    with pytest.raises(NotAllowed, match="in use"):
        await hosts.harnesses.remove_sign_in(
            RemoveSignInRequest(host="local", runner="claude-code", name="Office", force=True)
        )


async def test_rename_follows_sessions_even_after_the_agents_list_changed(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import records as orch_records
    from udl.plugins.apps.orch.agents import SessionState
    from udl.plugins.runners.base import SessionRef

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    session = await hosts.service.db.upsert_record(
        orch_records.AgentSession(
            agent="gone",
            project="udl",
            ref=SessionRef(runner="claude-code", id="s1", cwd="/w", host="local"),
            sign_in="Work",
            state=SessionState.RUNNING,
        )
    )
    await hosts.harnesses.rename_sign_in(
        RenameSignInRequest(host="local", runner="claude-code", name="Work", new_name="Office")
    )
    from udl.db.records import RecordQuery

    found = await hosts.service.db.list_records(
        orch_records.AgentSession, RecordQuery(where={"agent": "gone"})
    )
    assert [one.sign_in for one in found if one.id == session.id] == ["Office"]


async def test_default_sign_in_lists_the_agents_with_no_list(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.apps.orch import records as orch_records

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    await hosts.service.db.upsert_record(
        orch_records.Agent(name="plain", title="Plain", runner="claude-code")
    )
    listed = await hosts.harnesses.list_sign_ins(
        ListSignInsRequest(host="local", runner="claude-code")
    )
    default = next(one for one in listed.items if one.name == "Default")
    assert default.agents == ["plain"]


async def test_a_link_above_udl_sign_ins_is_not_refused(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets as secrets_module

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    real = tmp_path / "real"
    real.mkdir()
    linked_home = tmp_path / "home-link"
    linked_home.symlink_to(real, target_is_directory=True)
    monkeypatch.setattr(Path, "home", lambda: linked_home)

    def _token_hex(_size: int) -> str:
        return "12345678"

    monkeypatch.setattr(secrets_module, "token_hex", _token_hex)
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    assert await asyncio.to_thread(Path(made.folder).is_dir)


async def test_the_folder_script_checks_every_part_for_links_and_keeps_names_whole(
    hosts: Hosts, tmp_path: Path
) -> None:
    from udl.hosts.shell import LocalShell

    found = Host.local(str(tmp_path))
    shell = LocalShell(found)
    harnesses = Harnesses(hosts.service)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    linked_root = tmp_path / "linked"
    (linked_root / ".local" / "share" / "udl").mkdir(parents=True)
    (linked_root / ".local" / "share" / "udl" / "sign-ins").symlink_to(
        outside, target_is_directory=True
    )
    folder = str(linked_root / ".local" / "share" / "udl" / "sign-ins" / "claude-code" / "s-1")
    with pytest.raises(NotAllowed, match="link"):
        await harnesses._make_folder(found, shell, folder)  # pyright: ignore[reportPrivateUsage]
    assert not (outside / "claude-code").exists()

    base = tmp_path / ".local" / "share" / "udl" / "sign-ins"
    base.mkdir(parents=True)
    harness = base / "claude-code"
    harness.symlink_to(outside, target_is_directory=True)
    with pytest.raises(NotAllowed, match="link"):
        await harnesses._make_folder(  # pyright: ignore[reportPrivateUsage]
            found, shell, str(harness / "s-1")
        )
    with pytest.raises(NotAllowed, match="link"):
        await harnesses._remove_folder(  # pyright: ignore[reportPrivateUsage]
            found, shell, str(harness / "s-1")
        )
    assert not (outside / "s-1").exists()
    assert (outside / "keep").exists()

    harness.unlink()
    harness.mkdir()
    last = harness / "s-1"
    last.symlink_to(outside, target_is_directory=True)
    with pytest.raises(NotAllowed, match="link"):
        await harnesses._make_folder(  # pyright: ignore[reportPrivateUsage]
            found, shell, str(last)
        )
    with pytest.raises(NotAllowed, match="link"):
        await harnesses._remove_folder(  # pyright: ignore[reportPrivateUsage]
            found, shell, str(last)
        )
    assert (outside / "keep").exists()

    spaced = harness / 'Work\'s "sign in"'
    await harnesses._make_folder(found, shell, str(spaced))  # pyright: ignore[reportPrivateUsage]
    assert await asyncio.to_thread(spaced.is_dir)
    await harnesses._remove_folder(found, shell, str(spaced))  # pyright: ignore[reportPrivateUsage]
    assert not await asyncio.to_thread(spaced.exists)
    assert (outside / "keep").exists()


async def test_opencode_keeps_tool_credentials_for_its_agents() -> None:
    from udl.plugins.runners.opencode import OpenCode

    kept = {"GITHUB_TOKEN", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "GOOGLE_CLOUD_PROJECT"}
    assert kept.isdisjoint(OpenCode.auth_variables)
    assert "OPENAI_API_KEY" in OpenCode.auth_variables


async def test_a_new_sign_in_that_is_signed_in_reports_nothing(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets as secrets_module

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))

    def token_hex(_size: int = 8) -> str:
        return "12345678"

    monkeypatch.setattr(secrets_module, "token_hex", token_hex)
    folder = str(tmp_path / ".local/share/udl/sign-ins/claude-code/s-12345678")
    hosts.shell("local").answer_in(
        folder,
        ["claude", "auth", "status"],
        '{"loggedIn": true, "email": "work@example.com", "subscriptionType": "max"}',
    )
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    assert made.signed_in is True
    assert made.notice == ""
    assert made.offer_sign_out is False


async def test_a_new_sign_in_that_changed_another_is_said_on_both(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets as secrets_module

    from udl.db.records import RecordQuery
    from udl.plugins.runners.records import SignIn

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))
    shell = hosts.shell("local")
    ids = iter(["aaaa", "bbbb"])

    def token_hex(_size: int = 8) -> str:
        return next(ids)

    monkeypatch.setattr(secrets_module, "token_hex", token_hex)
    work = str(tmp_path / ".local/share/udl/sign-ins/claude-code/s-aaaa")
    personal = str(tmp_path / ".local/share/udl/sign-ins/claude-code/s-bbbb")
    shell.answer_in_sequence(
        work,
        ["claude", "auth", "status"],
        [
            '{"loggedIn": true, "email": "work@example.com"}',
            '{"loggedIn": true, "email": "work@example.com"}',
            '{"loggedIn": false}',
        ],
    )
    shell.answer_in(
        personal,
        ["claude", "auth", "status"],
        '{"loggedIn": true, "email": "personal@example.com"}',
    )
    await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Personal")
    )
    assert "Work" in made.notice
    assert made.offer_sign_out is True
    records = await hosts.service.db.list_records(SignIn, RecordQuery(where={"name": "Work"}))
    assert records
    assert "Personal" in records[0].notice
    assert records[0].offer_sign_out is True


async def test_a_new_sign_in_whose_answer_cannot_be_read_is_said(
    hosts: Hosts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import secrets as secrets_module

    _use_home(monkeypatch, tmp_path)
    script_claude(hosts.shell("local"))

    def token_hex(_size: int = 8) -> str:
        return "12345678"

    monkeypatch.setattr(secrets_module, "token_hex", token_hex)
    folder = str(tmp_path / ".local/share/udl/sign-ins/claude-code/s-12345678")
    hosts.shell("local").folder_answers[("claude auth status", folder)] = (
        hosts.shell("local")
        .answers["claude --version"]
        .model_copy(update={"returncode": 127, "stdout": "", "stderr": "not found"})
    )
    made = await hosts.harnesses.add_sign_in(
        AddSignInRequest(host="local", runner="claude-code", name="Work")
    )
    assert "could not read" in made.notice
    assert made.offer_sign_out is True
    assert made.signed_in is False


async def test_closing_and_stopping_end_a_private_opencode_server(hosts: Hosts) -> None:
    from support.opencode import FakeShell as OpenCodeShell
    from udl.plugins.runners.base import signed_in_shell
    from udl.plugins.runners.manage import _Made  # pyright: ignore[reportPrivateUsage]
    from udl.plugins.runners.opencode import OpenCode, OpenCodeOptions

    shell = OpenCodeShell()
    wrapped = signed_in_shell(
        shell,
        variable="XDG_DATA_HOME",
        folder="/sign-ins/One",
        drop=OpenCode.auth_variables,
    )
    runner = OpenCode(OpenCodeOptions(), shell=wrapped, clock=FakeClock())
    await runner._service()  # pyright: ignore[reportPrivateUsage]
    assert len(shell.started) == 1
    harnesses = hosts.harnesses
    harnesses._runners[("local", "opencode", "One")] = _Made(  # pyright: ignore[reportPrivateUsage]
        runner=runner,
        options=OpenCodeOptions(),
        host=host("local"),
    )
    await harnesses._close_sign_in_runner(  # pyright: ignore[reportPrivateUsage]
        "local", "opencode", "One"
    )
    assert shell.interactions[0].closed is True
    second = OpenCode(OpenCodeOptions(), shell=wrapped, clock=FakeClock())
    await second._service()  # pyright: ignore[reportPrivateUsage]
    harnesses._runners[("local", "opencode", "Two")] = _Made(  # pyright: ignore[reportPrivateUsage]
        runner=second,
        options=OpenCodeOptions(),
        host=host("local"),
    )
    await harnesses.stop()
    assert all(one.closed for one in shell.interactions)

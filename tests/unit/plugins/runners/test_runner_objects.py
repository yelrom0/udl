"""
--------------------------------
- test_runner_objects.py -
--------------------------------

One runner object per host and runner (27.7): the real runners keep each session's spec in
per-object state, so a turn sent through a second object cannot find the session the first one
started. Eight of the eleven fail before the fix; the settings-change and host-record ones pass on
`main`, which makes a new object every call.
"""

# System Imports
import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import settings
from support.harnesses import ScriptedShell
from support.per_object import PerObjectRunner
from udl.core.models import SetPluginSettingsRequest
from udl.core.service import UDLService
from udl.hosts.shell import Host
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.chat import ChatInfo
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import APPS, RUNNERS, PluginRegistry
from udl.plugins.runners.base import SessionSpec, TurnEnded, TurnReason
from udl.plugins.runners.manage import (
    Harnesses,
    LogoutRunnerRequest,
    RenameSignInRequest,
)
from udl.plugins.runners.records import SignIn


class Hosts:
    """A started service whose `local` host answers through a script, and one `Harnesses` (a
    second would keep its own runners, which is not what the app does)."""

    def __init__(self, service: UDLService) -> None:
        self.service = service
        self._harnesses = Harnesses(service)

    @property
    def harnesses(self) -> Harnesses:
        return self._harnesses


@pytest.fixture
async def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Hosts]:
    shell = ScriptedShell(Host.local(str(tmp_path)))

    def shell_for(found: Host, *_args: object) -> ScriptedShell:
        return shell

    monkeypatch.setattr("udl.hosts.manager.shell_for", shell_for)
    plugins = PluginRegistry.discover(builtin_only=True)
    plugins.register(RUNNERS, PerObjectRunner)
    plugins.register(APPS, Orch)
    service = UDLService(
        settings(tmp_path, integrations={"per-object": {}}),
        registry=plugins,
        clock=FakeClock(),
    )
    async with service:
        await service.db.upsert_record(Host.local(str(tmp_path)))
        yield Hosts(service)


async def test_the_same_host_and_runner_give_the_same_object(hosts: Hosts) -> None:
    """(A session's state lives on the object, so the object has to be the same one.)"""
    one = await hosts.harnesses.runner("local", "per-object")
    two = await hosts.harnesses.runner("local", "per-object")

    assert one is two


async def test_a_new_object_after_the_settings_change(hosts: Hosts) -> None:
    """(A runner whose settings changed is a runner made again, and the old object is not handed
    out for a new session.)"""
    one = await hosts.harnesses.runner("local", "per-object")

    await hosts.service.set_plugin_settings(
        SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
    )

    two = await hosts.harnesses.runner("local", "per-object")
    assert two is not one


async def test_a_chats_first_turn_reaches_the_session_it_started(hosts: Hosts) -> None:
    """(The bug: `orch_chat_start` starts on one object, the turn sends on another, and a real
    runner answers `No session`.)"""
    started = await hosts.service.call(
        "orch_chat_start", {"runner": "per-object", "directory": "/w", "text": "go"}
    )
    assert isinstance(started, ChatInfo)

    found = started
    for _ in range(200):
        read = await hosts.service.call("orch_chat_get", {"chat": started.id})
        assert isinstance(read, ChatInfo)
        found = read
        if read.turns >= 1:
            break
        await asyncio.sleep(0.01)

    assert found.last_text == "Done.", found
    assert found.state is not SessionState.FAILED, found


async def test_a_session_started_and_sent_through_two_calls(hosts: Hosts) -> None:
    """(The dispatcher's path: a session started on one call, its turn sent through the next —
    which must be the same object.)"""
    first = await hosts.harnesses.runner("local", "per-object")

    ref = await first.start(SessionSpec(cwd="/w"))
    second = await hosts.harnesses.runner("local", "per-object")
    said = [event async for event in second.send(ref, "go")]

    assert any(isinstance(event, TurnEnded) and event.text == "Done." for event in said), said


async def test_two_callers_that_arrive_together_make_one_object(hosts: Hosts) -> None:
    """(The race: two first calls, one object — else a session started on the first is unknown to
    the second.)"""
    one, two = await asyncio.gather(
        hosts.harnesses.runner("local", "per-object"),
        hosts.harnesses.runner("local", "per-object"),
    )

    assert one is two


async def test_a_changed_host_record_makes_a_new_object(hosts: Hosts) -> None:
    """(The other half of the key: the host's record, not only the options.)"""
    one = await hosts.harnesses.runner("local", "per-object")

    found = await hosts.service.hosts.get("local")
    await hosts.service.db.upsert_record(found.model_copy(update={"work_dir": "/other"}))

    two = await hosts.harnesses.runner("local", "per-object")
    assert two is not one


async def test_a_retired_object_lives_until_its_sessions_end(hosts: Hosts) -> None:
    """(A change does not break a running session: the turn goes to the object it was started on,
    even when that turn is the first call after the change.)"""
    first = await hosts.harnesses.runner("local", "per-object")
    ref = await first.start(SessionSpec(cwd="/w"))
    hosts.harnesses.started("local", "per-object", ref.id)

    await hosts.service.set_plugin_settings(
        SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
    )

    # (No `runner()` call in between: the turn itself is what settles the change.)
    mine = await hosts.harnesses.runner_for("local", "per-object", ref.id)
    said = [event async for event in mine.send(ref, "go")]
    assert any(isinstance(event, TurnEnded) and event.text == "Done." for event in said), said

    hosts.harnesses.ended("local", "per-object", ref.id)
    assert hosts.harnesses.retired("local", "per-object") is False


async def test_a_chat_s_turn_after_a_change_reaches_its_own_object(hosts: Hosts) -> None:
    """(A chat's session is on the object that started it: the settings change is settled while
    the chat is idle, and the turn after it — sent with `orch_chat_send` — still finds its
    session. The chat never calls `runner()` in between.)"""
    started = await hosts.service.call(
        "orch_chat_start", {"runner": "per-object", "directory": "/w"}
    )
    assert isinstance(started, ChatInfo)

    await hosts.service.set_plugin_settings(
        SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
    )
    sent = await hosts.service.call(
        "orch_chat_send", {"chat": str(started.id), "text": "again", "wait": False}
    )
    assert isinstance(sent, ChatInfo)

    found = sent
    for _ in range(400):
        read = await hosts.service.call("orch_chat_get", {"chat": str(started.id)})
        assert isinstance(read, ChatInfo)
        found = read
        if read.turns >= 1 and read.state is not SessionState.RUNNING:
            break
        await asyncio.sleep(0.01)

    assert found.turns == 1, found
    assert found.last_text == "Done.", found
    assert found.state is not SessionState.FAILED, found

    await hosts.service.call("orch_chat_stop", {"chat": str(started.id)})
    assert hosts.harnesses.retired("local", "per-object") is False


async def test_a_change_settled_between_start_and_started_keeps_the_session(hosts: Hosts) -> None:
    """(The window: a change settled after `start` and before `started`, with another session
    started and ended in between so `ended()` prunes the object — the session still goes to the
    object it began on, which `started` puts back.)"""
    first = await hosts.harnesses.runner("local", "per-object")
    ref = await first.start(SessionSpec(cwd="/w"))

    await hosts.service.set_plugin_settings(
        SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
    )
    second = await hosts.harnesses.runner("local", "per-object")
    assert second is not first
    # (Another session on the key, started and ended: `ended()` prunes the empty retired object.)
    other = await second.start(SessionSpec(cwd="/w"))
    hosts.harnesses.started("local", "per-object", other.id)
    hosts.harnesses.ended("local", "per-object", other.id)
    assert hosts.harnesses.retired("local", "per-object") is False

    hosts.harnesses.started("local", "per-object", ref.id, on=first)
    assert hosts.harnesses.retired("local", "per-object") is True

    mine = await hosts.harnesses.runner_for("local", "per-object", ref.id)
    said = [event async for event in mine.send(ref, "go")]
    assert any(
        isinstance(event, TurnEnded) and event.reason is TurnReason.DONE and event.text == "Done."
        for event in said
    ), said


async def test_a_second_change_keeps_both_retired_objects(hosts: Hosts) -> None:
    """(Two edits while sessions run: each session's object is kept, not only the last one's.)"""
    first = await hosts.harnesses.runner("local", "per-object")
    one = await first.start(SessionSpec(cwd="/w"))
    hosts.harnesses.started("local", "per-object", one.id)

    await hosts.service.set_plugin_settings(
        SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
    )
    second = await hosts.harnesses.runner("local", "per-object")
    two = await second.start(SessionSpec(cwd="/w"))
    hosts.harnesses.started("local", "per-object", two.id)

    await hosts.service.set_plugin_settings(
        SetPluginSettingsRequest(name="per-object", values={"answer": "changed again"})
    )
    third = await hosts.harnesses.runner("local", "per-object")
    assert third is not second

    for ref in (one, two):
        mine = await hosts.harnesses.runner_for("local", "per-object", ref.id)
        said = [event async for event in mine.send(ref, "go")]
        assert any(
            isinstance(event, TurnEnded) and event.reason is TurnReason.DONE for event in said
        ), (ref, said)


@pytest.mark.parametrize("way", ["settings", "rename", "logout"])
@pytest.mark.parametrize("running", [0, 1, 2])
async def test_a_replaced_runner_is_closed_only_when_its_last_session_ends(
    hosts: Hosts, tmp_path: Path, way: str, running: int
) -> None:
    sign_in = "One" if way == "rename" else "Default"
    if way == "rename":
        await hosts.service.db.upsert_record(
            SignIn(
                machine="local",
                harness="per-object",
                name="One",
                folder=str(tmp_path / "signins" / "s-1"),
            )
        )
    old = await hosts.harnesses.runner("local", "per-object", sign_in)
    refs = [await old.start(SessionSpec(cwd="/w")) for _ in range(running)]
    for ref in refs:
        hosts.harnesses.started("local", "per-object", ref.id, on=old, sign_in=sign_in)
    if way == "settings":
        await hosts.service.set_plugin_settings(
            SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
        )
        new = await hosts.harnesses.runner("local", "per-object", sign_in)
    elif way == "rename":
        await hosts.harnesses.rename_sign_in(
            RenameSignInRequest(host="local", runner="per-object", name="One", new_name="Two")
        )
        new = await hosts.harnesses.runner("local", "per-object", "Two")
    else:
        await hosts.harnesses.logout(
            LogoutRunnerRequest(host="local", runner="per-object", confirm="local/per-object")
        )
        new = await hosts.harnesses.runner("local", "per-object", sign_in)
    assert isinstance(old, PerObjectRunner)
    assert isinstance(new, PerObjectRunner)
    assert new is not old
    if running == 0:
        assert old.close_calls == 1
        assert hosts.harnesses.retired("local", "per-object") is False
    else:
        assert old.close_calls == 0
        assert hosts.harnesses.retired("local", "per-object") is True
        for ref in refs:
            mine = await hosts.harnesses.runner_for("local", "per-object", ref.id)
            assert mine is old
            said = [event async for event in mine.send(ref, "go")]
            assert any(
                isinstance(event, TurnEnded) and event.reason is TurnReason.DONE for event in said
            ), said
        for ref in refs:
            hosts.harnesses.ended("local", "per-object", ref.id)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert old.close_calls == 1
        assert hosts.harnesses.retired("local", "per-object") is False
    await hosts.harnesses.stop()
    assert old.close_calls == 1
    assert new.close_calls == 1


async def test_a_tests_runner_is_never_a_real_one(hosts: Hosts) -> None:
    """(What let a test reach a real runner at 02:06: a runner object made for one host and
    kept for another. The cache is per `Harnesses` and keyed by the host, so a test's fake is
    never swapped for a real `LocalShell` runner — this is the line that would fail if it were.)"""
    from udl.hosts.shell import LocalShell

    runner = await hosts.harnesses.runner("local", "per-object")

    assert not isinstance(runner.shell, LocalShell)

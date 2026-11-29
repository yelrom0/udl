"""
--------------------------------
- test_runner_objects.py -
--------------------------------

One runner object per host and runner (27.7): the real runners keep each session's spec in
per-object state, so a turn sent through a second object cannot find the session the first one
started. Seven of the nine fail before the fix; the settings-change and host-record ones pass on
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
from udl.plugins.runners.base import AgentEvent, SessionRef, SessionSpec, TurnEnded, TurnReason
from udl.plugins.runners.manage import Harnesses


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

    def shell_for(found: Host, seen: object = None) -> ScriptedShell:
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
    """(A chat's session is on the object that started it, so its turn after a change still finds
    it. The settings change is settled while the chat's first turn is held, so the turn that
    matters is the one after it — the chat never calls `runner()` in between.)"""
    gate = asyncio.Event()
    original = PerObjectRunner.send

    def held(self: PerObjectRunner, session: SessionRef, prompt: str) -> AsyncIterator[AgentEvent]:
        return _held(original(self, session, prompt), gate)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(PerObjectRunner, "send", held)
    try:
        started = await hosts.service.call(
            "orch_chat_start", {"runner": "per-object", "directory": "/w", "text": "go"}
        )
        assert isinstance(started, ChatInfo)
        await asyncio.sleep(0.05)  # (the turn is in its harness now)

        await hosts.service.set_plugin_settings(
            SetPluginSettingsRequest(name="per-object", values={"answer": "changed"})
        )
        gate.set()

        found = started
        for _ in range(200):
            read = await hosts.service.call("orch_chat_get", {"chat": started.id})
            assert isinstance(read, ChatInfo)
            found = read
            if read.turns >= 1:
                break
            await asyncio.sleep(0.01)
    finally:
        monkeypatch.undo()

    assert found.last_text == "Done.", found
    assert found.state is not SessionState.FAILED, found


async def _held(
    events: AsyncIterator[AgentEvent], gate: asyncio.Event
) -> AsyncIterator[AgentEvent]:
    """A turn's events, held until `gate` is set (so a change can settle mid-turn)."""
    async for event in events:
        yield event
    await gate.wait()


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

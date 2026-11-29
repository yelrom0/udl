"""
--------------------------------
- test_runner_objects.py -
--------------------------------

One runner object per host and runner (27.7): the real runners keep each session's spec in
per-object state, so a turn sent through a second object cannot find the session the first one
started. These tests fail before the fix: the second `runner()` call makes a new object, and the
turn says `No session`.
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
from udl.core.models import SetPluginSettingsRequest
from udl.core.service import UDLService
from udl.hosts.shell import Host
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.chat import ChatInfo
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import APPS, RUNNERS, PluginRegistry
from udl.plugins.runners.base import SessionSpec
from udl.plugins.runners.manage import Harnesses
from udl.plugins.runners.per_object import PerObjectRunner


class Hosts:
    """A started service whose `local` host answers through a script."""

    def __init__(self, service: UDLService, shell: ScriptedShell) -> None:
        self.service = service
        self.shell = shell
        self._harnesses = Harnesses(service)

    @property
    def harnesses(self) -> Harnesses:
        """The one manager the app would use (a second one would keep its own runners)."""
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
        yield Hosts(service, shell)


async def test_the_same_host_and_runner_give_the_same_object(hosts: Hosts) -> None:
    """(A session's state lives on the object, so the object has to be the same one.)"""
    one = await hosts.harnesses.runner("local", "per-object")
    two = await hosts.harnesses.runner("local", "per-object")

    assert one is two


async def test_a_new_object_after_the_settings_change(hosts: Hosts) -> None:
    """(A runner whose settings changed is a runner made again: its sessions are not the old
    one's, and the old object is not handed out.)"""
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


async def test_a_session_started_and_sent_by_the_harnesses_itself(hosts: Hosts) -> None:
    """(The dispatcher's path: the harnesses start a session, then send its turn.)"""
    runner = await hosts.harnesses.runner("local", "per-object")

    ref = await runner.start(SessionSpec(cwd="/w"))
    said = [event async for event in runner.send(ref, "go")]

    assert any("Done." in getattr(event, "text", "") for event in said), said

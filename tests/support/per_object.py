"""
-------------------
- per_object.py -
-------------------

A runner whose sessions live on the object, as the real ones do (27.7's test): a session started
on one object is unknown to the next, which is the bug `Harnesses` sharing one object fixes. It is
a test's runner, not part of udl.
"""

# System Imports
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from itertools import count
from typing import ClassVar

# Local Imports
from udl.clock import Clock
from udl.hosts.shell import HostShell
from udl.plugins.requirements import Requirement
from udl.plugins.runners.base import (
    AgentEvent,
    AgentRunner,
    RunnerHealth,
    RunnerModel,
    RunnerOptions,
    SessionRef,
    SessionSpec,
    TurnEnded,
    TurnReason,
)

_MADE = count()
"""How many objects have been made: each numbers its sessions with it."""


@dataclass
class PerObjectSessions:
    """A runner object's sessions: what each was started with, by id."""

    specs: dict[str, SessionSpec] = field(default_factory=dict[str, SessionSpec])


class PerObjectOptions(RunnerOptions):
    """The test runner's options: what a turn says."""

    answer: str = "Done."
    cwd: str = "/w"


class PerObjectRunner(AgentRunner[PerObjectOptions]):
    """A runner that keeps its sessions on itself, as `claude_code` and the others do."""

    name: ClassVar[str] = "per-object"
    options_model: ClassVar[type[RunnerOptions]] = PerObjectOptions
    settings_model: ClassVar[type[RunnerOptions]] = PerObjectOptions
    requires: ClassVar[tuple[Requirement, ...]] = ()
    capabilities: ClassVar[frozenset[str]] = frozenset({"several_sign_ins"})
    sign_in_variable: ClassVar[str | None] = "PER_OBJECT_HOME"

    def __init__(self, options: PerObjectOptions, *, shell: HostShell, clock: Clock) -> None:
        super().__init__(options, shell=shell, clock=clock)
        self._sessions = PerObjectSessions()
        self._made = next(_MADE)
        """A number of its own, so two objects' session ids never collide."""
        self.close_calls = 0
        """How many times close() was called on this object."""

    async def close(self) -> None:
        self.close_calls += 1

    async def health(self) -> RunnerHealth:
        return RunnerHealth(installed=True, signed_in=True, version="per-object-1.0")

    async def models(self) -> list[RunnerModel]:
        return []

    async def start(self, spec: SessionSpec) -> SessionRef:
        ref = SessionRef(
            runner=self.name,
            id=f"s{len(self._sessions.specs)}-{self._made}",
            cwd=spec.cwd,
            host="local",
        )
        self._sessions.specs[ref.id] = spec
        return ref

    async def send(self, session: SessionRef, prompt: str) -> AsyncIterator[AgentEvent]:
        if session.id not in self._sessions.specs:
            yield TurnEnded(reason=TurnReason.ERROR, text=f"No session {session.id!r}.")
            return
        yield TurnEnded(reason=TurnReason.DONE, text=self.options.answer)

    async def stop(self, session: SessionRef) -> None:
        self._sessions.specs.pop(session.id, None)

    async def logout(self) -> None:
        return None

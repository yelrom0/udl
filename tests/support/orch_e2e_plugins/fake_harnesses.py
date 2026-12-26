"""
------------------------
- fake_harnesses.py -
------------------------

Quick stand-ins for the real harness runners (`claude-code`, `codex`, `opencode`) in the e2e
server: same names and fixed model lists, but no process, no doctor and no network, so a browser
test that opens the agent editor does not wait for the harnesses installed on the machine.

It is a local plugin (`plugin_dirs` in the test's config): udl imports this file after its own
entry points, so each class here replaces the built-in runner of the same name.
"""

# System Imports
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import ClassVar
from uuid import uuid4

# Local Imports
from udl.plugins.runners.base import (
    AgentEvent,
    AgentRunner,
    RunnerHealth,
    RunnerModel,
    RunnerOptions,
    SessionRef,
    SessionSpec,
    TextDelta,
    TurnEnded,
    TurnReason,
)


class _FakeHarness(AgentRunner[RunnerOptions], ABC):
    """What the stand-ins share: instant health and models, and turns that do nothing."""

    options_model: ClassVar[type[RunnerOptions]] = RunnerOptions

    @abstractmethod
    def model_ids(self) -> tuple[str, ...]:
        """The fixed model ids this stand-in offers."""

    async def health(self) -> RunnerHealth:
        return RunnerHealth(installed=True, signed_in=True, version="e2e", guards=True)

    async def models(self) -> list[RunnerModel]:
        return [RunnerModel(id=one, name=one) for one in self.model_ids()]

    async def start(self, spec: SessionSpec) -> SessionRef:
        return SessionRef(
            runner=self.name,
            id=f"e2e-{uuid4()}",
            cwd=spec.cwd,
            host=self.shell.host.name,
        )

    async def send(self, session: SessionRef, prompt: str) -> AsyncIterator[AgentEvent]:
        del session, prompt
        yield TextDelta(text="Nothing to do.")
        yield TurnEnded(reason=TurnReason.DONE, text="Nothing to do.")

    async def stop(self, session: SessionRef) -> None:
        del session


class FakeClaudeCode(_FakeHarness):
    """The `claude-code` stand-in, with the aliases the real runner offers."""

    name: ClassVar[str] = "claude-code"
    supports_only_udl_tools: ClassVar[bool] = True
    capabilities: ClassVar[frozenset[str]] = frozenset({"several_sign_ins"})
    sign_in_variable: ClassVar[str | None] = "CLAUDE_CONFIG_DIR"

    def model_ids(self) -> tuple[str, ...]:
        return ("opus", "sonnet", "haiku")


class FakeCodex(_FakeHarness):
    """The `codex` stand-in, with the models the real runner offers."""

    name: ClassVar[str] = "codex"
    capabilities: ClassVar[frozenset[str]] = frozenset({"several_sign_ins"})
    sign_in_variable: ClassVar[str | None] = "CODEX_HOME"

    def model_ids(self) -> tuple[str, ...]:
        return ("gpt-5.1-codex", "gpt-5.1-codex-mini")


class FakeOpenCode(_FakeHarness):
    """The `opencode` stand-in, with a fixed model list."""

    name: ClassVar[str] = "opencode"
    capabilities: ClassVar[frozenset[str]] = frozenset({"several_sign_ins"})
    sign_in_variable: ClassVar[str | None] = "XDG_DATA_HOME"

    def model_ids(self) -> tuple[str, ...]:
        return ("deepseek-v4.1", "ernie-free")


__all__ = ["FakeClaudeCode", "FakeCodex", "FakeOpenCode"]

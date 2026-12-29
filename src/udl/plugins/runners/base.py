"""
-----------
- base.py -
-----------

AgentRunner: the interface every runner plugin implements (the udl.runners kind), and the models
it works with.

A runner drives a harness — Claude Code, OpenCode, or any command — on a host, through that host's
HostShell, so udl never learns whether the program is here or on thevault: a session is started
once (start), a turn is sent (send) and its events are read as they come, and the session is
stopped (stop). health, models, install and login are the harness's own machine and account,
which 25.11 puts on the API and the CLI.

A turn is a stream of AgentEvents, ending with exactly one TurnEnded that says how it ended, and a
runner that cannot finish says so in the stream rather than raising into whatever is reading it:
a RunnerLimited or a RunnerFailed comes first, then the TurnEnded that ends the turn
(TurnReason.LIMITED or TurnReason.ERROR), which is always the last event a turn gives. Nothing
follows a TurnEnded.

tests/contract/test_runner_contract.py is the behaviour every runner must have.
"""

# System Imports
import re
import shlex
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Awaitable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal
from uuid import uuid4

# Package Imports
from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    SecretStr,
    field_validator,
)

from udl.clock import Clock
from udl.config import Duration

# Local Imports
from udl.core.markdown import Markdown
from udl.errors import ErrorCode, PluginError, UDLError
from udl.hosts.shell import HostShell, Interaction, ResourceLimits, unit_name
from udl.plugins.requirements import Requirement
from udl.plugins.ui.base import UIBundle
from udl.process import CancelToken, ProcessResult

__all__ = [
    "AgentEvent",
    "AgentRunner",
    "AnAgentRunner",
    "LoginByHand",
    "McpEndpoint",
    "RunnerFailed",
    "RunnerHealth",
    "RunnerLimited",
    "RunnerModel",
    "RunnerOptions",
    "SessionRef",
    "SessionSpec",
    "TextDelta",
    "ToolFinished",
    "ToolStarted",
    "TurnEnded",
    "TurnReason",
    "Usage",
    "lines",
    "says_model_gone",
    "sign_in_env_of",
    "signed_in_shell",
]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


def _some_time(within: timedelta) -> timedelta:
    """A turn's time is more than none: a zero would bring back the shell's own 30 s cut-off
    (it is falsy, so `within or DEFAULT_TIMEOUT` picks the default), and less than none would
    time every turn out at once."""
    if within <= timedelta(0):
        raise ValueError("a turn's time is more than none, e.g. 30m")
    return within


class RunnerOptions(_Model):
    """A runner's options (each runner's model extends it): what `[runners.<name>]` sets in the
    config, then what set_plugin_settings set (25.11 puts a runner's settings there)."""

    turn_within: Annotated[Duration, AfterValidator(_some_time)] = timedelta(hours=1)
    """How long one turn may run (`30m`, `1h`): a turn's process is given this, never the shell's
    own (30 s) default, which cut a real agent turn off."""


def turn_too_long(within: timedelta) -> str:
    """What a turn that ran past its time says: in minutes from a minute up, else in seconds (a
    test's small `turn_within` reads as the time it is)."""
    seconds = within.total_seconds()
    count, unit = (seconds / 60, "minute") if seconds >= 60 else (seconds, "second")
    return f"The turn ran past its {count:g} {unit}{'' if count == 1 else 's'}."


class McpEndpoint(_Model):
    """udl's MCP server, as a harness is pointed at it: where it is, and the token it needs."""

    url: str
    """Its URL."""
    token: SecretStr | None = None
    """The token it answers to (never in a file another user can read, and never logged)."""


class SessionSpec(_Model):
    """What a session is started with: where it works, what it runs, and what it may not do."""

    cwd: str
    """The folder it works in (a worktree, for an agent that changes files; a folder of its own
    on its host, for a session with no worktree). An absolute path: a runner writes its files
    under `f"{cwd}/.udl"`, so no folder at all would write at the filesystem's root."""
    model: str | None = None
    """The model to run (None: the harness's own default)."""
    instructions: str | None = None
    """The system text it is given (the agent's brief)."""
    mcp: McpEndpoint | None = None
    """udl's MCP server, when the session is given one."""
    deny: list[str] = Field(default_factory=list)
    """Commands the harness must refuse (`git push`, `gh pr merge`, …)."""
    permission_mode: str | None = None
    """The permission mode this session runs in (None: the runner's own, from its settings)."""
    own_settings: bool = False
    """It runs as the person would (27.11's chat): their own settings decide, so udl passes no
    settings file, no permission mode and no strict MCP config."""
    only_udl_tools: bool = False
    """It may call only udl's MCP tools: every one of the harness's own tools is switched off
    (66.2). A runner that cannot guarantee that refuses to start such a session."""
    permission_tool: str | None = None
    """The MCP tool the harness asks before it acts, when it may ask (27.11: a person's chat
    points this at udl, so its own permission prompt is udl's)."""
    env: dict[str, str] = Field(default_factory=dict)
    """Its environment, over the host's own."""
    secret_env: dict[str, SecretStr] = Field(default_factory=dict)
    """Secrets for its environment: never in an argv."""
    memory: int | None = None
    """The memory one of its turns may use, and no swap (27.12): a runaway in a turn is that
    turn's failure, not the host's. None: no cap."""
    unit: str | None = None
    """What its turn's unit is named, as a prefix (27.12): `udl-session-<agent>`, then the turn's
    own 8 hex. None: the runner's own name."""

    @field_validator("cwd")
    @classmethod
    def _an_absolute_folder(cls, value: str) -> str:
        """The folder is an absolute path (27.8's fix), so no runner is ever given `""` (which
        wrote `/.udl` at the filesystem's root, every tick) or a relative one."""
        if not value.startswith("/"):
            raise ValueError(f"a session's folder is an absolute path, not {value!r}")
        return value


def turn_cap(spec: SessionSpec, runner: str) -> tuple[ResourceLimits | None, str | None]:
    """The cap a turn of `spec` runs under, and the unit it is named (27.12): each turn its own
    `udl-session-<agent>-<8 hex>`, so one turn's runaway is found and stopped as that turn's."""
    if spec.memory is None:
        return None, None
    prefix = spec.unit or unit_name("udl-session", runner)
    return ResourceLimits(memory=spec.memory), f"{prefix}-{uuid4().hex[:8]}"


class SessionRef(_Model):
    """A session that is running: the harness's own name for it, and where it runs."""

    runner: str
    """The runner that started it."""
    id: str
    """The harness's session id (what it resumes with)."""
    cwd: str
    """The folder it works in."""
    host: str
    """The host it runs on."""


class TurnReason(StrEnum):
    """How a turn ended."""

    DONE = "done"  # the model finished its answer
    STOPPED = "stopped"  # the session was stopped, or udl asked it to end
    ERROR = "error"  # the harness failed (see RunnerFailed for why)
    LIMITED = "limited"  # the harness's account is out of quota (see RunnerLimited for until when)


class AgentEvent(_Model):
    """One thing that happened in a turn (each kind is a subclass, below, and says which it is in
    its `kind`)."""


class TextDelta(AgentEvent):
    """What the model said, as it says it."""

    kind: Literal["text_delta"] = "text_delta"
    text: str
    """The text."""


class ToolStarted(AgentEvent):
    """The model started a tool (a file it edits, a command it runs)."""

    kind: Literal["tool_started"] = "tool_started"
    name: str
    """The tool's name."""
    summary: str
    """What it is doing, in a line (never a secret)."""


class ToolFinished(AgentEvent):
    """A tool it started ended."""

    kind: Literal["tool_finished"] = "tool_finished"
    name: str
    """The tool's name."""
    ok: bool
    """Whether it worked."""


class Usage(AgentEvent):
    """What a turn cost, as the harness reports it."""

    kind: Literal["usage"] = "usage"
    input_tokens: NonNegativeInt = 0
    """Tokens it was given."""
    output_tokens: NonNegativeInt = 0
    """Tokens it wrote."""
    cost: Decimal | None = None
    """What it cost, when the harness says (a subscription's turns cost nothing to count)."""


class LoginByHand(UDLError):
    """A harness whose sign-in cannot be driven from udl: what a person runs on the host instead.

    A harness that needs a terminal of its own (any CLI udl does not know) says so with this, and
    the caller answers with the command rather than a failure (25.11's relayed sign-in)."""

    code = ErrorCode.LOGIN_BY_HAND

    def __init__(self, argv: Sequence[str] = (), *, why: str = "", hint: str | None = None) -> None:
        self.argv = tuple(argv)
        self.why = why or "its sign-in needs a terminal"
        told = hint or (
            f"Run `{shlex.join(self.argv)}` in a shell on that host."
            if self.argv
            else "Sign it in on that host, in a shell."
        )
        super().__init__(self.why, hint=told)

    @property
    def command(self) -> str | None:
        """The command a person runs instead (None: the runner cannot say which)."""
        return shlex.join(self.argv) if self.argv else None


class TurnEnded(AgentEvent):
    """A turn ended."""

    kind: Literal["turn_ended"] = "turn_ended"
    reason: TurnReason
    """How it ended."""
    text: str = ""
    """Its answer, or why it ended (never a secret)."""


class RunnerLimited(AgentEvent):
    """The harness's account is out of quota: nothing runs again until `until` (when the harness
    says; None: it did not say). The turn's TurnEnded(reason=LIMITED) follows it, last."""

    kind: Literal["runner_limited"] = "runner_limited"
    until: AwareDatetime | None = None
    """When its quota is back, if it said."""
    message: str
    """What it said."""


class RunnerFailed(AgentEvent):
    """The harness failed: its message is what it said (or what udl could see), never a secret.
    The turn's TurnEnded(reason=ERROR) follows it, last."""

    kind: Literal["runner_failed"] = "runner_failed"
    message: str
    """What went wrong."""
    model_gone: bool = False
    """Whether the model can't be used with this account: it doesn't exist, isn't available any
    more, or the account behind it is out of credit (402) (44.1)."""


_MODEL_GONE: tuple[str, ...] = (
    "model not found",
    "model is not available",
    "model isn't available",
    "model unavailable",
    "unknown model",
    "no such model",
    "model does not exist",
    "no endpoints found",
    "model is not there",
    "does not exist or you do not have access",
    "invalid model",
    "model not supported",
    "model is not supported",
)
"""Phrases a harness's failure uses when the model itself is gone (44.1)."""


def says_model_gone(message: str) -> bool:
    """Whether a harness's failure message says the model itself is gone (44.1)."""
    lower = message.lower()
    if any(phrase in lower for phrase in _MODEL_GONE):
        return True
    if "may not exist" in lower and "model" in lower:
        # (The phrase alone fits "the file may not exist"; a model has to be near it.)
        return bool(re.search(r"(model.{0,60}may not exist|may not exist.{0,60}model)", lower))
    if "selected model" in lower:
        return any(
            word in lower
            for word in ("not ", "unavailable", "unknown", "invalid", "gone", "no such")
        )
    return False


class RunnerHealth(_Model):
    """Whether a harness is there, and signed in: what `udl orch runners` says about it (25.11)."""

    installed: bool
    """Whether its program is on the host."""
    version: str | None = None
    """Its version, when it says."""
    latest: str | None = None
    """The newest version there is, when udl can tell."""
    signed_in: bool = False
    """Whether its account is signed in."""
    account: str | None = None
    """The account it is signed in as (shown, never logged)."""
    plan: str | None = None
    """The plan its account is on, when the harness says."""
    limited_until: AwareDatetime | None = None
    """When its quota is back, if the dispatcher last saw it out of quota (27.7)."""
    memory: int | None = None
    """The memory its turns are capped to, in bytes (27.12): a runner that runs its turns in a
    service of its own says the service's cap; one that runs them as processes says nothing here
    (each turn's cap is the session's)."""
    oom_policy: str | None = None
    """Its service's `OOMPolicy`, when it runs its turns in one (27.12): `continue` keeps the
    service up when a turn is killed at its cap, and anything else stops it with the turn."""
    guards: bool = False
    """Whether the deny policies are in place: always true for a runner that enforces them per
    session (25.9's `deny`), else whether 25.11's setup wrote them on the host."""
    problems: list[str] = Field(default_factory=lambda: list[str]())
    """What the harness's own doctor says is wrong, when it says anything."""
    detail: str | None = None
    """Anything else worth showing (a missing sign-in's hint)."""
    auth_method: str | None = None
    """How it signed in, when the harness says (e.g. `console`)."""
    api_key_source: str | None = None
    """Where its API key comes from, when it says (empty for a sign-in without a key)."""
    capabilities: list[str] = Field(default_factory=lambda: list[str]())
    """What the harness can do beyond a turn (`several_sign_ins`, 62.12)."""


class _EnvShell:
    """A HostShell that gives every program one sign-in's folder and no other sign-in's
    variables (62.12): two sign-ins never share a variable, and nothing reaches past this
    wrapper."""

    def __init__(
        self,
        shell: HostShell,
        *,
        variable: str,
        folder: str,
        drop: frozenset[str],
    ) -> None:
        self._shell = shell
        self.host = shell.host
        self.variable = variable
        self.folder = folder
        self.drop = drop
        self.sign_in_env = {variable: folder}

    def _env(self, env: Mapping[str, str] | None) -> dict[str, str]:
        merged = {key: value for key, value in (env or {}).items() if key not in self.drop}
        merged.pop(self.variable, None)
        merged.update(self.sign_in_env)
        return merged

    def _secret(self, secret_env: Mapping[str, str] | None) -> dict[str, str]:
        return {
            key: value
            for key, value in (secret_env or {}).items()
            if key not in self.drop and key != self.variable
        }

    def _argv(self, argv: Sequence[str]) -> list[str]:
        """The argv with the harness's inherited auth variables cleared (a real shell starts
        from the process environment, which may hold a key from the account's profile)."""
        from udl.hosts.shell import LocalShell, SshShell

        if not self.drop or not isinstance(self._shell, (LocalShell, SshShell)):
            return list(argv)
        cleared = ["env"]
        for variable in sorted(self.drop):
            cleared.extend(["-u", variable])
        return [*cleared, *argv]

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
        return self._shell.run(
            self._argv(argv),
            cwd=cwd,
            env=self._env(env),
            secret_env=self._secret(secret_env),
            stdin=stdin,
            within=within,
            cancel=cancel,
            check=check,
            tail=tail,
            limits=limits,
            unit=unit,
        )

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
        return self._shell.stream(
            self._argv(argv),
            cwd=cwd,
            env=self._env(env),
            secret_env=self._secret(secret_env),
            stdin=stdin,
            within=within,
            limits=limits,
            unit=unit,
        )

    def interact(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        within: timedelta | None = None,
    ) -> Awaitable[Interaction]:
        return self._shell.interact(
            self._argv(argv),
            cwd=cwd,
            env=self._env(env),
            secret_env=self._secret(secret_env),
            within=within,
        )

    def forward(self, port: int) -> AbstractAsyncContextManager[str]:
        return self._shell.forward(port)


def signed_in_shell(
    shell: HostShell, *, variable: str, folder: str, drop: frozenset[str] = frozenset()
) -> HostShell:
    """A shell for one named sign-in: its folder in `variable`, and no variable of the
    harness's own auth (so another sign-in or the shell's environment cannot leak in)."""
    return _EnvShell(shell, variable=variable, folder=folder, drop=drop)


def sign_in_env_of(shell: HostShell) -> Mapping[str, str]:
    """The sign-in variables a shell carries, when it is a named sign-in's."""
    if isinstance(shell, _EnvShell):
        return shell.sign_in_env
    return {}


class RunnerModel(_Model):
    """A model a runner can run on this host."""

    id: str
    """What it is called in a SessionSpec (what the harness takes)."""
    name: str
    """What a person reads."""
    description: Markdown | None = None
    """What it is for, when the runner says."""


class AgentRunner[O: RunnerOptions](ABC):
    """A harness udl drives, on one host (the kind's interface)."""

    name: ClassVar[str]
    """What it is called (`claude-code`, `opencode`, `command`): the `[runners.<name>]` table's."""
    options_model: ClassVar[type[RunnerOptions]]
    """Its options' model (its own extends RunnerOptions)."""
    requires: ClassVar[tuple[Requirement, ...]] = ()
    """What it needs installed (a program, a module), for `udl plugins list`."""
    ui: ClassVar[UIBundle | None] = None  # its UI plugin, if it has one (18.7)
    supports_only_udl_tools: ClassVar[bool] = False
    """Whether it can switch off every one of its own tools and leave only udl's MCP tools."""
    capabilities: ClassVar[frozenset[str]] = frozenset()
    """What it can do beyond a turn (`several_sign_ins`, 62.12)."""
    sign_in_variable: ClassVar[str | None] = None
    """The variable that points the harness at one sign-in's folder (62.12)."""
    auth_variables: ClassVar[frozenset[str]] = frozenset()
    """The harness's own sign-in variables: dropped when a named sign-in's folder is given."""

    def __init__(self, options: O, *, shell: HostShell, clock: Clock) -> None:
        self._options = options
        self._shell = shell
        self._clock = clock

    @property
    def options(self) -> O:
        """The options it was made with."""
        return self._options

    @property
    def shell(self) -> HostShell:
        """The host it acts on (this machine, or another over SSH)."""
        return self._shell

    @property
    def clock(self) -> Clock:
        """Its clock (what it waits with, and what a limit's time is read from)."""
        return self._clock

    @abstractmethod
    async def health(self) -> RunnerHealth:
        """Whether its harness is on the host, signed in, and which version."""

    @abstractmethod
    async def models(self) -> list[RunnerModel]:
        """What it can run on this host."""

    def install(self, version: str | None = None) -> AsyncIterator[str]:
        """Install or update it, giving its output as it comes (25.11). A runner that cannot
        install itself says so, rather than pretending it did."""
        return self._refuse(f"{self.name} cannot be installed by udl")

    async def setup(
        self,
        roles: Sequence[str] = (),
        env: Mapping[str, str] | None = None,
    ) -> list[str]:
        """Write its deny policies and one agent file per role on the host, set the service's
        environment (`env`: a provider's key by variable name), and give the files it wrote
        (25.11). A runner that enforces its deny list per session (as Claude Code's settings file
        does) has nothing to write."""
        return []

    @property
    def sign_in_command(self) -> tuple[str, ...]:
        """The argv a person runs on the host to sign this harness in by hand (25.11)."""
        return ()

    async def login(self, provider: str | None = None) -> Interaction:
        """Its own sign-in, relayed to the person (25.11). A runner that cannot sign in itself
        says so with `LoginByHand`, carrying the command to run on the host instead."""
        raise LoginByHand(
            self.sign_in_command, why=f"{self.name} cannot sign in from udl by itself"
        )

    async def logout(self) -> None:
        """Sign its account out (25.11). A runner that cannot sign out itself says so."""
        raise PluginError(f"{self.name} cannot sign out by itself")

    async def close(self) -> None:  # noqa: B027 - (optional: most runners start nothing)
        """Release anything the runner started for itself (a private server, a process)."""

    @abstractmethod
    async def start(self, spec: SessionSpec) -> SessionRef:
        """Start a session with `spec`, and give what it takes to send it turns."""

    @abstractmethod
    def send(self, session: SessionRef, prompt: str) -> AsyncIterator[AgentEvent]:
        """Send one turn: its events as they come, ending with a TurnEnded."""

    @abstractmethod
    async def stop(self, session: SessionRef) -> None:
        """Stop a session (it ends, and nothing it was doing goes on)."""

    async def _refuse(self, message: str) -> AsyncIterator[str]:
        """An async generator that raises `message` when it is first read."""
        raise PluginError(message)
        yield message  # pragma: no cover  (unreachable: it is what makes this a generator)


type AnAgentRunner = AgentRunner[Any]
"""A runner of any options, as the registry and the API hold it (not AgentRunner[RunnerOptions]:
O is invariant, so an AgentRunner[FakeRunnerOptions] is not one)."""


async def lines(chunks: AsyncIterator[bytes]) -> AsyncIterator[str]:
    """A command's output as the lines it is: what a harness's install prints, decoded once here
    (a chunk that ends mid-character is replaced, never fatal)."""
    async for chunk in chunks:
        yield chunk.decode(errors="replace")

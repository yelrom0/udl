"""
---------------
- manage.py -
---------------

Managing harnesses on every host (25.11): what each one is and whether it is signed in
(orch_list_runners), installing or updating one, writing the deny policies and the agent files
(orch_runner_setup), signing one in (relayed to the person, one attempt per host and runner) and
signing it out.

Nothing here runs a command on a host that a runner did not name: an install is one of a runner's
own fixed argvs, and a version is checked against VERSION before anything runs. A runner is made
from its settings, on the host's shell, as the dispatcher (27.7) makes it: udl never learns whether
the program is here or on another machine.
"""

# System Imports
import asyncio
import contextlib
import logging
import re
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal
from uuid import uuid4

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

# Local Imports
from udl.core.remembered import ReadFailed, RememberedAnswer
from udl.db.records import RecordQuery, SignInName
from udl.errors import (
    ConfigError,
    DoesNotExist,
    NotAllowed,
    PluginError,
    ToolUnavailable,
    UDLError,
)
from udl.hosts.shell import DEFAULT_TIMEOUT, Host, HostShell, HostTransport
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import resources
from udl.plugins.registry import RUNNERS
from udl.plugins.runners.base import (
    AnAgentRunner,
    LoginByHand,
    RunnerHealth,
    RunnerModel,
    RunnerOptions,
    signed_in_shell,
)
from udl.plugins.runners.records import SignIn

if TYPE_CHECKING:
    from udl.core.service import UDLService
    from udl.hosts.shell import Interaction

__all__ = [
    "AddSignInRequest",
    "Harnesses",
    "InstallRunnerRequest",
    "ListRunnersRequest",
    "ListSignInsRequest",
    "LoginAttempt",
    "LoginReplyRequest",
    "LoginStatus",
    "LoginStatusRequest",
    "LogoutRunnerRequest",
    "RemoveSignInRequest",
    "RenameSignInRequest",
    "RunnerInstalled",
    "RunnerSetup",
    "RunnerStatus",
    "RunnerStatusList",
    "SetupRunnerRequest",
    "SignInInfo",
    "SignInList",
    "SignInRemoved",
    "StartLoginRequest",
]

VERSION = re.compile(r"^[0-9A-Za-z][0-9A-Za-z.\-]*$")
"""What a version may be (`latest`, `2.1.4`): letters, digits, dots and dashes, and it starts with a
letter or a digit — a leading dash would be an option to the harness's own program, never a
version. Anything else is refused before a command runs."""

TAIL: Final = 4_000
"""How much of an install's output is kept: its end, in characters, where a problem shows."""

_FOLDER_SCRIPT: Final = """
mode=$1
base=$2
shift 2
if [ -L "$base" ]; then exit 42; fi
if [ -e "$base" ] && [ ! -d "$base" ]; then exit 43; fi
if [ "$mode" = make ]; then
  umask 077
  mkdir -p -- "$base" || exit 44
  current=$base
  for part in "$@"; do
    current=$current/$part
    if [ -L "$current" ]; then exit 42; fi
    if [ -e "$current" ] && [ ! -d "$current" ]; then exit 43; fi
    if [ ! -e "$current" ]; then mkdir -- "$current" || exit 44; fi
  done
  exit 0
fi
if [ "$mode" = remove ]; then
  if [ ! -e "$base" ] && [ ! -L "$base" ]; then exit 0; fi
  current=$base
  for part in "$@"; do
    current=$current/$part
    if [ -L "$current" ]; then exit 42; fi
    if [ ! -e "$current" ]; then exit 0; fi
    if [ ! -d "$current" ]; then exit 43; fi
  done
  rm -rf -- "$current" || exit 44
  exit 0
fi
exit 44
"""

LOGIN_TIMEOUT = timedelta(minutes=10)
"""How long a relayed sign-in gets before it is ended."""
HEALTH_TTL = timedelta(minutes=1)
MODELS_TTL = timedelta(minutes=10)
"""How long harness health and models are remembered (45.38)."""


log = logging.getLogger(__name__)


@dataclass
class _Made:
    """One runner object, what it was made from, and the sessions it is on (27.7)."""

    runner: AnAgentRunner
    options: RunnerOptions
    host: Host | None
    """The host it was made for, None for an object kept only for a session it started."""
    sessions: set[str] = field(default_factory=set[str])
    closed: bool = False
    """Whether close() has already been called on this object."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


# ---------------------------------------------------------------------------------------------
# What the operations take and answer
# ---------------------------------------------------------------------------------------------


class ListRunnersRequest(_Model):
    """Which harnesses to show."""

    host: str | None = None
    """Only this host's (None: every host)."""
    fresh: bool = False
    """Read anew, not from memory (off by default)."""


class SignInInfo(_Model):
    """One harness sign-in on one machine (62.12): its folder, health, and who uses it."""

    host: str
    """The machine it is on."""
    runner: str
    """The harness (`claude-code`, `codex`, `opencode`)."""
    name: SignInName
    """Its name; `Default` is the harness's present folder."""
    folder: str = ""
    """Its own folder (empty for Default)."""
    default: bool = False
    """Whether this is the built-in Default sign-in."""
    signed_in: bool = False
    """Whether the harness says it is signed in."""
    account: str = ""
    """The account the harness says it is signed in as."""
    plan: str = ""
    """The plan the harness says it is on."""
    problems: list[str] = Field(default_factory=lambda: list[str]())
    """What the harness's own doctor says is wrong."""
    agents: list[str] = Field(default_factory=lambda: list[str]())
    """The agents that use this sign-in."""
    health: RunnerHealth | None = None
    """The full health of this sign-in's folder, when it could be asked."""
    notice: str = ""
    """A plain-words note from the last sign-in check (empty when all was well)."""
    offer_sign_out: bool = False
    """Whether signing this sign-in out is offered (when it took another's answer)."""


class SignInList(_Model):
    """Every sign-in of the requested machines and harnesses."""

    items: list[SignInInfo] = Field(default_factory=lambda: list[SignInInfo]())
    """The sign-ins, by machine, harness, then name (Default first)."""
    renewing: bool = False
    """Whether a newer read is being made behind this answer (the answer is remembered)."""


class ListSignInsRequest(_Model):
    """List harness sign-ins (62.12)."""

    host: str | None = None
    """Only this machine (None: every machine)."""
    runner: str | None = None
    """Only this harness (None: every harness)."""


class AddSignInRequest(_Model):
    """Make a named sign-in with its own folder under `~/.local/share/udl/sign-ins`."""

    host: str
    """The machine it is on."""
    runner: str
    """The harness."""
    name: SignInName
    """What it is called (`Work`, `Personal Plan`)."""


class RenameSignInRequest(_Model):
    """Rename a named sign-in; its folder moves with it."""

    host: str
    """The machine it is on."""
    runner: str
    """The harness."""
    name: SignInName
    """Its present name."""
    new_name: SignInName
    """Its new name."""


class RemoveSignInRequest(_Model):
    """Remove a named sign-in and its folder."""

    host: str
    """The machine it is on."""
    runner: str
    """The harness."""
    name: SignInName
    """Its name."""
    force: bool = False
    """Remove even when agents still use it (the answer names them first)."""


class SignInRemoved(_Model):
    """What removing a sign-in did."""

    host: str
    """The machine it was on."""
    runner: str
    """The harness."""
    name: SignInName
    """Its name."""
    removed: bool = True
    """Whether it is removed."""


class RunnerStatus(_Model):
    """One harness on one host: what it is, whether it is signed in, and what it can run."""

    host: str
    """The host it is on."""
    runner: str
    """The runner's name (`claude-code`, `opencode`, …)."""
    health: RunnerHealth
    """Whether it is there, its version and account, and what is wrong."""
    models: list[RunnerModel] = Field(default_factory=lambda: list[RunnerModel]())
    """What it can run there (empty: it could not say)."""
    sign_ins: list[SignInInfo] = Field(default_factory=lambda: list[SignInInfo]())
    """The harness's sign-ins on this host (62.12)."""


class RunnerStatusList(_Model):
    """Every harness on every host."""

    items: list[RunnerStatus] = Field(default_factory=lambda: list[RunnerStatus]())
    """One per (host, runner), by host then runner."""
    problems: list[str] = Field(default_factory=lambda: list[str]())
    """The (host, runner) pairs that could not be asked, and why."""
    renewing: bool = False
    """Whether a newer read is being made behind this answer (the answer is remembered)."""
    may_change: bool = True
    """Whether the caller may change runners and sign-ins (the page hides controls when false)."""


class InstallRunnerRequest(_Model):
    """Install or update a harness."""

    host: str
    """The host to install it on."""
    runner: str
    """The runner's name."""
    version: str | None = None
    """The version to install (None: the newest)."""


class RunnerInstalled(_Model):
    """What installing one did."""

    host: str
    """The host it was done on."""
    runner: str
    """The runner's name."""
    version: str | None = None
    """The version it is now, when it says."""
    output: str = ""
    """The end of what the install printed."""


class SetupRunnerRequest(_Model):
    """Write a harness's policies and agent files on a host."""

    host: str
    """The host to set up."""
    runner: str
    """The runner's name."""


class RunnerSetup(_Model):
    """What setting one up wrote."""

    host: str
    """The host it was done on."""
    runner: str
    """The runner's name."""
    guards: bool
    """Whether the deny policies are in place afterwards."""
    files: list[str] = Field(default_factory=lambda: list[str]())
    """The files it wrote, in the order it wrote them."""


class StartLoginRequest(_Model):
    """Sign a harness in."""

    host: str
    """The host it is on."""
    runner: str
    """The runner's name."""
    provider: str | None = None
    """The provider to sign in to (an OAuth one), when the runner has several."""
    sign_in: SignInName = "Default"
    """Which sign-in to sign in to (`Default`: the harness's present folder)."""


class LoginAttempt(_Model):
    """A sign-in that is running, and what it asks for."""

    id: str
    """What a reply and a status name it by."""
    host: str
    """The host it is on."""
    runner: str
    """The runner's name."""
    prompt: str = ""
    """What the harness printed: the text, and the URL to open."""
    expects: Literal["none", "code"] = "none"
    """What it wants back: nothing, or a code."""
    done: bool = False
    """Whether it has ended."""
    ok: bool | None = None
    """Whether it ended signed in (None: it has not ended)."""
    command: str | None = None
    """The command to run on the host, when the harness cannot be driven without a terminal."""
    sign_in: SignInName = "Default"
    """Which sign-in this attempt is for."""


class LoginReplyRequest(_Model):
    """Give a running sign-in what it asked for."""

    id: str
    """The attempt's id."""
    text: str
    """What the person typed (a code, or a line)."""


class LoginStatusRequest(_Model):
    """Ask how a sign-in is going."""

    id: str
    """The attempt's id."""


class LoginStatus(_Model):
    """How a sign-in is going."""

    attempt: LoginAttempt
    """The attempt as it is now."""


class LogoutRunnerRequest(_Model):
    """Sign a harness out."""

    host: str
    """The host it is on."""
    runner: str
    """The runner's name."""
    confirm: str
    """`<host>/<runner>`, or `<host>/<runner>/<name>` for a named sign-in, so a sign-out is
    never a typo away."""
    sign_in: SignInName = "Default"
    """Which sign-in to sign out of (`Default`: the harness's present folder)."""


class RunnerSignedOut(_Model):
    """What signing one out did."""

    host: str
    """The host it was done on."""
    runner: str
    """The runner's name."""
    signed_out: bool = True
    """Whether it is signed out now."""
    sign_in: SignInName = "Default"
    """Which sign-in was signed out."""


# ---------------------------------------------------------------------------------------------
# The manager
# ---------------------------------------------------------------------------------------------


class _Attempt:
    """One sign-in that is running: its interaction, its task and what it has said."""

    def __init__(
        self,
        *,
        id_: str,
        host: str,
        runner: str,
        interaction: Interaction,
        attempt: LoginAttempt,
    ) -> None:
        self.id = id_
        self.host = host
        self.runner = runner
        self.sign_in = attempt.sign_in
        self.interaction = interaction
        self.attempt = attempt
        self.said = attempt.prompt
        self.task: asyncio.Task[None] | None = None

    def shown(self) -> LoginAttempt:
        """The attempt, as the API shows it (the latest thing the harness said included)."""
        return self.attempt.model_copy(update={"prompt": self.said})


_ASK_FAILED = (PluginError, NotAllowed, DoesNotExist, ConfigError, ToolUnavailable, TimeoutError)
"""What asking a harness can fail with: a runner udl cannot make, one that cannot answer, and one
that runs past the time it is given (a shell's `wait_for`, which is a `TimeoutError`). Each
becomes a problem in its own row, never the end of the listing."""


class _Problem(ReadFailed):
    """A read memory keeps the reason of: its message is what the row says."""


def _why(failure: Exception) -> str:
    """What to say about something that could not be asked: a shell's timeout carries no message
    of its own, so it is named with the time it was given (and an empty message says so)."""
    if isinstance(failure, TimeoutError):
        return f"it did not answer in {DEFAULT_TIMEOUT.total_seconds():.0f}s"
    return str(failure) or "it failed without saying why"


class Harnesses:
    """The harnesses of every host: what each one is, and how to install, set up and sign it in."""

    def __init__(self, service: UDLService) -> None:
        self._service = service
        self._attempts: dict[str, _Attempt] = {}
        self._limited: dict[tuple[str, str, str], AwareDatetime] = {}
        """When each (host, runner, sign-in)'s quota is back, as the dispatcher last saw it."""
        self._sessions: dict[tuple[str, str, str], set[str]] = {}
        """The sessions running on each (host, runner, sign-in): an update waits for them to end,
        and a turn or a stop goes to the object the session is on."""
        self._runners: dict[tuple[str, str, str], _Made] = {}
        """One runner object per (host, runner, sign-in), with the options and host it was made
        from: a real runner keeps each session's spec on the object, so a turn sent through a
        second object would not find the session the first one started."""
        self._retired: dict[tuple[str, str, str], list[_Made]] = {}
        """The objects a change replaced, in order, each kept while its sessions run."""
        self._closing: set[asyncio.Task[None]] = set()
        """Tasks closing retired objects whose last session has ended."""
        self._locks: dict[tuple[str, str, str], asyncio.Lock] = {}
        """One lock per (host, runner, sign-in): two callers that arrive together make one."""
        self._sign_in_checks: dict[tuple[str, str, str], RunnerHealth] = {}
        """The health last read for each named sign-in, kept on the record (62.12)."""

    # -- reading -------------------------------------------------------------------------------

    async def all(self, request: ListRunnersRequest) -> RunnerStatusList:
        """Every harness on every host (or one host's), with what each says about itself.
        A remembered answer comes at once (`renewing` when a newer read is being made); a host
        never holds up another, and at most three harnesses of one host are asked at once."""
        hosts = (
            [await self._service.hosts.get(request.host)]
            if request.host
            else (await self._service.hosts.all())
        )

        async def one_host(host: Host) -> list[tuple[RunnerStatus, bool]]:
            gate = asyncio.Semaphore(3)

            async def one(name: str) -> tuple[RunnerStatus, bool]:
                async with gate:
                    health, models, renewing = await self._checked(
                        host.name, name, fresh=request.fresh
                    )
                    sign_ins, sign_renewing = await self._sign_ins_for(
                        host.name, name, fresh=request.fresh
                    )
                    return (
                        RunnerStatus(
                            host=host.name,
                            runner=name,
                            health=health,
                            models=models,
                            sign_ins=sign_ins,
                        ),
                        renewing or sign_renewing,
                    )

            return await asyncio.gather(*(one(name) for name in self._names()))

        per_host = await asyncio.gather(*(one_host(host) for host in hosts))
        items = [status for found in per_host for status, _ in found]
        renewing = any(flag for found in per_host for _, flag in found)
        # (Every harness has its row, whatever went wrong: what could not be asked is in its
        # health's problems, where the listing shows it, not dropped from the listing.)
        return RunnerStatusList(items=items, problems=[], renewing=renewing)

    async def _checked(
        self, host: str, name: str, *, fresh: bool = False
    ) -> tuple[RunnerHealth, list[RunnerModel], bool]:
        """What the harness called `name` on `host` says about itself, and its models, from
        memory (45.38). Anything that cannot be asked is a problem in its health, never an
        exception and never a missing row: a harness udl cannot make (its settings do not fit
        it), one whose doctor fails, and one whose models cannot be listed all still say which
        harness they are."""
        health_answer, models_answer = await asyncio.gather(
            self._read_health(host, name, fresh=fresh),
            self._read_models(host, name, fresh=fresh),
        )
        renewing = health_answer.renewing or models_answer.renewing
        if health_answer.value is None:
            if health_answer.problem is not None:
                health = RunnerHealth(installed=False, problems=[health_answer.problem])
            elif health_answer.renewing:
                health = RunnerHealth(installed=False, detail="still being read")
            else:
                health = RunnerHealth(installed=False, problems=["udl could not ask it"])
        else:
            health = health_answer.value
            if health_answer.problem is not None:
                health = health.model_copy(
                    update={"problems": [*health.problems, health_answer.problem]}
                )
        models = list(models_answer.value or [])
        if models_answer.problem is not None and models_answer.problem not in health.problems:
            health = health.model_copy(
                update={"problems": [*health.problems, models_answer.problem]}
            )
        return health, models, renewing

    async def _read_health(
        self, host: str, name: str, sign_in: str = "Default", *, fresh: bool = False
    ) -> RememberedAnswer[RunnerHealth]:
        """A harness sign-in's health, remembered for `HEALTH_TTL` (45.38)."""
        return await self._service.memory.runner_health.read(
            ("runner", host, name, "health", sign_in),
            lambda: self._load_health(host, name, sign_in),
            ttl=HEALTH_TTL,
            fresh=fresh,
        )

    async def _load_health(self, host: str, name: str, sign_in: str) -> RunnerHealth:
        try:
            runner = await self.runner(host, name, sign_in)
        except _ASK_FAILED as failure:
            raise _Problem(f"udl cannot make it: {_why(failure)}") from failure
        try:
            health = await self._health(host, name, runner, sign_in)
        except _ASK_FAILED as failure:
            raise _Problem(f"udl could not ask it: {_why(failure)}") from failure
        return health.model_copy(
            update={"capabilities": sorted(getattr(runner, "capabilities", ()))}
        )

    async def _read_models(
        self, host: str, name: str, *, fresh: bool = False
    ) -> RememberedAnswer[list[RunnerModel]]:
        """A harness's models, remembered for `MODELS_TTL` (45.38)."""
        return await self._service.memory.runner_models.read(
            ("runner", host, name, "models"),
            lambda: self._load_models(host, name),
            ttl=MODELS_TTL,
            fresh=fresh,
        )

    async def _load_models(self, host: str, name: str) -> list[RunnerModel]:
        try:
            runner = await self.runner(host, name)
        except _ASK_FAILED as failure:
            raise _Problem(f"udl cannot make it: {_why(failure)}") from failure
        try:
            return await runner.models()
        except _ASK_FAILED as failure:
            raise _Problem(f"its models: {_why(failure)}") from failure

    def _forget_runner(self, host: str, name: str, sign_in: str | None = None) -> None:
        """Forget what was remembered of one harness (or one sign-in) after a change."""
        if sign_in is None:
            self._service.memory.forget("runner", host, name)
        else:
            self._service.memory.forget("runner", host, name, "health", sign_in)

    def _names(self) -> list[str]:
        """The runners udl has, sorted."""
        return [info.name for info in self._service.registry.plugins(RUNNERS)]

    async def runner(self, host: str, name: str, sign_in: str = "Default") -> AnAgentRunner:
        """The runner called `name`, on the host called `host`, made from its settings, for
        `sign_in` (`Default`: the harness's present folder). Raises DoesNotExist for a host,
        runner or named sign-in there is not, ConfigError for settings that do not fit it.

        One object per (host, runner, sign-in), kept for as long as its options and its host's
        record say the same (27.7): a real runner keeps each session's spec on the object, so a
        second object would not know the session the first one started. The lock is per
        (host, runner, sign-in), so two callers that arrive together do not each make one."""
        key = (host, name, sign_in)
        async with self._lock(key):
            return await self._runner(key, host, name, sign_in)

    def _lock(self, key: tuple[str, str, str]) -> asyncio.Lock:
        """The lock for `key` (made the first time it is asked for)."""
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def _runner(
        self, key: tuple[str, str, str], host: str, name: str, sign_in: str = "Default"
    ) -> AnAgentRunner:
        """The object for `key`, made once and kept while its options and host say the same."""
        cls = self._service.registry.get(RUNNERS, name)
        try:
            made = await self._service.plugin_settings(name)
        except DoesNotExist:
            # (A runner's options are its config file table until it declares a settings model.)
            try:
                made = cls.options_model.model_validate(
                    self._service.settings.integrations.get(name, {})
                )
            except ValidationError as failure:
                raise ConfigError(
                    f"The {name} runner's settings do not fit it: {failure}"
                ) from failure
        if not isinstance(made, cls.options_model):
            raise ConfigError(
                f"The {name} runner's settings are {type(made).__qualname__}, not its "
                f"options_model's ({cls.options_model.__qualname__})"
            )
        found = await self._service.hosts.get(host)
        kept = self._runners.get(key)
        if kept is not None and kept.options == made and kept.host == found:
            return kept.runner
        # (A runner whose settings or host changed is made again. Its sessions may still be
        # running on the old object, so that one goes to `_retired` and `runner_for` hands it
        # back for their turns and their stop: a session started before the change ends on the
        # object it began on, and a new session begins on the new one.)
        if kept is not None:
            await self._retire(key, kept)
        shell = self._service.hosts.shell_of(found)
        if sign_in != "Default":
            record = await self._sign_in_record(host, name, sign_in)
            variable = getattr(cls, "sign_in_variable", None)
            if variable is None:
                raise NotAllowed(f"{name} cannot hold several sign-ins")
            shell = signed_in_shell(
                shell,
                variable=variable,
                folder=await self._folder_path(found, shell, record.folder),
                drop=frozenset(getattr(cls, "auth_variables", ())),
            )
        runner = cls(made, shell=shell, clock=self._service.clock)
        self._runners[key] = _Made(runner=runner, options=made, host=found)
        return runner

    async def runner_for(
        self, host: str, name: str, session: str, sign_in: str = "Default"
    ) -> AnAgentRunner:
        """The runner a session belongs to: the object it was started on, when that one was
        replaced (27.7). A session udl does not know gets the current one.

        The current object is settled first (`_runner`, which retires the old one when the
        settings or the host changed), so a session whose turn is the first call after a change is
        routed to the object it began on, not to the new one."""
        key = (host, name, sign_in)
        async with self._lock(key):
            current = await self._runner(key, host, name, sign_in)
            for made in self._retired.get(key, ()):
                if session in made.sessions:
                    return made.runner
            kept_current = self._runners.get(key)
            if kept_current is not None and session in kept_current.sessions:
                return current
            # (A session started before a sign-in was renamed keeps its old object, which may be
            # under any sign-in's key; look through the rest too.)
            for other, retired in self._retired.items():
                if other[:2] == (host, name) and other != key:
                    for made in retired:
                        if session in made.sessions:
                            return made.runner
            for other, made in self._runners.items():
                if other[:2] == (host, name) and other != key and session in made.sessions:
                    return made.runner
            return current

    async def _health(
        self, host: str, name: str, runner: AnAgentRunner, sign_in: str = "Default"
    ) -> RunnerHealth:
        """The runner's health, with what the dispatcher last saw of its quota (27.7)."""
        health = await runner.health()
        return health.model_copy(update={"limited_until": self._limited.get((host, name, sign_in))})

    def limited_until(
        self, host: str, runner: str, sign_in: str = "Default"
    ) -> AwareDatetime | None:
        """When `sign_in`'s quota is back, as the dispatcher last noted it (62.12)."""
        return self._limited.get((host, runner, sign_in))

    def limited(
        self, host: str, runner: str, until: AwareDatetime | None, sign_in: str = "Default"
    ) -> None:
        """Note that the harness on `host` is out of quota until `until` (what the dispatcher
        sees, 27.7); None forgets it."""
        key = (host, runner, sign_in)
        if until is None:
            self._limited.pop(key, None)
        else:
            self._limited[key] = until
        self._forget_runner(host, runner, sign_in)

    def started(
        self,
        host: str,
        runner: str,
        session: str,
        *,
        on: AnAgentRunner | None = None,
        sign_in: str = "Default",
    ) -> None:
        """Note that a session is running there (an update waits for it to end) and which object
        it is on — the one that started it, when the caller names it (27.7): a change settled
        between the start and this call must not move the session to the new object."""
        key = (host, runner, sign_in)
        self._sessions.setdefault(key, set()).add(session)
        if on is not None:
            # (The object that started it, by identity. `ended` may have pruned an empty retired
            # object in the window, so the session is kept on the object it began on — a `None`
            # host says that object is not the current one, and `runner_for` only reads `sessions`.)
            for made in (self._runners.get(key), *self._retired.get(key, ())):
                if made is not None and made.runner is on:
                    made.sessions.add(session)
                    return
            for other, made in self._runners.items():
                if other[:2] == (host, runner) and made.runner is on:
                    made.sessions.add(session)
                    return
            self._retired.setdefault(key, []).append(
                _Made(runner=on, options=on.options, host=None, sessions={session})
            )
            return
        kept = self._runners.get(key)
        if kept is not None:
            kept.sessions.add(session)

    def ended(self, host: str, runner: str, session: str) -> None:
        """Note that a session has ended, and let a replaced object go when its last one does."""
        for key in list(self._sessions):
            if key[:2] == (host, runner):
                self._sessions[key].discard(session)
                gone: list[_Made] = []
                kept: list[_Made] = []
                for made in self._retired.get(key, ()):
                    made.sessions.discard(session)
                    if made.sessions:
                        kept.append(made)
                    else:
                        gone.append(made)
                if kept:
                    self._retired[key] = kept
                else:
                    self._retired.pop(key, None)
                for made in gone:
                    self._schedule_close(made)

    async def _retire(self, key: tuple[str, str, str], made: _Made) -> None:
        """Keep an object with running sessions for them, or close it at once."""
        if made.sessions:
            self._retired.setdefault(key, []).append(made)
            return
        await self._close_once(made)

    async def _close_once(self, made: _Made) -> None:
        """Close an object once."""
        if made.closed:
            return
        made.closed = True
        await made.runner.close()

    def _schedule_close(self, made: _Made) -> None:
        """Close an object whose last session has ended, keeping the task for stop()."""
        if made.closed:
            return

        async def closing() -> None:
            try:
                await self._close_once(made)
            except Exception as error:  # noqa: BLE001 - (a close failure must not be lost)
                log.warning("Could not close a retired runner: %s", error)

        task = asyncio.create_task(closing(), name="udl close retired runner")
        self._closing.add(task)
        task.add_done_callback(self._closing.discard)

    def retired(self, host: str, runner: str, sign_in: str = "Default") -> bool:
        """Whether a replaced object is still kept for its running sessions (27.7)."""
        return any(key[:2] == (host, runner) for key in self._retired)

    def running(self, host: str, runner: str, sign_in: str | None = None) -> int:
        """How many sessions are running there (all sign-ins unless one is named)."""
        return sum(
            len(sessions)
            for key, sessions in self._sessions.items()
            if key[:2] == (host, runner) and (sign_in is None or key[2] == sign_in)
        )

    # -- named sign-ins (62.12) ----------------------------------------------------------------

    def _records(self) -> AppRecords:
        """The app records where sign-ins are kept."""
        return AppRecords(self._service.db)

    async def _sign_in_in_use(self, host: str, runner: str, name: str) -> bool:
        """Whether a running session or chat is using this sign-in (62.12)."""
        from udl.plugins.apps.orch import records as orch_records
        from udl.plugins.apps.orch.agents import SessionState

        if self.running(host, runner, name) > 0:
            return True
        active = {SessionState.STARTING, SessionState.RUNNING}
        agents = {
            agent.name
            for agent in await self._records().list(orch_records.Agent)
            if agent.host == host and agent.runner == runner
        }
        for session in await self._records().list(orch_records.AgentSession):
            if session.agent in agents and session.sign_in == name and session.state in active:
                return True
        for chat in await self._records().list(orch_records.Chat):
            if (
                chat.host == host
                and chat.runner == runner
                and chat.sign_in == name
                and chat.state in active
            ):
                return True
        return False

    async def _sign_in_records(self, host: str, runner: str) -> list[SignIn]:
        """Every named sign-in of one harness on one machine."""
        found = await self._records().list(
            SignIn, RecordQuery(where={"machine": host, "harness": runner})
        )
        return sorted(found, key=lambda one: one.name.casefold())

    async def _sign_in_record(self, host: str, runner: str, name: str) -> SignIn:
        """One named sign-in, or DoesNotExist (never a fallback to Default)."""
        for one in await self._sign_in_records(host, runner):
            if one.name == name:
                return one
        raise DoesNotExist(
            f"There is no sign-in {name!r} for {runner} on {host}",
            hint="Add it first, or use the Default sign-in.",
        )

    async def sign_in_record(self, host: str, runner: str, name: str) -> SignIn:
        """One named sign-in (raises DoesNotExist when there is none)."""
        return await self._sign_in_record(host, runner, name)

    async def has_sign_in(self, host: str, runner: str, name: str) -> bool:
        """Whether this sign-in exists now (`Default` always does)."""
        if name == "Default":
            return True
        try:
            await self._sign_in_record(host, runner, name)
        except DoesNotExist:
            return False
        return True

    def _capabilities(self, name: str) -> frozenset[str]:
        """What the runner plugin says it can do beyond a turn."""
        cls = self._service.registry.get(RUNNERS, name)
        return frozenset(getattr(cls, "capabilities", ()))

    async def _agents_using(self, host: str, runner: str, name: str) -> list[str]:
        """The agents whose sessions use this sign-in."""
        return (await self._agents_by_sign_in(host, runner)).get(name, [])

    async def _agents_by_sign_in(self, host: str, runner: str) -> dict[str, list[str]]:
        """The agents using each named sign-in of one harness on one machine, read once."""
        from udl.plugins.apps.orch import records as orch_records

        found: dict[str, list[str]] = {}
        for agent in await self._records().list(orch_records.Agent):
            if agent.host != host or agent.runner != runner:
                continue
            for name in agent.sign_ins or ["Default"]:
                found.setdefault(name, []).append(agent.name)
        return {name: sorted(names) for name, names in found.items()}

    async def _home(self, found: Host, shell: HostShell) -> str:
        """The home folder of the host's user."""
        if found.transport is HostTransport.LOCAL:
            return str(Path.home())
        made = await shell.run(["sh", "-c", 'printf "%s" "$HOME"'])
        home = made.stdout.strip()
        if not home.startswith("/"):
            raise UDLError(f"Could not find the home folder on {found.name}")
        return home

    async def _folder_path(self, found: Host, shell: HostShell, folder: str) -> str:
        """A sign-in record's folder, checked and with a leading `~` expanded on the host."""
        if folder == "~" or folder.startswith("~/"):
            home = await self._home(found, shell)
            folder = f"{home}{folder[1:]}"
        if not folder.startswith("/") or ".." in Path(folder).parts:
            raise NotAllowed(f"The sign-in folder {folder!r} is not an absolute path")
        return folder

    async def _make_folder(self, found: Host, shell: HostShell, folder: str) -> None:
        """Make a sign-in's folder, mode 0700 from the start (never through a link)."""
        del found
        await self._folder_script(shell, "make", folder)

    async def _remove_folder(self, found: Host, shell: HostShell, folder: str) -> None:
        """Remove a sign-in's folder (only under udl's sign-ins folder)."""
        del found
        await self._folder_script(shell, "remove", folder)

    async def _folder_script(self, shell: HostShell, mode: str, folder: str) -> None:
        """Make or remove a sign-in folder on any host, checking every part from `sign-ins`."""
        marker = "/.local/share/udl/sign-ins/"
        at = folder.find(marker)
        if at < 0 or ".." in Path(folder).parts:
            raise NotAllowed(f"Refusing to {mode} {folder!r}: not a udl sign-in folder")
        base = folder[: at + len(marker) - 1]
        relative = folder[at + len(marker) :]
        parts = relative.split("/") if relative else []
        if mode == "remove" and not parts:
            raise NotAllowed(f"Refusing to remove {folder!r}: not a udl sign-in folder")
        if any(part in ("", ".", "..") for part in parts):
            raise NotAllowed(f"Refusing to {mode} {folder!r}: not a udl sign-in folder")
        result = await shell.run(
            ["sh", "-c", _FOLDER_SCRIPT, "sh", mode, base, *parts],
            check=False,
        )
        if result.returncode == 42:
            raise NotAllowed(f"Refusing to {mode} {folder!r}: a part is a link")
        if result.returncode == 43:
            raise NotAllowed(f"Refusing to {mode} {folder!r}: a part is not a folder")
        if result.returncode != 0:
            raise PluginError(
                f"Could not {mode} the sign-in's folder {folder!r}: {result.stderr.strip()}"
            )

    async def _refresh_sign_in(self, record: SignIn) -> SignIn:
        """Ask the harness about one named sign-in and keep what it says on the record."""
        try:
            runner = await self.runner(record.machine, record.harness, record.name)
            health = await self._health(record.machine, record.harness, runner, record.name)
        except _ASK_FAILED:
            return record
        updated = record.model_copy(
            update={
                "signed_in": health.signed_in,
                "account": health.account or "",
                "plan": health.plan or "",
            }
        )
        if updated.model_dump(exclude={"updated_at", "created_at"}) != record.model_dump(
            exclude={"updated_at", "created_at"}
        ):
            return await self._records().save(updated)
        return record

    async def _sign_ins_for(
        self,
        host: str,
        runner: str,
        *,
        include_health: bool = True,
        allowed: frozenset[str] | None = None,
        checked: bool = False,
        agents: dict[str, list[str]] | None = None,
        fresh: bool = False,
    ) -> tuple[list[SignInInfo], bool]:
        """The Default and named sign-ins of one harness on one machine, filtered to what the
        caller may see (62.12). Each sign-in's health is remembered (45.38)."""
        if not checked:
            allowed = await self._allowed_sign_ins([host], [runner])
        if agents is None:
            agents = await self._agents_by_sign_in(host, runner)
        items: list[SignInInfo] = []
        renewing = False
        if allowed is None or resources.sign_in(host, runner, "Default") in allowed:
            health: RunnerHealth | None = None
            if include_health:
                answer = await self._read_health(host, runner, "Default", fresh=fresh)
                renewing = renewing or answer.renewing
                if answer.value is not None:
                    health = answer.value
                    if answer.problem is not None:
                        problem = answer.problem
                        health = health.model_copy(update={"problems": [*health.problems, problem]})
            items.append(
                SignInInfo(
                    host=host,
                    runner=runner,
                    name="Default",
                    default=True,
                    signed_in=bool(health and health.signed_in),
                    account=(health.account or "") if health else "",
                    plan=(health.plan or "") if health else "",
                    problems=list(health.problems) if health else [],
                    agents=agents.get("Default", []),
                    health=health,
                )
            )
        records = await self._sign_in_records(host, runner)
        for record in records:
            if allowed is not None and resources.sign_in(host, runner, record.name) not in allowed:
                continue
            health = None
            if include_health:
                answer = await self._read_health(host, runner, record.name, fresh=fresh)
                renewing = renewing or answer.renewing
                if answer.value is not None:
                    health = answer.value
                    if answer.problem is not None:
                        problem = answer.problem
                        health = health.model_copy(update={"problems": [*health.problems, problem]})
            items.append(
                SignInInfo(
                    host=host,
                    runner=runner,
                    name=record.name,
                    folder=record.folder,
                    signed_in=bool(health.signed_in) if health else record.signed_in,
                    account=(health.account or record.account) if health else record.account,
                    plan=(health.plan or record.plan) if health else record.plan,
                    problems=list(health.problems) if health else [],
                    agents=agents.get(record.name, []),
                    health=health,
                )
            )
        return (
            sorted(
                items,
                key=lambda item: (
                    len(item.agents),
                    item.name != "Default",
                    item.name.casefold(),
                ),
            ),
            renewing,
        )

    async def _allowed_sign_ins(
        self, hosts: Sequence[str] | None = None, runners: Sequence[str] | None = None
    ) -> frozenset[str] | None:
        """The `sign_in:<host>/<runner>/<name>` resources the current caller may read, or None
        when they may read the whole workspace (or there is no permission check). Only the
        hosts and runners asked about are looked at."""
        from udl.people import principals
        from udl.people.grants import ResourceFilter, needs_permission_check, statements_for

        who = principals.current_principal.get()
        if who is None or not needs_permission_check(who):
            return None
        statements = await statements_for(
            who,
            self._service.workspace,
            hub=self._service.hub_db,
            db=self._service.db,
            registry=self._service.registry,
        )
        filter_ = ResourceFilter(statements, "orch.read")
        host_names = (
            list(hosts)
            if hosts is not None
            else [found.name for found in await self._service.hosts.all()]
        )
        runner_names = list(runners) if runners is not None else self._names()
        allowed: set[str] = set()
        for host in host_names:
            for runner in runner_names:
                for name in [
                    "Default",
                    *[r.name for r in await self._sign_in_records(host, runner)],
                ]:
                    resource = resources.sign_in(host, runner, name)
                    if filter_.allows(resource):
                        allowed.add(resource)
        return frozenset(allowed)

    async def list_sign_ins(self, request: ListSignInsRequest) -> SignInList:
        """List harness sign-ins, with their folders, health and the agents that use them."""
        hosts = (
            [await self._service.hosts.get(request.host)]
            if request.host
            else (await self._service.hosts.all())
        )
        names = [request.runner] if request.runner else self._names()
        allowed = await self._allowed_sign_ins([found.name for found in hosts], names)
        items: list[SignInInfo] = []
        renewing = False
        for found in hosts:
            for name in names:
                found_items, found_renewing = await self._sign_ins_for(
                    found.name, name, allowed=allowed, checked=True
                )
                items.extend(found_items)
                renewing = renewing or found_renewing
        return SignInList(items=items, renewing=renewing)

    async def _sign_in_state(self, host: str, runner: str, sign_in: str) -> tuple[bool, str] | None:
        """Whether `sign_in` is signed in and as whom, or None when it cannot be read."""
        try:
            made = await self.runner(host, runner, sign_in)
            health = await self._health(host, runner, made, sign_in)
        except _ASK_FAILED:
            return None
        if not health.installed or (not health.signed_in and health.detail):
            return None
        return (bool(health.signed_in), health.account or "")

    async def add_sign_in(self, request: AddSignInRequest) -> SignInInfo:
        """Make a named sign-in with its own folder, mode 0700, under
        `~/.local/share/udl/sign-ins/<harness>/s-<short id>`."""
        if "several_sign_ins" not in self._capabilities(request.runner):
            raise NotAllowed(
                f"{request.runner} cannot hold several sign-ins",
                hint="It keeps its one sign-in (Default).",
            )
        if request.name == "Default":
            raise NotAllowed(
                "'Default' is the harness's present sign-in",
                hint="Pick another name for a new sign-in.",
            )
        existing = await self._sign_in_records(request.host, request.runner)
        if any(one.name == request.name for one in existing):
            raise NotAllowed(
                f"There is already a sign-in {request.name!r} for {request.runner} on "
                f"{request.host}",
                hint="Pick another name, or sign in to it.",
            )
        before: dict[str, tuple[bool, str] | None] = {}
        existing_names = ["Default", *[one.name for one in existing]]
        if request.runner == "claude-code":
            for existing_name in existing_names:
                before[existing_name] = await self._sign_in_state(
                    request.host, request.runner, existing_name
                )
        found = await self._service.hosts.get(request.host)
        shell = self._service.hosts.shell_of(found)
        home = await self._home(found, shell)
        folder = ""
        for _ in range(100):
            candidate = (
                f"{home}/.local/share/udl/sign-ins/{request.runner}/s-{secrets.token_hex(4)}"
            )
            if found.transport is HostTransport.LOCAL:
                if not await asyncio.to_thread(Path(candidate).exists):
                    folder = candidate
                    break
            else:
                folder = candidate
                break
        if not folder:
            raise PluginError("Could not find a free folder name for the sign-in")
        await self._make_folder(found, shell, folder)
        saved = await self._records().save(
            SignIn(
                machine=request.host,
                harness=request.runner,
                name=request.name,
                folder=folder,
            )
        )
        notice = ""
        offer_sign_out = False
        signed_in = saved.signed_in
        account = saved.account
        plan = saved.plan
        if request.runner == "claude-code":
            now = await self._sign_in_state(request.host, request.runner, request.name)
            if now is None:
                notice = (
                    "udl could not read whether this new sign-in is signed in. "
                    "Sign in to it, or sign out the new sign-in if it is not right."
                )
                offer_sign_out = True
            else:
                signed_in, account = now
                if not signed_in:
                    notice = (
                        "This new sign-in is not signed in yet. "
                        "Sign in to it, or sign out the new sign-in and try again."
                    )
                    offer_sign_out = True
            changed: list[str] = []
            for existing_name in existing_names:
                was = before.get(existing_name)
                current = await self._sign_in_state(request.host, request.runner, existing_name)
                if was is not None and current is not None and current != was:
                    if not current[0]:
                        changed.append(f"{existing_name} is now signed out")
                    else:
                        changed.append(
                            f"{existing_name} now answers as {current[1] or 'another account'}"
                        )
                    if existing_name != "Default":
                        record = await self._sign_in_record(
                            request.host, request.runner, existing_name
                        )
                        existing_notice = (
                            f"The new sign-in {request.name!r} changed this one's answer: "
                            f"{changed[-1]}. You can sign out {request.name!r} to put it back."
                        )
                        await self._records().save(
                            record.model_copy(
                                update={"notice": existing_notice, "offer_sign_out": True}
                            )
                        )
            if changed:
                text = "The new sign-in changed another sign-in: " + "; ".join(changed) + "."
                notice = (
                    f"{notice} {text} You can sign out {request.name!r} to put it back.".strip()
                )
                offer_sign_out = True
        saved = await self._records().save(
            saved.model_copy(
                update={
                    "signed_in": signed_in,
                    "account": account,
                    "plan": plan,
                    "notice": notice,
                    "offer_sign_out": offer_sign_out,
                }
            )
        )
        self._forget_runner(request.host, request.runner)
        return SignInInfo(
            host=saved.machine,
            runner=saved.harness,
            name=saved.name,
            folder=saved.folder,
            signed_in=saved.signed_in,
            account=saved.account,
            plan=saved.plan,
            agents=[],
            notice=saved.notice,
            offer_sign_out=saved.offer_sign_out,
        )

    async def rename_sign_in(self, request: RenameSignInRequest) -> SignInInfo:
        """Rename a named sign-in, keeping its folder and the agents that use it."""
        if request.name == "Default":
            raise NotAllowed("The Default sign-in cannot be renamed")
        record = await self._sign_in_record(request.host, request.runner, request.name)
        if request.new_name == "Default":
            raise NotAllowed("'Default' is the harness's present sign-in")
        if request.new_name == request.name:
            return await self._sign_in_info(record)
        existing = await self._sign_in_records(request.host, request.runner)
        if any(one.name == request.new_name for one in existing):
            raise NotAllowed(
                f"There is already a sign-in {request.new_name!r} for {request.runner} on "
                f"{request.host}"
            )
        updated = await self._records().save(record.model_copy(update={"name": request.new_name}))
        await self._close_sign_in_runner(request.host, request.runner, request.name)
        from udl.plugins.apps.orch import records as orch_records

        agents = await self._records().list(orch_records.Agent)
        for agent in agents:
            if agent.host != request.host or agent.runner != request.runner:
                continue
            if request.name in agent.sign_ins:
                names = [request.new_name if one == request.name else one for one in agent.sign_ins]
                await self._records().save(agent.model_copy(update={"sign_ins": names}))
        sessions = await self._records().list(orch_records.AgentSession)
        for session in sessions:
            if (
                session.sign_in == request.name
                and session.ref.host == request.host
                and session.ref.runner == request.runner
            ):
                await self._records().save(session.model_copy(update={"sign_in": request.new_name}))
        chats = await self._records().list(orch_records.Chat)
        for chat in chats:
            if (
                chat.host == request.host
                and chat.runner == request.runner
                and chat.sign_in == request.name
            ):
                await self._records().save(chat.model_copy(update={"sign_in": request.new_name}))
        self._forget_runner(request.host, request.runner)
        return await self._sign_in_info(updated)

    async def _sign_in_info(self, record: SignIn) -> SignInInfo:
        """One named sign-in's info, with fresh health."""
        health: RunnerHealth | None = None
        try:
            runner = await self.runner(record.machine, record.harness, record.name)
            health = await self._health(record.machine, record.harness, runner, record.name)
        except _ASK_FAILED:
            health = None
        return SignInInfo(
            host=record.machine,
            runner=record.harness,
            name=record.name,
            folder=record.folder,
            signed_in=bool(health.signed_in) if health else record.signed_in,
            account=(health.account or record.account) if health else record.account,
            plan=(health.plan or record.plan) if health else record.plan,
            problems=list(health.problems) if health else [],
            agents=await self._agents_using(record.machine, record.harness, record.name),
            health=health,
            notice=record.notice,
            offer_sign_out=record.offer_sign_out,
        )

    async def remove_sign_in(self, request: RemoveSignInRequest) -> SignInRemoved:
        """Remove a named sign-in and its folder; refuses while agents use it unless `force`."""
        if request.name == "Default":
            raise NotAllowed(
                "The Default sign-in is the harness's own and cannot be removed",
                hint="Sign it out instead, or remove a named sign-in.",
            )
        record = await self._sign_in_record(request.host, request.runner, request.name)
        agents = await self._agents_using(request.host, request.runner, request.name)
        if agents and not request.force:
            raise NotAllowed(
                f"The sign-in {request.name!r} is used by " + ", ".join(agents),
                hint="Change those agents to another sign-in first, or pass force to remove it "
                "anyway.",
            )
        if await self._sign_in_in_use(request.host, request.runner, request.name):
            raise NotAllowed(
                f"The sign-in {request.name!r} is in use by a running session or chat",
                hint="Stop it first; a running session cannot be moved to another sign-in.",
            )
        found = await self._service.hosts.get(request.host)
        shell = self._service.hosts.shell_of(found)
        folder = await self._folder_path(found, shell, record.folder)
        await self._close_sign_in_runner(request.host, request.runner, request.name)
        await self._remove_folder(found, shell, folder)
        await self._records().delete(SignIn, record.id)
        if request.force and agents:
            from udl.plugins.apps.orch import records as orch_records

            for agent in await self._records().list(orch_records.Agent):
                if agent.host != request.host or agent.runner != request.runner:
                    continue
                if request.name not in agent.sign_ins or len(agent.sign_ins) <= 1:
                    continue
                names = [one for one in agent.sign_ins if one != request.name]
                await self._records().save(agent.model_copy(update={"sign_ins": names}))
        self._forget_runner(request.host, request.runner)
        return SignInRemoved(
            host=request.host, runner=request.runner, name=request.name, removed=True
        )

    # -- installing and setting up --------------------------------------------------------------

    async def install(self, request: InstallRunnerRequest) -> RunnerInstalled:
        """Install or update a harness on a host: only its own fixed argv, and never while a
        session is running there. Raises NotAllowed for a version that is not one, or while a
        session runs."""
        if request.version is not None and not VERSION.fullmatch(request.version):
            raise NotAllowed(
                f"{request.version!r} is not a version udl will install",
                hint="A version is letters, digits, dots and dashes (`latest`, `2.1.4`).",
            )
        if self.running(request.host, request.runner):
            raise NotAllowed(
                f"{request.runner} has a session running on {request.host}",
                hint="An update waits for it to end (an upgraded harness mid-turn is lost work).",
            )
        runner = await self.runner(request.host, request.runner)
        output: list[str] = []
        async for line in runner.install(request.version):
            output.append(line)
        self._forget_runner(request.host, request.runner)
        health = await self._health(request.host, request.runner, runner)
        return RunnerInstalled(
            host=request.host,
            runner=request.runner,
            version=health.version,
            output="".join(output)[-TAIL:],
        )

    async def setup(
        self,
        request: SetupRunnerRequest,
        *,
        roles: Sequence[str] = (),
        env: Mapping[str, str] | None = None,
    ) -> RunnerSetup:
        """Write a harness's deny policies and one agent file per role on a host, and set the
        service's environment (`env`: a provider's key by variable name). Idempotent."""
        runner = await self.runner(request.host, request.runner)
        files = await runner.setup(roles, env)
        self._forget_runner(request.host, request.runner)
        health = await self._health(request.host, request.runner, runner)
        return RunnerSetup(
            host=request.host,
            runner=request.runner,
            guards=health.guards,
            files=files,
        )

    # -- signing in and out --------------------------------------------------------------------

    async def login(self, request: StartLoginRequest) -> LoginAttempt:
        """Sign a harness sign-in in, and relay what it asks: one attempt per (host, runner,
        sign-in) at a time. Raises NotAllowed while another attempt is running."""
        self._forget_finished()
        for attempt in self._attempts.values():
            if (attempt.host, attempt.runner, attempt.sign_in) == (
                request.host,
                request.runner,
                request.sign_in,
            ):
                raise NotAllowed(
                    f"{request.runner} is already signing in on {request.host}",
                    hint=f"Its attempt is {attempt.id}: answer it, or wait for it to end.",
                )
        runner = await self.runner(request.host, request.runner, request.sign_in)
        try:
            interaction = await runner.login(request.provider)
        except LoginByHand as by_hand:
            # (A harness that cannot be driven without a terminal: the command, not a failure.
            # Any other error is udl's own, and goes to the caller as it is.)
            attempt = LoginAttempt(
                id=str(uuid4()),
                host=request.host,
                runner=request.runner,
                sign_in=request.sign_in,
                done=True,
                ok=False,
                prompt="\n".join(part for part in (by_hand.message, by_hand.hint) if part),
                command=by_hand.command,
            )
            self._attempts[attempt.id] = _Attempt(
                id_=attempt.id,
                host=request.host,
                runner=request.runner,
                interaction=_Ended(),
                attempt=attempt,
            )
            return attempt
        attempt = LoginAttempt(
            id=str(uuid4()),
            host=request.host,
            runner=request.runner,
            sign_in=request.sign_in,
        )
        running = _Attempt(
            id_=attempt.id,
            host=request.host,
            runner=request.runner,
            interaction=interaction,
            attempt=attempt,
        )
        self._attempts[attempt.id] = running
        running.task = asyncio.create_task(
            self._watch(running), name=f"udl login {request.host}/{request.runner}"
        )
        return await self._first(running)

    async def reply(self, request: LoginReplyRequest) -> LoginAttempt:
        """Give a running sign-in what it asked for (a code, or a line)."""
        running = self._attempt(request.id)
        await running.interaction.write(request.text)
        return await self._read(running)

    async def status(self, request: LoginStatusRequest) -> LoginStatus:
        """How a sign-in is going (and whether it ended signed in)."""
        running = self._attempt(request.id)
        if running.attempt.done:
            return LoginStatus(attempt=running.shown())
        return LoginStatus(attempt=await self._read(running))

    async def logout(self, request: LogoutRunnerRequest) -> RunnerSignedOut:
        """Sign a harness out. `confirm` must be `<host>/<runner>`, or `<host>/<runner>/<name>`
        for a named sign-in, so it is never a typo."""
        expected = f"{request.host}/{request.runner}"
        if request.sign_in != "Default":
            expected = f"{expected}/{request.sign_in}"
        if request.confirm != expected:
            raise NotAllowed(
                f"confirm says {request.confirm!r}, not {expected}",
                hint="A sign-out names the host and runner (and sign-in, when named) it signs out.",
            )
        runner = await self.runner(request.host, request.runner, request.sign_in)
        await runner.logout()
        await self._close_sign_in_runner(request.host, request.runner, request.sign_in)
        if request.sign_in != "Default":
            record = await self._sign_in_record(request.host, request.runner, request.sign_in)
            await self._records().save(
                record.model_copy(update={"signed_in": False, "account": "", "plan": ""})
            )
        self._forget_runner(request.host, request.runner)
        return RunnerSignedOut(host=request.host, runner=request.runner, sign_in=request.sign_in)

    def attempt_host(self, id_: str) -> str | None:
        """The host a running sign-in attempt is on, or None when there is no such attempt."""
        found = self._attempts.get(id_)
        return found.attempt.host if found is not None else None

    def _attempt(self, id_: str) -> _Attempt:
        found = self._attempts.get(id_)
        if found is None:
            raise DoesNotExist(
                f"No sign-in attempt {id_!r}",
                hint="An attempt ends after ten minutes, and is forgotten when the next starts.",
            )
        return found

    def _forget_finished(self) -> None:
        """Drop the attempts that have ended (they are only kept until the next one starts)."""
        for id_, running in list(self._attempts.items()):
            if running.attempt.done and (running.task is None or running.task.done()):
                del self._attempts[id_]

    async def _first(self, running: _Attempt) -> LoginAttempt:
        """What a harness printed as its attempt started (it has a moment to say it)."""
        said = await running.interaction.read()
        if said:
            running.said = (running.said + said).strip()
        running.attempt = running.attempt.model_copy(
            update={"prompt": running.said, "expects": _expects(running.said)}
        )
        return running.shown()

    async def _read(self, running: _Attempt) -> LoginAttempt:
        """What a harness has printed since the last read."""
        if not running.attempt.done:
            said = await running.interaction.read()
            if said:
                running.said = (running.said + said).strip()
                running.attempt = running.attempt.model_copy(
                    update={"prompt": running.said, "expects": _expects(running.said)}
                )
        return running.shown()

    async def _watch(self, running: _Attempt) -> None:
        """Wait for the sign-in to end (or ten minutes), then say how it ended and let it go."""
        ok = False
        try:
            async with self._service.clock.timeout(LOGIN_TIMEOUT):
                code = await running.interaction.wait()
            ok = code == 0
        except TimeoutError:
            running.said = f"{running.said}\n(udl ended it after ten minutes)".strip()
        finally:
            await running.interaction.close()
            running.attempt = running.attempt.model_copy(
                update={"prompt": running.said, "done": True, "ok": ok}
            )
            if running.sign_in != "Default":
                with contextlib.suppress(UDLError, PluginError):
                    record = await self._sign_in_record(
                        running.host, running.runner, running.sign_in
                    )
                    await self._refresh_sign_in(record)
            self._forget_runner(running.host, running.runner)

    async def _close_sign_in_runner(self, host: str, runner: str, sign_in: str) -> None:
        """Retire or close the current runner object of one sign-in, if there is one."""
        key = (host, runner, sign_in)
        kept = self._runners.pop(key, None)
        if kept is not None:
            await self._retire(key, kept)

    async def stop(self) -> None:
        """End every sign-in that is running and close every runner (the service is going
        down)."""
        for running in self._attempts.values():
            if running.task is not None and not running.task.done():
                running.task.cancel()
        await asyncio.gather(
            *(running.task for running in self._attempts.values() if running.task is not None),
            return_exceptions=True,
        )
        for made in list(self._runners.values()):
            try:
                await self._close_once(made)
            except Exception as error:  # noqa: BLE001 - (still close the rest)
                log.warning("Could not close a runner: %s", error)
        self._runners.clear()
        for retired in self._retired.values():
            for made in retired:
                try:
                    await self._close_once(made)
                except Exception as error:  # noqa: BLE001 - (still close the rest)
                    log.warning("Could not close a retired runner: %s", error)
        self._retired.clear()
        closing = list(self._closing)
        if closing:
            await asyncio.gather(*closing, return_exceptions=True)
        self._closing.clear()


class _Ended:
    """An interaction that has already ended (a harness udl cannot drive)."""

    running = False

    async def read(self) -> str:
        return ""

    async def write(self, text: str) -> None:
        return

    async def close(self) -> None:
        return

    async def wait(self) -> int:
        return 1


def _expects(said: str) -> Literal["none", "code"]:
    """What a sign-in wants back: a code, when it asks for one (`paste the code`, `enter code`).
    A harness's own name is not an ask: "opencode" and "Claude Code" are matched as the words they
    are, so neither makes every sign-in look like it takes a code."""
    return "code" if _ASKS.search(said) else "none"


_ASKS: Final = re.compile(
    r"\b(?:paste|enter|type|provide|send)\b[^\n]{0,40}?\bcode\b"
    r"|\b(?:the|your|this|that)\s+code\b"
    r"|\bcode\s*[:?]",
    re.IGNORECASE,
)
"""What a harness says when it is asking for a code (and nothing it says otherwise)."""

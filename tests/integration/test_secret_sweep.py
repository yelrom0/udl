"""
----------------------
- test_secret_sweep.py -
----------------------

30.1, the sweep: every secret udl holds, looked for in everything a whole session leaves behind.

The card says a secret is in no record, log, `argv`, **event or transcript**. #122's note shows
each secret against records, logs and `argv`; this is the sweep that also covers events, the
transcript of an agent's session and of a person's chat, and the chat's own token.

Each value is distinct, so a hit names the secret that leaked, and each is *used*: the turn reads
the `op://` secret and uses the agent's token without echoing it, and the chat's token is the
one udl issues and keeps only the hash of. A value that does appear is a finding.
"""

# System Imports
import asyncio
import contextlib
import logging
import tempfile
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import ClassVar

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from support.integrations import FakeTokens, fake_integration
from support.runners import FakeRunner, FakeRunnerOptions, Sessions, Turn
from udl.config import APISettings
from udl.core.models import GetConfigRequest
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RECORD_KINDS, RecordQuery
from udl.errors import SecretStoreError, UDLError
from udl.hosts.shell import HostShell, LocalShell, ResourceLimits
from udl.hub.config import HubSettings
from udl.integrations.models import ConnectAccountRequest
from udl.plugins.apps.base import AppContext, AppEvents, AppRecords
from udl.plugins.apps.orch.chat import ChatInfo, chat_secret_ref
from udl.plugins.apps.orch.dispatcher import Dispatcher, first_prompt
from udl.plugins.apps.orch.models import QUEUED
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Feature,
    FeatureRecords,
    Project,
    ProjectRecords,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.settings import OrchSettings
from udl.plugins.apps.orch.tokens import issue_token
from udl.plugins.registry import APPS, INTEGRATIONS, RUNNERS, SECRET_RESOLVERS, PluginRegistry
from udl.plugins.runners.base import AgentEvent, SessionRef, TextDelta
from udl.plugins.secrets.base import SecretRef, SecretStore
from udl.plugins.secrets.resolvers import ResolverHealth, SecretResolver
from udl.process import CancelToken, ProcessResult

AGENT = "deepseek-b"
"""The agent that runs a turn."""

VALUES: dict[str, str] = {
    "op": "op-value-4c1b",
    "hub_db": "hub-db-secret-7a2d",
    "hub_workspace": "hub-ws-secret-9e4f",
    "account": "ghp-account-token-7e2d",
}
"""The values the test sets and sweeps for (distinct, so a hit names the secret that
leaked); the agent's and chat's tokens are merged in at the check, not kept here."""


class _OpResolver(SecretResolver):
    """The `op://` scheme, resolved to the test's own value (no `op` here)."""

    scheme = "op"

    def allows(self, reference: str) -> bool:
        return reference.startswith("vault/")

    async def resolve(self, reference: str) -> SecretStr:
        if reference == "vault/account":
            return SecretStr(VALUES["account"])
        if reference == "vault/down":
            raise SecretStoreError("op could not read 'vault/down': the vault is locked")
        return SecretStr(VALUES["op"])

    async def check(self) -> ResolverHealth:
        return ResolverHealth(ok=True, vaults=["vault"])


SCRIPT: dict[str, Turn] = {}
"""What each prompt's turn does (keyed by the dispatcher's own first prompt)."""


STORE = Sessions()
"""The sessions (they outlive the runner, as a real harness's do)."""
ARGV: list[list[str]] = []
"""Every `argv` the local shell ran (the app builds its own, so the class is patched)."""


class SweepRunner(FakeRunner):
    """`FakeRunner` on the recording shell, reading this module's script."""

    name: ClassVar[str] = "fake"

    def __init__(self, options: FakeRunnerOptions, *, shell: HostShell, clock: FakeClock) -> None:
        super().__init__(options, shell=shell, clock=clock, script=SCRIPT, store=STORE)


SECRETS: list[SecretStore] = []
"""The service's secret store, so a turn can read the `op://` secret as a tool call does."""
AGENT_TOKEN: list[str] = []
"""The agent's token, issued by the test (a turn uses it, never echoing it)."""


async def turn(runner: FakeRunner, session: SessionRef) -> AsyncIterator[AgentEvent]:
    """A turn that reads the `op://` secret and uses the agent's token, as a tool call does."""
    store = SECRETS[0]
    used = await store.get(SecretRef.of("op", "vault", "item"))
    assert used is not None
    yield TextDelta(text=f"read {len(used.get_secret_value())} characters")
    yield TextDelta(text=f"token {len(AGENT_TOKEN[0])} characters")


def sweep_registry() -> PluginRegistry:
    """The memory database, the secret store, the `op://` resolver, the fake runner and orch."""
    plugins = registry()
    plugins.register(RUNNERS, SweepRunner)
    plugins.register(APPS, Orch)
    plugins.register(SECRET_RESOLVERS, _OpResolver)
    plugins.register(INTEGRATIONS, fake_integration("acct"))
    return plugins


@pytest.fixture(autouse=True)
def fresh() -> None:
    """Each test starts with its own sessions and argv."""
    STORE.specs.clear()
    STORE.stopped.clear()
    STORE.turns = 0
    SCRIPT.clear()
    ARGV.clear()
    SECRETS.clear()
    AGENT_TOKEN.clear()
    STORE.secret_envs.clear()


async def test_every_secret_is_in_no_record_event_transcript_log_or_argv(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(30.1: a secret is in no record, log, `argv`, event or transcript — and each was used.)"""
    caplog.set_level(logging.DEBUG)
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "memory",
                    "url": f"memory://udl:{VALUES['hub_db']}@nas/udl",
                    "primary": True,
                }
            ],
            "workspace_db": (
                f"postgresql://udl:{VALUES['hub_workspace']}@db/udl?udl_schema=ws_{{workspace}}"
            ),
            "workspaces": {"default": {"local": True}},
        }
    )
    async with UDLService(
        settings(tmp_path, api=APISettings(api_key=SecretStr("test-key")), hub=hub),
        registry=sweep_registry(),
    ) as service:
        service.workspace = "default"
        SECRETS.append(service.secrets)
        await service.secrets.set(SecretRef.of("op", "vault", "item"), SecretStr("op://vault/item"))
        real_run = LocalShell.run

        async def recording_run(
            self: LocalShell,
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
            ARGV.append(list(argv))
            return await real_run(
                self,
                argv,
                cwd=cwd,
                env=env,
                secret_env=secret_env,
                stdin=stdin,
                within=within,
                cancel=cancel,
                check=check,
                tail=tail,
                limits=limits,
                unit=unit,
            )

        monkeypatch.setattr(LocalShell, "run", recording_run)
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
        await FeatureRecords(records).save_feature(Feature(project="udl", key="F-1", title="It"))
        await AgentRecords(records).save_agent(
            Agent(name=AGENT, title=AGENT, runner="fake", host="local")
        )
        task = await TaskRecords(records).save_task(
            Task(
                project="udl",
                feature="F-1",
                key="F-1.1",
                title="It",
                assignee=AGENT,
            )
        )
        AGENT_TOKEN.append(await issue_token(service, AGENT))
        await service.call("orch_move_task", {"key": "F-1.1", "to": QUEUED})

        # (One real turn, through the dispatcher: the prompt is the one it actually sends.)
        SCRIPT[first_prompt(task)] = turn
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        clock = FakeClock()
        ctx = AppContext(
            app=app,
            service=service,
            records=records,
            events=AppEvents(service.bus, "orch", Orch.event_types()),
            secrets=service.secrets,
            clock=clock,
            settings=OrchSettings(),
            stop=asyncio.Event(),
        )
        found = Dispatcher(ctx, harnesses=app.harnesses, prepare=_prepare)
        running = asyncio.ensure_future(found.run())
        try:
            for _ in range(4):
                await clock.advance(timedelta(seconds=31))
        finally:
            running.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await running

        # (A chat's own token, and a turn of its own.)
        started = await service.call(
            "orch_chat_start", {"runner": "fake", "directory": tempfile.gettempdir()}
        )
        assert isinstance(started, ChatInfo)
        kept = await service.secrets.get(chat_secret_ref(started.id))
        assert kept is not None
        chat_token = kept.get_secret_value()
        await service.call(
            "orch_chat_send",
            {"chat": str(started.id), "text": "hello", "wait": True},
        )

        # (An account connected with a token given as an op:// reference: identified with the
        # secret, its credentials read, and a resolver failure caught as an error.)
        await service.connect_account(
            ConnectAccountRequest.model_validate(
                {
                    "integration": "acct",
                    "name": "bot",
                    "tokens": {"api_key": "op://vault/account"},
                }
            )
        )
        account = await service.accounts.get("acct:bot")
        assert await (await service.accounts.handle(account)).credentials() == FakeTokens(
            api_key=SecretStr(VALUES["account"])
        )
        errors: list[str] = []
        try:
            await service.connect_account(
                ConnectAccountRequest.model_validate(
                    {
                        "integration": "acct",
                        "name": "other",
                        "tokens": {"api_key": "op://vault/down"},
                    }
                )
            )
        except UDLError as error:
            errors.append(f"{error.message} {error.hint or ''}")
        assert errors

        # (The work happened: a turn ran, a session event is stored, and the host ran something.)
        assert STORE.turns >= 2
        assert await SessionRecords(records).sessions(AGENT)
        assert await _transcripts(records, service.db)
        assert ARGV
        said = await _everything(service)
        said += (await service.get_config(GetConfigRequest())).model_dump_json()
        said += await _transcripts(records, service.db)
        said += caplog.text
        said += "\n".join(argv for one in ARGV for argv in one)
        said += "\n".join(errors)
        for name, value in {**VALUES, "agent": AGENT_TOKEN[0], "chat": chat_token}.items():
            assert value not in said, f"{name}'s value is in what a session left behind"


async def _prepare(task: Task, agent: Agent) -> Task:
    """A worktree of the test's own (a path, no git)."""
    return task.model_copy(update={"worktree": tempfile.gettempdir(), "branch": "feat/x"})


async def _transcripts(records: AppRecords, db: DBManager) -> str:
    """Every stored session's transcript, as one text to search."""
    sessions = SessionRecords(records)
    said: list[str] = []
    for kind in RECORD_KINDS.values():
        for one in await db.list_records(kind, RecordQuery()):
            if isinstance(one, AgentSession):
                for event in await sessions.transcript(one.id):
                    said.append(event.model_dump_json())
    return "\n".join(said)


async def _everything(service: UDLService) -> str:
    """Every stored record, as one text to search."""
    said: list[str] = []
    for kind in RECORD_KINDS.values():
        for one in await service.db.list_records(kind, RecordQuery()):
            said.append(one.model_dump_json())
    return "\n".join(said)

"""
------------------------
- test_hub_people.py -
------------------------

The hub's people operations through the API, CLI and MCP (32.10): who you are, a workspace's
users and invitations, memberships, sessions and personal tokens.
"""

# System Imports
import asyncio
import hashlib
import json
import logging
import secrets
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, TypedDict
from unittest.mock import patch

# Package Imports
import httpx
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from support.interfaces import Harness
from support.people import BROWSER_ONLY_OPERATIONS
from udl.config import APISettings, AutomationsSettings, Settings, data_dir
from udl.core.jobs import InstanceLock
from udl.core.models import Deleted
from udl.core.operations import Operation, OperationRegistry
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.hub.config import HubSettings
from udl.hub.operations import browser_hint, hub_operations
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app as cli_app
from udl.interfaces.remote import RemoteHub, RemoteService
from udl.interfaces.web.generated import generated, page_for_operation
from udl.interfaces.web.sessions import CSRF_HEADER, CSRF_VALUE, SESSION_COOKIE_HTTPS
from udl.people.lockout import Lockout
from udl.people.operations import InviteLink, SignInResetLink, TokenIssued
from udl.people.records import (
    Group,
    GroupMember,
    Membership,
    OAuthClient,
    OAuthClientSource,
    PersonSession,
    Role,
    User,
    UserStatus,
)
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Agent as AgentRecord
from udl.plugins.apps.orch.records import AgentRecords, Chat, ChatTokenRecords
from udl.plugins.apps.orch.tokens import issue_token
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS, DATABASES, PluginRegistry

MCP_HEADERS = {"Accept": "application/json, text/event-stream"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def plugins() -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    return found


def hub_config(tmp_path: Path, *, api_key: str | None = "s3cret") -> Settings:
    hub = HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": "https://hub.example",
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "max_active_runtimes": 10,
        }
    )
    fields: dict[str, Any] = {
        "hub": hub,
        "automations": AutomationsSettings(
            enabled=False, scripts_dir=tmp_path / "scripts", timezone="UTC"
        ),
    }
    if api_key is not None:
        fields["api"] = APISettings(api_key=SecretStr(api_key))
    return settings(tmp_path, **fields)


class Hub:
    def __init__(self, tmp_path: Path, *, api_key: str | None = "s3cret") -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(tmp_path, api_key=api_key)
        self.calls = 0
        self.app: Any = None

    def make_service(self, config: Settings) -> UDLService:
        self.calls += 1
        return UDLService(
            config,
            registry=self.registry,
            clock=self.clock,
            lock=InstanceLock(self.tmp_path / f"lock-{self.calls}"),
            progress_interval=0,
        )

    async def services(self) -> WorkspaceServices:
        found = WorkspaceServices(
            self.settings,
            registry=self.registry,
            clock=self.clock,
            make_service=self.make_service,
        )
        await found.hub.connect()
        return found

    async def seed(self) -> None:
        found = await self.services()
        for name in ("default", "a"):
            await found.hub.upsert_record(Workspace(name=name))
        alice = await found.hub.upsert_record(
            User(
                handle="alice",
                email="alice@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await found.hub.upsert_record(Membership(user="alice", workspace="a", role=Role.ADMIN))
        await found.hub.upsert_record(Membership(user="bob", workspace="a", role=Role.MEMBER))
        bob = await found.hub.upsert_record(
            User(handle="bob", email="bob@example.com", status=UserStatus.ACTIVE)
        )
        assert bob.handle == "bob"
        tokens = AccessTokens(found.hub, clock=self.clock)
        self.alice_token = (
            await tokens.issue("alice", "cli", scopes=["admin"], workspaces=["a"])
        ).token
        self.bob_read_token = (
            await tokens.issue("bob", "reader", scopes=["read"], workspaces=["a"])
        ).token
        assert alice.handle == "alice"
        await found.close_all()
        await found.hub.close()

    @asynccontextmanager
    async def client(self) -> AsyncGenerator[httpx.AsyncClient]:
        made = create_app(self.settings, make_service=self.make_service)
        self.app = made
        transport = httpx.ASGITransport(app=made)
        async with (
            made.router.lifespan_context(made),
            httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
        ):
            if self.settings.api.api_key is not None:
                client.headers["X-API-Key"] = self.settings.api.api_key.get_secret_value()
            yield client


@pytest.fixture
async def hub(tmp_path: Path) -> Hub:
    found = Hub(tmp_path)
    await found.seed()
    return found


def write_config(tmp_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(
        "[hub]\n"
        "enabled = true\n"
        'public_url = "https://hub.example"\n'
        f'workspace_db = "sqlite:///{tmp_path / "workspaces" / "{workspace}.db"}"\n'
        "[[hub.db]]\n"
        'name = "hub"\n'
        'plugin = "sqlite"\n'
        f'url = "sqlite:///{tmp_path / "hub.db"}"\n'
        "primary = true\n"
    )
    return config


async def test_the_api_serves_me_users_invites_and_tokens(hub: Hub) -> None:
    async with hub.client() as client:
        me = await client.get("/hub/me")
        assert me.status_code == 200, me.text
        assert me.json()["kind"] == "owner"

        users = await client.get("/hub/users", params={"workspace": "a"})
        assert users.status_code == 200, users.text
        assert [one["handle"] for one in users.json()["users"]] == ["alice", "bob"]

        invited = await client.post(
            "/hub/invites",
            json={"workspace": "a", "email": "new@example.com", "role": "member"},
        )
        assert invited.status_code == 201, invited.text
        assert invited.json()["link"].startswith("https://hub.example/ui/invite#")
        invite_id = invited.json()["id"]

        listed = await client.get("/hub/invites", params={"workspace": "a"})
        assert listed.status_code == 200, listed.text
        assert [one["email"] for one in listed.json()["invites"]] == ["new@example.com"]

        revoked = await client.delete(f"/hub/invites/{invite_id}", params={"workspace": "a"})
        assert revoked.status_code == 200, revoked.text
        assert revoked.json()["revoked"] is True

        tokens = await client.get("/hub/tokens", params={"user": "alice"})
        assert tokens.status_code == 200, tokens.text
        assert [one["name"] for one in tokens.json()["tokens"]] == ["cli"]

        created = await client.post(
            "/hub/tokens",
            json={"name": "laptop", "scopes": ["read"], "user": "alice"},
        )
        assert created.status_code == 201, created.text
        assert created.json()["token"].startswith("udl_pat_")
        token_id = created.json()["access_token"]["id"]
        removed = await client.delete(f"/hub/tokens/{token_id}")
        assert removed.status_code == 200, removed.text


async def test_a_browser_only_operation_needs_a_recent_confirmation(hub: Hub) -> None:
    services = await hub.services()
    alice = (
        await services.hub.list_records(User, RecordQuery(where={"handle": "alice"}, limit=1))
    )[0]
    token = await PersonSessions(services.hub, clock=hub.clock).sign_in(
        alice, signed_in_with="password"
    )
    await hub.clock.advance(timedelta(minutes=11))
    headers = {
        "Cookie": f"{SESSION_COOKIE_HTTPS}={token}",
        CSRF_HEADER: CSRF_VALUE,
        "Origin": "https://hub.example",
    }
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        refused = await client.post(
            "/hub/tokens",
            json={"name": "browser", "scopes": ["read"]},
            headers=headers,
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["code"] == "confirmation_required", refused.text
        stored = (
            await services.hub.list_records(
                PersonSession,
                RecordQuery(
                    where={"token_hash": hashlib.sha256(token.encode()).hexdigest()},
                    limit=1,
                ),
            )
        )[0]
        stored.confirmed_at = hub.clock.now()
        await services.hub.upsert_record(stored)
        allowed = await client.post(
            "/hub/tokens",
            json={"name": "browser", "scopes": ["read"]},
            headers=headers,
        )
        assert allowed.status_code == 201, allowed.text
    await services.close_all()
    await services.hub.close()


async def test_a_browser_only_operation_checks_permission_before_confirmation(hub: Hub) -> None:
    services = await hub.services()
    bob = (await services.hub.list_records(User, RecordQuery(where={"handle": "bob"}, limit=1)))[0]
    token = await PersonSessions(services.hub, clock=hub.clock).sign_in(
        bob, signed_in_with="password"
    )
    stored = (
        await services.hub.list_records(
            PersonSession,
            RecordQuery(where={"token_hash": hashlib.sha256(token.encode()).hexdigest()}, limit=1),
        )
    )[0]
    stored.confirmed_at = None
    await services.hub.upsert_record(stored)
    headers = {
        "Cookie": f"{SESSION_COOKIE_HTTPS}={token}",
        CSRF_HEADER: CSRF_VALUE,
        "Origin": "https://hub.example",
    }
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        refused = await client.post(
            "/hub/invites",
            json={"workspace": "a", "email": "new@example.com", "role": "member"},
            headers=headers,
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["code"] == "not_allowed"
        assert refused.json()["code"] != "confirmation_required"
    await services.close_all()
    await services.hub.close()


async def test_a_workspace_admin_token_reaches_their_workspace_but_not_another(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        admin = {
            "Authorization": f"Bearer {hub.alice_token}",
            "X-UDL-Workspace": "a",
        }
        me = await client.get("/hub/me", headers=admin)
        assert me.status_code == 200, me.text
        assert me.json()["name"] == "alice"
        assert me.json()["role"] == "admin"

        users = await client.get("/hub/users", params={"workspace": "a"}, headers=admin)
        assert users.status_code == 200, users.text

        updated = await client.put(
            "/hub/members/bob",
            headers=admin,
            json={"workspace": "a", "role": "member"},
        )
        assert updated.status_code == 200, updated.text

        # (A read token cannot change a membership.)
        reader = {
            "Authorization": f"Bearer {hub.bob_read_token}",
            "X-UDL-Workspace": "a",
        }
        refused = await client.put(
            "/hub/members/bob",
            headers=reader,
            json={"workspace": "a", "role": "member"},
        )
        assert refused.status_code == 403, refused.text


async def test_the_mcp_server_offers_none_of_the_browser_only_people_operations(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        started = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert started.status_code == 200, started.text
        session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
        await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={**MCP_HEADERS, **session},
        )
        listed = await client.post(
            "/mcp",
            headers={**MCP_HEADERS, **session},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert listed.status_code == 200, listed.text
        for name in BROWSER_ONLY_OPERATIONS:
            assert f'"{name}"' not in listed.text, name


def test_every_browser_only_operation_has_its_page_and_is_no_mcp_tool() -> None:
    found = {name for name, op in hub_operations().items() if op.hints.browser_only}
    assert found == set(BROWSER_ONLY_OPERATIONS)
    for name in BROWSER_ONLY_OPERATIONS:
        assert page_for_operation(name) is not None, name
        assert hub_operations()[name].hints.mcp is True, name


NOT_BROWSER_ONLY = {
    "revoke_invite": "only takes an invitation away",
    "revoke_session": "only ends a session",
    "reset_sign_in_lock": "only frees a sign-in lock",
    "orch_issue_token": "the orchestrator's own token for an agent",
}
BROWSER_ONLY_PREFIXES = (
    "create_token",
    "issue",
    "invite",
    "reset",
    "revoke",
    "enable",
    "set_hub_admin",
)
MAKER_RESPONSES = (TokenIssued, SignInResetLink, InviteLink)


def _every_operation() -> dict[str, Operation]:
    found = OperationRegistry.discover(PluginRegistry.discover(builtin_only=True))
    return {**{op.name: op for op in found}, **hub_operations()}


def test_every_operation_that_makes_a_credential_or_a_link_is_browser_only() -> None:
    all_ops = _every_operation()
    candidates: set[str] = set()
    for name, op in all_ops.items():
        local = name.removeprefix(f"{op.namespace}_") if op.namespace else name
        if op.response in MAKER_RESPONSES or any(
            name.startswith(prefix) or local.startswith(prefix) for prefix in BROWSER_ONLY_PREFIXES
        ):
            candidates.add(name)
    assert candidates == set(BROWSER_ONLY_OPERATIONS) | set(NOT_BROWSER_ONLY)
    for name in BROWSER_ONLY_OPERATIONS:
        assert all_ops[name].hints.browser_only, name
    for name, reason in NOT_BROWSER_ONLY.items():
        assert not all_ops[name].hints.browser_only, (name, reason)


def test_the_cli_with_a_personal_token_is_sent_to_the_browser_page(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())
    with patch("udl.interfaces.remote.open_remote", remote_as(seeded, seeded.alice_token)):
        refused = runner.invoke(
            cli_app,
            [
                "--config",
                str(config),
                "-W",
                "a",
                "--hub",
                "hub",
                "users",
                "invite",
                "new@example.com",
                "--json",
            ],
        )
    assert refused.exit_code == 1, refused.output
    assert "browser" in refused.output.lower(), refused.output
    assert "https://hub.example/ui/p/hub-invitations/" in refused.output, refused.output


def test_the_browser_hint_names_the_page_path_without_a_public_url(tmp_path: Path) -> None:
    config = hub_config(tmp_path).model_copy(
        update={"hub": hub_config(tmp_path).hub.model_copy(update={"public_url": None})}
    )
    hint = browser_hint(config, "invite_user")
    assert "/ui/p/hub-invitations/" in hint
    assert "https://" not in hint
    with_public = browser_hint(hub_config(tmp_path), "invite_user")
    assert "https://hub.example/ui/p/hub-invitations/" in with_public


def test_the_cli_adds_the_hub_address_when_the_hub_has_no_public_url(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    seeded.settings = seeded.settings.model_copy(
        update={"hub": seeded.settings.hub.model_copy(update={"public_url": None})}
    )
    asyncio.run(seeded.seed())
    with patch("udl.interfaces.remote.open_remote", remote_as(seeded, seeded.alice_token)):
        refused = runner.invoke(
            cli_app,
            [
                "--config",
                str(config),
                "-W",
                "a",
                "--hub",
                "hub",
                "users",
                "invite",
                "new@example.com",
                "--json",
            ],
        )
    assert refused.exit_code == 1, refused.output
    assert f"{BASE_URL}/ui/p/hub-invitations/" in refused.output, refused.output
    assert "//ui/" not in refused.output, refused.output


async def test_the_mcp_server_lists_and_calls_the_people_tools(hub: Hub) -> None:
    async with hub.client() as client:
        started = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        assert started.status_code == 200, started.text
        session = {"mcp-session-id": started.headers.get("mcp-session-id", "")}
        await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={**MCP_HEADERS, **session},
        )
        listed = await client.post(
            "/mcp",
            headers={**MCP_HEADERS, **session},
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert listed.status_code == 200, listed.text
        assert "get_me" in listed.text
        assert "invite_user" not in listed.text
        assert "create_token" not in listed.text
        called = await client.post(
            "/mcp",
            headers={**MCP_HEADERS, **session},
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_me", "arguments": {}},
            },
        )
        assert called.status_code == 200, called.text
        assert "owner" in called.text


def test_the_cli_me_users_and_tokens_commands_work_on_a_hub(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())
    result = runner.invoke(cli_app, ["--config", str(config), "me", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["kind"] == "owner"

    # (The command's own --workspace, then the group's -W, then default.)
    listed = runner.invoke(
        cli_app, ["--config", str(config), "users", "--workspace", "a", "--json"]
    )
    assert listed.exit_code == 0, listed.output
    assert [one["handle"] for one in json.loads(listed.output)["users"]] == ["alice", "bob"]
    from_group = runner.invoke(cli_app, ["--config", str(config), "-W", "a", "users", "--json"])
    assert from_group.exit_code == 0, from_group.output
    assert [one["handle"] for one in json.loads(from_group.output)["users"]] == ["alice", "bob"]
    default = runner.invoke(cli_app, ["--config", str(config), "users", "--json"])
    assert default.exit_code == 0, default.output
    assert json.loads(default.output)["users"] == []

    everyone = runner.invoke(cli_app, ["--config", str(config), "users", "--all", "--json"])
    assert everyone.exit_code == 0, everyone.output
    assert [one["handle"] for one in json.loads(everyone.output)["users"]] == ["alice", "bob"]
    both = runner.invoke(cli_app, ["--config", str(config), "users", "--all", "-W", "a", "--json"])
    assert both.exit_code == 2, both.output

    tokens = runner.invoke(
        cli_app,
        ["--config", str(config), "tokens", "--user", "alice", "--json"],
    )
    assert tokens.exit_code == 0, tokens.output
    assert [one["name"] for one in json.loads(tokens.output)["tokens"]] == ["cli"]


def test_the_cli_oauth_approve_and_refuse_commands(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())

    async def add_client() -> None:
        found = await seeded.services()
        await found.hub.upsert_record(
            OAuthClient(
                client_id="https://app.example/c",
                name="App",
                redirect_uris=["http://localhost:12345/callback"],
                source=OAuthClientSource.REGISTERED,
                approved=False,
            )
        )
        await found.close_all()
        await found.hub.close()

    asyncio.run(add_client())
    approved = runner.invoke(
        cli_app,
        ["--config", str(config), "oauth", "approve", "https://app.example/c", "--json"],
    )
    assert approved.exit_code == 0, approved.output
    assert json.loads(approved.output)["approved"] is True
    refused = runner.invoke(
        cli_app,
        ["--config", str(config), "oauth", "refuse", "https://app.example/c", "--json"],
    )
    assert refused.exit_code == 0, refused.output
    assert json.loads(refused.output)["approved"] is False


class _RemoteTo:
    """An open_remote that talks to `seeded`'s hub as `token` over in-process HTTP."""

    def __init__(self, seeded: Hub, token: str, name: str, workspace: str | None) -> None:
        self.seeded = seeded
        self.token = token
        self.name = name
        self.workspace = workspace
        self.made: Any = None
        self.lifespan: Any = None
        self.remote: RemoteService | None = None

    async def __aenter__(self) -> RemoteService:
        made = create_app(self.seeded.settings, make_service=self.seeded.make_service)
        self.made = made
        self.lifespan = made.router.lifespan_context(made)
        await self.lifespan.__aenter__()
        try:
            service = made.state.service
            remote = RemoteService(
                RemoteHub(name=self.name, url=BASE_URL),
                SecretStr(self.token),
                workspace=self.workspace,
                transport=httpx.ASGITransport(app=made),
                operations=service.operations,
                integrations=service.integrations,
                clock=self.seeded.clock,
            )
            await remote.__aenter__()
        except BaseException:
            await self.lifespan.__aexit__(None, None, None)
            raise
        self.remote = remote
        return remote

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        if self.remote is not None:
            await self.remote.__aexit__(exc_type, exc, tb)
        if self.lifespan is not None:
            # (No exception into the app's lifespan: an error from the CLI's work is the
            # command's, not the hub app's to wrap in a TaskGroup.)
            await self.lifespan.__aexit__(None, None, None)


def remote_as(seeded: Hub, token: str):
    def opened(
        settings: Settings,
        make_service: object,
        name: str,
        workspace: str | None = None,
    ) -> _RemoteTo:
        return _RemoteTo(seeded, token, name, workspace)

    return opened


def test_a_member_lists_their_workspace_through_a_hub_but_not_the_whole_hub(
    tmp_path: Path,
) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())
    with patch("udl.interfaces.remote.open_remote", remote_as(seeded, seeded.bob_read_token)):
        listed = runner.invoke(
            cli_app,
            ["--config", str(config), "-W", "a", "--hub", "hub", "users", "--json"],
        )
        assert listed.exit_code == 0, listed.output
        assert [one["handle"] for one in json.loads(listed.output)["users"]] == ["alice", "bob"]
        assert json.loads(listed.output)["users"][0]["email"] is None

        refused = runner.invoke(
            cli_app,
            ["--config", str(config), "-W", "a", "--hub", "hub", "users", "--all", "--json"],
        )
        assert refused.exit_code == 1, refused.output
        assert "hub.admin" in refused.output


def test_the_cli_hub_admin_command_needs_its_flag(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    asyncio.run(Hub(tmp_path).seed())
    missing = runner.invoke(cli_app, ["--config", str(config), "users", "hub-admin", "alice"])
    assert missing.exit_code == 2, missing.output
    changed = runner.invoke(
        cli_app,
        ["--config", str(config), "users", "hub-admin", "alice", "--hub-admin", "--json"],
    )
    assert changed.exit_code == 0, changed.output
    assert json.loads(changed.output)["hub_admin"] is True


def test_the_cli_reset_sign_in_prints_a_one_use_link(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    asyncio.run(Hub(tmp_path).seed())
    result = runner.invoke(
        cli_app,
        ["--config", str(config), "users", "reset-sign-in", "alice", "--json"],
    )
    assert result.exit_code == 0, result.output
    body = json.loads(result.output)
    assert body["user"] == "alice"
    assert body["link"].startswith("https://hub.example/ui/reset#")
    assert body["expires_at"]


def test_the_cli_sign_in_lock_commands_need_a_running_hub(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    asyncio.run(Hub(tmp_path).seed())
    locks = runner.invoke(cli_app, ["--config", str(config), "users", "locks"])
    assert locks.exit_code == 2, locks.output
    assert "running hub" in locks.output
    unlock = runner.invoke(
        cli_app,
        ["--config", str(config), "users", "unlock", "--user", "alice"],
    )
    assert unlock.exit_code == 2, unlock.output
    assert "running hub" in unlock.output


class _LockedRemote(_RemoteTo):
    lock_first: bool = False

    async def __aenter__(self) -> RemoteService:
        remote = await super().__aenter__()
        if self.lock_first:
            lockout = self.made.state.lockout
            for index in range(10):
                async with lockout.attempt("alice", f"203.0.113.{index + 1}") as attempt:
                    attempt.failed()
        return remote


def test_the_cli_lists_and_clears_sign_in_locks_through_a_running_hub(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())

    async def issue() -> str:
        found = await seeded.services()
        alice = (await found.hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        await found.hub.upsert_record(alice.model_copy(update={"hub_admin": True}))
        token = await AccessTokens(found.hub, clock=seeded.clock).issue(
            "alice", "hub-admin", scopes=["admin"]
        )
        await found.close_all()
        await found.hub.close()
        return token.token

    admin_token = asyncio.run(issue())

    first = [True]

    def opened(
        settings: Settings,
        make_service: object,
        name: str,
        workspace: str | None = None,
    ) -> _RemoteTo:
        made = _LockedRemote(seeded, admin_token, name, workspace)
        made.lock_first = first[0]
        first[0] = False
        return made

    with patch("udl.interfaces.remote.open_remote", opened):
        listed = runner.invoke(
            cli_app,
            ["--config", str(config), "-W", "a", "--hub", "hub", "users", "locks", "--json"],
        )
        assert listed.exit_code == 0, listed.output
        body = json.loads(listed.output)
        assert [one["user"] for one in body["accounts"]] == ["alice"]
        assert body["addresses"] == []
        cleared = runner.invoke(
            cli_app,
            [
                "--config",
                str(config),
                "-W",
                "a",
                "--hub",
                "hub",
                "users",
                "unlock",
                "--user",
                "alice",
                "--json",
            ],
        )
        assert cleared.exit_code == 0, cleared.output
        assert json.loads(cleared.output) == {"user": "alice", "address": None}
        after = runner.invoke(
            cli_app,
            ["--config", str(config), "-W", "a", "--hub", "hub", "users", "locks", "--json"],
        )
        assert after.exit_code == 0, after.output
        assert json.loads(after.output)["accounts"] == []


def test_the_cli_notices_commands_need_a_person_on_a_hub(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    asyncio.run(Hub(tmp_path).seed())
    for args in (["notices"], ["notices", "seen"]):
        result = runner.invoke(cli_app, ["--config", str(config), *args])
        assert result.exit_code == 2, result.output
        said = " ".join(result.output.split())
        assert "Notices are your own: run this through a running hub with your own sign-in" in said
        assert "--hub" in said, said


def test_the_cli_lists_and_clears_access_notices_through_a_running_hub(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())

    async def issue() -> str:
        from udl.people.notices import ACCESS_NOTICE_KEEP
        from udl.people.records import AccessNotice, AccessNoticeKind

        found = await seeded.services()
        bob = (await found.hub.list_records(User, RecordQuery(where={"handle": "bob"})))[0]
        await found.hub.upsert_record(
            AccessNotice(
                user_id=bob.id,
                what=AccessNoticeKind.MEMBER_ADDED,
                workspace="default",
                by="owner",
                at=seeded.clock.now() - ACCESS_NOTICE_KEEP / 2,
            )
        )
        token = await AccessTokens(found.hub, clock=seeded.clock).issue(
            "bob", "notices", scopes=["read", "write"]
        )
        await found.close_all()
        await found.hub.close()
        return token.token

    token = asyncio.run(issue())

    with patch("udl.interfaces.remote.open_remote", remote_as(seeded, token)):
        listed = runner.invoke(
            cli_app,
            ["--config", str(config), "--hub", "hub", "notices", "--json"],
        )
        assert listed.exit_code == 0, listed.output
        body = json.loads(listed.output)
        assert body["unseen"] == 1
        assert [one["what"] for one in body["notices"]] == ["member_added"]
        assert body["notices"][0]["seen"] is False
        marked = runner.invoke(
            cli_app,
            ["--config", str(config), "--hub", "hub", "notices", "seen", "--json"],
        )
        assert marked.exit_code == 0, marked.output
        assert json.loads(marked.output) == {"marked": 1, "unseen": 0}
        after = runner.invoke(
            cli_app,
            ["--config", str(config), "--hub", "hub", "notices", "--json"],
        )
        assert after.exit_code == 0, after.output
        assert json.loads(after.output)["unseen"] == 0
        assert json.loads(after.output)["notices"][0]["seen"] is True


def test_the_cli_says_me_is_not_a_hub_on_standalone(tmp_path: Path) -> None:
    config = tmp_path / "standalone.toml"
    config.write_text("")
    result = CliRunner().invoke(cli_app, ["--config", str(config), "me"])
    assert result.exit_code == 2
    assert "isn't a hub" in result.output


MATRIX_UUID = "00000000-0000-4000-8000-000000000001"


class MatrixKwargs(TypedDict, total=False):
    json: dict[str, object]
    params: dict[str, str]


def matrix_request(name: str, caller: str) -> tuple[str, str, MatrixKwargs]:
    """A valid (method, path, kwargs) for one hub operation, for `caller`."""
    if name == "list_workspaces":
        return "GET", "/hub/workspaces", {}
    if name == "get_hub_status":
        return "GET", "/hub/status", {}
    if name == "get_workspace":
        return "GET", "/hub/workspaces/no-such-ws", {}
    if name == "create_workspace":
        return "POST", "/hub/workspaces", {"json": {"name": f"tmp-{caller.replace('_', '-')}"}}
    if name == "rename_workspace":
        return "POST", "/hub/workspaces/no-such-ws/rename", {"json": {"new_name": "renamed"}}
    if name == "suspend_workspace":
        return "POST", "/hub/workspaces/no-such-ws/suspend", {}
    if name == "resume_workspace":
        return "POST", "/hub/workspaces/no-such-ws/resume", {}
    if name == "delete_workspace":
        return (
            "DELETE",
            "/hub/workspaces/no-such-ws",
            {"params": {"confirm": "no-such-ws"}},
        )
    if name == "export_workspace":
        return (
            "POST",
            "/hub/workspaces/no-such-ws/export",
            {"json": {"file": str(data_dir() / "exports" / "no-such.sqlite")}},
        )
    if name == "import_workspace":
        return (
            "POST",
            "/hub/workspaces/import",
            {
                "json": {
                    "file": str(data_dir() / "exports" / "no-such.sqlite"),
                    "name": "imported",
                }
            },
        )
    if name == "get_me":
        return "GET", "/hub/me", {}
    if name == "list_users":
        return "GET", "/hub/users", {"params": {"workspace": "a"}}
    if name == "get_user":
        return "GET", "/hub/users/nobody", {}
    if name == "invite_user":
        return (
            "POST",
            "/hub/invites",
            {
                "json": {
                    "workspace": "a",
                    "email": f"invite-{caller}@example.com",
                    "role": "member",
                }
            },
        )
    if name == "list_invites":
        return "GET", "/hub/invites", {"params": {"workspace": "a"}}
    if name == "revoke_invite":
        return (
            "DELETE",
            f"/hub/invites/{MATRIX_UUID}",
            {"params": {"workspace": "a"}},
        )
    if name == "set_membership":
        return (
            "PUT",
            "/hub/members/nobody",
            {"json": {"workspace": "a", "role": "member"}},
        )
    if name == "remove_member":
        return "DELETE", "/hub/members/nobody", {"params": {"workspace": "a"}}
    if name == "disable_user":
        return "POST", "/hub/users/nobody/disable", {}
    if name == "enable_user":
        return "POST", "/hub/users/nobody/enable", {}
    if name == "set_hub_admin":
        return (
            "PUT",
            "/hub/users/nobody/hub-admin",
            {"json": {"hub_admin": True}},
        )
    if name == "reset_sign_in":
        return "POST", "/hub/users/nobody/reset-sign-in", {"json": {}}
    if name == "list_sign_in_locks":
        return "GET", "/hub/sign-in-locks", {}
    if name == "reset_sign_in_lock":
        return "POST", "/hub/sign-in-locks/reset", {"json": {"user": "nobody"}}
    if name == "list_my_sessions":
        return "GET", "/hub/sessions", {}
    if name == "list_access_notices":
        return "GET", "/hub/notices", {}
    if name == "mark_access_notices_seen":
        return "POST", "/hub/notices/seen", {"json": {}}
    if name == "revoke_session":
        return "DELETE", f"/hub/sessions/{MATRIX_UUID}", {}
    if name == "list_tokens":
        return "GET", "/hub/tokens", {}
    if name == "create_token":
        body: dict[str, object] = {"name": "matrix", "scopes": ["read"]}
        if caller == "owner":
            body["user"] = "bob"
        return "POST", "/hub/tokens", {"json": body}
    if name == "revoke_token":
        return "DELETE", f"/hub/tokens/{MATRIX_UUID}", {}
    if name == "list_oauth_grants":
        return "GET", "/hub/oauth/grants", {}
    if name == "revoke_oauth_grant":
        return "DELETE", f"/hub/oauth/grants/{MATRIX_UUID}", {}
    if name == "list_oauth_clients":
        return "GET", "/hub/oauth/clients", {}
    if name == "delete_oauth_client":
        return "DELETE", "/hub/oauth/clients", {"params": {"client_id": "https://app.example/c"}}
    if name == "get_audit_status":
        return "GET", "/hub/audit", {}
    if name == "set_audit_enabled":
        return "POST", "/hub/audit", {"json": {"enabled": False}}
    if name == "get_audit_entry":
        return "GET", "/hub/audit/entries/1", {}
    if name == "set_audit_choices":
        return "POST", "/hub/audit/choices", {"json": {"request": True}}
    if name == "set_oauth_client":
        return (
            "PATCH",
            "/hub/oauth/clients",
            {"json": {"client_id": "https://app.example/c", "approved": True}},
        )
    raise AssertionError(f"no matrix request for {name}")


HUB_ONLY = {
    "list_workspaces",
    "get_hub_status",
    "get_workspace",
    "create_workspace",
    "rename_workspace",
    "suspend_workspace",
    "resume_workspace",
    "delete_workspace",
    "export_workspace",
    "import_workspace",
    "get_user",
    "disable_user",
    "enable_user",
    "set_hub_admin",
    "reset_sign_in",
    "list_sign_in_locks",
    "reset_sign_in_lock",
    "list_oauth_clients",
    "delete_oauth_client",
    "set_oauth_client",
    "get_audit_status",
    "set_audit_enabled",
    "get_audit_entry",
    "set_audit_choices",
}
WORKSPACE_ADMIN = {
    "invite_user",
    "list_invites",
    "revoke_invite",
    "set_membership",
    "remove_member",
}
WORKSPACE_READ: set[str] = set()
OWN = {
    "get_me",
    "list_access_notices",
    "list_my_sessions",
    "mark_access_notices_seen",
    "revoke_session",
    "list_tokens",
    "create_token",
    "revoke_token",
    "list_oauth_grants",
    "revoke_oauth_grant",
}
ALL_OPS = HUB_ONLY | WORKSPACE_ADMIN | OWN | {"list_users"}


async def test_every_people_operation_and_caller_over_the_api(hub: Hub) -> None:
    assert set(hub_operations()) == ALL_OPS
    hub.registry.register(APPS, Orch)
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        services = hub.app.state.workspace_services
        db = services.hub
        await db.upsert_record(Workspace(name="b"))

        async def add(
            handle: str, role: Role, workspace: str = "a", *, hub_admin: bool = False
        ) -> User:
            user = await db.upsert_record(
                User(
                    handle=handle,
                    email=f"{handle}@example.com",
                    status=UserStatus.ACTIVE,
                    hub_admin=hub_admin,
                )
            )
            await db.upsert_record(Membership(user=handle, workspace=workspace, role=role))
            return user

        alice = (await db.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        bob = (await db.list_records(User, RecordQuery(where={"handle": "bob"})))[0]
        await db.upsert_record(Membership(user="alice", workspace="b", role=Role.ADMIN))
        await db.upsert_record(Membership(user="alice", workspace="default", role=Role.MEMBER))
        carol = await add("carol", Role.OWNER)
        erin = await add("erin", Role.MEMBER)
        frank = await add("frank", Role.GUEST)
        gina = await add("gina", Role.MEMBER, "b")
        hank = await add("hank", Role.MEMBER, hub_admin=True)

        sessions = PersonSessions(db, clock=hub.clock)
        tokens = AccessTokens(db, clock=hub.clock)

        def session_headers(token: str, workspace: str = "a") -> dict[str, str]:
            return {
                "Cookie": f"{SESSION_COOKIE_HTTPS}={token}",
                CSRF_HEADER: CSRF_VALUE,
                "Origin": BASE_URL,
                "X-UDL-Workspace": workspace,
            }

        hank_session = session_headers(await sessions.sign_in(hank, signed_in_with="password"))
        carol_session = session_headers(await sessions.sign_in(carol, signed_in_with="password"))
        alice_session = session_headers(await sessions.sign_in(alice, signed_in_with="password"))
        erin_session = session_headers(await sessions.sign_in(erin, signed_in_with="password"))
        frank_session = session_headers(await sessions.sign_in(frank, signed_in_with="password"))
        gina_session = session_headers(await sessions.sign_in(gina, signed_in_with="password"), "b")
        alice_read = (
            await tokens.issue("alice", "matrix-read", scopes=["read"], workspaces=["a"])
        ).token
        alice_write = (
            await tokens.issue("alice", "matrix-write", scopes=["write"], workspaces=["a"])
        ).token
        alice_admin = (
            await tokens.issue("alice", "matrix-admin", scopes=["admin"], workspaces=["a"])
        ).token
        hank_admin = (
            await tokens.issue("hank", "matrix-admin", scopes=["admin"], workspaces=["a"])
        ).token

        ws = await services.get("default")
        records = AppRecords(ws.db)
        await AgentRecords(records).save_agent(
            AgentRecord.model_validate({"name": "fake-a", "title": "Fake A", "runner": "fake"})
        )
        agent_token = await issue_token(ws, "fake-a")
        chat = await records.save(
            Chat.model_validate({"owner": "user:alice", "runner": "fake", "title": "A chat"})
        )
        chat_token = f"udl_chat_{secrets.token_urlsafe(24)}"
        await ChatTokenRecords(records).issue(chat, chat_token)

        callers: dict[str, tuple[dict[str, str], set[str]]] = {
            "owner": (
                {"X-API-Key": "s3cret"},
                ALL_OPS,
            ),
            "hub_admin": (hank_session, ALL_OPS),
            "workspace_owner": (carol_session, WORKSPACE_ADMIN | OWN | {"list_users"}),
            "workspace_admin": (alice_session, WORKSPACE_ADMIN | OWN | {"list_users"}),
            "member": (erin_session, OWN | {"list_users"} | WORKSPACE_READ),
            "guest": (frank_session, OWN),
            "other_workspace": (gina_session, OWN),
            "token_read": (
                {"Authorization": f"Bearer {alice_read}", "X-UDL-Workspace": "a"},
                {"get_me", "list_users", "list_invites"} | WORKSPACE_READ,
            ),
            "token_write": (
                {"Authorization": f"Bearer {alice_write}", "X-UDL-Workspace": "a"},
                {"get_me", "list_users", "list_invites"} | WORKSPACE_READ,
            ),
            "token_admin": (
                {"Authorization": f"Bearer {alice_admin}", "X-UDL-Workspace": "a"},
                (WORKSPACE_ADMIN - set(BROWSER_ONLY_OPERATIONS)) | {"get_me", "list_users"},
            ),
            "hub_admin_token": (
                {"Authorization": f"Bearer {hank_admin}", "X-UDL-Workspace": "a"},
                (WORKSPACE_ADMIN - set(BROWSER_ONLY_OPERATIONS)) | {"get_me", "list_users"},
            ),
            "agent": ({"Authorization": f"Bearer {agent_token}"}, {"get_me"}),
            "chat": ({"Authorization": f"Bearer {chat_token}"}, {"get_me"}),
        }
        for caller, (headers, allowed) in callers.items():
            for name in sorted(ALL_OPS):
                method, path, kwargs = matrix_request(name, caller)
                response = await client.request(method, path, headers=headers, **kwargs)
                if name in allowed:
                    assert response.status_code not in (401, 403, 422), (
                        caller,
                        name,
                        response.status_code,
                        response.text,
                    )
                elif caller == "other_workspace" and name in WORKSPACE_ADMIN | {"list_users"}:
                    assert response.status_code == 404, (
                        caller,
                        name,
                        response.status_code,
                        response.text,
                    )
                else:
                    assert response.status_code == 403, (
                        caller,
                        name,
                        response.status_code,
                        response.text,
                    )

        # Point 1: a token limited to `a` cannot make a hub admin, even in its workspace.
        refused_hub_admin = await client.post(
            "/hub/invites",
            headers={"Authorization": f"Bearer {hank_admin}", "X-UDL-Workspace": "a"},
            json={
                "workspace": "a",
                "email": "new-admin@example.com",
                "role": "member",
                "hub_admin": True,
            },
        )
        assert refused_hub_admin.status_code == 403, refused_hub_admin.text
        # (A workspace-limited token may only call get_me among the account operations; it
        # cannot revoke a token from a personal token, its own included.)
        self_token = await tokens.issue("alice", "self", scopes=["write"], workspaces=["a"])
        other_token = await tokens.issue("alice", "other", scopes=["write"], workspaces=["a"])
        self_headers = {
            "Authorization": f"Bearer {self_token.token}",
            "X-UDL-Workspace": "a",
        }
        for path in ("/hub/me",):
            assert (await client.get(path, headers=self_headers)).status_code == 200
        for path in ("/hub/sessions", "/hub/tokens", "/hub/notices"):
            assert (await client.get(path, headers=self_headers)).status_code == 403
        refused_other = await client.delete(
            f"/hub/tokens/{other_token.access_token.id}", headers=self_headers
        )
        assert refused_other.status_code == 403, refused_other.text
        revoked_self = await client.delete(
            f"/hub/tokens/{self_token.access_token.id}", headers=self_headers
        )
        assert revoked_self.status_code == 403, revoked_self.text
        # Point 1: a token limited to `a` cannot act on `b`, nor on hub operations.
        refused_b = await client.post(
            "/hub/invites",
            headers={"Authorization": f"Bearer {alice_admin}", "X-UDL-Workspace": "a"},
            json={"workspace": "b", "email": "b-invite@example.com"},
        )
        assert refused_b.status_code == 403, refused_b.text
        refused_hub = await client.put(
            "/hub/users/bob/hub-admin",
            headers={"Authorization": f"Bearer {hank_admin}", "X-UDL-Workspace": "a"},
            json={"hub_admin": True},
        )
        assert refused_hub.status_code == 403, refused_hub.text
        bob_now = await db.get_record(User, bob.id)
        assert bob_now is not None
        assert bob_now.hub_admin is False


async def test_a_person_sees_only_their_own_access_notices_and_marks_them_seen(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        services = hub.app.state.workspace_services
        db = services.hub
        alice = (await db.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        bob = (await db.list_records(User, RecordQuery(where={"handle": "bob"})))[0]
        alice_session = await PersonSessions(db, clock=hub.clock).sign_in(
            alice, signed_in_with="password"
        )
        bob_session = await PersonSessions(db, clock=hub.clock).sign_in(
            bob, signed_in_with="password"
        )
        alice_headers = {
            "Cookie": f"{SESSION_COOKIE_HTTPS}={alice_session}",
            CSRF_HEADER: CSRF_VALUE,
            "Origin": "https://hub.example",
        }
        bob_headers = {
            "Cookie": f"{SESSION_COOKIE_HTTPS}={bob_session}",
            CSRF_HEADER: CSRF_VALUE,
            "Origin": "https://hub.example",
        }
        # (An admin changes bob's access: bob gets a notice, alice gets none.)
        added = await client.put(
            "/hub/members/bob",
            headers={"X-API-Key": "s3cret"},
            json={"workspace": "default", "role": "member"},
        )
        assert added.status_code == 200, added.text
        alice_list = await client.get("/hub/notices", headers=alice_headers)
        assert alice_list.status_code == 200, alice_list.text
        assert alice_list.json() == {"notices": [], "unseen": 0}
        bob_list = await client.get("/hub/notices", headers=bob_headers)
        assert bob_list.status_code == 200, bob_list.text
        found = bob_list.json()
        assert found["unseen"] == 1
        assert [one["what"] for one in found["notices"]] == ["member_added"]
        assert found["notices"][0]["workspace"] == "default"
        assert found["notices"][0]["by"] == "owner"
        assert found["notices"][0]["seen"] is False
        # (Alice cannot mark bob's notices seen.)
        alice_marked = await client.post("/hub/notices/seen", headers=alice_headers, json={})
        assert alice_marked.status_code == 200, alice_marked.text
        assert alice_marked.json() == {"marked": 0, "unseen": 0}
        still = (await client.get("/hub/notices", headers=bob_headers)).json()
        assert still["unseen"] == 1
        # (A page marks up to the newest notice that it showed, as it was given: 45.46.)
        newest = still["notices"][0]["at"]
        before = await client.post(
            "/hub/notices/seen", headers=bob_headers, json={"until": "2020-01-01T00:00:00Z"}
        )
        assert before.json() == {"marked": 0, "unseen": 1}
        bob_marked = await client.post(
            "/hub/notices/seen", headers=bob_headers, json={"until": newest}
        )
        assert bob_marked.status_code == 200, bob_marked.text
        assert bob_marked.json() == {"marked": 1, "unseen": 0}
        again = (await client.get("/hub/notices", headers=bob_headers)).json()
        assert again["unseen"] == 0
        assert again["notices"][0]["seen"] is True


async def test_a_person_removed_from_their_last_workspace_still_reads_their_notices(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        services = hub.app.state.workspace_services
        db = services.hub
        bob = (await db.list_records(User, RecordQuery(where={"handle": "bob"})))[0]
        bob_session = await PersonSessions(db, clock=hub.clock).sign_in(
            bob, signed_in_with="password"
        )
        headers = {
            "Cookie": f"{SESSION_COOKIE_HTTPS}={bob_session}",
            CSRF_HEADER: CSRF_VALUE,
            "Origin": "https://hub.example",
        }
        removed = await client.delete(
            "/hub/members/bob",
            headers={"X-API-Key": "s3cret"},
            params={"workspace": "a"},
        )
        assert removed.status_code == 200, removed.text
        listed = await client.get("/hub/notices", headers=headers)
        assert listed.status_code == 200, listed.text
        found = listed.json()
        assert [one["what"] for one in found["notices"]] == ["member_removed"]
        assert found["notices"][0]["workspace"] == "a"
        account = await client.get("/auth/account", headers=headers)
        assert account.status_code == 200, account.text
        assert account.json()["memberships"] == []


async def test_an_admin_lists_and_resets_sign_in_locks(hub: Hub) -> None:
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        admin = {"X-API-Key": "s3cret"}
        lockout = hub.app.state.lockout
        assert isinstance(lockout, Lockout)
        for index in range(10):
            async with lockout.attempt("bob", f"203.0.113.{index + 1}") as attempt:
                attempt.failed()
        for index in range(100):
            async with lockout.attempt(f"ghost{index}", "198.51.100.7", known=False) as attempt:
                attempt.failed()
        listed = await client.get("/hub/sign-in-locks", headers=admin)
        assert listed.status_code == 200, listed.text
        answer = listed.json()
        assert [one["user"] for one in answer["accounts"]] == ["bob"]
        assert [one["address"] for one in answer["addresses"]] == ["198.51.100.7"]
        # (A member may not read or reset the locks.)
        bob = {
            "Cookie": f"{SESSION_COOKIE_HTTPS}={await hub_session(hub, 'bob')}",
            CSRF_HEADER: CSRF_VALUE,
            "Origin": BASE_URL,
            "X-UDL-Workspace": "a",
        }
        refused = await client.get("/hub/sign-in-locks", headers=bob)
        assert refused.status_code == 403, refused.text
        refused_reset = await client.post(
            "/hub/sign-in-locks/reset", headers=bob, json={"user": "bob"}
        )
        assert refused_reset.status_code == 403, refused_reset.text
        # (One of each: neither, or both, is refused.)
        for body in ({}, {"user": "bob", "address": "198.51.100.7"}):
            bad = await client.post("/hub/sign-in-locks/reset", headers=admin, json=body)
            assert bad.status_code == 400, bad.text
        cleared_user = await client.post(
            "/hub/sign-in-locks/reset", headers=admin, json={"user": "bob"}
        )
        assert cleared_user.status_code == 200, cleared_user.text
        assert cleared_user.json() == {"user": "bob", "address": None}
        after_user = (await client.get("/hub/sign-in-locks", headers=admin)).json()
        assert after_user["accounts"] == []
        assert [one["address"] for one in after_user["addresses"]] == ["198.51.100.7"]
        cleared_address = await client.post(
            "/hub/sign-in-locks/reset",
            headers=admin,
            json={"address": "198.51.100.7"},
        )
        assert cleared_address.status_code == 200, cleared_address.text
        assert cleared_address.json() == {"user": None, "address": "198.51.100.7"}
        after_address = (await client.get("/hub/sign-in-locks", headers=admin)).json()
        assert after_address["addresses"] == []


async def test_reset_sign_in_lock_logs_the_person_and_the_target(
    hub: Hub, caplog: pytest.LogCaptureFixture
) -> None:
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        services = hub.app.state.workspace_services
        alice = (await services.hub.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
        alice = await services.hub.upsert_record(alice.model_copy(update={"hub_admin": True}))
        session = await PersonSessions(services.hub, clock=hub.clock).sign_in(
            alice, signed_in_with="password"
        )
        headers = {
            "Cookie": f"{SESSION_COOKIE_HTTPS}={session}",
            CSRF_HEADER: CSRF_VALUE,
            "Origin": BASE_URL,
            "X-UDL-Workspace": "a",
        }
        with caplog.at_level(logging.INFO, logger="udl.hub.operations"):
            one = await client.post(
                "/hub/sign-in-locks/reset", headers=headers, json={"user": "bob"}
            )
            two = await client.post(
                "/hub/sign-in-locks/reset", headers=headers, json={"address": "198.51.100.7"}
            )
        assert one.status_code == 200, one.text
        assert two.status_code == 200, two.text
        messages = [record.getMessage() for record in caplog.records]
        assert any("alice" in one and "bob" in one for one in messages), messages
        assert any("alice" in one and "198.51.100.7" in one for one in messages), messages


async def test_reset_sign_in_lock_accepts_trimmed_unknown_and_ipv6_64_and_refuses_others(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        admin = {"X-API-Key": "s3cret"}
        for bad in ("203.0.113", "a name", "2001:db8:1:2::/48"):
            refused = await client.post(
                "/hub/sign-in-locks/reset", headers=admin, json={"address": bad}
            )
            assert refused.status_code == 422, (bad, refused.text)
        for given, expected in (
            (" 198.51.100.7 ", "198.51.100.7"),
            ("unknown", "unknown"),
            ("2001:db8:1:2::/64", "2001:db8:1:2::/64"),
            ("2001:db8:1:2::5", "2001:db8:1:2::/64"),
        ):
            cleared = await client.post(
                "/hub/sign-in-locks/reset", headers=admin, json={"address": given}
            )
            assert cleared.status_code == 200, (given, cleared.text)
            assert cleared.json() == {"user": None, "address": expected}


async def test_an_ipv6_lock_is_listed_as_its_64_and_reset_by_its_listed_or_other_form(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        admin = {"X-API-Key": "s3cret"}
        lockout = hub.app.state.lockout
        for index in range(100):
            async with lockout.attempt(f"ghost{index}", "2001:db8:1:2::1", known=False) as attempt:
                attempt.failed()
        listed = (await client.get("/hub/sign-in-locks", headers=admin)).json()
        assert [one["address"] for one in listed["addresses"]] == ["2001:db8:1:2::/64"]

        cleared = await client.post(
            "/hub/sign-in-locks/reset", headers=admin, json={"address": "2001:db8:1:2::/64"}
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json() == {"user": None, "address": "2001:db8:1:2::/64"}
        assert (await client.get("/hub/sign-in-locks", headers=admin)).json()["addresses"] == []

        for index in range(100):
            async with lockout.attempt(
                f"ghost{index}", "2001:db8:1:2:abcd::9", known=False
            ) as attempt:
                attempt.failed()
        listed = (await client.get("/hub/sign-in-locks", headers=admin)).json()
        assert [one["address"] for one in listed["addresses"]] == ["2001:db8:1:2::/64"]
        cleared = await client.post(
            "/hub/sign-in-locks/reset", headers=admin, json={"address": "2001:db8:1:2::5"}
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json() == {"user": None, "address": "2001:db8:1:2::/64"}
        assert (await client.get("/hub/sign-in-locks", headers=admin)).json()["addresses"] == []


async def hub_session(hub: Hub, handle: str) -> str:
    services = hub.app.state.workspace_services
    found = await services.hub.list_records(User, RecordQuery(where={"handle": handle}))
    return await PersonSessions(services.hub, clock=hub.clock).sign_in(
        found[0], signed_in_with="password"
    )


async def test_generated_ui_lists_the_four_hub_pages(hub: Hub) -> None:
    async with hub.client() as client:
        answer = await client.get("/ui/generated.json")
        assert answer.status_code == 200, answer.text
        plugins = {found["name"]: found for found in answer.json()["plugins"]}
        members = plugins["hub-members"]
        assert (members["title"], members["area"], members["needs"]) == (
            "Members",
            "people",
            "read",
        )
        assert [
            one["section"]
            for one in (
                members,
                plugins["hub-invitations"],
                plugins["hub-tokens"],
                plugins["hub-admin"],
            )
        ] == ["settings"] * 4
        assert [op["name"] for op in members["operations"]] == [
            "list_users",
            "set_membership",
            "remove_member",
            "reset_sign_in",
        ]
        invitations = plugins["hub-invitations"]
        assert (invitations["title"], invitations["area"], invitations["needs"]) == (
            "Invitations",
            "people",
            "admin",
        )
        assert [op["name"] for op in invitations["operations"]] == [
            "invite_user",
            "list_invites",
            "revoke_invite",
        ]
        tokens = plugins["hub-tokens"]
        assert (tokens["title"], tokens["area"], tokens["needs"]) == ("Tokens", None, "read")
        assert [op["name"] for op in tokens["operations"]] == [
            "list_tokens",
            "create_token",
            "revoke_token",
            "list_my_sessions",
            "revoke_session",
            "list_oauth_grants",
            "revoke_oauth_grant",
        ]
        admin = plugins["hub-admin"]
        assert (admin["title"], admin["area"], admin["needs"]) == ("Hub", "hub", "admin")
        assert [op["name"] for op in admin["operations"]] == [
            "get_user",
            "disable_user",
            "enable_user",
            "set_hub_admin",
            "list_workspaces",
            "rename_workspace",
            "list_sign_in_locks",
            "reset_sign_in_lock",
            "list_oauth_clients",
            "set_oauth_client",
            "delete_oauth_client",
        ]
        by_name = {op["name"]: op for op in admin["operations"]}
        assert by_name["set_hub_admin"]["ui"]["group"] == "People"
        assert by_name["rename_workspace"]["ui"]["group"] == "Workspaces"
        assert by_name["list_sign_in_locks"]["ui"]["group"] == "Sign-in locks"
        assert by_name["reset_sign_in_lock"]["ui"]["group"] == "Sign-in locks"
        listed = {op["name"] for page in plugins.values() for op in page["operations"]}
        assert "get_me" not in listed
        get_me_ui = hub_operations()["get_me"].ui
        assert get_me_ui is not None
        assert get_me_ui.hidden is True
        invite = next(op for op in invitations["operations"] if op["name"] == "invite_user")
        props = invite["request_schema"]["properties"]
        assert props["email"]["x-udl-ui"]["label"] == "Email address"
        assert props["workspace"]["x-udl-ui"]["placeholder"] == "default"
        assert props["workspace"]["x-udl-ui"]["widget"] == "workspace"
        for page in (members, invitations):
            for op in page["operations"]:
                if op["request_schema"] is None:
                    continue
                properties = op["request_schema"]["properties"]
                if "workspace" not in properties:
                    continue
                workspace = properties["workspace"]
                assert workspace["x-udl-ui"]["widget"] == "workspace", op["name"]
        assert props["role"]["x-udl-ui"]["widget"] == "select"
        assert props["hub_admin"]["x-udl-ui"]["widget"] == "switch"
        assert props["hub_admin"]["x-udl-ui"]["advanced"] is True
        token_op = next(op for op in tokens["operations"] if op["name"] == "create_token")
        token_props = token_op["request_schema"]["properties"]
        assert token_props["name"]["x-udl-ui"]["placeholder"] == "e.g. laptop-cli"
        assert token_props["scopes"]["x-udl-ui"]["widget"] == "multiselect"
        assert token_props["workspaces"]["x-udl-ui"]["widget"] == "workspaces"
        assert token_props["expires_at"]["x-udl-ui"]["widget"] == "datetime"
        assert token_props["user"]["x-udl-ui"]["advanced"] is True


async def test_groups_are_managed_through_the_api_and_events_say_who_changed(hub: Hub) -> None:
    from udl.automations.events import EventRecord

    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        made = await client.put(
            "/groups/editors",
            json={"title": "Editors", "description": "People who edit"},
            headers=a,
        )
        assert made.status_code == 200, made.text
        assert made.json()["name"] == "editors"
        assert made.json()["title"] == "Editors"
        assert made.json()["members"] == []

        added = await client.post(
            "/groups/editors/members",
            json={"member": "user:alice"},
            headers=a,
        )
        assert added.status_code in (200, 201), added.text
        assert added.json()["member"] == "user:alice"

        shown = await client.get("/groups/editors", headers=a)
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == ["user:alice"]

        listed = await client.get("/groups", headers=a)
        assert listed.status_code == 200, listed.text
        assert [one["name"] for one in listed.json()["groups"]] == ["editors"]

        changed = await client.put("/groups/editors", json={"title": "Writers"}, headers=a)
        assert changed.status_code == 200, changed.text
        assert changed.json()["title"] == "Writers"
        assert changed.json()["description"] == "People who edit"

        removed = await client.delete("/groups/editors/members/user:alice", headers=a)
        assert removed.status_code == 200, removed.text
        assert removed.json()["removed"] is True

        deleted = await client.delete("/groups/editors", headers=a)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True

        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("a")
        events = await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "people.group.changed"})
        )
        assert any(
            event.data.get("added") == ["user:alice"] and event.data.get("removed") == []
            for event in events
        )
        assert any(
            event.data.get("added") == [] and event.data.get("removed") == ["user:alice"]
            for event in events
        )


async def test_groups_refuse_an_outsider_and_a_nested_group(hub: Hub) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={}, headers=a)).status_code == 200
        outsider = await client.post(
            "/groups/editors/members",
            json={"member": "user:nobody"},
            headers=a,
        )
        assert outsider.status_code == 403, outsider.text
        nested = await client.post(
            "/groups/editors/members",
            json={"member": "group:other"},
            headers=a,
        )
        assert nested.status_code == 403, nested.text
        assert "nest" in nested.text.lower()


async def test_removing_a_member_takes_them_out_of_groups(hub: Hub) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={}, headers=a)).status_code == 200
        assert (
            await client.post(
                "/groups/editors/members",
                json={"member": "user:alice"},
                headers=a,
            )
        ).status_code in (200, 201)
        removed = await client.delete("/hub/members/alice", params={"workspace": "a"})
        assert removed.status_code == 200, removed.text
        shown = await client.get("/groups/editors", headers=a)
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == []


async def test_leaving_a_suspended_workspace_takes_the_member_out_of_its_groups(hub: Hub) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={}, headers=a)).status_code == 200
        assert (
            await client.post(
                "/groups/editors/members",
                json={"member": "user:alice"},
                headers=a,
            )
        ).status_code in (200, 201)
        suspended = await client.post("/hub/workspaces/a/suspend")
        assert suspended.status_code == 200, suspended.text
        removed = await client.delete("/hub/members/alice", params={"workspace": "a"})
        assert removed.status_code == 200, removed.text
        assert removed.json()["removed"] is True
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        assert (
            await services.hub.list_records(GroupMember, RecordQuery(where={"workspace": "a"}))
            == []
        )
        assert (
            await services.hub.list_records(
                Membership, RecordQuery(where={"workspace": "a", "user": "alice"})
            )
            == []
        )


async def test_leaving_a_workspace_whose_service_cannot_start_takes_the_member_out_of_its_groups(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with hub.client() as client:
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        await services.hub.upsert_record(Workspace(name="b"))
        await services.hub.upsert_record(Membership(user="alice", workspace="b", role=Role.ADMIN))
        await services.hub.upsert_record(Group(workspace="b", name="editors"))
        await services.hub.upsert_record(
            GroupMember(workspace="b", group="editors", member="user:alice")
        )
        original = UDLService.start

        async def failing_start(self: UDLService) -> None:
            if self.workspace == "b":
                raise RuntimeError("this workspace cannot start")
            await original(self)

        monkeypatch.setattr(UDLService, "start", failing_start)
        removed = await client.delete("/hub/members/alice", params={"workspace": "b"})
        assert removed.status_code == 200, removed.text
        assert removed.json()["removed"] is True
        assert (
            await services.hub.list_records(GroupMember, RecordQuery(where={"workspace": "b"}))
            == []
        )
        assert (
            await services.hub.list_records(
                Membership, RecordQuery(where={"workspace": "b", "user": "alice"})
            )
            == []
        )


async def test_a_refused_removal_of_the_last_owner_leaves_the_groups_as_they_were(
    hub: Hub,
) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        existing = (
            await services.hub.list_records(
                Membership, RecordQuery(where={"workspace": "a", "user": "alice"})
            )
        )[0]
        await services.hub.upsert_record(existing.model_copy(update={"role": Role.OWNER}))
        assert (await client.put("/groups/editors", json={}, headers=a)).status_code == 200
        assert (
            await client.post("/groups/editors/members", json={"member": "user:alice"}, headers=a)
        ).status_code in (200, 201)
        refused = await client.delete("/hub/members/alice", params={"workspace": "a"})
        assert refused.status_code == 403, refused.text
        shown = await client.get("/groups/editors", headers=a)
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == ["user:alice"]


async def test_a_member_removal_failing_after_the_group_step_leaves_less_and_a_retry_finishes(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={}, headers=a)).status_code == 200
        assert (
            await client.post("/groups/editors/members", json={"member": "user:alice"}, headers=a)
        ).status_code in (200, 201)
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        hubdb = services.hub
        original = hubdb.delete_record
        failed = False

        async def failing_delete[R: Record](kind: type[R], record_id: Any) -> bool:
            nonlocal failed
            if kind is Membership and not failed:
                failed = True
                raise RuntimeError("the membership write failed")
            return await original(kind, record_id)

        monkeypatch.setattr(hubdb, "delete_record", failing_delete)
        with pytest.raises(RuntimeError, match="membership write failed"):
            await client.delete("/hub/members/alice", params={"workspace": "a"})
        shown = await client.get("/groups/editors", headers=a)
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == []
        assert (
            await hubdb.list_records(
                Membership, RecordQuery(where={"workspace": "a", "user": "alice"})
            )
            != []
        )
        retry = await client.delete("/hub/members/alice", params={"workspace": "a"})
        assert retry.status_code == 200, retry.text
        assert retry.json()["removed"] is True
        assert (
            await hubdb.list_records(
                Membership, RecordQuery(where={"workspace": "a", "user": "alice"})
            )
            == []
        )


async def test_deleting_an_agent_failing_after_the_group_step_leaves_less_and_a_retry_finishes(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub.registry.register(APPS, Orch)
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={})).status_code == 200
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("default")
        agents = AgentRecords(AppRecords(service.db))
        await agents.save_agent(
            AgentRecord.model_validate({"name": "bot", "title": "Bot", "runner": "fake"})
        )
        added = await client.post("/groups/editors/members", json={"member": "agent:bot"})
        assert added.status_code in (200, 201), added.text
        original = AgentRecords.delete_agent
        failed = False

        async def failing_delete(self: AgentRecords, name: str) -> bool:
            nonlocal failed
            if name == "bot" and not failed:
                failed = True
                raise RuntimeError("the agent write failed")
            return await original(self, name)

        monkeypatch.setattr(AgentRecords, "delete_agent", failing_delete)
        with pytest.raises(RuntimeError, match="agent write failed"):
            await service.call("orch_delete_agent", {"name": "bot"})
        shown = await client.get("/groups/editors")
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == []
        assert await agents.agent("bot") is not None
        retry = await service.call("orch_delete_agent", {"name": "bot"})
        assert isinstance(retry, Deleted)
        assert retry.deleted is True
        assert await agents.agent("bot") is None


async def test_removing_a_member_says_group_changed_once_per_group_with_names_only(
    hub: Hub,
) -> None:
    from udl.automations.events import EventRecord

    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        for group in ("editors", "writers"):
            assert (await client.put(f"/groups/{group}", json={}, headers=a)).status_code == 200
            assert (
                await client.post(
                    f"/groups/{group}/members", json={"member": "user:alice"}, headers=a
                )
            ).status_code in (200, 201)
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("a")
        before = {
            event.id
            for event in await service.db.list_records(
                EventRecord, RecordQuery(where={"type": "people.group.changed"})
            )
        }
        removed = await client.delete("/hub/members/alice", params={"workspace": "a"})
        assert removed.status_code == 200, removed.text
        after = await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "people.group.changed"})
        )
        new = [event for event in after if event.id not in before]
        assert sorted(
            (event.data["group"], event.data["added"], event.data["removed"]) for event in new
        ) == [
            ("editors", [], ["user:alice"]),
            ("writers", [], ["user:alice"]),
        ]
        assert all(event.data["workspace"] == "a" for event in new)
        assert all(set(event.data) == {"workspace", "group", "added", "removed"} for event in new)


async def test_deleting_an_agent_says_group_changed_once_per_group_with_names_only(
    hub: Hub,
) -> None:
    from udl.automations.events import EventRecord

    hub.registry.register(APPS, Orch)
    async with hub.client() as client:
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("default")
        agents = AgentRecords(AppRecords(service.db))
        await agents.save_agent(
            AgentRecord.model_validate({"name": "bot", "title": "Bot", "runner": "fake"})
        )
        for group in ("editors", "writers"):
            assert (await client.put(f"/groups/{group}", json={})).status_code == 200
            assert (
                await client.post(f"/groups/{group}/members", json={"member": "agent:bot"})
            ).status_code in (200, 201)
        before = {
            event.id
            for event in await service.db.list_records(
                EventRecord, RecordQuery(where={"type": "people.group.changed"})
            )
        }
        deleted = await service.call("orch_delete_agent", {"name": "bot"})
        assert isinstance(deleted, Deleted)
        assert deleted.deleted is True
        after = await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "people.group.changed"})
        )
        new = [event for event in after if event.id not in before]
        assert sorted(
            (event.data["group"], event.data["added"], event.data["removed"]) for event in new
        ) == [
            ("editors", [], ["agent:bot"]),
            ("writers", [], ["agent:bot"]),
        ]
        assert all(event.data["workspace"] == "default" for event in new)
        assert all(set(event.data) == {"workspace", "group", "added", "removed"} for event in new)


async def test_deleting_an_agent_takes_it_out_of_groups(hub: Hub) -> None:
    hub.registry.register(APPS, Orch)
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={})).status_code == 200
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("default")
        await AgentRecords(AppRecords(service.db)).save_agent(
            AgentRecord.model_validate({"name": "bot", "title": "Bot", "runner": "fake"})
        )
        added = await client.post(
            "/groups/editors/members",
            json={"member": "agent:bot"},
        )
        assert added.status_code in (200, 201), added.text
        deleted = await service.call("orch_delete_agent", {"name": "bot"})
        assert isinstance(deleted, Deleted)
        assert deleted.deleted is True
        shown = await client.get("/groups/editors")
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == []


async def test_deleting_an_agent_gone_already_takes_it_out_of_groups(hub: Hub) -> None:
    hub.registry.register(APPS, Orch)
    async with hub.client() as client:
        assert (await client.put("/groups/editors", json={})).status_code == 200
        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("default")
        agents = AgentRecords(AppRecords(service.db))
        await agents.save_agent(
            AgentRecord.model_validate({"name": "bot", "title": "Bot", "runner": "fake"})
        )
        added = await client.post("/groups/editors/members", json={"member": "agent:bot"})
        assert added.status_code in (200, 201), added.text
        assert await agents.delete_agent("bot") is True
        again = await service.call("orch_delete_agent", {"name": "bot"})
        assert isinstance(again, Deleted)
        assert again.deleted is False
        shown = await client.get("/groups/editors")
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == []


def test_the_cli_groups_commands_work_on_a_hub(tmp_path: Path) -> None:
    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())
    base = ["--config", str(config), "-W", "a", "groups"]

    made = runner.invoke(cli_app, [*base, "set", "editors", "--title", "Editors", "--json"])
    assert made.exit_code == 0, made.output
    assert json.loads(made.output)["name"] == "editors"

    added = runner.invoke(cli_app, [*base, "add", "editors", "user:alice", "--json"])
    assert added.exit_code == 0, added.output
    assert json.loads(added.output)["member"] == "user:alice"

    shown = runner.invoke(cli_app, [*base, "show", "editors", "--json"])
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output)["members"] == ["user:alice"]

    listed = runner.invoke(cli_app, [*base, "--json"])
    assert listed.exit_code == 0, listed.output
    assert [one["name"] for one in json.loads(listed.output)["groups"]] == ["editors"]

    removed = runner.invoke(cli_app, [*base, "remove", "editors", "user:alice", "--json"])
    assert removed.exit_code == 0, removed.output
    assert json.loads(removed.output)["removed"] is True

    deleted = runner.invoke(cli_app, [*base, "rm", "editors", "--json"])
    assert deleted.exit_code == 0, deleted.output
    assert json.loads(deleted.output)["deleted"] is True


def test_the_cli_groups_commands_work_on_a_standalone_udl(tmp_path: Path) -> None:
    from support.cli import CLI
    from support.interfaces import Harness

    cli = CLI(Harness(tmp_path))
    made = cli("groups", "set", "editors", "--title", "Editors", "--json")
    assert made.exit_code == 0, made.output
    assert json.loads(made.output)["name"] == "editors"
    added = cli("groups", "add", "editors", "user:owner", "--json")
    assert added.exit_code == 0, added.output
    assert json.loads(added.output)["member"] == "user:owner"
    shown = cli("groups", "show", "editors", "--json")
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output)["members"] == ["user:owner"]
    listed = cli("groups", "--json")
    assert listed.exit_code == 0, listed.output
    assert [one["name"] for one in json.loads(listed.output)["groups"]] == ["editors"]
    removed = cli("groups", "remove", "editors", "user:owner", "--json")
    assert removed.exit_code == 0, removed.output
    assert json.loads(removed.output)["removed"] is True
    deleted = cli("groups", "rm", "editors", "--json")
    assert deleted.exit_code == 0, deleted.output
    assert json.loads(deleted.output)["deleted"] is True


def test_the_cli_group_with_a_person_and_agent_loses_the_agent_when_deleted(tmp_path: Path) -> None:
    from support.cli import CLI
    from support.interfaces import Harness

    harness = Harness(tmp_path)
    harness.registry.register(APPS, Orch)

    async def seed(db: Any) -> None:
        await db.upsert_record(
            AgentRecord.model_validate({"name": "bot", "title": "Bot", "runner": "fake"})
        )

    harness.seed(seed)
    cli = CLI(harness)
    made = cli("groups", "set", "editors", "--json")
    assert made.exit_code == 0, made.output
    person = cli("groups", "add", "editors", "user:owner", "--json")
    assert person.exit_code == 0, person.output
    agent = cli("groups", "add", "editors", "agent:bot", "--json")
    assert agent.exit_code == 0, agent.output
    shown = cli("groups", "show", "editors", "--json")
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output)["members"] == ["agent:bot", "user:owner"]
    deleted = cli("orch", "agents", "rm", "bot", "--json")
    assert deleted.exit_code == 0, deleted.output
    shown = cli("groups", "show", "editors", "--json")
    assert shown.exit_code == 0, shown.output
    assert json.loads(shown.output)["members"] == ["user:owner"]


async def test_groups_are_managed_through_the_api_on_a_standalone_udl(tmp_path: Path) -> None:
    from support.api import client_for
    from support.interfaces import Harness

    harness = Harness(tmp_path)
    async with client_for(harness) as client:
        made = await client.put("/groups/editors", json={"title": "Editors"})
        assert made.status_code == 200, made.text
        assert made.json()["name"] == "editors"
        added = await client.post("/groups/editors/members", json={"member": "user:owner"})
        assert added.status_code in (200, 201), added.text
        shown = await client.get("/groups/editors")
        assert shown.status_code == 200, shown.text
        assert shown.json()["members"] == ["user:owner"]
        listed = await client.get("/groups")
        assert listed.status_code == 200, listed.text
        assert [one["name"] for one in listed.json()["groups"]] == ["editors"]
        removed = await client.delete("/groups/editors/members/user:owner")
        assert removed.status_code == 200, removed.text
        assert removed.json()["removed"] is True
        deleted = await client.delete("/groups/editors")
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True


async def test_roles_bindings_and_rules_are_managed_through_the_api(hub: Hub) -> None:
    from udl.automations.events import EventRecord

    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        listed = await client.get("/roles", headers=a)
        assert listed.status_code == 200, listed.text
        built_in = {one["name"]: one["built_in"] for one in listed.json()["roles"]}
        assert built_in["owner"] is True
        assert built_in["admin"] is True
        assert built_in["member"] is True
        assert built_in["guest"] is True

        made = await client.put(
            "/roles/reviewer",
            json={
                "title": "Reviewer",
                "description": "May merge in one project",
                "statements": [
                    {
                        "effect": "allow",
                        "permissions": ["decide.merge"],
                        "resources": ["workspace"],
                    }
                ],
            },
            headers=a,
        )
        assert made.status_code == 200, made.text
        assert made.json()["name"] == "reviewer"
        assert made.json()["built_in"] is False
        assert made.json()["title"] == "Reviewer"

        listed = await client.get("/roles", headers=a)
        assert listed.status_code == 200, listed.text
        roles = {one["name"]: one for one in listed.json()["roles"]}
        assert roles["reviewer"]["built_in"] is False

        assert (await client.put("/groups/reviewers", json={}, headers=a)).status_code == 200
        assert (
            await client.post("/groups/reviewers/members", json={"member": "user:alice"}, headers=a)
        ).status_code in (200, 201)

        bound = await client.post(
            "/bindings",
            json={"subject": "group:reviewers", "role": "reviewer", "resource": "project:udl"},
            headers=a,
        )
        assert bound.status_code == 200, bound.text
        assert bound.json()["subject"] == "group:reviewers"
        assert bound.json()["role"] == "reviewer"
        assert bound.json()["resource"] == "project:udl"

        bindings = await client.get("/bindings", params={"subject": "group:reviewers"}, headers=a)
        assert bindings.status_code == 200, bindings.text
        assert [one["role"] for one in bindings.json()["bindings"]] == ["reviewer"]

        rule = await client.put(
            "/rules",
            json={
                "subject": "user:bob",
                "statement": {
                    "effect": "deny",
                    "permissions": ["decide.merge"],
                    "resources": ["project:udl"],
                },
                "reason": "Read only in this project.",
            },
            headers=a,
        )
        assert rule.status_code == 200, rule.text
        rule_id = rule.json()["id"]
        assert rule.json()["reason"] == "Read only in this project."

        assert hub.app is not None
        services: WorkspaceServices = hub.app.state.workspace_services
        service = await services.get("a")
        events = await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "people.access.changed"})
        )
        assert events
        assert all(set(event.data) == {"workspace", "who", "whom", "what"} for event in events)
        assert all("reason" not in json.dumps(event.data).lower() for event in events)
        assert not any("Read only" in json.dumps(event.data) for event in events)

        refused = await client.delete("/roles/reviewer", headers=a)
        assert refused.status_code == 403, refused.text
        assert "reviewer" in refused.text

        unbound = await client.delete(
            "/bindings",
            params={"subject": "group:reviewers", "role": "reviewer", "resource": "project:udl"},
            headers=a,
        )
        assert unbound.status_code == 200, unbound.text
        assert unbound.json()["removed"] is True

        deleted_rule = await client.delete(f"/rules/{rule_id}", headers=a)
        assert deleted_rule.status_code == 200, deleted_rule.text
        assert deleted_rule.json()["deleted"] is True

        deleted_role = await client.delete("/roles/reviewer", headers=a)
        assert deleted_role.status_code == 200, deleted_role.text
        assert deleted_role.json()["deleted"] is True


async def test_deleting_a_group_bound_by_a_role_refuses_or_forces_the_bindings(
    hub: Hub,
) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (
            await client.put(
                "/roles/reviewer",
                json={
                    "statements": [
                        {
                            "effect": "allow",
                            "permissions": ["decide.merge"],
                            "resources": ["workspace"],
                        }
                    ]
                },
                headers=a,
            )
        ).status_code == 200
        assert (await client.put("/groups/reviewers", json={}, headers=a)).status_code == 200
        assert (
            await client.post(
                "/bindings",
                json={"subject": "group:reviewers", "role": "reviewer", "resource": "project:udl"},
                headers=a,
            )
        ).status_code == 200
        refused = await client.delete("/groups/reviewers", headers=a)
        assert refused.status_code == 403, refused.text
        assert "reviewer" in refused.text
        forced = await client.delete("/groups/reviewers", params={"force": "true"}, headers=a)
        assert forced.status_code == 200, forced.text
        assert forced.json()["deleted"] is True
        bindings = await client.get("/bindings", params={"subject": "group:reviewers"}, headers=a)
        assert bindings.status_code == 200, bindings.text
        assert bindings.json()["bindings"] == []


async def test_nobody_gives_what_they_do_not_have(hub: Hub) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        token = await client.post(
            "/hub/tokens",
            json={"name": "bob-admin", "scopes": ["admin"], "user": "bob", "workspaces": ["a"]},
        )
        assert token.status_code == 201, token.text
        bob = {**a, "Authorization": f"Bearer {token.json()['token']}"}
        assert (
            await client.put(
                "/roles/grantor",
                json={
                    "statements": [
                        {
                            "effect": "allow",
                            "permissions": ["people.admin", "decide.merge"],
                            "resources": ["workspace"],
                        }
                    ]
                },
                headers=a,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/bindings",
                json={"subject": "user:bob", "role": "grantor", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        client.headers.pop("X-API-Key", None)
        allowed = await client.put(
            "/roles/allowed",
            json={
                "statements": [
                    {
                        "effect": "allow",
                        "permissions": ["decide.merge"],
                        "resources": ["project:udl"],
                    }
                ]
            },
            headers=bob,
        )
        assert allowed.status_code == 200, allowed.text
        refused = await client.put(
            "/roles/too-much",
            json={
                "statements": [
                    {
                        "effect": "allow",
                        "permissions": ["settings.admin"],
                        "resources": ["workspace"],
                    }
                ]
            },
            headers=bob,
        )
        assert refused.status_code == 403, refused.text
        assert "settings.admin" in refused.text


def test_the_cli_reviewer_role_merges_in_one_project_and_nowhere_else(tmp_path: Path) -> None:
    from udl.people.grants import statements_for
    from udl.people.policy import evaluate
    from udl.people.principals import Principal, PrincipalKind

    runner = CliRunner()
    config = write_config(tmp_path)
    seeded = Hub(tmp_path)
    asyncio.run(seeded.seed())
    base = ["--config", str(config), "-W", "a"]
    statement = json.dumps(
        {
            "effect": "allow",
            "permissions": ["decide.merge"],
            "resources": ["workspace"],
        }
    )
    made = runner.invoke(
        cli_app,
        [
            *base,
            "roles",
            "set",
            "reviewer",
            "--title",
            "Reviewer",
            "--statements",
            statement,
            "--json",
        ],
    )
    assert made.exit_code == 0, made.output
    assert json.loads(made.output)["name"] == "reviewer"
    assert runner.invoke(cli_app, [*base, "groups", "set", "reviewers", "--json"]).exit_code == 0
    added = runner.invoke(cli_app, [*base, "groups", "add", "reviewers", "user:bob", "--json"])
    assert added.exit_code == 0, added.output
    bound = runner.invoke(
        cli_app,
        [
            *base,
            "bindings",
            "add",
            "--subject",
            "group:reviewers",
            "--role",
            "reviewer",
            "--resource",
            "project:udl",
            "--json",
        ],
    )
    assert bound.exit_code == 0, bound.output

    async def check() -> None:
        other = Hub(tmp_path)
        services = await other.services()
        try:
            service = await services.get("a")
            bob = await statements_for(
                Principal(kind=PrincipalKind.USER, name="bob"),
                "a",
                hub=services.hub,
                db=service.db,
                registry=other.registry,
            )
            assert evaluate(bob, "decide.merge", "project:udl").allowed
            assert not evaluate(bob, "decide.merge", "project:other").allowed
            assert not evaluate(bob, "decide.merge", "workspace").allowed
        finally:
            await services.close_all()
            await services.hub.close()

    asyncio.run(check())


async def test_generated_ui_has_no_hub_pages_without_a_hub(tmp_path: Path) -> None:
    # (Standalone udl's generated UI has only its own and its plugins' pages.)
    harness = Harness(tmp_path)
    service = harness.service()
    found = generated(service.operations, harness.registry)
    assert not any(plugin.name.startswith("hub-") for plugin in found.plugins)


async def _bob_only_people_admin(client: httpx.AsyncClient, c: httpx.AsyncClient) -> dict[str, str]:
    token = await c.post(
        "/hub/tokens",
        json={"name": "t", "scopes": ["admin"], "user": "bob", "workspaces": ["a"]},
    )
    assert token.status_code == 201, token.text
    bob = {"X-UDL-Workspace": "a", "Authorization": f"Bearer {token.json()['token']}"}

    def st(effect: str, *perms: str, res: str = "workspace") -> dict[str, object]:
        return {"effect": effect, "permissions": list(perms), "resources": [res]}

    a = {"X-UDL-Workspace": "a"}
    assert (
        await c.put(
            "/roles/people",
            json={"statements": [st("allow", "people.admin", "people.read")]},
            headers=a,
        )
    ).status_code == 200
    assert (
        await c.post(
            "/bindings",
            json={"subject": "user:bob", "role": "people", "resource": "workspace"},
            headers=a,
        )
    ).status_code == 200
    assert (
        await c.put("/roles/merger", json={"statements": [st("allow", "decide.merge")]}, headers=a)
    ).status_code == 200
    assert (await c.put("/groups/mergers", json={}, headers=a)).status_code == 200
    assert (
        await c.post(
            "/bindings",
            json={"subject": "group:mergers", "role": "merger", "resource": "workspace"},
            headers=a,
        )
    ).status_code == 200
    return bob


async def test_a_person_cannot_join_a_group_that_gives_what_they_lack(hub: Hub) -> None:
    async with hub.client() as c:
        a = {"X-UDL-Workspace": "a"}
        bob = await _bob_only_people_admin(c, c)
        key = c.headers.pop("X-API-Key")
        try:
            joined = await c.post(
                "/groups/mergers/members", json={"member": "user:bob"}, headers=bob
            )
            assert joined.status_code == 403, joined.text
        finally:
            c.headers["X-API-Key"] = key
        members = await c.get("/groups/mergers", headers=a)
        assert "user:bob" not in [m["member"] for m in members.json().get("members", [])]


async def test_a_person_cannot_lift_a_deny_on_themselves_or_leave_a_group_carrying_one(
    hub: Hub,
) -> None:
    async with hub.client() as c:
        a = {"X-UDL-Workspace": "a"}
        bob = await _bob_only_people_admin(c, c)
        st = {"effect": "deny", "permissions": ["ai.write"], "resources": ["workspace"]}
        rule = await c.put(
            "/rules", json={"subject": "user:bob", "statement": st, "reason": "no"}, headers=a
        )
        assert rule.status_code == 200, rule.text
        rid = rule.json()["id"]
        assert (await c.put("/groups/deniers", json={}, headers=a)).status_code == 200
        deny_role = await c.put(
            "/roles/denier",
            json={
                "statements": [
                    {
                        "effect": "deny",
                        "permissions": ["ai.write"],
                        "resources": ["workspace"],
                    }
                ]
            },
            headers=a,
        )
        assert deny_role.status_code == 200, deny_role.text
        assert (
            await c.post(
                "/bindings",
                json={"subject": "group:deniers", "role": "denier", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        assert (
            await c.post("/groups/deniers/members", json={"member": "user:bob"}, headers=a)
        ).status_code == 200
        key = c.headers.pop("X-API-Key")
        try:
            lifted = await c.delete(f"/rules/{rid}", headers=bob)
            assert lifted.status_code == 403, lifted.text
            left = await c.delete("/groups/deniers/members/user:bob", headers=bob)
            assert left.status_code == 403, left.text
        finally:
            c.headers["X-API-Key"] = key


async def test_a_person_cannot_raise_their_own_base_role_or_invite_a_role_they_lack(
    hub: Hub,
) -> None:
    async with hub.client() as c:
        bob = await _bob_only_people_admin(c, c)
        key = c.headers.pop("X-API-Key")
        try:
            raised = await c.put(
                "/hub/members/bob", json={"workspace": "a", "role": "admin"}, headers=bob
            )
            assert raised.status_code == 403, raised.text
            invited = await c.post(
                "/hub/invites",
                json={"email": "new@example.com", "workspace": "a", "role": "admin"},
                headers=bob,
            )
            assert invited.status_code == 403, invited.text
        finally:
            c.headers["X-API-Key"] = key


async def test_nobody_but_an_owner_may_bring_a_deny_to_an_owner(hub: Hub) -> None:
    async with hub.client() as c:
        a = {"X-UDL-Workspace": "a"}
        bob = await _bob_only_people_admin(c, c)
        made = await c.put(
            "/hub/members/alice", json={"workspace": "a", "role": "owner"}, headers=a
        )
        assert made.status_code == 200, made.text
        deny = {"effect": "deny", "permissions": ["*"], "resources": ["workspace"]}
        key = c.headers.pop("X-API-Key")
        try:
            rule = await c.put(
                "/rules",
                json={"subject": "user:alice", "statement": deny, "reason": "x"},
                headers=bob,
            )
            assert rule.status_code == 403, rule.text
        finally:
            c.headers["X-API-Key"] = key


async def test_a_removed_member_does_not_get_their_old_bindings_back(hub: Hub) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (
            await client.put(
                "/roles/merger",
                json={
                    "statements": [
                        {
                            "effect": "allow",
                            "permissions": ["decide.merge"],
                            "resources": ["workspace"],
                        }
                    ]
                },
                headers=a,
            )
        ).status_code == 200
        assert (
            await client.post(
                "/bindings",
                json={"subject": "user:bob", "role": "merger", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        assert (
            await client.delete("/hub/members/bob", params={"workspace": "a"}, headers=a)
        ).status_code == 200
        assert (
            await client.put(
                "/hub/members/bob", json={"workspace": "a", "role": "guest"}, headers=a
            )
        ).status_code == 200
        bindings = await client.get("/bindings", params={"subject": "user:bob"}, headers=a)
        assert bindings.status_code == 200, bindings.text
        assert bindings.json()["bindings"] == []


async def test_deleting_a_group_with_an_access_rule_refuses_or_forces_the_rule(hub: Hub) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        assert (await client.put("/groups/g", json={}, headers=a)).status_code == 200
        rule = await client.put(
            "/rules",
            json={
                "subject": "group:g",
                "statement": {
                    "effect": "deny",
                    "permissions": ["ai.write"],
                    "resources": ["workspace"],
                },
                "reason": "no",
            },
            headers=a,
        )
        assert rule.status_code == 200, rule.text
        refused = await client.delete("/groups/g", headers=a)
        assert refused.status_code == 403, refused.text
        assert "rule" in refused.text.lower() or rule.json()["id"] in refused.text
        forced = await client.delete("/groups/g", params={"force": "true"}, headers=a)
        assert forced.status_code == 200, forced.text
        assert forced.json()["deleted"] is True
        gone = await client.delete(f"/rules/{rule.json()['id']}", headers=a)
        assert gone.status_code == 200, gone.text
        assert gone.json()["deleted"] is False
        # A new group of the same name has none of the old rule.
        assert (await client.put("/groups/g", json={}, headers=a)).status_code == 200


async def test_adding_someone_who_was_not_a_member_clears_their_leftover_access(
    hub: Hub,
) -> None:
    a = {"X-UDL-Workspace": "a"}
    async with hub.client() as client:
        # bob is a member in the fixture; remove and add a non-member (carol) with a leftover
        # binding made directly in the hub database.
        assert (
            await client.put(
                "/roles/merger",
                json={
                    "statements": [
                        {
                            "effect": "allow",
                            "permissions": ["decide.merge"],
                            "resources": ["workspace"],
                        }
                    ]
                },
                headers=a,
            )
        ).status_code == 200
        services = hub.app.state.workspace_services
        from udl.people.records import RoleBinding, User, UserStatus

        await services.hub.upsert_record(
            User(handle="carol", email="carol@example.com", status=UserStatus.ACTIVE)
        )
        await services.hub.upsert_record(
            RoleBinding(
                workspace="a",
                subject="user:carol",
                role="merger",
                resource="workspace",
                expires_at=None,
                created_by="owner",
            )
        )
        assert (
            await client.put(
                "/hub/members/carol", json={"workspace": "a", "role": "guest"}, headers=a
            )
        ).status_code == 200
        bindings = await client.get("/bindings", params={"subject": "user:carol"}, headers=a)
        assert bindings.status_code == 200, bindings.text
        assert bindings.json()["bindings"] == []


async def test_an_absent_workspace_and_one_you_are_not_in_answer_alike(hub: Hub) -> None:
    services = await hub.services()
    await services.hub.upsert_record(Workspace(name="b"))
    token = (
        await AccessTokens(services.hub, clock=hub.clock).issue(
            "alice", "everywhere", scopes=["admin"], workspaces=None
        )
    ).token
    await services.close_all()
    await services.hub.close()
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        headers = {"Authorization": f"Bearer {token}"}
        absent = await client.get("/hub/users", params={"workspace": "nope"}, headers=headers)
        outside = await client.get("/hub/users", params={"workspace": "b"}, headers=headers)
        absent_sites = await client.get("/sites", headers={**headers, "X-UDL-Workspace": "nope"})
        outside_sites = await client.get("/sites", headers={**headers, "X-UDL-Workspace": "b"})

    assert absent.status_code == outside.status_code, (
        absent.status_code,
        outside.status_code,
        absent.text,
        outside.text,
    )
    assert absent.json()["code"] == outside.json()["code"] == "does_not_exist"
    assert absent.json()["message"] == "No workspace called 'nope'"
    assert outside.json()["message"] == "No workspace called 'b'"
    assert absent.json()["hint"] == outside.json()["hint"]
    assert absent_sites.status_code == outside_sites.status_code == 404
    assert absent_sites.json()["message"] == "No workspace called 'nope'"
    assert outside_sites.json()["message"] == "No workspace called 'b'"


def _answer(response: httpx.Response, name: str) -> tuple[object, ...]:
    body = response.json()
    return (
        response.status_code,
        body.get("code"),
        str(body.get("message", "")).replace(name, "NAME"),
        str(body.get("hint", "")).replace(name, "NAME"),
        {
            k.lower(): v.replace(name, "NAME")
            for k, v in response.headers.items()
            if k.lower() != "x-request-id"
        },
    )


async def test_a_member_of_acme_only_reaches_their_account_me_and_workspaces(hub: Hub) -> None:
    services = await hub.services()
    db = services.hub
    await db.upsert_record(Workspace(name="acme"))
    dana = await db.upsert_record(
        User(handle="dana", email="dana@example.com", status=UserStatus.ACTIVE)
    )
    await db.upsert_record(Membership(user="dana", workspace="acme", role=Role.MEMBER))
    session = await PersonSessions(db, clock=hub.clock).sign_in(dana, signed_in_with="password")
    await services.close_all()
    await db.close()
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        headers = {"Cookie": f"{SESSION_COOKIE_HTTPS}={session}"}
        account = await client.get("/auth/account", headers=headers)
        me = await client.get("/hub/me", headers=headers)
        works = await client.get("/sites", headers={**headers, "X-UDL-Workspace": "acme"})
    assert account.status_code == 200, account.text
    assert "acme" in [m["workspace"] for m in account.json()["memberships"]]
    assert me.status_code == 200, me.text
    assert works.status_code == 200, works.text


async def test_workspaces_you_cannot_see_answer_alike_by_header_path_and_users(
    hub: Hub,
) -> None:
    services = await hub.services()
    db = services.hub
    await db.upsert_record(Workspace(name="outs"))
    await db.upsert_record(Workspace(name="susp", status=WorkspaceStatus.SUSPENDED))
    alice = (await db.list_records(User, RecordQuery(where={"handle": "alice"})))[0]
    session = await PersonSessions(db, clock=hub.clock).sign_in(alice, signed_in_with="password")
    token = (
        await AccessTokens(db, clock=hub.clock).issue(
            "alice", "everywhere", scopes=["admin"], workspaces=None
        )
    ).token
    await services.close_all()
    await db.close()
    names = ("nope", "outs", "susp")
    async with hub.client() as client:
        client.headers.pop("X-API-Key", None)
        cookie = {"Cookie": f"{SESSION_COOKIE_HTTPS}={session}"}
        bearer = {"Authorization": f"Bearer {token}"}
        by_cookie_header = [
            await client.get("/sites", headers={**cookie, "X-UDL-Workspace": name})
            for name in names
        ]
        by_token_header = [
            await client.get("/sites", headers={**bearer, "X-UDL-Workspace": name})
            for name in names
        ]
        by_token_path = [
            await client.post(
                f"/w/{name}/mcp",
                json=INITIALIZE,
                headers={**bearer, **MCP_HEADERS},
            )
            for name in names
        ]
        by_cookie_users = [
            await client.get("/hub/users", params={"workspace": name}, headers=cookie)
            for name in names
        ]
        by_token_users = [
            await client.get("/hub/users", params={"workspace": name}, headers=bearer)
            for name in names
        ]
    for group in (
        by_cookie_header,
        by_token_header,
        by_token_path,
        by_cookie_users,
        by_token_users,
    ):
        answers = [_answer(response, name) for response, name in zip(group, names, strict=True)]
        assert answers[0] == answers[1] == answers[2], answers
        if group is not by_token_path:
            assert "No workspace called 'NAME'" in str(answers[0][2])


async def test_a_personal_tokens_shown_prefix_is_recorded_in_its_audit_credential(
    hub: Hub,
) -> None:
    from udl.audit.log import AuditLog
    from udl.people.tokens import PREFIX_LENGTH

    found = await hub.services()
    try:
        second = (
            await AccessTokens(found.hub, clock=hub.clock).issue(
                "alice", "second", scopes=["admin"], workspaces=["a"]
            )
        ).token
    finally:
        await found.close_all()
        await found.hub.close()
    async with hub.client() as client:
        turned_on = await client.post("/hub/audit", json={"enabled": True})
        assert turned_on.status_code == 200, turned_on.text
        client.headers.pop("X-API-Key", None)
        for token in (hub.alice_token, second):
            answer = await client.put(
                "/hub/members/bob",
                headers={"Authorization": f"Bearer {token}", "X-UDL-Workspace": "a"},
                json={"workspace": "a", "role": "member"},
            )
            assert answer.status_code == 200, answer.text
    found = await hub.services()
    try:
        entries = list(await AuditLog(found.hub, "hub").entries())
    finally:
        await found.close_all()
        await found.hub.close()
    with_credential = [one for one in entries if one.credential is not None]
    assert len(with_credential) >= 2
    first_two = [one.credential for one in with_credential[-2:]]
    assert first_two == [
        hub.alice_token[:PREFIX_LENGTH],
        second[:PREFIX_LENGTH],
    ]
    assert first_two[0] != first_two[1]

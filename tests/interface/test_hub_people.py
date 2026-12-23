"""
------------------------
- test_hub_people.py -
------------------------

The hub's people operations through the API, CLI and MCP (32.10): who you are, a workspace's
users and invitations, memberships, sessions and personal tokens.
"""

# System Imports
import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
import httpx
import pytest
from pydantic import SecretStr
from typer.testing import CliRunner

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from udl.config import APISettings, Settings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.hub.services import WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app as cli_app
from udl.people.records import Membership, Role, User, UserStatus
from udl.people.tokens import AccessTokens
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES, PluginRegistry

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
    fields: dict[str, Any] = {"hub": hub}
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

        users = await client.get("/hub/workspaces/a/users")
        assert users.status_code == 200, users.text
        assert [one["handle"] for one in users.json()["users"]] == ["alice", "bob"]

        invited = await client.post(
            "/hub/workspaces/a/invites",
            json={"email": "new@example.com", "role": "member"},
        )
        assert invited.status_code == 201, invited.text
        assert invited.json()["link"].startswith("https://hub.example/ui/invite#")
        invite_id = invited.json()["id"]

        listed = await client.get("/hub/workspaces/a/invites")
        assert listed.status_code == 200, listed.text
        assert [one["email"] for one in listed.json()["invites"]] == ["new@example.com"]

        revoked = await client.delete(f"/hub/workspaces/a/invites/{invite_id}")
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

        users = await client.get("/hub/workspaces/a/users", headers=admin)
        assert users.status_code == 200, users.text

        invited = await client.post(
            "/hub/workspaces/a/invites",
            headers=admin,
            json={"email": "other@example.com"},
        )
        assert invited.status_code == 201, invited.text

        # (A read token cannot invite, and a member token cannot either.)
        reader = {
            "Authorization": f"Bearer {hub.bob_read_token}",
            "X-UDL-Workspace": "a",
        }
        refused = await client.post(
            "/hub/workspaces/a/invites",
            headers=reader,
            json={"email": "nope@example.com"},
        )
        assert refused.status_code == 403, refused.text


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
        assert "invite_user" in listed.text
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

    listed = runner.invoke(
        cli_app, ["--config", str(config), "users", "--workspace", "a", "--json"]
    )
    assert listed.exit_code == 0, listed.output
    assert [one["handle"] for one in json.loads(listed.output)["users"]] == ["alice", "bob"]

    tokens = runner.invoke(
        cli_app,
        ["--config", str(config), "tokens", "--user", "alice", "--json"],
    )
    assert tokens.exit_code == 0, tokens.output
    assert [one["name"] for one in json.loads(tokens.output)["tokens"]] == ["cli"]


def test_the_cli_says_me_is_not_a_hub_on_standalone(tmp_path: Path) -> None:
    config = tmp_path / "standalone.toml"
    config.write_text("")
    result = CliRunner().invoke(cli_app, ["--config", str(config), "me"])
    assert result.exit_code == 2
    assert "isn't a hub" in result.output

"""
-------------------------
- test_hub_accounts.py -
-------------------------

OAuth callbacks on a hub (31.9): each workspace's authorization answers in that workspace,
through the hub's one /accounts/callback, whichever workspace started it. The hub remembers
which workspace a state belongs to (in memory, for the flow's 10 minutes), never trusts a
workspace from the query, and refuses a suspended workspace. Every workspace service built for
`udl serve` uses the server's callback URL (from public_url when set), while a CLI command on
the hub keeps its own listener.
"""

# System Imports
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

# Package Imports
import httpx
import pytest
from pydantic import SecretStr

# Local Imports
from support.accounts import Fakes
from support.api import BASE_URL
from support.clock import FakeClock
from support.engine import registry, settings
from support.github import BASE, FakeGitHub
from support.integrations import fake_integration, http_to
from support.oauth import BASE as OAUTH_BASE
from support.oauth import FakeAuthorizationServer
from udl.config import APISettings, AutomationsSettings, WebSettings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceServices
from udl.interfaces.api.app import create_app
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.integrations.base import Account, AccountStatus
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import DATABASES, INTEGRATIONS, PluginRegistry


def hub_settings(tmp_path: Path, *, public_url: str | None = None) -> HubSettings:
    data: dict[str, Any] = {
        "enabled": True,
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
    if public_url is not None:
        data["public_url"] = public_url
    return HubSettings.model_validate(data)


def hub_config(
    tmp_path: Path, *, public_url: str | None = None, hub_public_url: str | None = None
) -> Any:
    fields: dict[str, Any] = {
        "hub": hub_settings(tmp_path, public_url=hub_public_url),
        "api": APISettings(api_key=SecretStr("s3cret")),
        "automations": AutomationsSettings(
            enabled=False, scripts_dir=tmp_path / "scripts", timezone="UTC"
        ),
    }
    if public_url is not None:
        fields["web"] = WebSettings(public_url=public_url)
    return settings(tmp_path, **fields)


def plugins() -> PluginRegistry:
    found = registry()
    found.register(DATABASES, SQLitePlugin)
    return found


class Hub:
    """A hub with seeded workspaces and a fake OAuth integration."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        public_url: str | None = None,
        hub_public_url: str | None = None,
    ) -> None:
        self.tmp_path = tmp_path
        self.clock = FakeClock()
        self.registry = plugins()
        self.settings = hub_config(tmp_path, public_url=public_url, hub_public_url=hub_public_url)
        self.fakes = Fakes(fake_integration("fake"), FakeAuthorizationServer())
        self.registry.register(INTEGRATIONS, self.fakes.plugin)
        self.http = http_to((OAUTH_BASE, self.fakes.server.app()))
        self.calls = 0
        self.app: Any = None

    def make_service(self, config: Any) -> UDLService:
        self.calls += 1
        return UDLService(
            config,
            registry=self.registry,
            clock=self.clock,
            http=self.http,
            lock=InstanceLock(self.tmp_path / f"lock-{self.calls}"),
            progress_interval=0,
        )

    async def seed(self) -> None:
        services = WorkspaceServices(
            self.settings,
            registry=self.registry,
            clock=self.clock,
            make_service=self.make_service,
        )
        await services.hub.connect()
        for name in ("default", "a", "b"):
            await services.hub.upsert_record(Workspace(name=name))
        await services.hub.close()

    @asynccontextmanager
    async def client(self) -> AsyncGenerator[httpx.AsyncClient]:
        made = create_app(self.settings, make_service=self.make_service)
        self.app = made
        transport = httpx.ASGITransport(app=made)
        async with (
            made.router.lifespan_context(made),
            httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
        ):
            client.headers["X-API-Key"] = "s3cret"
            yield client

    async def accounts(self, workspace: str) -> list[Account]:
        service = await self.app.state.workspace_services.get(workspace)
        return await service.db.list_records(Account, RecordQuery())

    async def set_status(self, workspace: str, status: WorkspaceStatus) -> None:
        services = self.app.state.workspace_services
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": workspace}, limit=1)
        )
        await services.hub.upsert_record(found[0].model_copy(update={"status": status}))

    async def suspend(self, workspace: str) -> None:
        await self.set_status(workspace, WorkspaceStatus.SUSPENDED)


def path_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.path}?{parts.query}"


@pytest.fixture
async def hub(tmp_path: Path) -> Hub:
    found = Hub(tmp_path, public_url="https://udl.example/")
    await found.seed()
    return found


async def test_a_hub_connects_accounts_in_their_own_workspaces_through_the_callback(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        a = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "a"},
        )
        b = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "b"},
        )
        assert a.status_code == 201, a.text
        assert b.status_code == 201, b.text
        a_back = hub.fakes.server.approve(a.json()["authorization_url"])
        b_back = hub.fakes.server.approve(b.json()["authorization_url"])
        assert a_back.startswith("https://udl.example/accounts/callback?")
        assert b_back.startswith("https://udl.example/accounts/callback?")
        page = await client.get(path_of(a_back))

        assert page.status_code == 200, page.text
        assert "fake:work is connected" in page.text
        assert (await hub.accounts("a"))[0].status is AccountStatus.CONNECTED
        assert (await hub.accounts("b"))[0].status is AccountStatus.PENDING

        page = await client.get(path_of(b_back))
        assert page.status_code == 200, page.text
        assert (await hub.accounts("a"))[0].status is AccountStatus.CONNECTED
        assert (await hub.accounts("b"))[0].status is AccountStatus.CONNECTED


async def test_a_hub_connect_in_a_second_workspace_returns_to_that_workspace_page(
    hub: Hub,
) -> None:
    async with hub.client() as client:
        started = await client.post(
            "/accounts",
            json={
                "integration": "fake",
                "name": "work",
                "return_to": "/ui/w/b/accounts",
            },
            headers={"X-UDL-Workspace": "b"},
        )
        assert started.status_code == 201, started.text
        back = path_of(hub.fakes.server.approve(started.json()["authorization_url"]))
        answered = await client.get(back, follow_redirects=False)
        assert answered.status_code == 303, answered.text
        assert answered.headers["location"] == "/ui/w/b/accounts"
        page = await client.get(answered.headers["location"])
        assert page.status_code == 200, page.text
        assert (await hub.accounts("b"))[0].status is AccountStatus.CONNECTED
        assert await hub.accounts("a") == []


async def test_a_hub_callback_url_comes_from_hub_public_url(tmp_path: Path) -> None:
    found = Hub(tmp_path, hub_public_url="https://hub.example.com/")
    await found.seed()
    async with found.client():
        assert found.app.state.service.accounts.callback_url == (
            "https://hub.example.com/accounts/callback"
        )
        service = await found.app.state.workspace_services.get("a")
        assert service.accounts.callback_url == "https://hub.example.com/accounts/callback"


async def test_a_hub_callback_refuses_unknown_used_and_expired_states(hub: Hub) -> None:
    async with hub.client() as client:
        unknown = await client.get("/accounts/callback?state=forged&code=x")
        assert unknown.status_code == 403

        answer = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "a"},
        )
        back = path_of(hub.fakes.server.approve(answer.json()["authorization_url"]))
        first = await client.get(back)
        used = await client.get(back)
        assert first.status_code == 200, first.text
        assert used.status_code == 403

        answer = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "b"},
        )
        back = path_of(hub.fakes.server.approve(answer.json()["authorization_url"]))
        await hub.clock.advance(timedelta(minutes=10))
        expired = await client.get(back)

        assert expired.status_code == 403
        assert "within 10 minutes" in expired.text
        assert (await hub.accounts("b"))[0].status is AccountStatus.ERROR


async def test_a_hub_callback_refuses_a_suspended_workspace(hub: Hub) -> None:
    async with hub.client() as client:
        answer = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "a"},
        )
        back = path_of(hub.fakes.server.approve(answer.json()["authorization_url"]))
        await hub.suspend("a")
        page = await client.get(back)
        await hub.set_status("a", WorkspaceStatus.ACTIVE)
        retried = await client.get(back)
        account = await (await hub.app.state.workspace_services.get("a")).accounts.get("fake:work")

    assert page.status_code == 403
    assert "suspended" in page.text
    assert retried.status_code == 200, retried.text
    assert "fake:work is connected" in retried.text
    assert account.status is AccountStatus.CONNECTED


async def test_closing_a_workspace_forgets_its_pending_authorizations(hub: Hub) -> None:
    async with hub.client() as client:
        answer = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "a"},
        )
        back = path_of(hub.fakes.server.approve(answer.json()["authorization_url"]))
        state = back.split("state=")[1].split("&")[0]
        services = hub.app.state.workspace_services
        assert services.workspace_for_state(state) == "a"
        await services.close("a")
        assert services.workspace_for_state(state) is None
        page = await client.get(back)

    assert page.status_code == 403
    assert "a" not in hub.app.state.workspace_services._services


async def test_a_hub_callback_ignores_a_workspace_in_the_query_or_header(hub: Hub) -> None:
    async with hub.client() as client:
        answer = await client.post(
            "/accounts",
            json={"integration": "fake", "name": "work"},
            headers={"X-UDL-Workspace": "a"},
        )
        back = path_of(hub.fakes.server.approve(answer.json()["authorization_url"]))
        page = await client.get(
            back + "&workspace=b",
            headers={"X-UDL-Workspace": "b"},
        )
        assert page.status_code == 200, page.text
        assert (await hub.accounts("a"))[0].status is AccountStatus.CONNECTED
        assert await hub.accounts("b") == []


async def test_a_cli_command_on_the_hub_keeps_its_own_listener(hub: Hub) -> None:
    services = WorkspaceServices(
        hub.settings,
        registry=hub.registry,
        clock=hub.clock,
        make_service=hub.make_service,
    )
    async with services:
        service = await services.get("a")
        assert service.accounts.callback_url is None


async def test_an_app_begun_in_a_second_workspace_is_stored_there(tmp_path: Path) -> None:
    """(62.1: GitHub's callback names no workspace; the state remembers the one that began it.)"""
    fake = FakeGitHub()
    hub = Hub(tmp_path, public_url="https://udl.example/")
    hub.registry.register(INTEGRATIONS, GitHubIntegration)
    hub.http = fake.http()
    fake.now = hub.clock.now
    await hub.seed()
    async with hub.client() as client:
        begun = await client.post(
            "/accounts",
            json={
                "integration": "github",
                "name": "work",
                "method": "app",
                "options": {"api_url": BASE, "app_name": "udl-test"},
            },
            headers={"X-UDL-Workspace": "b"},
        )
        assert begun.status_code == 201, begun.text
        begun_body: dict[str, str] = begun.json()
        query: dict[str, list[str]] = parse_qs(urlsplit(begun_body["authorization_url"]).query)
        state = query["state"][0]
        fake.manifest("code-1", begun.json()["manifest"])
        page = await client.get(
            f"/accounts/callback?code=code-1&state={state}&workspace=a",
            headers={"X-UDL-Workspace": "a"},
        )
        assert page.status_code == 200, page.text
        assert [one.status for one in await hub.accounts("b")] == [AccountStatus.CONNECTED]
        assert await hub.accounts("a") == []
        assert await hub.accounts("default") == []

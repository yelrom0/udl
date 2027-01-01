"""
-------------------
- test_proxy.py -
-------------------

Behind a reverse proxy (39.2): forwarded headers are believed only from trusted_proxies (none
by default, loopback included); the client address and scheme come from the right-most
untrusted X-Forwarded-For entry; the Host check follows public_url (also on a 0.0.0.0 bind);
/healthz and /readyz answer any Host without a key; the two public URLs agree; and serve refuses
a public URL with no api_key.
"""

# System Imports
import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
import httpx
import pytest
from fastapi import Request
from pydantic import SecretStr, ValidationError
from starlette.types import Message

# Local Imports
from support.api import BASE_URL
from support.engine import registry
from support.granian import FakeGranian
from support.interfaces import Harness
from support.ports import free_port
from udl.config import APISettings, Settings, WebSettings, normalise_public_url
from udl.errors import ConfigError, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.init import init_hub
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace
from udl.interfaces.api import app as app_module
from udl.interfaces.api import serve
from udl.interfaces.api.app import create_app
from udl.interfaces.proxy import ForwardedHeaders, client_from_forwarded, parse_networks
from udl.interfaces.web.sessions import check_write_origin
from udl.people.records import User, UserStatus
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES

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


def hub(*, public_url: str | None = None, trusted: list[str] | None = None) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "public_url": public_url,
            "trusted_proxies": trusted or [],
        }
    )


@asynccontextmanager
async def client_for(
    settings: Settings, *, tmp_path: Path, peer: str = "127.0.0.1", whoami: bool = False
) -> AsyncGenerator[httpx.AsyncClient]:
    hub_settings = settings.hub
    if hub_settings.enabled and any(
        connection.url == "memory://" for connection in hub_settings.db
    ):
        data = hub_settings.model_dump()
        data["db"] = [
            {
                "name": "hub",
                "plugin": "sqlite",
                "url": f"sqlite:///{tmp_path / 'hub.db'}",
                "primary": True,
            }
        ]
        data["workspace_db"] = f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}"
        hub_settings = HubSettings.model_validate(data)
        plugins = registry()
        plugins.register(DATABASES, SQLitePlugin)
        await init_hub(Settings(hub=hub_settings), plugins)
        async with hub_manager(hub_settings, plugins) as hub:
            await hub.upsert_record(Workspace(name="a"))
        settings = settings.model_copy(update={"hub": hub_settings})
    api = settings.api
    if hub_settings.enabled and api.api_key is None:
        api = api.model_copy(update={"api_key": SecretStr("s3cret")})
    harness = Harness(tmp_path, api=api, hub=hub_settings, web=settings.web)
    harness.registry.register(DATABASES, SQLitePlugin)
    app = create_app(harness.settings, make_service=harness.service)
    if whoami:

        @app.get("/_whoami")
        async def whoami_route(request: Request) -> dict[str, str | None]:
            return {
                "client": request.client.host if request.client else None,
                "scheme": request.url.scheme,
                "host": request.headers.get("host"),
            }

    transport = httpx.ASGITransport(app, client=(peer, 1234))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        if api.api_key is not None:
            client.headers["X-API-Key"] = api.api_key.get_secret_value()
        yield client


async def whoami(
    client: httpx.AsyncClient, *, headers: dict[str, str] | None = None
) -> dict[str, str | None]:
    response = await client.get("/_whoami", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_forwarded_headers_are_ignored_by_default_even_from_loopback(
    tmp_path: Path,
) -> None:
    settings = Settings(hub=hub())
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(
            client,
            headers={"X-Forwarded-For": "203.0.113.5", "X-Forwarded-Proto": "https"},
        )

    assert found["client"] == "127.0.0.1"
    assert found["scheme"] == "http"


async def test_forwarded_headers_from_a_trusted_proxy_are_believed(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["127.0.0.0/8"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(
            client,
            headers={"X-Forwarded-For": "203.0.113.5", "X-Forwarded-Proto": "https"},
        )

    assert found["client"] == "203.0.113.5"
    assert found["scheme"] == "https"


async def test_a_spoofed_left_most_entry_is_never_believed(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["127.0.0.1/32", "10.0.0.0/8"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(
            client,
            headers={"X-Forwarded-For": "198.51.100.9, 203.0.113.5, 10.0.0.2"},
        )

    assert found["client"] == "203.0.113.5"


async def test_two_trusted_hops_are_walked(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["127.0.0.1/32", "10.0.0.0/8"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(
            client,
            headers={"X-Forwarded-For": "203.0.113.5, 10.0.0.2, 10.0.0.3"},
        )

    assert found["client"] == "203.0.113.5"


async def test_a_malformed_entry_ends_the_walk_at_the_last_good_address(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["127.0.0.1/32", "10.0.0.0/8"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(
            client,
            headers={"X-Forwarded-For": "203.0.113.5, not-an-ip, 10.0.0.2"},
        )

    assert found["client"] == "10.0.0.2"


async def test_an_ipv6_client_and_proxy_are_walked(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["::1/128", "2001:db8::/32"]))
    async with client_for(settings, tmp_path=tmp_path, peer="::1", whoami=True) as client:
        found = await whoami(
            client,
            headers={
                "X-Forwarded-For": "2001:db9::1, 2001:db8::2",
                "X-Forwarded-Proto": "https",
            },
        )

    assert found["client"] == "2001:db9::1"
    assert found["scheme"] == "https"


async def test_an_untrusted_proxy_is_ignored(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["10.0.0.0/8"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(client, headers={"X-Forwarded-For": "203.0.113.5"})

    assert found["client"] == "127.0.0.1"


async def test_the_host_check_follows_public_url_on_a_0000_bind(tmp_path: Path) -> None:
    settings = Settings(
        hub=hub(public_url="https://hub.example.com"),
        api=APISettings(host="0.0.0.0"),  # noqa: S104
    )
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        ours = await client.get("/sites", headers={"Host": "hub.example.com"})
        local = await client.get("/sites", headers={"Host": "localhost:8765"})
        evil = await client.get("/sites", headers={"Host": "evil.example"})
        mcp = await client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Host": "evil.example"}
        )
        ui = await client.get("/ui/", headers={"Host": "evil.example"})
        spoofed = await client.get(
            "/sites",
            headers={"Host": "evil.example", "X-Forwarded-Host": "hub.example.com"},
        )

    assert ours.status_code == 200
    assert local.status_code == 200
    for refused in (evil, mcp, ui, spoofed):
        assert refused.status_code == 421


async def test_health_checks_answer_any_host_without_a_key(tmp_path: Path) -> None:
    settings = Settings(
        hub=hub(public_url="https://hub.example.com"),
        api=APISettings(host="0.0.0.0", api_key=SecretStr("s3cret")),  # noqa: S104
    )
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        health = await client.get("/healthz", headers={"Host": "192.0.2.10"})
        ready = await client.get("/readyz", headers={"Host": "192.0.2.10"})

    assert health.status_code == 200
    assert ready.status_code == 200
    assert health.json() == {"status": "ok"}
    assert ready.json() == {"status": "ok"}


def test_the_two_public_urls_must_agree() -> None:
    same = Settings.model_validate(
        {
            "hub": {"enabled": True, "public_url": "https://hub.example.com"},
            "web": {"public_url": "https://hub.example.com"},
        }
    )
    assert same.public_url is not None
    with pytest.raises(ValidationError, match="public_url") as error:
        Settings.model_validate(
            {
                "hub": {"enabled": True, "public_url": "https://hub.example.com"},
                "web": {"public_url": "https://other.example.com"},
            }
        )
    assert "hub.example.com" in str(error.value)
    assert "other.example.com" in str(error.value)
    standalone = Settings.model_validate({"web": {"public_url": "https://other.example.com"}})
    assert standalone.public_url == "https://other.example.com"


def test_a_hub_public_url_is_used_for_oauth_callbacks(tmp_path: Path) -> None:
    settings = Settings(hub=hub(public_url="https://hub.example.com"))
    harness = Harness(tmp_path, api=settings.api, hub=settings.hub)
    app = create_app(harness.settings, make_service=harness.service)
    assert app.state.service.accounts.callback_url == "https://hub.example.com/accounts/callback"


def initialized_hub(tmp_path: Path, *, public_url: str | None = None) -> HubSettings:
    found = HubSettings.model_validate(
        {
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
            "public_url": public_url,
        }
    )
    plugins = registry()
    plugins.register(DATABASES, SQLitePlugin)
    asyncio.run(init_hub(Settings(hub=found), plugins))
    return found


def test_serve_refuses_a_public_url_with_no_api_key(tmp_path: Path) -> None:
    settings = Settings(hub=initialized_hub(tmp_path, public_url="https://hub.example.com"))
    with pytest.raises(ConfigError, match=r"api\.api_key"):
        serve.serve(settings)


def test_serve_refuses_a_standalone_public_url_with_no_api_key() -> None:
    settings = Settings.model_validate({"web": {"public_url": "https://hub.example.com"}})
    with pytest.raises(ConfigError, match=r"api\.api_key"):
        serve.serve(settings)


def test_serve_allows_a_public_url_with_a_key_or_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve, "Granian", FakeGranian)
    serve.serve(
        Settings(
            hub=initialized_hub(tmp_path / "a", public_url="https://hub.example.com"),
            api=APISettings(api_key=SecretStr("s3cret")),
        )
    )
    serve.serve(Settings(hub=initialized_hub(tmp_path / "b", public_url="http://127.0.0.1:8765")))


@pytest.mark.parametrize("bind", ["127.0.0.1", "0.0.0.0"])  # noqa: S104
async def test_mcp_answers_the_public_host_and_origin_but_refuses_a_foreign_origin(
    tmp_path: Path, bind: str
) -> None:
    settings = Settings(
        hub=hub(public_url="https://hub.example.com"),
        api=APISettings(host=bind),
    )
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        host = {"Host": "hub.example.com"}
        no_origin = await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **host})
        public_origin = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, **host, "Origin": "https://hub.example.com"},
        )
        foreign = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={**MCP_HEADERS, **host, "Origin": "https://evil.example"},
        )

    assert no_origin.status_code == 200, no_origin.text
    assert public_origin.status_code == 200, public_origin.text
    assert foreign.status_code == 403


async def server_info(settings: Settings, tmp_path: Path, path: str) -> dict[str, object]:
    """What the MCP server says about itself to a client that connects."""
    host = {"Host": "hub.example.com"} if settings.public_url else {}
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        answer = await client.post(path, json=INITIALIZE, headers={**MCP_HEADERS, **host})
    assert answer.status_code == 200, answer.text
    data = next(line for line in answer.text.splitlines() if line.startswith("data: "))
    return json.loads(data.removeprefix("data: "))["result"]["serverInfo"]


@pytest.mark.parametrize("path", ["/mcp", "/w/a/mcp"])
async def test_mcp_names_udls_own_icon_at_the_public_url(tmp_path: Path, path: str) -> None:
    settings = Settings(hub=hub(public_url="https://hub.example.com"))

    info = await server_info(settings, tmp_path, path)

    assert info["websiteUrl"] == "https://hub.example.com"
    assert info["icons"] == [
        {
            "src": "https://hub.example.com/ui/favicon.svg",
            "mimeType": "image/svg+xml",
            "sizes": ["any"],
        },
        {
            "src": "https://hub.example.com/ui/favicon-32.png",
            "mimeType": "image/png",
            "sizes": ["32x32"],
        },
    ]


@pytest.mark.parametrize(
    "settings",
    [
        pytest.param(Settings(hub=hub()), id="no public url"),
        pytest.param(
            Settings(hub=hub(public_url="https://hub.example.com"), web=WebSettings(enabled=False)),
            id="no web UI to serve it",
        ),
    ],
)
async def test_mcp_names_no_icon_that_it_cannot_serve(tmp_path: Path, settings: Settings) -> None:
    info = await server_info(settings, tmp_path, "/mcp")

    assert "icons" not in info
    assert "websiteUrl" not in info


@pytest.mark.parametrize("path", ["/mcp", "/w/a/mcp"])
@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Host": "hub.example.com"}, 200),
        ({"Host": "hub.example.com", "Origin": "https://hub.example.com"}, 200),
        ({"Host": "hub.example.com", "Origin": "https://evil.example"}, 403),
        ({"Host": "evil.example", "Origin": "https://hub.example.com"}, 421),
    ],
)
async def test_both_mcp_paths_answer_the_public_host_and_origin_only(
    tmp_path: Path, path: str, headers: dict[str, str], expected: int
) -> None:
    settings = Settings(hub=hub(public_url="https://hub.example.com"))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        answer = await client.post(path, json=INITIALIZE, headers={**MCP_HEADERS, **headers})

    assert answer.status_code == expected, answer.text


@pytest.mark.parametrize("entry", ["0.0.0.0/0", "::/0"])
def test_trusted_proxies_refuses_a_network_that_trusts_everyone(entry: str) -> None:
    with pytest.raises(ValidationError, match="trusted_proxies"):
        hub(trusted=[entry])


async def test_ipv4_mapped_ipv6_peer_and_entries_are_matched_as_ipv4(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["172.18.0.0/16"]))
    async with client_for(
        settings, tmp_path=tmp_path, peer="::ffff:172.18.0.2", whoami=True
    ) as client:
        found = await whoami(
            client,
            headers={"X-Forwarded-For": "203.0.113.5, ::ffff:172.18.0.3"},
        )

    assert found["client"] == "203.0.113.5"
    assert (
        client_from_forwarded(
            "::ffff:172.18.0.2",
            "::ffff:203.0.113.9, ::ffff:172.18.0.3",
            parse_networks(["172.18.0.0/16"]),
        )
        == "203.0.113.9"
    )


async def test_readyz_is_unavailable_when_the_primary_database_is_not_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    harness = Harness(tmp_path)
    app = create_app(harness.settings, make_service=harness.service)
    database = harness.db.database(harness.db.primary)

    async def unhealthy() -> bool:
        return False

    monkeypatch.setattr(database, "health", unhealthy)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=BASE_URL) as client,
    ):
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "The primary database failed its readiness check" in caplog.text


async def test_readyz_is_unavailable_when_the_health_check_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    app = create_app(harness.settings, make_service=harness.service)
    database = harness.db.database(harness.db.primary)

    async def broken() -> bool:
        raise RuntimeError("down")

    monkeypatch.setattr(database, "health", broken)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=BASE_URL) as client,
    ):
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


async def test_readyz_is_unavailable_when_the_health_check_takes_over_two_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert app_module.READY_TIMEOUT == 2.0
    monkeypatch.setattr(app_module, "READY_TIMEOUT", 0.05)
    harness = Harness(tmp_path)
    app = create_app(harness.settings, make_service=harness.service)
    database = harness.db.database(harness.db.primary)
    never = asyncio.Event()

    async def slow() -> bool:
        await never.wait()
        return True

    monkeypatch.setattr(database, "health", slow)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=BASE_URL) as client,
    ):
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


async def test_readyz_checks_the_hubs_database_and_shows_no_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    settings = Settings(
        hub=HubSettings.model_validate(
            {
                "enabled": True,
                "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            }
        )
    )
    harness = Harness(tmp_path, hub=settings.hub)
    app = create_app(harness.settings, make_service=harness.service)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=BASE_URL) as client,
    ):
        assert (await client.get("/readyz")).status_code == 200
        hub_db = app.state.workspace_services.hub

        async def broken() -> bool:
            raise RuntimeError("postgresql://udl:s3cret@db/udl is down")

        monkeypatch.setattr(hub_db.database(hub_db.primary), "health", broken)
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "s3cret" not in response.text
    assert "s3cret" not in caplog.text
    assert "The hub database failed its readiness check" in caplog.text


async def test_healthz_never_touches_the_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    app = create_app(harness.settings, make_service=harness.service)
    database = harness.db.database(harness.db.primary)

    async def broken() -> bool:
        raise RuntimeError("down")

    monkeypatch.setattr(database, "health", broken)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=BASE_URL) as client,
    ):
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_a_standalone_udl_on_0000_answers_any_host(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {"api": {"host": "0.0.0.0"}, "web": {"public_url": "https://hub.example.com"}}  # noqa: S104
    )
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        response = await client.get("/sites", headers={"Host": "evil.example"})
        mcp = await client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Host": "evil.example"}
        )

    assert response.status_code == 200
    assert mcp.status_code == 200, mcp.text


async def test_a_standalone_udl_on_loopback_accepts_public_host_and_refuses_others(
    tmp_path: Path,
) -> None:
    settings = Settings.model_validate(
        {"api": {"host": "127.0.0.1"}, "web": {"public_url": "https://hub.example.com"}}
    )
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        ours = await client.get("/sites", headers={"Host": "hub.example.com"})
        evil = await client.get("/sites", headers={"Host": "evil.example"})

    assert ours.status_code == 200
    assert evil.status_code == 421


def test_public_url_normalisation() -> None:
    assert normalise_public_url("HTTPS://HUB.Example.COM:443/path/") == (
        "https://hub.example.com/path"
    )
    assert normalise_public_url("http://Hub.Example.com:80/") == "http://hub.example.com"
    assert normalise_public_url("https://hub.example.com:8443/") == ("https://hub.example.com:8443")


def test_the_two_public_urls_agree_when_spelled_differently() -> None:
    settings = Settings.model_validate(
        {
            "hub": {"enabled": True, "public_url": "https://HUB.example.com:443/"},
            "web": {"public_url": "https://hub.example.com/"},
        }
    )
    assert settings.public_url == "https://hub.example.com"


async def test_mcp_origin_matches_a_normalised_public_url(tmp_path: Path) -> None:
    settings = Settings.model_validate(
        {
            "api": {"host": "127.0.0.1"},
            "web": {"public_url": "https://HUB.example.com:443/"},
        }
    )
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1") as client:
        response = await client.post(
            "/mcp",
            json=INITIALIZE,
            headers={
                **MCP_HEADERS,
                "Host": "hub.example.com",
                "Origin": "https://hub.example.com",
            },
        )

    assert response.status_code == 200, response.text


def test_write_origin_uses_the_normalised_public_url() -> None:
    settings = Settings.model_validate({"web": {"public_url": "https://HUB.example.com:443/"}})
    check_write_origin(
        settings,
        "POST",
        {"host": "hub.example.com", "origin": "https://hub.example.com"},
    )
    check_write_origin(
        settings,
        "POST",
        {"host": "HUB.example.com:443", "origin": "https://HUB.example.com:443"},
    )
    with pytest.raises(NotAllowed):
        check_write_origin(
            settings,
            "POST",
            {"host": "hub.example.com", "origin": "https://evil.example"},
        )


@pytest.mark.parametrize(
    "origin", ["null", "", "evil", "file://", "http://", "https://evil.example"]
)
@pytest.mark.parametrize("required", [False, True])
def test_write_origin_refuses_anything_that_is_not_an_http_origin(
    origin: str, required: bool
) -> None:
    settings = Settings.model_validate({"web": {"public_url": "https://hub.example.com"}})
    with pytest.raises(NotAllowed):
        check_write_origin(
            settings,
            "POST",
            {"host": "hub.example.com", "origin": origin},
            required=required,
        )


@pytest.mark.parametrize(
    ("host", "origin"),
    [
        ("hub.example.com", "https://HUB.example.com"),
        ("hub.example.com", "https://hub.example.com:443"),
        ("HUB.example.com:443", "https://hub.example.com"),
    ],
)
@pytest.mark.parametrize("required", [False, True])
def test_write_origin_allows_the_same_host_in_upper_case_or_default_port(
    host: str, origin: str, required: bool
) -> None:
    settings = Settings.model_validate({"web": {"public_url": "https://hub.example.com"}})
    check_write_origin(
        settings,
        "POST",
        {"host": host, "origin": origin},
        required=required,
    )


@pytest.mark.parametrize("url", ["null", "", "evil", "file://", "http://", "ftp://hub.example.com"])
def test_public_url_must_be_http_or_https_with_a_host(url: str) -> None:
    with pytest.raises(ValidationError, match="public_url"):
        Settings.model_validate({"web": {"public_url": url}})


async def test_forwarded_proto_without_forwarded_for(tmp_path: Path) -> None:
    settings = Settings(hub=hub(trusted=["127.0.0.1/32"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(client, headers={"X-Forwarded-Proto": "https"})

    assert found["client"] == "127.0.0.1"
    assert found["scheme"] == "https"


@pytest.mark.parametrize(
    ("proto", "expected"), [("ftp", "http"), ("http, https", "https"), ("https, http", "http")]
)
async def test_forwarded_proto_uses_the_rightmost_known_value(
    tmp_path: Path, proto: str, expected: str
) -> None:
    settings = Settings(hub=hub(trusted=["127.0.0.1/32"]))
    async with client_for(settings, tmp_path=tmp_path, peer="127.0.0.1", whoami=True) as client:
        found = await whoami(client, headers={"X-Forwarded-Proto": proto})

    assert found["scheme"] == expected


@pytest.mark.parametrize(
    ("proto", "expected"),
    [("https", "wss"), ("wss", "wss"), ("http", "ws"), ("ws", "ws"), ("ftp", "ws")],
)
async def test_forwarded_proto_maps_websocket_schemes(proto: str, expected: str) -> None:
    seen: dict[str, Any] = {}

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.update(scope)

    async def receive() -> Message:
        return {"type": "websocket.connect"}

    async def send(message: Message) -> None:
        pass

    middleware = ForwardedHeaders(app, trusted_proxies=["127.0.0.1/32"])
    await middleware(
        {
            "type": "websocket",
            "client": ("127.0.0.1", 1234),
            "scheme": "ws",
            "headers": [(b"x-forwarded-proto", proto.encode())],
        },
        receive,
        send,
    )

    assert seen["scheme"] == expected


async def test_forwarded_headers_without_a_client_are_left_alone() -> None:
    seen: dict[str, Any] = {}

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.update(scope)

    async def receive() -> Message:
        return {"type": "http.request"}

    async def send(message: Message) -> None:
        pass

    middleware = ForwardedHeaders(app, trusted_proxies=["127.0.0.1/32"])
    await middleware(
        {
            "type": "http",
            "scheme": "http",
            "headers": [
                (b"x-forwarded-for", b"203.0.113.5"),
                (b"x-forwarded-proto", b"https"),
            ],
        },
        receive,
        send,
    )

    assert seen["scheme"] == "http"
    assert "client" not in seen


def test_real_granian_does_not_believe_forwarded_headers_without_trusted_proxies(
    tmp_path: Path,
) -> None:
    port = free_port()
    script = tmp_path / "granian_probe.py"
    script.write_text(
        textwrap.dedent(
            f"""
            from fastapi import Request
            from granian import Granian
            from granian.constants import Interfaces
            from udl.config import (
                APISettings,
                AutomationsSettings,
                DBConnectionConfig,
                DBSettings,
                SecretsSettings,
                Settings,
            )
            from udl.interfaces.api.app import create_app

            settings = Settings(
                api=APISettings(host="127.0.0.1", port={port}),
                db=DBSettings(
                    connections=[
                        DBConnectionConfig(
                            name="local", plugin="memory", url="memory://", primary=True
                        )
                    ]
                ),
                automations=AutomationsSettings(enabled=False),
                secrets=SecretsSettings(store="memory"),
            )
            app = create_app(settings)

            @app.get("/_whoami")
            async def whoami(request: Request) -> dict[str, str]:
                return {{
                    "client": request.client.host if request.client else "",
                    "scheme": request.url.scheme,
                }}

            if __name__ == "__main__":
                Granian(
                    "granian_probe:app",
                    address="127.0.0.1",
                    port={port},
                    interface=Interfaces.ASGI,
                    workers=1,
                ).serve()
            """
        )
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tmp_path), env["PYTHONPATH"]] if env.get("PYTHONPATH") else [str(tmp_path)]
    )
    process = subprocess.Popen(  # noqa: S603 - the interpreter running the tests
        [sys.executable, str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                httpx.get(f"{url}/healthz", timeout=1).raise_for_status()
                break
            except httpx.HTTPError:
                if process.poll() is not None or time.monotonic() > deadline:
                    output = process.stdout.read().decode() if process.stdout else ""
                    pytest.fail(f"Granian did not start:\n{output}")
                time.sleep(0.1)
        response = httpx.get(
            f"{url}/_whoami",
            headers={"X-Forwarded-For": "203.0.113.5", "X-Forwarded-Proto": "https"},
            timeout=5,
        )
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
        if process.stdout is not None:
            process.stdout.close()

    assert response.status_code == 200, response.text
    assert response.json() == {"client": "127.0.0.1", "scheme": "http"}


def _seed_hub_user(
    tmp_path: Path, settings: Settings, handle: str, *, admin: bool, active: bool
) -> None:
    found = registry()
    found.register(DATABASES, SQLitePlugin)

    async def seed() -> None:
        async with hub_manager(settings.hub, found) as hub:
            await hub.upsert_record(
                User(
                    handle=handle,
                    display_name=handle.title(),
                    email=f"{handle}@example.com",
                    status=UserStatus.ACTIVE if active else UserStatus.DISABLED,
                    hub_admin=admin,
                )
            )

    asyncio.run(seed())


def test_serve_allows_a_public_hub_with_an_active_hub_admin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(serve, "Granian", FakeGranian)
    settings = Settings(hub=initialized_hub(tmp_path, public_url="https://hub.example.com"))
    _seed_hub_user(tmp_path, settings, "admin", admin=True, active=True)
    serve.serve(settings)


def test_serve_refuses_a_public_hub_with_only_a_disabled_admin(
    tmp_path: Path,
) -> None:
    settings = Settings(hub=initialized_hub(tmp_path, public_url="https://hub.example.com"))
    _seed_hub_user(tmp_path, settings, "admin", admin=True, active=False)
    with pytest.raises(ConfigError, match=r"api\.api_key"):
        serve.serve(settings)


def test_serve_does_not_warn_that_a_hub_lets_anyone_download(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(serve, "Granian", FakeGranian)
    settings = Settings(
        hub=initialized_hub(tmp_path, public_url="http://127.0.0.1:8765"),
        api=APISettings(host="0.0.0.0"),  # noqa: S104
    )
    serve.serve(settings)
    assert "anyone who can reach it can download with it" not in caplog.text

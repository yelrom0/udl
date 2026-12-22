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
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
import httpx
import pytest
from fastapi import Request
from pydantic import SecretStr, ValidationError

# Local Imports
from support.api import BASE_URL
from support.interfaces import Harness
from udl.config import APISettings, Settings
from udl.errors import ConfigError
from udl.hub.config import HubSettings
from udl.interfaces.api import serve
from udl.interfaces.api.app import create_app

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
            "public_url": public_url,
            "trusted_proxies": trusted or [],
        }
    )


@asynccontextmanager
async def client_for(
    settings: Settings, *, tmp_path: Path, peer: str = "127.0.0.1", whoami: bool = False
) -> AsyncGenerator[httpx.AsyncClient]:
    harness = Harness(tmp_path, api=settings.api, hub=settings.hub, web=settings.web)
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


class FakeGranian:
    def __init__(self, target: str, **options: Any) -> None:
        self.options = options

    def serve(self, *, target_loader: Any, wrap_loader: bool = True) -> None:
        pass


def test_serve_refuses_a_public_url_with_no_api_key() -> None:
    settings = Settings(hub=hub(public_url="https://hub.example.com"))
    with pytest.raises(ConfigError, match=r"api\.api_key"):
        serve.serve(settings)


def test_serve_allows_a_public_url_with_a_key_or_loopback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(serve, "Granian", FakeGranian)
    serve.serve(
        Settings(
            hub=hub(public_url="https://hub.example.com"),
            api=APISettings(api_key=SecretStr("s3cret")),
        )
    )
    serve.serve(Settings(hub=hub(public_url="http://127.0.0.1:8765")))

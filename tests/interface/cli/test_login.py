"""`udl login` in the browser (32.9-pages): the device flow against a real hub, on a FakeClock."""

# System Imports
import asyncio
import re
import threading
import time
import webbrowser
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Final

# Package Imports
import httpx
import pytest
import uvicorn
from pydantic import SecretStr
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

# Local Imports
from support.cli import CLI
from support.clock import FakeClock
from support.e2e import free_port
from support.engine import registry
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.remote import find_hub, token_ref
from udl.interfaces.web.sessions import CSRF_HEADER, SESSION_COOKIE
from udl.people.records import Membership, Role, User, UserStatus
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.databases.sqlite import SQLitePlugin

KEY: Final = "s3cret"


@contextmanager
def hub_served(
    tmp_path: Path, *, oauth_enabled: bool = True
) -> Generator[tuple[str, str, FakeClock, str]]:
    """A real hub with OAuth enabled, one user and a session cookie, and one personal token."""
    clock = FakeClock()
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    settings = HubSettings.model_validate(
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
            "public_url": url,
            "oauth": {"enabled": oauth_enabled, "registration": "open"},
        }
    )
    hub = Harness(
        tmp_path / "hub",
        clock=clock,
        hub=settings,
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True),
        databases=(SQLitePlugin,),
    )
    plugin_registry = registry(databases=(SQLitePlugin,))

    async def seed() -> tuple[str, str]:
        manager = hub_manager(settings, plugin_registry, clock=clock)
        await manager.connect()
        try:
            await manager.upsert_record(Workspace(name="default"))
            user = await manager.upsert_record(
                User(
                    handle="alice",
                    display_name="Alice",
                    email="alice@example.com",
                    status=UserStatus.ACTIVE,
                    hub_admin=True,
                )
            )
            await manager.upsert_record(
                Membership(user="alice", workspace="default", role=Role.OWNER)
            )
            sessions = PersonSessions(manager, clock=clock)
            cookie = await sessions.sign_in(user)
            issued = await AccessTokens(manager, clock=clock).issue(
                "alice", "script", scopes=["read", "write"], workspaces=["default"]
            )
            return cookie, issued.token
        finally:
            await manager.close()

    cookie, token = asyncio.run(seed())
    app = create_app(hub.settings, make_service=hub.service)
    serving = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the test hub did not start")
        time.sleep(0.02)
    try:
        yield url, cookie, clock, token
    finally:
        serving.should_exit = True
        thread.join(timeout=10)


@contextmanager
def fake_hub(handler: Callable[[Request], Response]) -> Generator[str]:
    """A tiny HTTP server answering the device authorization request however the test says."""
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    app = Starlette(routes=[Route("/oauth/device_authorization", handler, methods=["POST"])])
    serving = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the fake hub did not start")
        time.sleep(0.02)
    try:
        yield url
    finally:
        serving.should_exit = True
        thread.join(timeout=10)


def _stored(local: Harness) -> tuple[bool, bool]:
    async def check() -> tuple[bool, bool]:
        async with local.db:
            hub = await find_hub(local.db, "prod")
            token = await local.secrets.get(token_ref("prod"))
            return hub is not None, token is not None

    return asyncio.run(check())


def _schedule_approval(
    url: str,
    cookie: str,
    clock: FakeClock,
    code: str,
    done: list[bool] | None = None,
) -> None:
    async def approve() -> None:
        async with httpx.AsyncClient(base_url=url) as client:
            page = await client.get(
                "/auth/oauth/device",
                params={"user_code": code},
                headers={"Cookie": f"{SESSION_COOKIE}={cookie}"},
            )
            assert page.status_code == 200, page.text
            answer = await client.post(
                "/auth/oauth/device",
                json={
                    "user_code": code,
                    "allow": True,
                    "workspace": "default",
                    "scopes": ["read", "write"],
                },
                headers={
                    "Cookie": f"{SESSION_COOKIE}={cookie}",
                    "Origin": url,
                    CSRF_HEADER: "1",
                },
            )
            assert answer.status_code == 200, answer.text
        await clock.advance(timedelta(seconds=20))
        if done is not None:
            done.append(True)

    asyncio.get_running_loop().create_task(approve())


def _capture_echo(
    seen: list[str], url: str, cookie: str, clock: FakeClock, done: list[bool] | None = None
) -> Callable[..., None]:
    def echo(text: object = "", *args: object, **kwargs: object) -> None:
        line = str(text)
        seen.append(line)
        match = re.search(r"code:\s*([A-Z0-9-]+)", line)
        if match is not None:
            _schedule_approval(url, cookie, clock, match.group(1), done)

    return echo


def test_login_with_the_browser_approves_and_stores_the_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, cookie, clock, _token):
        opened: list[str] = []
        opened_event = threading.Event()
        seen: list[str] = []
        done: list[bool] = []
        monkeypatch.setattr("udl.interfaces.cli.commands.remote.sys.platform", "linux")
        monkeypatch.setenv("DISPLAY", ":99")
        monkeypatch.setattr(
            "udl.interfaces.cli.commands.remote.typer.echo",
            _capture_echo(seen, url, cookie, clock, done),
        )

        def open_browser(address: str) -> bool:
            opened.append(address)
            opened_event.set()
            return True

        monkeypatch.setattr(webbrowser, "open", open_browser)
        result = cli("login", url, "--name", "prod")
        assert result.exit_code == 0, result.output
        assert done == [True]
        assert opened_event.wait(timeout=2)
        assert opened == [f"{url}/ui/device"]
        assert any(f"{url}/ui/device" in line for line in seen)
        assert any(re.search(r"code:\s*[A-Z0-9-]+", line) for line in seen)
        assert _stored(local) == (True, True)


def test_login_opens_the_browser_in_a_thread_when_there_is_a_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, cookie, clock, _token):
        seen: list[str] = []
        called: list[tuple[str, bool]] = []
        opened_event = threading.Event()
        monkeypatch.setattr("udl.interfaces.cli.commands.remote.sys.platform", "linux")
        monkeypatch.setenv("DISPLAY", ":99")
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.setattr(
            "udl.interfaces.cli.commands.remote.typer.echo",
            _capture_echo(seen, url, cookie, clock),
        )

        def open_browser(address: str) -> bool:
            called.append((address, threading.current_thread() is threading.main_thread()))
            opened_event.set()
            return False

        monkeypatch.setattr(webbrowser, "open", open_browser)
        result = cli("login", url, "--name", "prod")
        assert result.exit_code == 0, result.output
        assert opened_event.wait(timeout=2)
        assert called == [(f"{url}/ui/device", False)]
        assert _stored(local) == (True, True)


def test_login_does_not_open_a_browser_without_a_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, cookie, clock, _token):
        seen: list[str] = []
        monkeypatch.setattr("udl.interfaces.cli.commands.remote.sys.platform", "linux")
        monkeypatch.delenv("DISPLAY", raising=False)
        monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
        monkeypatch.setattr(
            "udl.interfaces.cli.commands.remote.typer.echo",
            _capture_echo(seen, url, cookie, clock),
        )

        def open_browser(_address: str) -> bool:
            raise AssertionError("webbrowser.open must not be called without a display")

        monkeypatch.setattr(webbrowser, "open", open_browser)
        result = cli("login", url, "--name", "prod")
        assert result.exit_code == 0, result.output
        assert any(f"{url}/ui/device" in line for line in seen)
        assert any(re.search(r"code:\s*[A-Z0-9-]+", line) for line in seen)
        assert _stored(local) == (True, True)


def test_login_without_a_browser_only_prints_the_address_and_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, cookie, clock, _token):

        def open_no_browser(_address: str) -> bool:
            return False

        monkeypatch.setattr(webbrowser, "open", open_no_browser)
        seen: list[str] = []

        def echo(text: object = "", *args: object, **kwargs: object) -> None:
            line = str(text)
            seen.append(line)
            match = re.search(r"code:\s*([A-Z0-9-]+)", line)
            if match is not None:
                code = match.group(1)

                async def approve_code() -> None:
                    async with httpx.AsyncClient(base_url=url) as client:
                        page = await client.get(
                            "/auth/oauth/device",
                            params={"user_code": code},
                            headers={"Cookie": f"{SESSION_COOKIE}={cookie}"},
                        )
                        assert page.status_code == 200, page.text
                        answer = await client.post(
                            "/auth/oauth/device",
                            json={
                                "user_code": code,
                                "allow": True,
                                "workspace": "default",
                                "scopes": ["read", "write"],
                            },
                            headers={
                                "Cookie": f"{SESSION_COOKIE}={cookie}",
                                "Origin": url,
                                CSRF_HEADER: "1",
                            },
                        )
                        assert answer.status_code == 200, answer.text
                    await clock.advance(timedelta(seconds=20))

                asyncio.get_running_loop().create_task(approve_code())

        monkeypatch.setattr("udl.interfaces.cli.commands.remote.typer.echo", echo)
        result = cli("login", url, "--name", "prod")
        assert result.exit_code == 0, result.output
        assert any(url in line for line in seen)
        assert any(re.search(r"code:\s*[A-Z0-9-]+", line) for line in seen)
        assert _stored(local) == (True, True)


def test_login_token_option_still_reads_a_token_from_stdin(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, _cookie, _clock, token):
        result = cli("login", url, "--name", "prod", "--token", stdin=f"{token}\n")
        assert result.exit_code == 0, result.output
        assert token not in result.output
        assert _stored(local) == (True, True)


def test_ctrl_c_leaves_nothing_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, _cookie, _clock, _token):

        def interrupted(_address: str) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr("udl.interfaces.cli.commands.remote._open_browser", interrupted)
        result = cli("login", url, "--name", "prod")
        assert result.exit_code == 130, result.output
        assert _stored(local) == (False, False)


def test_login_says_when_the_hub_does_not_offer_browser_login(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, oauth_enabled=False) as (url, _cookie, _clock, _token):
        result = cli("login", url, "--name", "prod")
    assert result.exit_code == 1
    assert "does not offer browser sign-in" in result.output
    assert "--token" in result.output
    assert _stored(local) == (False, False)


def test_login_does_not_follow_a_redirect_to_another_host(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)

    def redirect(_request: Request) -> Response:
        return Response(
            status_code=302,
            headers={"Location": "http://evil.example/oauth/device_authorization"},
        )

    with fake_hub(redirect) as url:
        result = cli("login", url, "--name", "prod")
    assert result.exit_code == 1
    assert "redirect" in result.output.lower()
    assert _stored(local) == (False, False)


def test_login_refuses_a_browser_sign_in_address_on_another_host(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)

    def other_host(_request: Request) -> Response:
        return JSONResponse(
            {
                "device_code": "device-code",
                "user_code": "ABCD-EFGH",
                "verification_uri": "https://evil.example/ui/device",
                "expires_in": 600,
                "interval": 5,
            }
        )

    with fake_hub(other_host) as url:
        result = cli("login", url, "--name", "prod")
    assert result.exit_code == 1
    assert "unexpected browser sign-in address" in result.output
    assert "https://evil.example" in result.output
    assert "log in with that address" in result.output.lower()
    assert _stored(local) == (False, False)

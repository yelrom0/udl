"""`udl login` in the browser (32.9-pages): the device flow against a real hub, on a FakeClock."""

# System Imports
import asyncio
import json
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
from support.engine import registry
from support.interfaces import Harness
from support.ports import free_port
from udl.config import APISettings, WebSettings
from udl.errors import UDLError
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.commands.remote import (
    _device_login,  # pyright: ignore[reportPrivateUsage]
    _same_origin,  # pyright: ignore[reportPrivateUsage]
)
from udl.interfaces.remote import RemoteHub, find_hub, token_ref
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
            cookie = await sessions.sign_in(user, signed_in_with="password")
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
def fake_hub(
    handler: Callable[[Request], Response],
    *,
    token: Callable[[Request], Response] | None = None,
) -> Generator[str]:
    """A tiny HTTP server answering the device authorization request however the test says."""
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    routes = [Route("/oauth/device_authorization", handler, methods=["POST"])]
    if token is not None:
        routes.append(Route("/oauth/token", token, methods=["POST"]))
    app = Starlette(routes=routes)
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


class ImmediateClock(FakeClock):
    """A FakeClock that moves on by each sleep at once, so a poll loop runs to its answer."""

    slept: list[timedelta]

    def __init__(self) -> None:
        super().__init__()
        self.slept = []

    async def sleep(self, delay: timedelta) -> None:
        self.slept.append(delay)
        await self.advance(delay)


def _device_start(request: Request, **overrides: object) -> Response:
    base = f"{request.url.scheme}://{request.url.netloc}"
    body: dict[str, object] = {
        "device_code": "device-code",
        "user_code": "ABCD-EFGH",
        "verification_uri": f"{base}/ui/device",
        "expires_in": 600,
        "interval": 5,
    }
    body.update(overrides)
    return JSONResponse(body)


async def test_device_login_slow_down_waits_longer_and_succeeds() -> None:
    calls: list[int] = []

    def token(_request: Request) -> Response:
        calls.append(1)
        if len(calls) == 1:
            return JSONResponse({"error": "slow_down"}, status_code=400)
        return JSONResponse({"access_token": "tok"})

    with fake_hub(_device_start, token=token) as url:
        clock = ImmediateClock()
        result = await _device_login(RemoteHub(name="hub", url=url), url, clock)
    assert result == "tok"
    assert clock.slept == [timedelta(seconds=5), timedelta(seconds=10)]


async def test_device_login_access_denied() -> None:
    with fake_hub(
        _device_start,
        token=lambda _request: JSONResponse({"error": "access_denied"}, status_code=400),
    ) as url:
        clock = ImmediateClock()
        with pytest.raises(UDLError) as caught:
            await _device_login(RemoteHub(name="hub", url=url), url, clock)
    assert caught.value.message == "The browser sign-in was refused"
    assert caught.value.hint == "Run `udl login` again if you want to allow it."


async def test_device_login_expired_token() -> None:
    with fake_hub(
        _device_start,
        token=lambda _request: JSONResponse({"error": "expired_token"}, status_code=400),
    ) as url:
        clock = ImmediateClock()
        with pytest.raises(UDLError) as caught:
            await _device_login(RemoteHub(name="hub", url=url), url, clock)
    assert caught.value.message == "The sign-in code expired"
    assert caught.value.hint == "Run `udl login` again for a new code."


async def test_device_login_expires_locally() -> None:
    calls: list[int] = []

    def token(_request: Request) -> Response:
        calls.append(1)
        return JSONResponse({"error": "authorization_pending"}, status_code=400)

    def start(request: Request) -> Response:
        return _device_start(request, expires_in=10, interval=5)

    with fake_hub(start, token=token) as url:
        clock = ImmediateClock()
        with pytest.raises(UDLError) as caught:
            await _device_login(RemoteHub(name="hub", url=url), url, clock)
    assert caught.value.message == "The sign-in code expired"
    assert caught.value.hint == "Run `udl login` again for a new code."
    assert clock.slept == [timedelta(seconds=5), timedelta(seconds=5)]
    assert len(calls) == 1


async def test_device_login_unreadable_start_answer() -> None:
    with (
        fake_hub(lambda _request: Response("not json")) as url,
        pytest.raises(UDLError) as caught,
    ):
        await _device_login(RemoteHub(name="hub", url=url), url, ImmediateClock())
    assert caught.value.message == "Hub 'hub' gave an unreadable browser sign-in answer"


async def test_device_login_unreadable_token_answer() -> None:
    with (
        fake_hub(_device_start, token=lambda _request: Response("not json")) as url,
        pytest.raises(UDLError) as caught,
    ):
        await _device_login(RemoteHub(name="hub", url=url), url, ImmediateClock())
    assert caught.value.message == "Hub 'hub' gave an unreadable sign-in answer"


async def test_device_login_refusal_that_is_not_404() -> None:
    with (
        fake_hub(
            _device_start,
            token=lambda _request: JSONResponse({"detail": "boom"}, status_code=500),
        ) as url,
        pytest.raises(UDLError) as caught,
    ):
        await _device_login(RemoteHub(name="hub", url=url), url, ImmediateClock())
    assert caught.value.message == "Hub 'hub' refused the browser sign-in: boom"
    assert caught.value.hint == "Run `udl login` again if you want to try again."


async def test_device_login_network_error_while_polling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "http://127.0.0.1:9"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/device_authorization":
            return httpx.Response(
                200,
                json={
                    "device_code": "device-code",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": f"{url}/ui/device",
                    "expires_in": 600,
                    "interval": 5,
                },
            )
        raise httpx.ConnectError("down", request=request)

    def fake_hub_client(_url: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    monkeypatch.setattr("udl.interfaces.cli.commands.remote.hub_client", fake_hub_client)
    with pytest.raises(UDLError) as caught:
        await _device_login(RemoteHub(name="hub", url=url), url, ImmediateClock())
    assert caught.value.message == f"Could not reach hub 'hub' at {url}: down"
    assert caught.value.hint == "Check that the hub is running and that the address is right."


def test_same_origin_accepts_the_hubs_own_origin_with_capitals_and_default_port() -> None:
    hub = "https://hub.example.com"
    assert (
        _same_origin("https://Hub.Example.com/ui/device", hub, "hub", "browser sign-in")
        == "https://Hub.Example.com/ui/device"
    )
    assert (
        _same_origin("https://hub.example.com:443/ui/device", hub, "hub", "browser sign-in")
        == "https://hub.example.com:443/ui/device"
    )


@pytest.mark.parametrize(
    "candidate",
    [
        "https://hub.example.com:8443/ui/device",
        "https://other.example.com/ui/device",
        "https://hub@other.example.com/ui/device",
        "https://hub@hub.example.com/ui/device",
        "http://hub.example.com/ui/device",
    ],
)
def test_same_origin_refuses_another_origin(candidate: str) -> None:
    with pytest.raises(UDLError) as caught:
        _same_origin(candidate, "https://hub.example.com", "hub", "browser sign-in")
    assert "unexpected browser sign-in address" in caught.value.message
    assert "log in with that address" in (caught.value.hint or "").lower()


def test_setup_on_a_real_hub_prints_its_workspace_address_and_programs(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path) as (url, _cookie, _clock, _token):
        login = cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n")
        assert login.exit_code == 0, login.output
        result = cli("--hub", "prod", "setup", "--json")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["available"] is True
    assert body["hub"] is True
    assert body["workspace"] == "default"
    assert body["check_operation"] == "get_me"
    assert body["address"] == f"{url}/w/default/mcp"
    assert f"{url}/w/default/mcp" in body["text"]
    assert "`get_me`" in body["text"]
    assert [program["key"] for program in body["programs"]] == [
        "claude-code",
        "claude-ai",
        "claude-code-app",
        "codex",
        "opencode",
        "gemini",
        "other",
        "no-mcp",
        "another-computer",
    ]
    for program in body["programs"]:
        for step in program["steps"]:
            assert step["command"] is not None or step["text"] is not None
            if step["command"] is not None:
                assert step["command"] in body["text"]
            if step["text"] is not None:
                assert step["text"] in body["text"]

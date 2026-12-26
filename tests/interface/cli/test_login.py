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
from udl.config import APISettings, Settings, WebSettings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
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
from udl.people.ai_setup import NO_PUBLIC_ADDRESS
from udl.people.permissions import connect_refusal_message
from udl.people.records import Invite, Membership, Role, User, UserStatus
from udl.people.sessions import PersonSessions
from udl.people.tokens import AccessTokens
from udl.plugins.databases.sqlite import SQLitePlugin

KEY: Final = "s3cret"


@contextmanager
def hub_served(
    tmp_path: Path,
    *,
    oauth_enabled: bool = True,
    workspaces: tuple[str, ...] = ("default",),
    token_workspaces: list[str] | None = None,
    revoked: bool = False,
    extra_members: tuple[tuple[str, str], ...] = (),
    extra_roles: tuple[tuple[str, str, Role], ...] = (),
    issued_to: str = "alice",
    invites: tuple[tuple[str, str], ...] = (),
    public_url: str | None = None,
) -> Generator[tuple[str, str, FakeClock, str]]:
    """A real hub with OAuth enabled, one user and a session cookie, and one personal token."""
    clock = FakeClock()
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    raw: dict[str, object] = {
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
        "oauth": {"enabled": oauth_enabled, "registration": "open"},
    }
    if public_url != "":
        raw["public_url"] = public_url or url
    settings = HubSettings.model_validate(raw)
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
            for workspace in workspaces:
                await manager.upsert_record(Workspace(name=workspace))
            user = await manager.upsert_record(
                User(
                    handle="alice",
                    display_name="Alice",
                    email="alice@example.com",
                    status=UserStatus.ACTIVE,
                    hub_admin=True,
                )
            )
            for workspace in workspaces:
                await manager.upsert_record(
                    Membership(user="alice", workspace=workspace, role=Role.OWNER)
                )
            for handle, workspace in extra_members:
                await manager.upsert_record(
                    User(
                        handle=handle,
                        display_name=handle.title(),
                        email=f"{handle}@example.com",
                        status=UserStatus.ACTIVE,
                    )
                )
                await manager.upsert_record(
                    Membership(user=handle, workspace=workspace, role=Role.MEMBER)
                )
            for handle, workspace, role in extra_roles:
                await manager.upsert_record(
                    User(
                        handle=handle,
                        display_name=handle.title(),
                        email=f"{handle}@example.com",
                        status=UserStatus.ACTIVE,
                    )
                )
                await manager.upsert_record(Membership(user=handle, workspace=workspace, role=role))
            for workspace, email in invites:
                await manager.upsert_record(
                    Invite(
                        workspace=workspace,
                        role=Role.MEMBER,
                        email=email,
                        token_hash=f"hash-{workspace}-{email}",
                        created_by="alice",
                    )
                )
            sessions = PersonSessions(manager, clock=clock)
            cookie = await sessions.sign_in(user, signed_in_with="password")
            tokens = AccessTokens(manager, clock=clock)
            issued = await tokens.issue(
                issued_to,
                "script",
                scopes=["read", "write"],
                workspaces=token_workspaces if token_workspaces is not None else list(workspaces),
            )
            if revoked:
                await tokens.revoke(issued.access_token.id)
            return cookie, issued.token
        finally:
            await manager.close()

    cookie, token = asyncio.run(seed())
    calls = 0

    def make_service(config: Settings) -> UDLService:
        nonlocal calls
        calls += 1
        return UDLService(
            config,
            registry=plugin_registry,
            clock=clock,
            lock=InstanceLock(tmp_path / f"lock-{calls}"),
            progress_interval=0,
        )

    app = create_app(
        hub.settings,
        make_service=make_service if len(workspaces) > 1 else hub.service,
    )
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


def _stored_workspace(local: Harness) -> str | None:
    async def check() -> str | None:
        async with local.db:
            hub = await find_hub(local.db, "prod")
            return None if hub is None else hub.workspace

    return asyncio.run(check())


def _stored_token(local: Harness) -> str:
    async def check() -> str:
        async with local.db:
            token = await local.secrets.get(token_ref("prod"))
            assert token is not None
            return token.get_secret_value()

    return asyncio.run(check())


def _set_site(url: str, token: str, workspace: str, site: str) -> None:
    async def work() -> None:
        async with httpx.AsyncClient(base_url=url) as client:
            answer = await client.put(
                f"/sites/{site}/strategies",
                json={"tool": "yt-dlp"},
                headers={
                    "Authorization": f"Bearer {token}",
                    "X-UDL-Workspace": workspace,
                },
            )
            assert answer.status_code == 200, answer.text

    asyncio.run(work())


def _schedule_approval(
    url: str,
    cookie: str,
    clock: FakeClock,
    code: str,
    done: list[bool] | None = None,
    workspace: str = "default",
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
                    "workspace": workspace,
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
    seen: list[str],
    url: str,
    cookie: str,
    clock: FakeClock,
    done: list[bool] | None = None,
    workspace: str = "default",
) -> Callable[..., None]:
    def echo(text: object = "", *args: object, **kwargs: object) -> None:
        line = str(text)
        seen.append(line)
        match = re.search(r"code:\s*([A-Z0-9-]+)", line)
        if match is not None:
            _schedule_approval(url, cookie, clock, match.group(1), done, workspace)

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


def test_login_with_a_issued_to_b_stores_b_and_uses_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["b"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        _set_site(url, token, "b", "b.example")
        by_option = cli(
            "--workspace", "b", "login", url, "--name", "prod", "--token", stdin=f"{token}\n"
        )
        assert by_option.exit_code == 0, by_option.output
        assert _stored_workspace(local) == "b"
        listed = cli("--hub", "prod", "sites", "list", "--json")
        assert listed.exit_code == 0, listed.output
        assert "b.example" in listed.stdout
        assert _stored_token(local) == token

        cli("logout", "prod")
        monkeypatch.setenv("UDL_WORKSPACE", "b")
        by_env = cli("login", url, "--name", "prod", "--token", stdin=f"{token}\n")
        assert by_env.exit_code == 0, by_env.output
        assert _stored_workspace(local) == "b"


def test_login_with_a_issued_to_b_without_a_workspace_says_to_use_workspace(
    tmp_path: Path,
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["b"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        result = cli("login", url, "--name", "prod", "--token", stdin=f"{token}\n")
    assert result.exit_code == 1
    assert "--workspace" in result.output
    assert _stored(local) == (False, False)


def test_login_with_a_issued_to_default_at_workspace_b_says_so(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["default"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        result = cli(
            "--workspace", "b", "login", url, "--name", "prod", "--token", stdin=f"{token}\n"
        )
    assert result.exit_code == 1
    assert "not for workspace" in result.output
    assert "--workspace" in result.output
    assert _stored(local) == (False, False)


def test_login_with_a_revoked_token_still_says_it_is_unknown_expired_or_revoked(
    tmp_path: Path,
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(
        tmp_path, workspaces=("default", "b"), token_workspaces=["b"], revoked=True
    ) as (url, _cookie, _clock, token):
        result = cli(
            "--workspace", "b", "login", url, "--name", "prod", "--token", stdin=f"{token}\n"
        )
    assert result.exit_code == 1
    assert "unknown, expired or revoked" in result.output
    assert "--workspace" not in result.output
    assert _stored(local) == (False, False)


def test_login_with_a_browser_sign_in_approved_for_b_stores_b(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b")) as (url, cookie, clock, _token):
        seen: list[str] = []
        done: list[bool] = []
        monkeypatch.setattr("udl.interfaces.cli.commands.remote.sys.platform", "linux")
        monkeypatch.setenv("DISPLAY", ":99")
        with monkeypatch.context() as local_monkeypatch:
            local_monkeypatch.setattr(
                "udl.interfaces.cli.commands.remote.typer.echo",
                _capture_echo(seen, url, cookie, clock, done, "b"),
            )

            def no_browser(_address: str) -> bool:
                return False

            local_monkeypatch.setattr(webbrowser, "open", no_browser)
            result = cli("login", url, "--name", "prod")
        assert result.exit_code == 0, result.output
        assert done == [True]
        assert _stored_workspace(local) == "b"
        _set_site(url, _stored_token(local), "b", "from-browser.example")
        listed = cli("--hub", "prod", "sites", "list", "--json")
        assert listed.exit_code == 0, listed.output
        assert "from-browser.example" in listed.stdout


def test_later_commands_use_the_logged_in_workspace_and_workspace_option_goes_to_default(
    tmp_path: Path,
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["default", "b"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        _set_site(url, token, "b", "b.example")
        _set_site(url, token, "default", "default.example")
        logged_in = cli(
            "--workspace", "b", "login", url, "--name", "prod", "--token", stdin=f"{token}\n"
        )
        assert logged_in.exit_code == 0, logged_in.output
        in_b = cli("--hub", "prod", "sites", "list", "--json")
        in_default = cli("--workspace", "default", "--hub", "prod", "sites", "list", "--json")
    assert in_b.exit_code == 0, in_b.output
    assert "b.example" in in_b.stdout
    assert "default.example" not in in_b.stdout
    assert in_default.exit_code == 0, in_default.output
    assert "default.example" in in_default.stdout
    assert "b.example" not in in_default.stdout


def test_udl_mcp_hub_uses_the_logged_in_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver import MCPServer
    from mcp_types import CallToolResult

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    seen: list[str] = []

    async def run_stdio(_server: MCPServer) -> None:
        answer = await _server.call_tool("list_sites", {})
        assert isinstance(answer, CallToolResult)
        seen.append(json.dumps(answer.structured_content))

    monkeypatch.setattr(MCPServer, "run_stdio_async", run_stdio)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["b"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        _set_site(url, token, "b", "mcp-b.example")
        logged_in = cli(
            "--workspace", "b", "login", url, "--name", "prod", "--token", stdin=f"{token}\n"
        )
        assert logged_in.exit_code == 0, logged_in.output
        result = cli("mcp", "--hub", "prod")
    assert result.exit_code == 0, result.output
    assert any("mcp-b.example" in text for text in seen)


def test_a_hub_logged_in_to_before_keeps_using_default(tmp_path: Path) -> None:
    from udl.interfaces.remote import save_hub

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["default", "b"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        _set_site(url, token, "default", "old-default.example")
        _set_site(url, token, "b", "new-b.example")

        async def store_old() -> None:
            async with local.db:
                await save_hub(local.db, RemoteHub(name="prod", url=url))
                await local.secrets.set(token_ref("prod"), SecretStr(token))

        asyncio.run(store_old())
        listed = cli("--hub", "prod", "sites", "list", "--json")
    assert listed.exit_code == 0, listed.output
    assert "old-default.example" in listed.stdout
    assert "new-b.example" not in listed.stdout


def test_login_refuses_an_invalid_workspace_name_and_keeps_the_hub(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, workspaces=("default", "b"), token_workspaces=["default", "b"]) as (
        url,
        _cookie,
        _clock,
        token,
    ):
        good = cli(
            "--workspace",
            "default",
            "login",
            url,
            "--name",
            "prod",
            "--token",
            stdin=f"{token}\n",
        )
        assert good.exit_code == 0, good.output
        bad = cli(
            "--workspace",
            "my ws",
            "login",
            url,
            "--name",
            "prod",
            "--token",
            stdin=f"{token}\n",
        )
        assert bad.exit_code == 2, bad.output
        assert "workspace's name is not valid" in bad.output
        assert _stored_workspace(local) == "default"
        listed = cli("--hub", "prod", "sites", "list", "--json")
    assert listed.exit_code == 0, listed.output


def test_members_and_invites_use_the_stored_workspace_without_workspace_option(
    tmp_path: Path,
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(
        tmp_path,
        workspaces=("default", "b"),
        token_workspaces=["default", "b"],
        extra_members=(("bob", "b"),),
        invites=(("b", "new@example.com"), ("default", "old@example.com")),
    ) as (url, _cookie, _clock, token):
        logged_in = cli(
            "--workspace", "b", "login", url, "--name", "prod", "--token", stdin=f"{token}\n"
        )
        assert logged_in.exit_code == 0, logged_in.output
        members = cli("--hub", "prod", "users", "--json")
        assert members.exit_code == 0, members.output
        assert [one["handle"] for one in json.loads(members.output)["users"]] == ["alice", "bob"]
        invites = cli("--hub", "prod", "users", "invites", "--json")
        assert invites.exit_code == 0, invites.output
        assert [one["email"] for one in json.loads(invites.output)["invites"]] == [
            "new@example.com"
        ]


def test_members_and_invites_use_default_when_the_hub_has_no_stored_workspace(
    tmp_path: Path,
) -> None:
    from udl.interfaces.remote import save_hub

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(
        tmp_path,
        workspaces=("default", "b"),
        token_workspaces=["default", "b"],
        extra_members=(("bob", "b"),),
        invites=(("b", "new@example.com"), ("default", "old@example.com")),
    ) as (url, _cookie, _clock, token):

        async def store_old() -> None:
            async with local.db:
                await save_hub(local.db, RemoteHub(name="prod", url=url))
                await local.secrets.set(token_ref("prod"), SecretStr(token))

        asyncio.run(store_old())
        members = cli("--hub", "prod", "users", "--json")
        assert members.exit_code == 0, members.output
        assert [one["handle"] for one in json.loads(members.output)["users"]] == ["alice"]
        invites = cli("--hub", "prod", "users", "invites", "--json")
        assert invites.exit_code == 0, invites.output
        assert [one["email"] for one in json.loads(invites.output)["invites"]] == [
            "old@example.com"
        ]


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
        granted, workspace = await _device_login(RemoteHub(name="hub", url=url), url, clock)
    assert granted == "tok"
    assert workspace is None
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


def test_setup_on_a_hub_prints_the_hubs_public_address_not_the_login_one(
    tmp_path: Path,
) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, public_url="https://hub.example.com") as (
        url,
        _cookie,
        _clock,
        _token,
    ):
        login = cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n")
        assert login.exit_code == 0, login.output
        result = cli("--hub", "prod", "setup", "--json")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["available"] is True
    assert body["address"] == "https://hub.example.com/w/default/mcp"
    assert "https://hub.example.com/w/default/mcp" in body["text"]
    assert url not in body["text"]


def test_setup_on_a_hub_without_a_public_address_says_so(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(tmp_path, public_url="") as (url, _cookie, _clock, _token):
        login = cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n")
        assert login.exit_code == 0, login.output
        # (The hub's answer has no public_url: the login address is not one programs may use.)
        result = cli("--hub", "prod", "setup", "--json")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["available"] is False, body
    assert body["text"] == NO_PUBLIC_ADDRESS
    assert body["programs"] == []


def test_setup_on_a_hub_for_someone_who_may_not_connect_says_so(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with hub_served(
        tmp_path,
        public_url="https://hub.example.com",
        extra_roles=(("carol", "default", Role.GUEST),),
        issued_to="carol",
    ) as (url, _cookie, _clock, token):
        login = cli("login", url, "--name", "prod", "--token", stdin=f"{token}\n")
        assert login.exit_code == 0, login.output
        result = cli("--hub", "prod", "setup", "--json")
    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["available"] is False, body
    assert body["programs"] == []
    assert body["text"] == connect_refusal_message("default")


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

"""
------------
- test_remote.py -
------------

The CLI against a hub: `udl login` keeps the hub's name and address in udl's own database and
its token in the secret store, and `udl --hub` runs the same operations over the hub's API.
"""

# System Imports
import json
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, TypeGuard

# Package Imports
import httpx
import pytest
import uvicorn
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.cli import CLI
from support.interfaces import Harness
from support.ports import free_port
from udl.config import APISettings, DBConnectionConfig
from udl.core.models import Deleted
from udl.db.records import RecordQuery
from udl.errors import ConfigError, DoesNotExist, UDLError
from udl.interfaces.api.app import create_app
from udl.interfaces.remote import (
    RemoteHub,
    RemoteService,
    delete_hub,
    find_hub,
    save_hub,
    token_ref,
    validate_hub_url,
)
from udl.plugins.databases.sqlite import SQLitePlugin

KEY = "s3cret"


@pytest.fixture
def keyed(tmp_path: Path) -> Harness:
    return Harness(tmp_path, api=APISettings(api_key=SecretStr(KEY)))


def test_hub_urls_are_https_or_loopback_http() -> None:
    assert validate_hub_url("https://hub.example.com") == "https://hub.example.com"
    assert validate_hub_url("http://127.0.0.1:8765") == "http://127.0.0.1:8765"
    assert validate_hub_url("http://localhost:8765/") == "http://localhost:8765"
    assert validate_hub_url("http://[::1]:8765") == "http://[::1]:8765"
    for bad in ("http://hub.example.com", "ftp://hub.example.com", "not a url"):
        with pytest.raises(ConfigError):
            validate_hub_url(bad)


async def test_saving_and_finding_a_hub_record(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    async with harness.db:
        saved = await save_hub(harness.db, RemoteHub(name="prod", url="https://hub.example.com"))
        again = await find_hub(harness.db, "prod")
        assert again == saved
        assert await find_hub(harness.db, "nope") is None
        replaced = await save_hub(
            harness.db, RemoteHub(name="prod", url="https://hub2.example.com")
        )
        assert replaced.id == saved.id
        replaced_hub = await find_hub(harness.db, "prod")
        assert replaced_hub is not None
        assert replaced_hub.url == "https://hub2.example.com"
        assert await delete_hub(harness.db, "prod") is True
        assert await find_hub(harness.db, "prod") is None
        assert await delete_hub(harness.db, "prod") is False
        assert not await harness.db.list_records(RemoteHub, RecordQuery())


@contextmanager
def served(tmp_path: Path) -> Generator[str]:
    """A real standalone udl, on a loopback port, with an API key (so its key is the token)."""
    remote = Harness(
        tmp_path / "remote",
        api=APISettings(api_key=SecretStr(KEY)),
        databases=(SQLitePlugin,),
        connections=[
            DBConnectionConfig(
                name="local",
                plugin="sqlite",
                url=f"sqlite:///{tmp_path / 'remote.db'}",
                primary=True,
            )
        ],
    )
    port = free_port()
    app = create_app(remote.settings, make_service=remote.service)
    serving = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the test hub did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        serving.should_exit = True
        thread.join(timeout=10)


def test_login_keeps_the_hub_and_token_then_commands_run_against_it(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        logged_in = cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n")
        assert logged_in.exit_code == 0, logged_in.output
        assert "prod" in logged_in.output
        assert KEY not in logged_in.output

        async def check() -> None:
            async with local.db:
                hub = await find_hub(local.db, "prod")
                assert hub is not None
                assert hub.url == url
                token = await local.secrets.get(token_ref("prod"))
                assert token is not None
                assert token.get_secret_value() == KEY

        import asyncio

        asyncio.run(check())

        listed = cli("--hub", "prod", "sites", "list", "--json")
        assert listed.exit_code == 0, listed.output
        assert '"sites"' in listed.stdout

        logged_out = cli("logout", "prod")
        assert logged_out.exit_code == 0, logged_out.output
        after = cli("--hub", "prod", "sites", "list")
        assert after.exit_code == 1
        assert "prod" in after.output
        assert KEY not in after.output


def test_login_refuses_plain_http_to_another_host_before_reading_a_token(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    result = cli(
        "login", "http://hub.example.com", "--name", "prod", "--token", stdin="secret-token\n"
    )
    assert result.exit_code == 2
    assert "loopback" in result.output.lower() or "https" in result.output.lower()
    assert "secret-token" not in result.output

    async def check() -> None:
        async with local.db:
            assert await find_hub(local.db, "prod") is None
            assert await local.secrets.get(token_ref("prod")) is None

    import asyncio

    asyncio.run(check())


def test_login_does_not_follow_a_redirect_to_another_host(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse

    redirect = FastAPI()

    @redirect.get("/status", operation_id="get_status")
    async def status() -> RedirectResponse:
        return RedirectResponse("https://elsewhere.example/status", status_code=307)

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    port = free_port()
    serving = uvicorn.Server(
        uvicorn.Config(redirect, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the redirecting server did not start")
        time.sleep(0.02)
    try:
        result = cli(
            "login", f"http://127.0.0.1:{port}", "--name", "prod", "--token", stdin="secret-token\n"
        )
    finally:
        serving.should_exit = True
        thread.join(timeout=10)
    assert result.exit_code == 1
    assert "redirect" in result.output.lower()
    assert "secret-token" not in result.output

    async def check() -> None:
        async with local.db:
            assert await find_hub(local.db, "prod") is None
            assert await local.secrets.get(token_ref("prod")) is None

    import asyncio

    asyncio.run(check())


def test_the_cli_config_can_choose_the_hub(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    config = tmp_path / "config.toml"
    config.write_text('[cli]\nhub = "prod"\n')
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        listed = cli("--config", config, "sites", "list", "--json")
    assert listed.exit_code == 0, listed.output
    assert '"sites"' in listed.stdout


def test_an_unreachable_hub_is_a_plain_error_with_its_name(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
    result = cli("--hub", "prod", "sites", "list")
    assert result.exit_code == 1
    assert "prod" in result.output
    assert "Traceback" not in result.output
    assert KEY not in result.output


def test_hub_operations_work_through_the_remote_service(tmp_path: Path) -> None:
    from udl.hub.config import HubSettings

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
        }
    )
    hub = Harness(
        tmp_path / "hub",
        hub=settings,
        api=APISettings(api_key=SecretStr(KEY)),
        databases=(SQLitePlugin,),
    )
    from support.engine import registry
    from udl.hub.manager import hub_manager
    from udl.hub.records import Workspace

    async def seed() -> None:
        manager = hub_manager(settings, registry(databases=(SQLitePlugin,)))
        await manager.connect()
        try:
            await manager.upsert_record(Workspace(name="default"))
        finally:
            await manager.close()

    import asyncio

    asyncio.run(seed())
    port = free_port()
    app = create_app(hub.settings, make_service=hub.service)
    serving = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the test hub did not start")
        time.sleep(0.02)
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    try:
        assert (
            cli(
                "login", f"http://127.0.0.1:{port}", "--name", "prod", "--token", stdin=f"{KEY}\n"
            ).exit_code
            == 0
        )
        listed = cli("--hub", "prod", "workspaces", "--json")
    finally:
        serving.should_exit = True
        thread.join(timeout=10)
    assert listed.exit_code == 0, listed.output
    assert "default" in listed.stdout


def test_a_local_operation_is_not_sent_to_the_hub(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        refused = cli("--hub", "prod", "probe", "https://example.com/")

    assert refused.exit_code == 1
    assert "local" in refused.output
    assert "prod" in refused.output


def test_udl_mcp_hub_serves_tools_through_the_remote_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mcp.server.mcpserver import MCPServer
    from mcp_types import CallToolResult

    from udl.core.models import ConfigInfo

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    seen: list[tuple[list[str], ConfigInfo]] = []

    async def run_stdio(server: MCPServer) -> None:
        tools = [tool.name for tool in await server.list_tools()]
        answer = await server.call_tool("get_config", {})
        assert isinstance(answer, CallToolResult)
        seen.append((tools, ConfigInfo.model_validate(answer.structured_content)))

    monkeypatch.setattr(MCPServer, "run_stdio_async", run_stdio)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        result = cli("mcp", "--hub", "prod")

    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    [(tools, config)] = seen
    assert "get_config" in tools
    assert config.settings is not None
    assert KEY not in result.output


def test_remote_cli_commands_run_against_the_hub(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    commands = (
        ("status", "--json"),
        ("sites", "list", "--json"),
        ("plugins", "list", "--json"),
        ("db", "list", "--json"),
        ("events", "types", "--json"),
        ("events", "list", "--json"),
        ("subs", "list", "--json"),
        ("actions", "list", "--json"),
        ("runs", "list", "--json"),
        ("schedules", "list", "--json"),
        ("accounts", "list", "--json"),
        ("ai", "providers", "list", "--json"),
        ("secrets", "status", "--json"),
        ("fetch", "list", "--json"),
        ("config", "show", "--json"),
    )
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        for command in commands:
            result = cli("--hub", "prod", *command)
            assert result.exit_code == 0, (command, result.output)
            assert result.stdout.strip().startswith("{"), (command, result.stdout)
            assert KEY not in result.output


def test_fetch_solve_is_refused_as_local_over_the_cli(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        refused = cli("--hub", "prod", "fetch", "solve")

    assert refused.exit_code == 1
    assert "local" in refused.output
    assert "Traceback" not in refused.output


def test_fetch_get_is_refused_as_local_over_the_cli(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        refused = cli("--hub", "prod", "fetch", "get", "https://example.com/a")

    assert refused.exit_code == 1
    assert "local" in refused.output
    assert "Traceback" not in refused.output


def test_a_hub_schema_cannot_send_the_token_to_another_address() -> None:
    import asyncio

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={
                    "paths": {"@elsewhere.example/status": {"get": {"operationId": "get_status"}}}
                },
            )
        return httpx.Response(200, json={})

    async def run() -> None:
        service = RemoteService(
            RemoteHub(name="prod", url="https://hub.example.com"),
            "secret-token",
            transport=httpx.MockTransport(handler),
        )
        async with service:
            with pytest.raises(UDLError) as caught:
                await service.call("get_status", {})
        assert "does not have" in caught.value.message
        assert all(url.startswith("https://hub.example.com/") for url in seen)
        assert not any("secret-token" in url for url in seen)

    asyncio.run(run())


def test_wait_for_account_polls_the_hub_until_the_account_is_connected() -> None:
    import asyncio
    from datetime import UTC, datetime, timedelta

    from udl.integrations.models import AccountInfo, AccountList
    from udl.plugins.integrations.base import AccountStatus

    account_id = "00000000-0000-4000-8000-000000000001"
    now = datetime.now(UTC)
    pending = AccountInfo.model_validate(
        {
            "id": account_id,
            "account": "fake:work",
            "integration": "fake",
            "name": "work",
            "method": "oauth",
            "status": "pending",
            "enabled": True,
            "identity": None,
            "access": ["read"],
            "options": {},
            "pending_until": (now + timedelta(minutes=5)).isoformat(),
            "last_error": None,
            "connected_at": None,
            "created_at": now.isoformat(),
        }
    )
    connected = pending.model_copy(update={"status": AccountStatus.CONNECTED})
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={"paths": {"/accounts": {"get": {"operationId": "list_accounts"}}}},
            )
        calls += 1
        listed = AccountList(accounts=[pending if calls == 1 else connected])
        return httpx.Response(200, content=listed.model_dump_json())

    async def run() -> None:
        service = RemoteService(
            RemoteHub(name="prod", url="https://hub.example.com"),
            "secret-token",
            transport=httpx.MockTransport(handler),
        )
        async with service:
            answer = await service.wait_for_account(connected.id)
        assert answer.status is AccountStatus.CONNECTED
        assert calls == 2

    asyncio.run(run())


def test_remote_commands_map_path_and_body_fields(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0
        set_result = cli(
            "--hub", "prod", "sites", "set", "example.com", "--tool", "yt-dlp", "--json"
        )
        shown = cli("--hub", "prod", "sites", "show", "example.com", "--json")
        removed = cli("--hub", "prod", "sites", "rm", "example.com", "--json")

    assert set_result.exit_code == 0, set_result.output
    assert shown.exit_code == 0, shown.output
    assert "example.com" in shown.stdout
    assert removed.exit_code == 0, removed.output
    assert '"deleted":true' in removed.stdout.replace(" ", "")


def test_login_with_a_wrong_token_keeps_nothing(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        result = cli("login", url, "--name", "prod", "--token", stdin="not-the-key\n")
    assert result.exit_code == 1
    assert "API key" in result.output
    assert "not-the-key" not in result.output

    async def check() -> None:
        async with local.db:
            assert await find_hub(local.db, "prod") is None
            assert await local.secrets.get(token_ref("prod")) is None

    import asyncio

    asyncio.run(check())


async def test_remote_service_calls_operations_over_the_api(keyed: Harness) -> None:
    app = create_app(keyed.settings, make_service=keyed.service)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        remote = RemoteService(
            RemoteHub(name="hub", url=BASE_URL),
            SecretStr(KEY),
            transport=transport,
        )
        async with remote:
            status = await remote.call("get_status", {})
            assert status is not None
            deleted = await remote.call("delete_site", {"site": "example.com"})
            assert isinstance(deleted, Deleted)
            assert deleted.deleted is False
            with pytest.raises(DoesNotExist):
                await remote.call("get_site", {"site": "example.com"})
            with pytest.raises(DoesNotExist):
                await remote.call("no_such_operation", {})
            document = await remote._schema()  # pyright: ignore[reportPrivateUsage]
            paths: dict[str, dict[str, dict[str, Any]]] = {
                path: {
                    method: details
                    for method, details in methods.items()
                    if isinstance(details, dict) and details.get("operationId") != "get_status"  # pyright: ignore[reportUnknownMemberType]
                }
                for path, methods in document.paths.items()
            }
            remote._openapi = document.model_copy(update={"paths": paths})  # pyright: ignore[reportPrivateUsage]
            with pytest.raises(UDLError) as caught:
                await remote.call("get_status", {})
            assert "hub" in str(caught.value)


async def test_remote_service_sends_the_hubs_stored_workspace() -> None:
    seen: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, request.headers.get("x-udl-workspace")))
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        return httpx.Response(200, json={"automations": "disabled"})

    for workspace, expected in [(None, "b"), ("default", "default")]:
        seen = []
        hub = RemoteHub(name="prod", url="https://hub.example.com", workspace="b")
        service = RemoteService(
            hub,
            "secret-token",
            workspace=workspace,
            transport=httpx.MockTransport(handler),
        )
        async with service:
            await service.call("get_status", {})
        assert seen, "no request was sent"
        assert all(header == expected for _path, header in seen), seen

    seen = []
    service = RemoteService(
        RemoteHub(name="old", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        await service.call("get_status", {})
    assert all(header is None for _path, header in seen), seen


def test_changing_a_hubs_address_drops_the_old_token_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.errors import SecretStoreError

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path / "one") as first:
        assert cli("login", first, "--name", "prod", "--token", stdin=f"{KEY}\n").exit_code == 0

    async def failing_set(ref: object, value: object) -> None:
        raise SecretStoreError("the secret store is full")

    monkeypatch.setattr(local.secrets, "set", failing_set)
    with served(tmp_path / "two") as second:
        result = cli("login", second, "--name", "prod", "--token", stdin=f"{KEY}\n")
    assert result.exit_code == 1
    assert KEY not in result.output

    import asyncio

    async def check() -> None:
        async with local.db:
            assert await local.secrets.get(token_ref("prod")) is None
            hub = await find_hub(local.db, "prod")
            assert hub is not None
            assert hub.url == second

    asyncio.run(check())


async def test_a_non_json_answer_is_a_plain_error_naming_the_hub() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        return httpx.Response(200, text="<html>sign in to the proxy</html>")

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        with pytest.raises(UDLError) as caught:
            await service.call("get_status", {})
    assert "prod" in caught.value.message
    assert "sign in to the proxy" not in caught.value.message


async def test_an_answer_error_does_not_repeat_the_answer_or_the_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        return httpx.Response(200, json={"status": "sup3rsecret"})

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        with pytest.raises(UDLError) as caught:
            await service.call("get_status", {})
    assert "status" in caught.value.message
    assert "sup3rsecret" not in caught.value.message


async def test_a_422_error_says_the_fields_and_messages_but_not_the_input() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        return httpx.Response(
            422,
            json={
                "detail": [
                    {
                        "type": "missing",
                        "loc": ["body", "password"],
                        "msg": "Field required",
                        "input": "sup3rsecret",
                    }
                ]
            },
        )

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        with pytest.raises(UDLError) as caught:
            await service.call("get_status", {})
    assert "password" in caught.value.message
    assert "Field required" in caught.value.message
    assert "sup3rsecret" not in caught.value.message


async def test_an_unknown_error_body_says_only_the_status() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        return httpx.Response(500, text='{"password": "sup3rsecret"}')

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        with pytest.raises(UDLError) as caught:
            await service.call("get_status", {})
    assert "500" in caught.value.message
    assert "sup3rsecret" not in caught.value.message


def test_hub_init_and_browser_login_refuse_an_explicit_hub(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.interfaces.cli.commands import browser as browser_commands

    local = Harness(tmp_path / "local")
    cli = CLI(local)
    calls: list[object] = []

    async def fake_login(*args: object, **kwargs: object) -> list[object]:
        calls.append((args, kwargs))
        return []

    monkeypatch.setattr(browser_commands, "browser_login", fake_login)

    refused = cli("--hub", "prod", "hub", "init")
    assert refused.exit_code == 2, refused.output
    assert "machine" in refused.output.lower()
    assert "Traceback" not in refused.output

    refused_browser = cli("--hub", "prod", "browser", "login", "example.com")
    assert refused_browser.exit_code == 2, refused_browser.output
    assert "machine" in refused_browser.output.lower()
    assert calls == []

    monkeypatch.setenv("UDL_HUB", "prod")
    refused_env = cli("hub", "init")
    assert refused_env.exit_code == 2, refused_env.output
    assert "machine" in refused_env.output.lower()


def test_hub_init_and_browser_login_use_the_cli_hub_setting_on_this_machine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.interfaces.cli.commands import browser as browser_commands

    config = tmp_path / "config.toml"
    config.write_text(
        "[cli]\n"
        'hub = "prod"\n'
        "[browser]\n"
        f'profile_dir = "{tmp_path / "profile"}"\n'
        "[[db.connections]]\n"
        'name = "local"\n'
        'plugin = "sqlite"\n'
        f'url = "sqlite:///{tmp_path / "udl.db"}"\n'
        "primary = true\n"
    )
    harness = Harness(tmp_path, databases=(SQLitePlugin,))
    cli = CLI(harness)

    initialized = cli("--config", config, "hub", "init")
    assert initialized.exit_code == 0, initialized.output
    assert "[hub]" in initialized.stdout

    calls: list[object] = []

    async def fake_login(*args: object, **kwargs: object) -> list[object]:
        calls.append((args, kwargs))
        return []

    monkeypatch.setattr(browser_commands, "browser_login", fake_login)
    signed_in = cli("--config", config, "browser", "login", "example.com")
    assert signed_in.exit_code == 0, signed_in.output
    assert calls


def test_a_loopback_hub_ignores_http_proxy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1")
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        result = cli("login", url, "--name", "prod", "--token", stdin=f"{KEY}\n")
    assert result.exit_code == 0, result.output


async def test_a_path_parameter_is_not_guessed_from_another_field() -> None:
    from pydantic import BaseModel

    from udl.core.operations import Operation, OperationRegistry

    class ThingRequest(BaseModel):
        name: str

    class ThingResponse(BaseModel):
        ok: bool

    async def thing_get(service: object, request: ThingRequest) -> ThingResponse:
        """Get a thing."""
        return ThingResponse(ok=True)

    op = Operation.of(thing_get, name="thing_get", title="Get thing")
    registry = OperationRegistry([op])
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={"paths": {"/things/{thing_id}": {"get": {"operationId": "thing_get"}}}},
            )
        return httpx.Response(200, json={"ok": True})

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
        operations=registry,
    )
    async with service:
        with pytest.raises(UDLError) as caught:
            await service.call("thing_get", {"name": "x"})
    assert "thing_id" in caught.value.message
    assert "/things/x" not in seen


@pytest.mark.parametrize(
    ("error_type", "phrase"),
    [
        (httpx.ConnectError, "Could not reach"),
        (httpx.ConnectTimeout, "Could not reach"),
        (httpx.PoolTimeout, "Could not reach"),
        (httpx.ProxyError, "Could not reach"),
        (httpx.UnsupportedProtocol, "Could not reach"),
        (httpx.ReadTimeout, "may have done"),
        (httpx.ReadError, "may have done"),
        (httpx.WriteTimeout, "may have done"),
        (httpx.WriteError, "may have done"),
        (httpx.RemoteProtocolError, "may have done"),
    ],
)
async def test_a_connection_error_says_whether_the_hub_may_have_done_it(
    error_type: type[httpx.HTTPError], phrase: str
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        raise error_type("")

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        with pytest.raises(UDLError) as caught:
            await service.call("get_status", {})
    assert phrase in caught.value.message


async def test_check_token_does_not_change_the_services_workspace() -> None:
    headers_seen: list[dict[str, str]] = []
    workspaces_seen: list[str | None] = []
    holder: list[RemoteService] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/status": {"get": {"operationId": "get_status"}}}}
            )
        headers_seen.append(dict(request.headers))
        workspaces_seen.append(holder[0].workspace)
        if request.headers.get("x-udl-workspace") == "other":
            return httpx.Response(401, json={"code": "unauthorized", "message": "wrong workspace"})
        return httpx.Response(200, json={"automations": "disabled"})

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        workspace="other",
        transport=httpx.MockTransport(handler),
    )
    holder.append(service)
    async with service:
        await service.check_token()
        assert service.workspace == "other"
    assert headers_seen[0].get("x-udl-workspace") == "other"
    assert "x-udl-workspace" not in headers_seen[1]
    assert workspaces_seen == ["other", "other"]


def test_a_typed_token_is_stripped(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    from types import SimpleNamespace

    import typer

    from udl.interfaces.cli.commands import remote as remote_commands

    def fake_prompt(*args: object, **kwargs: object) -> str:
        return "  secret-token  "

    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(typer, "prompt", fake_prompt)
    assert remote_commands._read_token() == "secret-token"  # pyright: ignore[reportPrivateUsage]


def test_remote_web_open_writes_a_0600_pair_file_with_the_hubs_full_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    from collections.abc import AsyncGenerator
    from contextlib import asynccontextmanager
    from datetime import timedelta
    from urllib.parse import urlparse

    from support.clock import FakeClock
    from udl.core.models import PairBrowserInfo

    class ImmediateClock(FakeClock):
        slept: list[timedelta]

        def __init__(self) -> None:
            super().__init__()
            self.slept = []

        async def sleep(self, delay: timedelta) -> None:
            self.slept.append(delay)

    clock = ImmediateClock()
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("UDL_HUB", "hub")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={"paths": {"/web/pairing": {"post": {"operationId": "pair_browser"}}}},
            )
        info = PairBrowserInfo(links=["/ui/pair#abc123"], expires_at=None)
        return httpx.Response(200, content=info.model_dump_json())

    @asynccontextmanager
    async def fake_open_remote(
        settings: object, make_service: object, name: str, workspace: str | None = None
    ) -> AsyncGenerator[RemoteService]:
        remote = RemoteService(
            RemoteHub(name="hub", url="https://hub.example.com"),
            "token",
            transport=httpx.MockTransport(handler),
            clock=clock,
        )
        async with remote:
            yield remote

    monkeypatch.setattr("udl.interfaces.remote.open_remote", fake_open_remote)
    harness = Harness(tmp_path)
    cli = CLI(harness)
    opened: list[str] = []

    def fake_open(target: str) -> bool:
        opened.append(target)
        path = Path(urlparse(target).path)
        assert path.stat().st_mode & 0o777 == 0o600
        assert "https://hub.example.com/ui/pair#abc123" in path.read_text()
        return True

    monkeypatch.setattr("webbrowser.open", fake_open)
    result = cli("web", "open")

    assert result.exit_code == 0, result.output
    assert len(opened) == 1
    assert "http" not in opened[0]
    assert "#" not in opened[0]
    assert "ui/pair#" not in " ".join(sys.argv)
    assert "ui/pair#" not in result.output
    assert clock.slept == [timedelta(seconds=30)]
    assert list(runtime.rglob("*.html")) == []


def test_the_read_timeout_is_the_requests_own_plus_30_seconds_or_ten_minutes() -> None:
    import asyncio

    from pydantic import BaseModel

    from udl.core.operations import Operation, OperationRegistry

    class ThingRequest(BaseModel):
        timeout: float | None = None

    class ThingResponse(BaseModel):
        ok: bool

    async def thing_get(service: object, request: ThingRequest) -> ThingResponse:
        """Get a thing."""
        return ThingResponse(ok=True)

    op = Operation.of(thing_get, name="thing_get", title="Get thing")
    registry = OperationRegistry([op])
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200, json={"paths": {"/things": {"get": {"operationId": "thing_get"}}}}
            )
        seen.append(dict(request.extensions["timeout"]))
        return httpx.Response(200, json={"ok": True})

    async def run() -> None:
        service = RemoteService(
            RemoteHub(name="prod", url="https://hub.example.com"),
            "secret-token",
            transport=httpx.MockTransport(handler),
            operations=registry,
        )
        async with service:
            await service.call("thing_get", ThingRequest(timeout=5))
            await service.call("thing_get", ThingRequest())

    asyncio.run(run())
    assert seen[0] == {"connect": 30.0, "read": 35.0, "write": 30.0, "pool": 30.0}
    assert seen[1] == {"connect": 30.0, "read": 600.0, "write": 30.0, "pool": 30.0}


def test_a_remote_run_leaves_current_principal_unset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import AsyncGenerator
    from contextlib import asynccontextmanager

    import typer
    from typer.testing import CliRunner

    from udl.interfaces.cli.common import Runtime, run
    from udl.people.principals import current_principal

    @asynccontextmanager
    async def fake_open_remote(
        settings: object, make_service: object, name: str, workspace: str | None = None
    ) -> AsyncGenerator[RemoteService]:
        yield RemoteService(RemoteHub(name="hub", url="https://hub.example.com"), "token")

    monkeypatch.setattr("udl.interfaces.remote.open_remote", fake_open_remote)
    harness = Harness(tmp_path)
    app = typer.Typer()

    from udl.interfaces.cli.common import CLIService

    @app.command()
    def check(ctx: typer.Context) -> None:
        async def work(service: CLIService) -> str:
            return "unset" if current_principal.get() is None else "set"

        typer.echo(run(ctx, work))

    runtime = Runtime(
        settings=harness.settings,
        make_service=harness.service,
        verbosity=0,
        hub="hub",
    )
    result = CliRunner().invoke(app, [], obj=runtime)
    assert result.exit_code == 0, result.output
    assert "unset" in result.output


def _has_secret_field(model: object) -> bool:
    from typing import get_args

    from pydantic import BaseModel

    seen: set[type[BaseModel]] = set()

    def walk(tp: object) -> bool:
        if isinstance(tp, type) and issubclass(tp, BaseModel):
            if tp in seen:
                return False
            seen.add(tp)
            return any(walk(field.annotation) for field in tp.model_fields.values())
        if tp is SecretStr:
            return True
        return any(walk(arg) for arg in get_args(tp))

    return isinstance(model, type) and issubclass(model, BaseModel) and walk(model)


async def test_every_operation_with_a_secret_sends_its_real_value() -> None:
    from pydantic import BaseModel
    from pydantic import SecretStr as Secret

    from udl.core.operations import operations
    from udl.integrations.models import ConnectAccountRequest
    from udl.plugins.ai.models import SetAIProviderRequest
    from udl.plugins.integrations.base import ConnectMethod
    from udl.plugins.secrets.models import SetToken

    secret_ops = {
        name
        for name, op in operations().items()
        if not op.hints.local and _has_secret_field(op.request)
    }
    cases: list[tuple[str, BaseModel, dict[str, object]]] = [
        (
            "connect_account",
            ConnectAccountRequest(
                integration="fake",
                name="work",
                method=ConnectMethod.TOKENS,
                tokens={"api_key": Secret("tok-123")},
            ),
            {"tokens": {"api_key": "tok-123"}},
        ),
        (
            "set_ai_provider",
            SetAIProviderRequest(name="local", plugin="fake", api_key=Secret("sk-123")),
            {"api_key": "sk-123"},
        ),
        (
            "set_onepassword_token",
            SetToken(token=Secret("ops-123")),
            {"token": "ops-123"},
        ),
    ]
    assert secret_ops == {name for name, _, _ in cases}

    paths: dict[str, dict[str, dict[str, object]]] = {}
    for name, _request, _expected in cases:
        op = operations()[name]
        assert op.api is not None
        assert op.api.path is not None
        paths.setdefault(op.api.path, {})[op.api.method.lower()] = {
            "operationId": name,
            "requestBody": {"content": {"application/json": {}}},
        }
    bodies: dict[str, dict[str, object]] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json={"paths": paths})
        body: dict[str, object] = json.loads(request.content)
        operation = next(
            (
                name
                for name, _request, _expected in cases
                if (api := operations()[name].api) is not None and api.path == request.url.path
            ),
            "",
        )
        bodies[operation] = body
        return httpx.Response(200, json={})

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        for name, request, expected in cases:
            with pytest.raises(UDLError):
                await service.call(name, request)
            sent = bodies[name]
            for key, value in expected.items():
                assert sent[key] == value, name
            assert "**********" not in json.dumps(sent), name


async def test_remote_connect_account_keeps_the_real_token_on_the_hub(keyed: Harness) -> None:
    from support.accounts import with_fake_integration
    from udl.integrations.models import ConnectAccountRequest
    from udl.plugins.integrations.base import ConnectMethod
    from udl.plugins.secrets.base import SecretRef

    with_fake_integration(keyed)
    app = create_app(keyed.settings, make_service=keyed.service)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        remote = RemoteService(
            RemoteHub(name="hub", url=BASE_URL),
            SecretStr(KEY),
            transport=transport,
        )
        async with remote:
            connection = await remote.connect_account(
                ConnectAccountRequest(
                    integration="fake",
                    name="work",
                    method=ConnectMethod.TOKENS,
                    tokens={"api_key": SecretStr("key-1234")},
                )
            )
    kept = await keyed.secrets.get(SecretRef.of("accounts", connection.account.id, "credentials"))
    assert kept is not None
    assert json.loads(kept.get_secret_value()) == {"api_key": "key-1234"}


async def test_remote_set_ai_provider_keeps_the_real_key_on_the_hub(keyed: Harness) -> None:
    from support.ai import DEFAULT_URL, FakeAI
    from udl.plugins.ai.models import SetAIProviderRequest
    from udl.plugins.registry import AI
    from udl.plugins.secrets.base import SecretRef

    keyed.registry.register(AI, FakeAI)
    app = create_app(keyed.settings, make_service=keyed.service)
    transport = httpx.ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        remote = RemoteService(
            RemoteHub(name="hub", url=BASE_URL),
            SecretStr(KEY),
            transport=transport,
        )
        async with remote:
            await remote.call(
                "set_ai_provider",
                SetAIProviderRequest(
                    name="local",
                    plugin="fake",
                    options={"url": DEFAULT_URL},
                    api_key=SecretStr("sk-secret"),
                ),
            )
    kept = await keyed.secrets.get(SecretRef.of("ai", "providers", "local", "api_key"))
    assert kept is not None
    assert kept.get_secret_value() == "sk-secret"


async def test_the_schema_and_limitless_requests_have_timeouts() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(dict(request.extensions["timeout"]))
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={"paths": {"/status": {"get": {"operationId": "get_status"}}}},
            )
        return httpx.Response(200, json={"automations": "disabled"})

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    async with service:
        await service._schema()  # pyright: ignore[reportPrivateUsage]
        await service._send(  # pyright: ignore[reportPrivateUsage]
            "GET", "/status", workspace=None, limits=None
        )
    assert seen[0] == {"connect": 30.0, "read": 30.0, "write": 30.0, "pool": 30.0}
    assert seen[1] == {"connect": 30.0, "read": 600.0, "write": 30.0, "pool": 30.0}


async def test_remote_web_open_removes_the_pair_file_when_interrupted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    from urllib.parse import urlparse

    from support.clock import FakeClock
    from udl.core.models import PairBrowserInfo
    from udl.interfaces.cli.commands.web import _open_browser  # pyright: ignore[reportPrivateUsage]

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    opened: list[str] = []

    def fake_open(target: str) -> bool:
        opened.append(target)
        return True

    monkeypatch.setattr("webbrowser.open", fake_open)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(
                200,
                json={"paths": {"/web/pairing": {"post": {"operationId": "pair_browser"}}}},
            )
        info = PairBrowserInfo(links=["/ui/pair#abc123"], expires_at=None)
        return httpx.Response(200, content=info.model_dump_json())

    clock = FakeClock()
    remote = RemoteService(
        RemoteHub(name="hub", url="https://hub.example.com"),
        "token",
        transport=httpx.MockTransport(handler),
        clock=clock,
    )
    async with remote:
        task = asyncio.create_task(_open_browser(remote))
        await clock.asleep(1)
        assert len(opened) == 1
        path = Path(urlparse(opened[0]).path)
        assert await asyncio.to_thread(path.exists)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert await asyncio.to_thread(lambda: list(runtime.rglob("*.html"))) == []


def _sample_value(annotation: object, name: str) -> object:
    """A value for a request field of `annotation`, for the every-field remote test."""
    import types
    from datetime import UTC, datetime, timedelta
    from enum import Enum
    from pathlib import Path
    from typing import Annotated, Any, Literal, Union, get_args, get_origin
    from uuid import UUID

    from pydantic import BaseModel, SecretStr
    from pydantic.types import AwareDatetime

    alias_value: object = getattr(annotation, "__value__", None)
    alias_name: object = getattr(annotation, "__name__", None)
    if alias_value is not None and isinstance(alias_name, str):
        if alias_name == "JsonValue":
            return "abc"
        return _sample_value(alias_value, name)
    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin is Annotated:
        return _sample_value(args[0], name)
    if origin in (Union, types.UnionType):
        options = [arg for arg in args if arg is not type(None)]
        return _sample_value(options[0], name)
    if origin in (list, set, frozenset):
        return [_sample_value(args[0], name)]
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            return (_sample_value(args[0], name),)
        return tuple(_sample_value(arg, name) for arg in args)
    if origin is dict:
        return {"key": _sample_value(args[1], name)}
    if origin is Literal:
        return args[0]
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return next(iter(annotation))
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        fields: dict[str, Any] = {
            field_name: _sample_value(info.annotation, field_name)
            for field_name, info in annotation.model_fields.items()
        }
        return annotation.model_construct(**fields)
    if annotation is str:
        if name == "email":
            return "a@example.com"
        if name == "timezone":
            return "UTC"
        if name == "cron":
            return "* * * * *"
        return "abc"
    if annotation is int:
        return 1
    if annotation is bool:
        return True
    if annotation is float:
        return 1.5
    if annotation is UUID:
        return UUID("00000000-0000-4000-8000-000000000001")
    if annotation is AwareDatetime or (
        isinstance(annotation, type) and issubclass(annotation, datetime)
    ):
        return datetime(2026, 1, 1, tzinfo=UTC)
    if isinstance(annotation, type) and issubclass(annotation, timedelta):
        return timedelta(seconds=90)
    if annotation is SecretStr:
        return SecretStr("secret-value")
    if annotation is Path:
        return Path("value")
    if annotation is Any or annotation is object:
        return "abc"
    raise AssertionError(f"no sample for {annotation!r} ({name})")


def _object_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _object_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _whole_secrets(value: object) -> object:
    """The JSON value with every masked SecretStr put back whole (the test fills them all
    with `secret-value`)."""
    if value == "**********":
        return "secret-value"
    if _object_dict(value):
        return {key: _whole_secrets(item) for key, item in value.items()}
    if _object_list(value):
        return [_whole_secrets(item) for item in value]
    return value


def _query_text(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value)
    return str(value)


async def test_every_nonlocal_operation_sends_every_field_whole(keyed: Harness) -> None:
    import re
    from datetime import timedelta
    from urllib.parse import quote

    from udl.core.operations import operations

    path_aliases = {"key": "site"}

    app = create_app(keyed.settings, make_service=keyed.service)
    schema: dict[str, Any] = app.openapi()
    routes: dict[str, tuple[str, str, dict[str, Any]]] = {}
    for path, methods in schema["paths"].items():
        for method, details in methods.items():
            operation_id = details.get("operationId")
            if isinstance(operation_id, str):
                routes[operation_id] = (path, method.upper(), details)

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/openapi.json":
            return httpx.Response(200, json=schema)
        requests.append(request)
        return httpx.Response(200, json={})

    service = RemoteService(
        RemoteHub(name="prod", url="https://hub.example.com"),
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    saw_timedelta = False
    async with service:
        for name, op in operations().items():
            if op.hints.local:
                continue
            assert name in routes, name
            values: dict[str, Any] = {
                field_name: _sample_value(info.annotation, field_name)
                for field_name, info in op.request.model_fields.items()
            }
            if any(isinstance(value, timedelta) for value in values.values()):
                saw_timedelta = True
            request = op.request.model_construct(**values)
            raw: object = request.model_dump(mode="json", by_alias=True)
            whole = _whole_secrets(raw)
            assert _object_dict(whole)
            expected: dict[str, object] = whole
            template, method, details = routes[name]
            parameters: list[dict[str, Any]] = details.get("parameters", [])
            query_names = {
                param["name"]
                for param in parameters
                if param.get("in") == "query" and isinstance(param.get("name"), str)
            }
            path_params = re.findall(r"{([^}:]+)(?::[^}]+)?}", template)
            path_fields: set[str] = set()
            expected_path = template
            for param in path_params:
                field = param if param in expected else path_aliases.get(param)
                assert field is not None, (name, param)
                assert field in expected, (name, param)
                path_fields.add(field)
                expected_path = expected_path.replace(
                    "{" + param + "}", quote(str(expected[field]), safe="")
                )
            before = len(requests)
            with suppress(UDLError):
                await service.call(name, request)
            assert len(requests) == before + 1, name
            sent = requests[-1]
            sent_path = sent.url.raw_path.decode().split("?", 1)[0]
            assert sent_path == expected_path, name
            body: dict[str, Any] = json.loads(sent.content) if sent.content else {}
            for field, value in expected.items():
                if field in path_fields:
                    continue
                if field in query_names:
                    if _object_list(value):
                        assert sent.url.params.get_list(field) == [
                            _query_text(item) for item in value
                        ], (name, field)
                    else:
                        assert sent.url.params.get(field) == _query_text(value), (name, field)
                else:
                    assert field in body, (name, field)
                    assert body[field] == value, (name, field)
            assert "**********" not in sent.content.decode(), name
    assert saw_timedelta

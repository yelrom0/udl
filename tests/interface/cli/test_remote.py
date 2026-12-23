"""
------------
- test_remote.py -
------------

The CLI against a hub: `udl login` keeps the hub's name and address in udl's own database and
its token in the secret store, and `udl --hub` runs the same operations over the hub's API.
"""

# System Imports
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# Package Imports
import httpx
import pytest
import uvicorn
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.cli import CLI
from support.interfaces import Harness
from udl.config import APISettings, DBConnectionConfig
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
        assert (await find_hub(harness.db, "prod")).url == "https://hub2.example.com"
        assert await delete_hub(harness.db, "prod") is True
        assert await find_hub(harness.db, "prod") is None
        assert await delete_hub(harness.db, "prod") is False
        assert not await harness.db.list_records(RemoteHub, RecordQuery())


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def served(tmp_path: Path) -> Iterator[str]:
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
    port = _free_port()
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
        logged_in = cli("login", url, "--name", "prod", stdin=f"{KEY}\n")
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


def test_a_local_operation_is_not_sent_to_the_hub(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", stdin=f"{KEY}\n").exit_code == 0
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
        assert cli("login", url, "--name", "prod", stdin=f"{KEY}\n").exit_code == 0
        result = cli("mcp", "--hub", "prod")

    assert result.exit_code == 0, result.output
    assert result.stdout == ""
    [(tools, config)] = seen
    assert "get_config" in tools
    assert config.settings is not None
    assert KEY not in result.output


def test_remote_commands_map_path_and_body_fields(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    cli = CLI(local)
    with served(tmp_path) as url:
        assert cli("login", url, "--name", "prod", stdin=f"{KEY}\n").exit_code == 0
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
        result = cli("login", url, "--name", "prod", stdin="not-the-key\n")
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
            assert deleted.deleted is False
            with pytest.raises(DoesNotExist):
                await remote.call("get_site", {"site": "example.com"})
            with pytest.raises(DoesNotExist):
                await remote.call("no_such_operation", {})
            document = await remote._schema()
            paths = {
                path: {
                    method: details
                    for method, details in methods.items()
                    if isinstance(details, dict) and details.get("operationId") != "get_status"
                }
                for path, methods in document.paths.items()
            }
            remote._openapi = document.model_copy(update={"paths": paths})
            with pytest.raises(UDLError) as caught:
                await remote.call("get_status", {})
            assert "hub" in str(caught.value)

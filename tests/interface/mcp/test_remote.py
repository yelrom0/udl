"""
----------------
- test_remote.py -
----------------

`udl mcp --hub NAME` serves a logged-in hub's tools over stdio through RemoteService, as the
token's user, within the token's scopes and workspaces; a missing or revoked token says to run
`udl login`.
"""

# System Imports
import asyncio
import json
import socket
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

# Package Imports
import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult

# Local Imports
from support.cli import CLI
from support.engine import registry
from support.interfaces import Harness
from udl.config import WebSettings
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.people.records import Membership, Role, User, UserStatus
from udl.people.tokens import AccessTokens
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Feature, Project, Task
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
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


@contextmanager
def hub_server(tmp_path: Path) -> Generator[tuple[str, dict[str, str]]]:
    """A real hub on a loopback port, with a hub admin and read/write tokens."""
    settings = _hub_settings(tmp_path)
    hub_harness = Harness(
        tmp_path / "hub",
        hub=settings,
        web=WebSettings(enabled=True),
        databases=(SQLitePlugin,),
    )
    hub_harness.registry.register(APPS, Orch)

    async def seed() -> dict[str, str]:
        manager = hub_manager(settings, registry(databases=(SQLitePlugin,)))
        await manager.connect()
        try:
            await manager.upsert_record(Workspace(name="default"))
            await manager.upsert_record(Workspace(name="other"))
            await manager.upsert_record(
                User(
                    handle="alice",
                    display_name="Alice",
                    email="alice@example.com",
                    status=UserStatus.ACTIVE,
                    hub_admin=True,
                )
            )
            await manager.upsert_record(
                Membership(user="alice", workspace="default", role=Role.ADMIN)
            )
            await manager.upsert_record(
                Membership(user="alice", workspace="other", role=Role.ADMIN)
            )
            tokens = AccessTokens(manager)
            read = await tokens.issue("alice", "read", scopes=("read",))
            write = await tokens.issue(
                "alice", "write", scopes=("read", "write"), workspaces=["default"]
            )
            return {"read": read.token, "write": write.token}
        finally:
            await manager.close()

    tokens = asyncio.run(seed())

    async def seed_workspace(db: Any) -> None:
        await db.upsert_record(Project(name="udl", title="udl"))
        await db.upsert_record(Feature(project="udl", key="1", title="One"))
        await db.upsert_record(Task(project="udl", feature="1", key="1.1", title="A task"))

    hub_harness.seed(seed_workspace)
    port = _free_port()
    app = create_app(hub_harness.settings, make_service=hub_harness.service)
    serving = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the test hub did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}", tokens
    finally:
        serving.should_exit = True
        thread.join(timeout=10)


def _login(local: Harness, url: str, token: str) -> None:
    result = CLI(local)("login", url, "--name", "prod", "--token", stdin=f"{token}\n")
    assert result.exit_code == 0, result.output
    assert token not in result.output


def _mcp_call(
    local: Harness,
    monkeypatch: pytest.MonkeyPatch,
    *args: str,
    tool: str,
    arguments: dict[str, Any],
) -> tuple[list[str], list[tuple[str, CallToolResult | str]]]:
    seen: list[tuple[list[str], list[tuple[str, CallToolResult | str]]]] = []

    async def run_stdio(server: MCPServer) -> None:
        names = [tool.name for tool in await server.list_tools()]
        try:
            answer = await server.call_tool(tool, arguments)
        except ToolError as e:
            seen.append((names, [(tool, str(e))]))
            return
        assert isinstance(answer, CallToolResult)
        seen.append((names, [(tool, answer)]))

    monkeypatch.setattr(MCPServer, "run_stdio_async", run_stdio)
    result = CLI(local)("mcp", *args)
    assert result.exit_code == 0, result.output
    [(names, calls)] = seen
    return names, calls


def test_a_read_token_answers_reads_and_is_refused_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["read"])
        names, calls = _mcp_call(
            local, monkeypatch, "--hub", "prod", tool="get_status", arguments={}
        )
        assert "get_status" in names
        _, read_answer = calls[0]
        assert isinstance(read_answer, CallToolResult)
        assert not read_answer.is_error, read_answer.content

        names, calls = _mcp_call(
            local,
            monkeypatch,
            "--hub",
            "prod",
            tool="delete_site",
            arguments={"site": "example.com"},
        )
        _, refused = calls[0]
        if isinstance(refused, CallToolResult):
            assert refused.is_error
            text = refused.content[0].text.lower()  # type: ignore[union-attr]
        else:
            text = refused.lower()
        assert "not allowed" in text or "needs a token" in text
        assert tokens["read"] not in text


def test_another_workspace_than_the_tokens_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["write"])
        _, calls = _mcp_call(
            local,
            monkeypatch,
            "--hub",
            "prod",
            "-W",
            "other",
            tool="get_status",
            arguments={},
        )
        _, refused = calls[0]
        if isinstance(refused, CallToolResult):
            assert refused.is_error
            text = refused.content[0].text  # type: ignore[union-attr]
        else:
            text = refused
        assert tokens["write"] not in text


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


async def _hub_mcp_call(
    url: str, token: str, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    import httpx

    headers = {"Authorization": f"Bearer {token}", **MCP_HEADERS}
    async with httpx.AsyncClient(base_url=url) as client:
        init = await client.post("/mcp", json=INITIALIZE, headers=headers)
        assert init.status_code == 200, init.text
        session = init.headers["mcp-session-id"]
        answer = await client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            headers={**headers, "mcp-session-id": session},
        )
        assert answer.status_code == 200, answer.text
        for block in answer.text.split("\n\n"):
            for line in block.splitlines():
                if line.startswith("data:"):
                    payload: dict[str, Any] = json.loads(line[5:].strip())
                    result: dict[str, Any] = payload["result"]
                    return result
        raise AssertionError(answer.text)


def test_orch_list_tasks_answers_as_on_the_hubs_own_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    local.registry.register(APPS, Orch)
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["read"])
        _, calls = _mcp_call(
            local,
            monkeypatch,
            "--hub",
            "prod",
            tool="orch_list_tasks",
            arguments={},
        )
        _, remote_answer = calls[0]
        assert isinstance(remote_answer, CallToolResult)
        assert not remote_answer.is_error, remote_answer.content
        own = asyncio.run(_hub_mcp_call(url, tokens["read"], "orch_list_tasks", {}))
        assert not own.get("isError"), own
        own_answer = own.get("structuredContent") or json.loads(own["content"][0]["text"])
        assert remote_answer.structured_content == own_answer
        assert remote_answer.structured_content["project"] == "udl"
        assert [task["key"] for task in remote_answer.structured_content["tasks"]] == ["1.1"]


def test_the_hubs_principal_is_the_tokens_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = Harness(tmp_path / "local")
    local.registry.register(APPS, Orch)
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["write"])
        _, calls = _mcp_call(
            local,
            monkeypatch,
            "--hub",
            "prod",
            tool="orch_add_note",
            arguments={
                "project": "udl",
                "owner_kind": "task",
                "owner": "1.1",
                "text": "from the remote",
                "note_kind": "progress",
            },
        )
        _, answer = calls[0]
        assert isinstance(answer, CallToolResult)
        assert not answer.is_error, answer.content
        _, calls = _mcp_call(
            local,
            monkeypatch,
            "--hub",
            "prod",
            tool="orch_get_task",
            arguments={"project": "udl", "key": "1.1"},
        )
        _, task_answer = calls[0]
        assert isinstance(task_answer, CallToolResult)
        assert not task_answer.is_error, task_answer.content
        notes = task_answer.structured_content["notes"]
        assert notes[-1]["author"] == "human:alice"
        assert notes[-1]["text"] == "from the remote"


def test_the_cli_runs_a_plugin_operation_through_the_hub(
    tmp_path: Path,
) -> None:
    import json

    local = Harness(tmp_path / "local")
    local.registry.register(APPS, Orch)
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["read"])
        result = CLI(local)("--hub", "prod", "orch", "tasks", "--json")
    assert result.exit_code == 0, result.output
    tasks = json.loads(result.stdout)
    assert tasks["project"] == "udl"
    assert [task["key"] for task in tasks["tasks"]] == ["1.1"]


def test_a_missing_token_names_udl_login(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    result = CLI(local)("mcp", "--hub", "prod")
    assert result.exit_code == 1
    assert "udl login" in result.output


def test_a_revoked_token_names_udl_login(tmp_path: Path) -> None:
    local = Harness(tmp_path / "local")
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["write"])
        settings = _hub_settings(tmp_path)

        async def revoke() -> None:
            manager = hub_manager(settings, registry(databases=(SQLitePlugin,)))
            await manager.connect()
            try:
                stored = await AccessTokens(manager).list()
                assert stored
                for token in stored:
                    assert await manager.delete_record(type(token), token.id)
            finally:
                await manager.close()

        asyncio.run(revoke())
        result = CLI(local)("mcp", "--hub", "prod")
        assert result.exit_code == 1
        assert "udl login" in result.output
        assert tokens["write"] not in result.output


def test_the_token_is_in_no_argv_or_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local = Harness(tmp_path / "local")
    seen_argv: list[list[str]] = []

    async def run_stdio(server: MCPServer) -> None:
        seen_argv.append(list(sys.argv))
        await server.list_tools()

    monkeypatch.setattr(MCPServer, "run_stdio_async", run_stdio)
    with hub_server(tmp_path) as (url, tokens):
        _login(local, url, tokens["read"])
        result = CLI(local)("mcp", "--hub", "prod")
    assert result.exit_code == 0, result.output
    assert tokens["read"] not in result.output
    assert all(tokens["read"] not in " ".join(argv) for argv in seen_argv)

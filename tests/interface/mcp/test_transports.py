"""
----------------------
- test_transports.py -
----------------------

Where the MCP server is served: `udl mcp` on stdin/stdout (the stdio loop is stood in for here),
and at /mcp in the API, behind its API key and Host check (tests/integration/test_servers.py
connects real clients to both)
"""

# System Imports
import json
import time
from pathlib import Path

# Package Imports
import pytest
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult
from pydantic import SecretStr

# Local Imports
from support.api import client_for
from support.cli import CLI
from support.interfaces import Harness
from support.operations import service_operations
from udl.config import APISettings
from udl.core.models import ConfigInfo
from udl.errors import ErrorCode, ErrorInfo
from udl.plugins.runners.base import McpEndpoint, SessionSpec
from udl.plugins.runners.claude_code import _mcp_config  # pyright: ignore[reportPrivateUsage]  (the runner's own)

INITIALIZE_PARAMS: dict[str, object] = {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": {"name": "test", "version": "1"},
}
INITIALIZE: dict[str, object] = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": INITIALIZE_PARAMS,
}
MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


def test_udl_mcp_serves_the_tools_on_stdio_on_its_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[tuple[list[str], ConfigInfo]] = []

    async def run_stdio(server: MCPServer) -> None:
        tools = [tool.name for tool in await server.list_tools()]
        config = await server.call_tool("get_config", {})
        assert isinstance(config, CallToolResult)
        served.append((tools, ConfigInfo.model_validate(config.structured_content)))

    monkeypatch.setattr(MCPServer, "run_stdio_async", run_stdio)
    config = tmp_path / "config.toml"
    config.write_text("max_per_site = 5\n")

    result = CLI(Harness(tmp_path))("--config", config, "mcp")

    assert result.exit_code == 0, result.output
    assert result.stdout == ""  # (stdout is the protocol's)
    [(tools, config)] = served
    assert tools == [name for name, op in service_operations().items() if op.hints.mcp]
    from udl.people.ai_setup import setup_for

    assert setup_for(base_url=None, workspace="default", hub=False).check_operation in tools
    assert config.settings.max_per_site == 5


async def test_the_api_serves_the_mcp_server_at_mcp(harness: Harness) -> None:
    async with client_for(harness) as client:
        response = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)

    assert response.status_code == 200
    assert '"name":"udl"' in response.text.replace(" ", "")


async def test_a_crafted_trace_header_in_a_message_does_not_hold_up_the_server(
    harness: Harness,
) -> None:
    """The SDK reads `_meta.traceparent` from every message, on the event loop. opentelemetry-api
    before 1.45.2 took quadratic time on this one (CVE-2026-126360): about 20 s for these 100 kB,
    in which udl answered nobody."""
    traceparent = f"00-{'1' * 32}-{'1' * 16}-01-{' ' * 100_000}\nx"
    params = {**INITIALIZE_PARAMS, "_meta": {"traceparent": traceparent}}

    async with client_for(harness) as client:
        started = time.perf_counter()
        response = await client.post(
            "/mcp", json={**INITIALIZE, "params": params}, headers=MCP_HEADERS
        )
        took = time.perf_counter() - started

    assert response.status_code == 200
    assert took < 5


async def test_the_mcp_server_at_mcp_needs_the_api_key(tmp_path: Path) -> None:
    harness = Harness(tmp_path, api=APISettings(api_key=SecretStr("s3cret")))
    async with client_for(harness) as client:
        refused = await client.post("/mcp", json=INITIALIZE, headers=MCP_HEADERS)
        allowed = await client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "X-API-Key": "s3cret"}
        )

    assert refused.status_code == 401
    assert ErrorInfo.model_validate(refused.json()).code is ErrorCode.UNAUTHORIZED
    assert allowed.status_code == 200


async def test_the_header_claude_codes_own_mcp_config_sends_is_accepted(
    tmp_path: Path,
) -> None:
    """The claude-code runner hands its harness a config file that carries
    `Authorization: Bearer <token>`; /mcp reads that as the API key. The two halves meet here, so
    a change to either side fails this test rather than an agent's tools."""
    harness = Harness(tmp_path, api=APISettings(api_key=SecretStr("s3cret")))
    spec = SessionSpec(
        cwd=str(tmp_path),
        mcp=McpEndpoint(url="http://127.0.0.1:8765/mcp", token=SecretStr("s3cret")),
    )
    config = json.loads(_mcp_config(spec))
    sent = config["mcpServers"]["udl"]["headers"]["Authorization"]

    async with client_for(harness) as client:
        response = await client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Authorization": sent}
        )

    assert response.status_code == 200
    assert '"name":"udl"' in response.text.replace(" ", "")


async def test_the_mcp_server_at_mcp_answers_only_requests_for_localhost(
    harness: Harness,
) -> None:
    async with client_for(harness) as client:
        response = await client.post(
            "/mcp", json=INITIALIZE, headers={**MCP_HEADERS, "Host": "evil.example"}
        )

    assert response.status_code == 421

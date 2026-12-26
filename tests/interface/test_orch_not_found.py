"""A hidden task and a missing one look the same over HTTP and MCP, and the log tells them apart."""

# System Imports
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Final

# Package Imports
import httpx
from fastapi import FastAPI
from pydantic import SecretStr

# Local Imports
from support.api import BASE_URL
from support.clock import FakeClock
from support.interfaces import Harness
from udl.audit.log import AuditLog
from udl.audit.models import AuditOutcome
from udl.config import APISettings, WebSettings
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.people.policy import Statement
from udl.people.records import CustomRole, Membership, Role, RoleBinding, User, UserStatus
from udl.people.tokens import AccessTokens
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Feature, Project, Task
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS, DATABASES

KEY = "s3cret"
MCP_HEADERS: Final = {"Accept": "application/json, text/event-stream"}
INITIALIZE: Final = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": BASE_URL,
        }
    )


@asynccontextmanager
async def hub_client(
    tmp_path: Path,
) -> AsyncGenerator[tuple[httpx.AsyncClient, Any, FastAPI]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
        audit={"enabled": True, "reads": True},
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    harness.registry.register(APPS, Orch)
    app = create_app(harness.settings, make_service=harness.service)
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client,
    ):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        yield client, hub, app


async def token_for(hub: Any, handle: str) -> str:
    issued = await AccessTokens(hub).issue(handle, "test", scopes=("read", "write"))
    return str(issued.token)


async def add_users(hub: Any, app: FastAPI) -> tuple[str, str]:
    await hub.upsert_record(User(handle="fay", display_name="Fay", status=UserStatus.ACTIVE))
    await hub.upsert_record(Membership(user="fay", workspace="default", role=Role.GUEST))
    await hub.upsert_record(
        CustomRole(
            workspace="default",
            name="feature-reader",
            statements=[
                Statement(
                    effect="allow",
                    permissions=("orch.read",),
                    resources=("feature:udl/F-1",),
                )
            ],
        )
    )
    await hub.upsert_record(
        RoleBinding(workspace="default", subject="user:fay", role="feature-reader")
    )
    await hub.upsert_record(User(handle="mia", display_name="Mia", status=UserStatus.ACTIVE))
    await hub.upsert_record(Membership(user="mia", workspace="default", role=Role.MEMBER))
    await hub.upsert_record(
        CustomRole(
            workspace="default",
            name="hidden-feature",
            statements=[
                Statement(
                    effect="deny",
                    permissions=("orch.read",),
                    resources=("feature:udl/F-2",),
                )
            ],
        )
    )
    await hub.upsert_record(
        RoleBinding(workspace="default", subject="user:mia", role="hidden-feature")
    )
    service = await app.state.workspace_services.get("default")
    records = AppRecords(service.db)
    await records.save(Project(name="udl", title="udl"))
    await records.save(Feature(project="udl", key="F-1", title="Mine", spec="Spec."))
    await records.save(Feature(project="udl", key="F-2", title="Hidden", spec="Spec."))
    await records.save(Task(project="udl", feature="F-1", key="F-1.1", title="Mine"))
    await records.save(Task(project="udl", feature="F-2", key="F-2.1", title="Hidden"))
    return await token_for(hub, "fay"), await token_for(hub, "mia")


def rpc_answer(response: httpx.Response) -> dict[str, Any]:
    if response.headers.get("content-type", "").startswith("application/json"):
        return response.json()
    for line in response.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line.removeprefix("data: "))
    raise AssertionError(f"no JSON-RPC answer in {response.text!r}")


async def mcp_session(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, str]:
    init = await client.post("/mcp", json=INITIALIZE, headers={**MCP_HEADERS, **headers})
    assert init.status_code == 200, init.text
    session_id = init.headers.get("mcp-session-id")
    assert session_id is not None
    return {**headers, **MCP_HEADERS, "mcp-session-id": session_id}


async def call_mcp_tool(
    client: httpx.AsyncClient, headers: dict[str, str], name: str, arguments: dict[str, Any]
) -> httpx.Response:
    return await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        headers=headers,
    )


async def test_a_hidden_task_and_a_missing_one_look_the_same_over_http_and_mcp(
    tmp_path: Path,
) -> None:
    async with hub_client(tmp_path) as (client, hub, app):
        guest, member = await add_users(hub, app)
        headers = {"Authorization": f"Bearer {guest}"}
        hidden = {"project": "udl", "key": "F-2.1"}
        missing = {"project": "udl", "key": "F-9.9"}

        answers: dict[str, httpx.Response] = {}
        for label, body in (("hidden", hidden), ("missing", missing)):
            answers[label] = await client.post("/plugins/orch/get_task", json=body, headers=headers)
        assert answers["hidden"].status_code == answers["missing"].status_code
        assert answers["hidden"].json() == answers["missing"].json()
        assert "hidden" not in answers["hidden"].text
        assert "hidden" not in answers["missing"].text

        session = await mcp_session(client, {"Authorization": f"Bearer {member}"})
        for body in (hidden, missing):
            called = await call_mcp_tool(client, session, "orch_get_task", body)
            assert called.status_code == 200, called.text
            result = rpc_answer(called)["result"]
            assert result.get("isError") is True
            assert "hidden" not in json.dumps(result)

        service = await app.state.workspace_services.get("default")
        entries = [
            one
            for one in await AuditLog(service.db, service.audit_log).entries()
            if one.action == "orch_get_task"
        ]
        assert [(one.request.get("key"), one.outcome) for one in entries] == [
            ("F-2.1", AuditOutcome.REFUSED),
            ("F-9.9", AuditOutcome.NOT_FOUND),
            ("F-2.1", AuditOutcome.REFUSED),
            ("F-9.9", AuditOutcome.NOT_FOUND),
        ]

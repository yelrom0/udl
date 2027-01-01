"""
------------------
- test_parity.py -
------------------

Every operation (udl.core.service.operations()) has a CLI command, an API route and an MCP tool,
named as planning/archive/01-core.md's Feature Matrix names them, and the interfaces offer
nothing else except the interface-only commands listed here
"""

# System Imports
import inspect
from collections.abc import Iterator
from typing import Any

# Package Imports
from typer.core import TyperGroup

# Local Imports
from udl.config import Settings
from udl.core.operations import operations
from udl.core.service import UDLService
from udl.hub.operations import hub_operations

# The Feature Matrices of planning/archive/01-core.md and planning/archive/planning.md: each
# operation's CLI command and API route (its MCP tool is named after the operation).
MATRIX: dict[str, tuple[str | tuple[str, ...], str]] = {
    "download": ("get", "POST /downloads"),
    "get_download": ("jobs show", "GET /downloads/{id}"),
    "list_downloads": ("history", "GET /downloads"),
    "cancel_download": ("jobs cancel", "DELETE /downloads/{id}"),
    "probe_url": ("probe", "POST /probe"),
    "list_sites": ("sites list", "GET /sites"),
    "get_site": ("sites show", "GET /sites/{key}"),
    "set_site_strategy": ("sites set", "PUT /sites/{key}/strategies"),
    "delete_site": ("sites rm", "DELETE /sites/{key}"),
    "suggest_chain": ("chain suggest", "POST /chains/suggest"),
    "test_chain": ("chain test", "POST /chains/test"),
    "set_site_chain": ("chain set", "PUT /sites/{key}/chain"),
    "import_chains": ("chain import", "POST /chains/import"),
    "export_chain": ("chain export", "GET /sites/{key}/chain"),
    "list_databases": ("db list", "GET /databases"),
    "sync_databases": ("db sync", "POST /databases/sync"),
    "list_plugins": ("plugins list", "GET /plugins"),
    "get_plugin_settings": ("plugins settings", "GET /plugins/{name}/settings"),
    "set_plugin_settings": ("plugins configure", "PUT /plugins/{name}/settings"),
    "get_config": ("config show", "GET /config"),
    "list_event_types": ("events types", "GET /event-types"),
    "list_events": ("events list", "GET /events"),
    "get_event": ("events show", "GET /events/{id}"),
    "emit_event": ("events emit", "POST /events"),
    "replay_event": ("events replay", "POST /events/{id}/replay"),
    "list_subscriptions": ("subs list", "GET /subscriptions"),
    "get_subscription": ("subs show", "GET /subscriptions/{name}"),
    "set_subscription": ("subs set", "PUT /subscriptions/{name}"),
    "test_subscription": ("subs test", "POST /subscriptions/test"),
    "delete_subscription": ("subs rm", "DELETE /subscriptions/{name}"),
    "list_actions": ("actions list", "GET /actions"),
    "get_action": ("actions show", "GET /actions/{name}"),
    "set_action": ("actions set", "PUT /actions/{name}"),
    "run_action": ("actions run", "POST /actions/{name}/run"),
    "delete_action": ("actions rm", "DELETE /actions/{name}"),
    "list_scripts": ("actions scripts", "GET /actions/scripts"),
    "list_runs": ("runs list", "GET /runs"),
    "get_run": ("runs show", "GET /runs/{id}"),
    "cancel_run": ("runs cancel", "DELETE /runs/{id}"),
    "get_status": ("status", "GET /status"),
    "list_schedules": ("schedules list", "GET /schedules"),
    "get_schedule": ("schedules show", "GET /schedules/{name}"),
    "set_schedule": ("schedules set", "PUT /schedules/{name}"),
    "run_schedule": ("schedules run", "POST /schedules/{name}/run"),
    "preview_schedule": ("schedules preview", "POST /schedules/preview"),
    "delete_schedule": ("schedules rm", "DELETE /schedules/{name}"),
    "list_accounts": ("accounts list", "GET /accounts"),
    "get_account": ("accounts show", "GET /accounts/{account}"),
    "connect_account": ("accounts add", "POST /accounts"),
    "set_account": ("accounts set", "PATCH /accounts/{account}"),
    "check_account": ("accounts check", "POST /accounts/{account}/check"),
    "disconnect_account": ("accounts rm", "DELETE /accounts/{account}"),
    "fetch_pages": ("fetch get", "POST /fetches"),
    "list_fetches": ("fetch list", "GET /fetches"),
    "get_fetch": ("fetch show", "GET /fetches/{id}"),
    "get_fetched_page": ("fetch page", "GET /fetches/pages/{id}"),
    "cancel_fetch": ("fetch cancel", "DELETE /fetches/{id}"),
    "retry_fetch": ("fetch retry", "POST /fetches/{id}/retry"),
    "list_challenges": ("fetch challenges", "GET /fetches/challenges"),
    "solve_challenges": ("fetch solve", "POST /fetches/challenges/solve"),
    "import_cookies": ("browser cookies import", "POST /browser/cookies"),
    "list_cookies": ("browser cookies list", "GET /browser/cookies"),
    "delete_cookies": ("browser cookies rm", "DELETE /browser/cookies/{site}"),
    "list_hosts": ("hosts list", "GET /hosts"),
    "set_host": ("hosts set", "PUT /hosts"),
    "delete_host": ("hosts rm", "DELETE /hosts/{host}"),
    "check_host": ("hosts check", "POST /hosts/{host}/check"),
    "list_ai_providers": ("ai providers list", "GET /ai/providers"),
    "set_ai_provider": ("ai providers set", "PUT /ai/providers"),
    "delete_ai_provider": ("ai providers rm", "DELETE /ai/providers/{provider}"),
    "list_ai_models": ("ai models", "GET /ai/models"),
    "get_secrets_status": ("secrets status", "GET /secrets"),
    "set_onepassword_token": ("secrets onepassword login", "PUT /secrets/onepassword"),
    "pair_browser": ("web pair", "POST /web/pairing"),
    "list_browsers": ("web browsers", "GET /web/browsers"),
    "forget_browser": ("web forget", "DELETE /web/browsers/{id}"),
    "list_workspaces": ("workspaces", "GET /hub/workspaces"),
    "get_workspace": ("workspaces show", "GET /hub/workspaces/{name}"),
    "create_workspace": ("workspaces create", "POST /hub/workspaces"),
    "rename_workspace": ("workspaces rename", "POST /hub/workspaces/{name}/rename"),
    "suspend_workspace": ("workspaces suspend", "POST /hub/workspaces/{name}/suspend"),
    "resume_workspace": ("workspaces resume", "POST /hub/workspaces/{name}/resume"),
    "delete_workspace": ("workspaces rm", "DELETE /hub/workspaces/{name}"),
    "export_workspace": ("workspaces export", "POST /hub/workspaces/{name}/export"),
    "import_workspace": ("workspaces import", "POST /hub/workspaces/import"),
    "get_hub_status": ("hub status", "GET /hub/status"),
    "get_me": ("me", "GET /hub/me"),
    "list_users": ("users", "GET /hub/users"),
    "get_user": ("users show", "GET /hub/users/{user}"),
    "invite_user": ("users invite", "POST /hub/invites"),
    "list_invites": ("users invites", "GET /hub/invites"),
    "revoke_invite": (
        "users revoke-invite",
        "DELETE /hub/invites/{invite_id}",
    ),
    "set_membership": ("users set-role", "PUT /hub/members/{user}"),
    "remove_member": ("users rm", "DELETE /hub/members/{user}"),
    "list_groups": ("groups", "GET /groups"),
    "get_group": ("groups show", "GET /groups/{name}"),
    "set_group": ("groups set", "PUT /groups/{name}"),
    "delete_group": ("groups rm", "DELETE /groups/{name}"),
    "add_to_group": ("groups add", "POST /groups/{name}/members"),
    "remove_from_group": ("groups remove", "DELETE /groups/{name}/members/{member}"),
    "disable_user": ("users disable", "POST /hub/users/{user}/disable"),
    "enable_user": ("users enable", "POST /hub/users/{user}/enable"),
    "set_hub_admin": ("users hub-admin", "PUT /hub/users/{user}/hub-admin"),
    "reset_sign_in": ("users reset-sign-in", "POST /hub/users/{user}/reset-sign-in"),
    "list_sign_in_locks": ("users locks", "GET /hub/sign-in-locks"),
    "reset_sign_in_lock": ("users unlock", "POST /hub/sign-in-locks/reset"),
    "list_my_sessions": ("sessions", "GET /hub/sessions"),
    "list_access_notices": ("notices", "GET /hub/notices"),
    "mark_access_notices_seen": ("notices seen", "POST /hub/notices/seen"),
    "revoke_session": ("sessions revoke", "DELETE /hub/sessions/{session_id}"),
    "list_tokens": ("tokens", "GET /hub/tokens"),
    "create_token": ("tokens create", "POST /hub/tokens"),
    "revoke_token": ("tokens rm", "DELETE /hub/tokens/{token_id}"),
    "list_oauth_grants": ("oauth", "GET /hub/oauth/grants"),
    "revoke_oauth_grant": ("oauth revoke-grant", "DELETE /hub/oauth/grants/{grant_id}"),
    "list_oauth_clients": ("oauth clients", "GET /hub/oauth/clients"),
    "delete_oauth_client": ("oauth delete-client", "DELETE /hub/oauth/clients"),
    "set_oauth_client": (
        ("oauth approve", "oauth refuse"),
        "PATCH /hub/oauth/clients",
    ),
    "get_audit_status": ("audit", "GET /hub/audit"),
    "set_audit_enabled": (("audit on", "audit off"), "POST /hub/audit"),
    "get_audit_entry": ("audit show", "GET /hub/audit/entries/{seq}"),
    "set_audit_choices": ("audit record", "POST /hub/audit/choices"),
    "list_roles": ("roles", "GET /roles"),
    "set_role": ("roles set", "PUT /roles/{name}"),
    "delete_role": ("roles rm", "DELETE /roles/{name}"),
    "list_bindings": ("bindings", "GET /bindings"),
    "bind_role": ("bindings add", "POST /bindings"),
    "unbind_role": ("bindings rm", "DELETE /bindings"),
    "set_access_rule": ("rules set", "PUT /rules"),
    "delete_access_rule": ("rules rm", "DELETE /rules/{rule_id}"),
}

# (The audit log's operations are the hub's, and a standalone udl serves them too.)
AUDIT_OPERATIONS = {
    "get_audit_status",
    "set_audit_enabled",
    "get_audit_entry",
    "set_audit_choices",
}

# Interface-only, so exempt: they run the other interfaces, need a browser on the user's
# machine, or ask the user (the wizard, which runs suggest_chain, test_chain and set_site_chain).
CLI_ONLY = {
    "serve",
    "mcp",
    "service install",
    "service uninstall",
    "browser login",
    "chain wizard",
    "web open",
    "hub init",
    "login",
    "logout",
    "audit verify",
    "setup",
}
# A job's events, and the events and runs, as they happen (SSE): streams, not operations.
API_ONLY = {
    "GET /downloads/{id}/events": "download_events",
    "GET /events/stream": "events_stream",
    # (One agent's session, as it happens, 27.9: a stream is not an operation, as the events'
    # is not.)
    "GET /orch/sessions/{session}/stream": "orch_session_stream",
    # (A chat's turns, as they happen, 27.11: a stream is not an operation either.)
    "GET /orch/chats/{chat}/stream": "orch_chat_stream",
}


def test_the_matrix_lists_every_operation() -> None:
    assert set(MATRIX) == set(operations()) | set(hub_operations())


# ---------------------------------------------------------------------------------------------
# The CLI
# ---------------------------------------------------------------------------------------------


def _commands(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[str, Any]]:
    # (Typer's commands are its own Click's, which it does not export.)
    if isinstance(command, TyperGroup):
        if path and getattr(command, "callback", None) is not None:
            yield " ".join(path), command
        for name, sub in command.commands.items():
            yield from _commands(sub, (*path, name))
    else:
        yield " ".join(path), command


def test_every_operation_has_its_cli_command() -> None:
    import typer.main

    from udl.interfaces.cli.app import app
    from udl.interfaces.cli.common import operation_of

    found = {
        path: operation_of(inspect.unwrap(command.callback)) if command.callback else None
        for path, command in _commands(typer.main.get_command(app))
    }

    assert {path: op for path, op in found.items() if op} == {
        cli: op
        for op, (clis, _) in MATRIX.items()
        for cli in (clis if isinstance(clis, tuple) else (clis,))
    }
    assert {path for path, op in found.items() if op is None} == CLI_ONLY


# ---------------------------------------------------------------------------------------------
# The API
# ---------------------------------------------------------------------------------------------


def _api_operations(app: Any) -> dict[str, str]:
    from udl.core.operations import route

    # (The documented routes, from the OpenAPI schema: its operationIds are the operations'.)
    paths = app.openapi()["paths"]
    found = {
        f"{method.upper()} {path}": details["operationId"]
        for path, methods in paths.items()
        for method, details in methods.items()
    }
    # (A plugin's routes are generated from its operations, as /plugins/<plugin>/<op> or, for an
    # integration's, /integrations/<integration>/<op>: tests/interface/test_generated.py tries
    # them, over a test plugin, on all three interfaces.)
    added = {op.name: op for op in app.state.service.operations if op.namespace is not None}
    assert {f"{route(op).method.upper()} {route(op).path}": name for name, op in added.items()} == {
        path: op for path, op in found.items() if op in added
    }
    return {path: op for path, op in found.items() if op not in added}


def test_every_operation_has_its_api_route() -> None:
    from udl.interfaces.api.app import create_app

    defaults = Settings()
    standalone = create_app(defaults)
    assert (
        _api_operations(standalone)
        == {
            api: op
            for op, (_, api) in MATRIX.items()
            if op not in hub_operations() or op in AUDIT_OPERATIONS
        }
        | API_ONLY
    )

    hub = create_app(
        defaults.model_copy(update={"hub": defaults.hub.model_copy(update={"enabled": True})})
    )
    assert _api_operations(hub) == {api: op for op, (_, api) in MATRIX.items()} | API_ONLY


def test_the_hub_app_has_no_route_twice_and_its_schema_answers() -> None:
    from fastapi.testclient import TestClient

    from udl.interfaces.api.app import create_app

    defaults = Settings()
    hub = create_app(
        defaults.model_copy(update={"hub": defaults.hub.model_copy(update={"enabled": True})})
    )
    seen: set[tuple[str, str]] = set()
    for route in hub.routes:
        methods = getattr(route, "methods", None) or ()
        path = getattr(route, "path", "")
        for method in methods:
            key = (method, path)
            assert key not in seen, f"{method} {path} is registered twice"
            seen.add(key)
    client = TestClient(hub, base_url="http://localhost:8765")
    try:
        assert client.get("/openapi.json").status_code == 200
    finally:
        client.close()


# ---------------------------------------------------------------------------------------------
# The MCP server
# ---------------------------------------------------------------------------------------------


async def test_every_operation_has_its_mcp_tool() -> None:
    from udl.interfaces.mcp.server import create_server

    def no_service() -> UDLService:
        raise AssertionError("listing the tools needs no service")

    server = create_server(no_service)
    assert {tool.name for tool in await server.list_tools()} == {
        op.name for op in operations().values() if op.hints.mcp
    }

    hub_server = create_server(no_service, hub_operations=lambda: None)
    assert {tool.name for tool in await hub_server.list_tools()} == {
        op.name
        for op in [*operations().values(), *hub_operations().values()]
        if op.hints.mcp and not op.hints.browser_only
    }

"""
------------------------------
- test_account_file_only.py -
------------------------------

An account option marked `FileOnly` may be given by the server's own key or by a person signed
in through the browser when the account is connected, and changed later only by the server's own
key; never over MCP or by an automation.
"""

# System Imports
import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

# Package Imports
import pytest
from pydantic import BaseModel, Field, HttpUrl, JsonValue, SecretStr
from pydantic.fields import FieldInfo

# Local Imports
from support.accounts import connected
from support.integrations import FakeAccountOptions, FakeIntegration, FakeTokens
from support.interfaces import Harness
from udl.audit.log import AuditLog
from udl.audit.models import AuditOutcome
from udl.automations.events import EventRecord
from udl.core.operations import Caller, current_caller
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import NotAllowed
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.integrations.base import (
    AccountIdentity,
    AccountStatus,
    ConnectMethod,
    Integration,
)
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import INTEGRATIONS, PluginRegistry
from udl.plugins.settings import FileOnly, is_file_only


class FileOnlyAccountOptions(FakeAccountOptions):
    endpoint: Annotated[str, FileOnly(), Field(pattern=r"^https://")] = "https://api.example.test"
    """Where the fake service's API is."""


class FileOnlyIntegration(FakeIntegration):
    name = "fileonly"
    title = "FileOnly"
    account_model = FileOnlyAccountOptions


class RequiredAccountOptions(FakeAccountOptions):
    tenant: str
    endpoint: Annotated[str, FileOnly(), Field(pattern=r"^https://")] = "https://api.example.test"
    """Where the fake service's API is."""


class RequiredIntegration(FakeIntegration):
    name = "required"
    title = "Required"
    account_model = RequiredAccountOptions


class HttpUrlAccountOptions(FakeAccountOptions):
    endpoint: Annotated[HttpUrl, FileOnly()] = HttpUrl("https://api.example.test/")
    """Where the fake service's API is."""


class HttpUrlIntegration(FakeIntegration):
    name = "httpurl"
    title = "HttpUrl"
    account_model = HttpUrlAccountOptions


def _file_only_fields(plugin: type[Integration[Any, Any]]) -> list[str]:
    model = getattr(plugin, "account_model", None)
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        return []
    return sorted(name for name, field in model.model_fields.items() if is_file_only(field))


def _file_only_plugins() -> list[type[Integration[Any, Any]]]:
    registry = PluginRegistry.discover(builtin_only=True)
    found = [
        plugin
        for info, plugin in registry.entries()
        if info.kind == INTEGRATIONS.group and _file_only_fields(plugin)
    ]
    assert found, "no integration with a FileOnly account option was found"
    return found


PLUGINS = _file_only_plugins()


def _another_value(field: FieldInfo) -> JsonValue:
    default = field.get_default(call_default_factory=True)
    if isinstance(default, str):
        return f"{default.rstrip('/')}/changed" if default else "changed"
    if isinstance(default, Path):
        return "changed"
    if isinstance(default, bool):
        return not default
    if isinstance(default, int):
        return default + 1
    if isinstance(default, list):
        return [*default, "changed"]
    return "changed"


def _options_with_changed_field(
    plugin: type[Integration[Any, Any]],
) -> tuple[str, JsonValue]:
    model = plugin.account_model
    name = _file_only_fields(plugin)[0]
    return name, _another_value(model.model_fields[name])


def _default_options(
    plugin: type[Integration[Any, Any]],
) -> JsonObject:
    return plugin.account_model().model_dump(mode="json")


@contextlib.asynccontextmanager
async def _as(who: Principal | None, via: Caller | None) -> AsyncGenerator[None]:
    principal = current_principal.set(who)
    caller = current_caller.set(via)
    try:
        yield
    finally:
        current_caller.reset(caller)
        current_principal.reset(principal)


def _who(caller: str) -> tuple[Principal | None, Caller | None]:
    if caller == "server_key":
        return Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.CLI), Caller.CLI
    if caller == "browser_person":
        return Principal(kind=PrincipalKind.USER, name="alice", via=Caller.API), Caller.API
    if caller == "personal_token":
        return (
            Principal(
                kind=PrincipalKind.USER,
                name="alice",
                scopes=frozenset({"admin", "write", "read"}),
                via=Caller.API,
            ),
            Caller.API,
        )
    if caller == "mcp_chat":
        return (
            Principal(
                kind=PrincipalKind.CHAT,
                name="user:owner",
                chat=uuid4(),
                via=Caller.MCP,
            ),
            Caller.MCP,
        )
    if caller == "agent":
        return (
            Principal(
                kind=PrincipalKind.AGENT,
                name="bot",
                role="implementer",
                via=Caller.API,
            ),
            Caller.API,
        )
    if caller == "owner_over_mcp":
        return Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.MCP), Caller.MCP
    if caller == "automation_owner":
        return (
            Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.AUTOMATION),
            Caller.AUTOMATION,
        )
    if caller == "automation_user":
        return (
            Principal(kind=PrincipalKind.USER, name="alice", via=Caller.AUTOMATION),
            Caller.AUTOMATION,
        )
    if caller == "automation_person":
        return (
            Principal(
                kind=PrincipalKind.SYSTEM,
                name="automation",
                via=Caller.AUTOMATION,
                on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
            ),
            Caller.AUTOMATION,
        )
    if caller == "owner_via_none_api":
        return Principal(kind=PrincipalKind.OWNER, name="owner"), Caller.API
    if caller == "owner_via_none_mcp":
        return Principal(kind=PrincipalKind.OWNER, name="owner"), Caller.MCP
    if caller == "owner_via_none_automation":
        return Principal(kind=PrincipalKind.OWNER, name="owner"), Caller.AUTOMATION
    if caller == "none_over_mcp":
        return None, Caller.MCP
    raise AssertionError(f"unknown caller {caller}")


CALLERS = [
    ("server_key", True, True),
    ("browser_person", False, True),
    ("personal_token", False, False),
    ("mcp_chat", False, False),
    ("agent", False, False),
    ("owner_over_mcp", False, False),
    ("automation_owner", False, False),
    ("automation_user", False, False),
    ("automation_person", False, False),
    ("owner_via_none_api", True, True),
    ("owner_via_none_mcp", False, False),
    ("owner_via_none_automation", False, False),
    ("none_over_mcp", False, False),
]


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    return Harness(tmp_path)


def _patch_plugin(plugin: type[Integration[Any, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plugin, "connect", (ConnectMethod.NONE,))

    async def identify(cls: object, credentials: object, options: object) -> AccountIdentity:
        del cls, credentials, options
        return AccountIdentity(id="id-work", display="work@example.test")

    monkeypatch.setattr(plugin, "identify", identify)


@pytest.mark.parametrize("plugin", PLUGINS, ids=lambda plugin: plugin.name)
@pytest.mark.parametrize(("caller", "set_allowed", "connect_allowed"), CALLERS)
async def test_a_file_only_account_option_follows_the_rule(
    plugin: type[Integration[Any, Any]],
    caller: str,
    set_allowed: bool,
    connect_allowed: bool,
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_plugin(plugin, monkeypatch)
    harness.registry.register(INTEGRATIONS, plugin)
    who, via = _who(caller)
    field, value = _options_with_changed_field(plugin)

    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=plugin.name,
            options=_default_options(plugin),
        )
        async with _as(who, via):
            if set_allowed:
                changed = await service.accounts.change(
                    SetAccountRequest(account=f"{plugin.name}:work", options={field: value})
                )
                assert changed.options[field] == value
            else:
                with pytest.raises(NotAllowed) as refused:
                    await service.accounts.change(
                        SetAccountRequest(account=f"{plugin.name}:work", options={field: value})
                    )
                assert field in refused.value.message
                assert "server's own key only" in refused.value.message
                assert "widens what udl reaches, so no API client or AI may change it" in (
                    refused.value.hint or ""
                )
                kept = await service.accounts.get(f"{plugin.name}:work")
                assert kept.options[field] != value

            request = ConnectAccountRequest(
                integration=plugin.name,
                name="other",
                method=ConnectMethod.NONE,
                options={field: value},
            )
            if connect_allowed:
                connection = await service.accounts.connect(request)
                assert connection.account.options[field] == value
            else:
                with pytest.raises(NotAllowed) as refused:
                    await service.accounts.connect(request)
                assert field in refused.value.message
                assert (
                    "is set by the server's own key or a signed-in person in the browser"
                    in refused.value.message
                )
                assert await service.accounts.find(plugin.name, "other") is None


async def test_changing_a_file_only_option_asks_for_reconnecting_an_account_with_credentials(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_plugin(FileOnlyIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, FileOnlyIntegration)
    async with harness.service() as service:
        account = await connected(
            service,
            name="work",
            integration=FileOnlyIntegration.name,
            method=ConnectMethod.TOKENS,
            credentials=FakeTokens(api_key=SecretStr("secret")),
            options=_default_options(FileOnlyIntegration),
        )
        async with _as(
            Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.CLI), Caller.CLI
        ):
            changed = await service.accounts.change(
                SetAccountRequest(
                    account=f"{FileOnlyIntegration.name}:work",
                    options={"endpoint": "https://elsewhere.example.test"},
                )
            )

        assert changed.status is AccountStatus.NEEDS_REAUTH
        assert changed.last_error is not None
        assert changed.last_error.code == "reauth_required"
        assert "connected again" in changed.last_error.message
        events = await service.db.list_records(
            EventRecord, RecordQuery(where={"type": "udl.account.needs_reauth"})
        )
        assert [event.data["account"] for event in events] == [account.ref]


async def test_changing_a_file_only_option_without_credentials_keeps_the_account_connected(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_plugin(FileOnlyIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, FileOnlyIntegration)
    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=FileOnlyIntegration.name,
            method=ConnectMethod.NONE,
            options=_default_options(FileOnlyIntegration),
        )
        async with _as(
            Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.CLI), Caller.CLI
        ):
            changed = await service.accounts.change(
                SetAccountRequest(
                    account=f"{FileOnlyIntegration.name}:work",
                    options={"endpoint": "https://elsewhere.example.test"},
                )
            )

        assert changed.status is AccountStatus.CONNECTED
        assert changed.last_error is None


async def test_a_file_only_change_works_for_an_account_model_with_a_required_field(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_plugin(RequiredIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, RequiredIntegration)
    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=RequiredIntegration.name,
            method=ConnectMethod.NONE,
            options={"tenant": "t1", "endpoint": "https://old.example.test"},
        )
        async with _as(
            Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.CLI), Caller.CLI
        ):
            changed = await service.accounts.change(
                SetAccountRequest(
                    account=f"{RequiredIntegration.name}:work",
                    options={"endpoint": "https://new.example.test"},
                )
            )

        assert changed.options["endpoint"] == "https://new.example.test"
        assert changed.options["tenant"] == "t1"


async def test_stored_options_that_are_not_valid_can_be_set_right_by_the_server_key(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_plugin(FileOnlyIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, FileOnlyIntegration)
    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=FileOnlyIntegration.name,
            method=ConnectMethod.NONE,
            options={"endpoint": "not-a-url", "label": "work"},
        )
        async with _as(
            Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.CLI), Caller.CLI
        ):
            changed = await service.accounts.change(
                SetAccountRequest(
                    account=f"{FileOnlyIntegration.name}:work",
                    options={"endpoint": "https://fixed.example.test"},
                )
            )

        assert changed.options["endpoint"] == "https://fixed.example.test"


async def test_invalid_stored_non_file_only_option_can_be_changed_by_anyone_who_may_change_accounts(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_plugin(GitHubIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=GitHubIntegration.name,
            method=ConnectMethod.NONE,
            options={"repos": ["not a repo"], "api_url": "https://api.github.com"},
        )
        who = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            scopes=frozenset({"admin", "write", "read"}),
            via=Caller.API,
        )
        async with _as(who, Caller.API):
            changed = await service.accounts.change(
                SetAccountRequest(
                    account=f"{GitHubIntegration.name}:work",
                    options={"repos": ["acme/widgets"]},
                )
            )

        assert changed.options["repos"] == ["acme/widgets"]
        assert changed.options["api_url"] == "https://api.github.com"


async def test_the_same_http_url_without_its_last_slash_is_not_a_change(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_plugin(HttpUrlIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, HttpUrlIntegration)
    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=HttpUrlIntegration.name,
            method=ConnectMethod.NONE,
            options={"endpoint": "https://api.example.test"},
        )
        who = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            scopes=frozenset({"admin", "write", "read"}),
            via=Caller.API,
        )
        async with _as(who, Caller.API):
            changed = await service.accounts.change(
                SetAccountRequest(
                    account=f"{HttpUrlIntegration.name}:work",
                    options={"endpoint": "https://api.example.test/"},
                )
            )

        assert changed.status is AccountStatus.CONNECTED
        assert str(changed.options["endpoint"]).rstrip("/") == "https://api.example.test"


async def test_a_file_only_refusal_through_service_call_leaves_an_audit_entry(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(harness.tmp_path, audit={"enabled": True})
    _patch_plugin(FileOnlyIntegration, monkeypatch)
    harness.registry.register(INTEGRATIONS, FileOnlyIntegration)
    who, via = _who("personal_token")
    async with harness.service() as service:
        await connected(
            service,
            name="work",
            integration=FileOnlyIntegration.name,
            options=_default_options(FileOnlyIntegration),
        )
        async with _as(who, via):
            with pytest.raises(NotAllowed):
                await service.call(
                    "set_account",
                    SetAccountRequest(
                        account=f"{FileOnlyIntegration.name}:work",
                        options={"endpoint": "https://elsewhere.example.test"},
                    ),
                )
            entries = list(await AuditLog(service.db, service.audit_log).entries())
            assert entries[-1].action == "set_account"
            assert entries[-1].outcome is AuditOutcome.REFUSED

            with pytest.raises(NotAllowed):
                await service.call(
                    "connect_account",
                    ConnectAccountRequest(
                        integration=FileOnlyIntegration.name,
                        name="other",
                        method=ConnectMethod.NONE,
                        options={"endpoint": "https://elsewhere.example.test"},
                    ),
                )
            entries = list(await AuditLog(service.db, service.audit_log).entries())
            assert entries[-1].action == "connect_account"
            assert entries[-1].outcome is AuditOutcome.REFUSED

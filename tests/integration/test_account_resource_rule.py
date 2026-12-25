"""A deny rule on one GitHub account hides its signing key and stops making one for it."""

# System Imports
import hashlib
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.accounts import connected
from support.clock import FakeClock
from support.github import BASE
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.errors import DoesNotExist
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import AccessRule, Membership, PersonSession, Role, User, UserStatus
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.integrations.base import ConnectMethod
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import DATABASES, INTEGRATIONS


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": "http://localhost:8765",
        }
    )


@asynccontextmanager
async def hub_service(tmp_path: Path) -> AsyncGenerator[tuple[UDLService, DBManager]]:
    harness = Harness(
        tmp_path,
        clock=FakeClock(),
        api=APISettings(),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    app = create_app(harness.settings, make_service=harness.service)
    async with app.router.lifespan_context(app):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        service = await app.state.workspace_services.get("default")
        yield service, hub


async def call_as(
    service: UDLService, who: Principal, name: str, body: dict[str, object]
) -> BaseModel:
    token = current_principal.set(who)
    try:
        return await service.call(name, body)
    finally:
        current_principal.reset(token)


async def test_a_deny_rule_on_one_account_hides_its_key_and_stops_making_one(
    tmp_path: Path,
) -> None:
    async with hub_service(tmp_path) as (service, hub):
        alice = await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user="alice", workspace="default", role=Role.ADMIN))
        await hub.upsert_record(
            AccessRule(
                workspace="default",
                subject="user:alice",
                statement=Statement(
                    effect="deny",
                    permissions=("github.read", "github.admin"),
                    resources=("account:github:work",),
                ),
                reason="This account is hidden.",
            )
        )
        for name in ("work", "other"):
            await connected(
                service,
                name,
                integration="github",
                method=ConnectMethod.NONE,
                options={"repos": [], "api_url": BASE},
            )
        sid = uuid4()
        now = service.clock.now()
        await hub.upsert_record(
            PersonSession(
                id=sid,
                user="alice",
                user_id=alice.id,
                token_hash=hashlib.sha256(sid.bytes).hexdigest(),
                expires_at=now + timedelta(hours=12),
                last_seen_at=now,
                confirmed_at=now,
            )
        )
        who = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            user_id=alice.id,
            workspace="default",
            credential=str(sid),
        )

        with pytest.raises(DoesNotExist):
            await call_as(service, who, "github_signing_key", {"account": "github:work"})
        with pytest.raises(DoesNotExist):
            await call_as(service, who, "github_make_signing_key", {"account": "github:work"})
        hidden = await service.call("github_signing_key", {"account": "github:work"})
        assert hidden.model_dump()["public_key"] is None

        shown = await call_as(service, who, "github_signing_key", {"account": "github:other"})
        assert shown.model_dump()["public_key"] is None
        made = await call_as(service, who, "github_make_signing_key", {"account": "github:other"})
        assert str(made.model_dump()["public_key"]).startswith("ssh-ed25519 AAAA")

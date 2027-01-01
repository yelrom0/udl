"""
------------------------------
- test_read_only_ceiling.py -
------------------------------

A chat or an @ answer with a read-only project principal is still held under the person's
rights: a deny rule on a task hides it from the chat's tools and the answer's token, and when
the person loses the project the next call with the token is refused.
"""

# System Imports
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.interfaces import Harness
from udl.config import APISettings, WebSettings
from udl.core.operations import Touches
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.people.grants import ceiling_for, permitted
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import AccessRule, Membership, Role, User, UserStatus
from udl.plugins.apps.base import AppEvents, AppRecords
from udl.plugins.apps.orch import mentions as spoken
from udl.plugins.apps.orch import reading
from udl.plugins.apps.orch.chat import ChatAbout
from udl.plugins.apps.orch.models import Mention, MentionState, OwnerKind
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Chat,
    Feature,
    FeatureRecords,
    MentionRun,
    MentionRunRecords,
    MentionTokenRecords,
    Project,
    ProjectRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.tokens import OrchTokens
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS, DATABASES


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
async def hub_service(tmp_path: Path) -> AsyncGenerator[tuple[UDLService, Any]]:
    clock = FakeClock()
    harness = Harness(
        tmp_path,
        clock=clock,
        api=APISettings(),
        hub=hub_settings(tmp_path),
        web=WebSettings(enabled=True),
    )
    harness.registry.register(DATABASES, SQLitePlugin)
    harness.registry.register(APPS, Orch)
    app = create_app(harness.settings, make_service=harness.service)
    async with app.router.lifespan_context(app):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        service = await app.state.workspace_services.get("default")
        yield service, hub


async def call_as(service: UDLService, who: Principal, name: str, body: dict[str, Any]) -> Any:
    token = current_principal.set(who)
    try:
        return await service.call(name, body)
    finally:
        current_principal.reset(token)


async def seed_person_and_tasks(hub: Any, service: UDLService) -> Membership:
    await hub.upsert_record(
        User(
            handle="alice",
            display_name="Alice",
            email="a@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    membership = await hub.upsert_record(
        Membership(user="alice", workspace="default", role=Role.MEMBER)
    )
    await hub.upsert_record(
        AccessRule(
            workspace="default",
            subject="user:alice",
            statement=Statement(
                effect="deny",
                permissions=("orch.read",),
                resources=("feature:udl/26/26.1",),
            ),
            reason="This task is hidden.",
        )
    )
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name="udl", title="udl"))
    await FeatureRecords(records).save_feature(
        Feature(project="udl", key="26", title="Work tracking", order=26)
    )
    for key, title in (("26.1", "Hidden task"), ("26.2", "Shown task")):
        await TaskRecords(records).save_task(
            Task(project="udl", feature="26", key=key, title=title)
        )
    return membership


async def test_a_read_only_project_chat_is_under_the_person_s_ceiling(tmp_path: Path) -> None:
    async with hub_service(tmp_path) as (service, hub):
        await seed_person_and_tasks(hub, service)
        owner = await reading.principal_for(service, AppRecords(service.db), "user:alice")
        assert owner is not None
        chat = Principal(
            kind=PrincipalKind.CHAT,
            name="user:alice",
            workspace="default",
            read_only_project="udl",
            on_behalf_of=owner,
        )
        ceiling = await ceiling_for(
            chat, "default", hub=hub, db=service.db, registry=service.registry
        )
        assert ceiling is not None
        assert not permitted(
            (
                Statement(
                    effect="allow",
                    permissions=("orch.read",),
                    resources=("project:udl",),
                ),
            ),
            "orch.read",
            Touches(on=("feature:udl/26/26.1",)),
            ceiling=ceiling,
        )


async def test_a_chat_s_tools_hide_a_task_the_person_may_not_read(tmp_path: Path) -> None:
    async with hub_service(tmp_path) as (service, hub):
        await seed_person_and_tasks(hub, service)
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        chat = Chat(
            id=uuid4(),
            owner="user:alice",
            runner="fake",
            about=ChatAbout(item="task:udl:26.1"),
        )
        _tools, call_tool = await app.chats._provider_tools(chat)  # pyright: ignore[reportPrivateUsage]
        text, error = await call_tool("orch_list_tasks", {"project": "udl"})
        assert not error
        assert "26.1" not in text
        assert "26.2" in text


# (A run keeps the name its workspace had when it was asked: the workspace may be renamed since.)
@pytest.mark.parametrize("asked_in", ["default", "its-old-name"])
async def test_a_mention_s_token_is_refused_when_the_person_loses_the_project(
    tmp_path: Path, asked_in: str
) -> None:
    async with hub_service(tmp_path) as (service, hub):
        membership = await seed_person_and_tasks(hub, service)
        records = AppRecords(service.db)
        run = await MentionRunRecords(records).add(
            MentionRun(
                project="udl",
                note=uuid4(),
                owner_kind=OwnerKind.TASK,
                owner=uuid4(),
                owner_key="26.1",
                model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
                name="Opus",
                asked_by="user:alice",
                state=MentionState.ANSWERING,
                workspace=asked_in,
            )
        )
        token = "udl_mention_test_token"  # noqa: S105
        await MentionTokenRecords(records).issue(run, token)
        principal = await OrchTokens(records, service=service).principal_for(token)
        assert principal is not None
        await call_as(service, principal, "orch_list_tasks", {"project": "udl"})

        await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
        with pytest.raises(NotAllowed):
            await call_as(service, principal, "orch_list_tasks", {"project": "udl"})


# (A run keeps the name its workspace had when it was asked: the workspace may be renamed since.)
@pytest.mark.parametrize("asked_in", ["default", "its-old-name"])
async def test_a_mention_s_tools_hide_a_task_the_person_may_not_read(
    tmp_path: Path, asked_in: str
) -> None:
    async with hub_service(tmp_path) as (service, hub):
        await seed_person_and_tasks(hub, service)
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        records = AppRecords(service.db)
        run = MentionRun(
            project="udl",
            note=uuid4(),
            owner_kind=OwnerKind.TASK,
            owner=uuid4(),
            owner_key="26.1",
            model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
            name="Opus",
            asked_by="user:alice",
            state=MentionState.ANSWERING,
            workspace=asked_in,
        )
        worker = spoken.Mentions(
            records=records,
            events=AppEvents(service.bus, "orch", Orch.event_types()),
            service=service,
            clock=service.clock,
            settings=app.settings,
            harnesses=app.harnesses,
        )
        _tools, call_tool = await worker._tools(run)  # pyright: ignore[reportPrivateUsage]
        text, error = await call_tool("orch_list_tasks", {"project": "udl"})
        assert not error
        assert "26.1" not in text
        assert "26.2" in text

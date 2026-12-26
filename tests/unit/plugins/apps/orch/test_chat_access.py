"""
----------------------
- test_chat_access.py -
----------------------

A chat is its own person's (32.7): only the person it belongs to, that chat's own token, udl's
owner or a hub admin may read, stop or delete it. Everybody else gets the same DoesNotExist as
for a chat that is not there.
"""

# System Imports
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

# Package Imports
import pytest
from fastapi.exceptions import RequestValidationError

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.errors import DoesNotExist, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, Role
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import (
    AgentSession,
    Chat,
    ChatRecords,
    SessionRecords,
)
from udl.plugins.runners.base import SessionRef


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


@pytest.fixture
async def hub_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as service,
    ):
        await hub.upsert_record(Membership(user="admin", workspace="acme", role=Role.MEMBER))
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.MEMBER))
        yield service, hub


async def make_chat(service: UDLService) -> Chat:
    return await AppRecords(service.db).save(Chat(owner="user:admin", runner="fake"))


async def test_another_member_cannot_read_stop_or_delete_a_persons_chat(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    chat = await make_chat(service)
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        for operation, request in (
            ("orch_chat_get", {"chat": str(chat.id)}),
            ("orch_chat_stop", {"chat": str(chat.id)}),
            ("orch_chat_delete", {"chat": str(chat.id)}),
            ("orch_chat_send", {"chat": str(chat.id), "text": "hi"}),
        ):
            with pytest.raises(DoesNotExist, match=r"There is no chat"):
                await service.call(operation, request)
    finally:
        current_principal.reset(token)
    assert await ChatRecords(AppRecords(service.db)).by_id(chat.id) is not None

    _, hub = hub_service
    await hub.upsert_record(Membership(user="bob", workspace="acme", role=Role.ADMIN))
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        with pytest.raises(DoesNotExist, match=r"There is no chat"):
            await service.call(
                "orch_chat_permission", {"chat": str(chat.id), "request": str(chat.id)}
            )
    finally:
        current_principal.reset(token)


async def test_the_person_the_chat_belongs_to_the_owner_and_a_hub_admin_may(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    chat = await make_chat(service)
    for who in (
        Principal(kind=PrincipalKind.USER, name="admin"),
        Principal(kind=PrincipalKind.OWNER, name="owner"),
        Principal(kind=PrincipalKind.USER, name="hubby", hub_admin=True),
    ):
        token = current_principal.set(who)
        try:
            found: Any = await service.call("orch_chat_get", {"chat": str(chat.id)})
            assert found.id == chat.id
        finally:
            current_principal.reset(token)


async def test_a_chat_token_reaches_its_own_chat_and_no_other(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    chat = await make_chat(service)
    other = await AppRecords(service.db).save(Chat(owner="user:alice", runner="fake"))
    token = current_principal.set(Principal(kind=PrincipalKind.CHAT, name="chat", chat=other.id))
    try:
        with pytest.raises(NotAllowed, match="not one of the operations a chat"):
            await service.call("orch_chat_get", {"chat": str(chat.id)})
    finally:
        current_principal.reset(token)


async def test_the_session_stream_resource_uses_the_sessions_project(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.interfaces.api.routes.events import session_stream_resource

    service, _ = hub_service
    session = await SessionRecords(AppRecords(service.db)).save_session(
        AgentSession(
            agent="boss",
            project="udl",
            ref=SessionRef(runner="fake", id="one", cwd="/work/udl", host="local"),
        )
    )
    request: Any = SimpleNamespace(path_params={"session": str(session.id)})
    from udl.core.operations import Touches

    chosen = await session_stream_resource(request, service)
    assert isinstance(chosen, Touches)
    assert chosen.on == ("project:udl",)
    assert chosen.beside == ("agent:boss",)

    unknown: Any = SimpleNamespace(path_params={"session": "00000000-0000-0000-0000-000000000000"})
    with pytest.raises(DoesNotExist, match=r"There is no session"):
        await session_stream_resource(unknown, service)

    bad: Any = SimpleNamespace(path_params={"session": "not-a-uuid"})
    with pytest.raises(RequestValidationError):
        await session_stream_resource(bad, service)


async def test_chat_for_finds_a_chats_own_token_and_refuses_another(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.plugin import chat_for

    service, _ = hub_service
    chat = await make_chat(service)
    other = await AppRecords(service.db).save(Chat(owner="user:alice", runner="fake"))
    records = AppRecords(service.db)
    own = Principal(kind=PrincipalKind.CHAT, name="chat", chat=chat.id)
    assert (await chat_for(records, chat.id, own)).id == chat.id
    with pytest.raises(DoesNotExist, match=r"There is no chat"):
        await chat_for(records, other.id, own)


async def test_a_chat_with_the_old_spelling_belongs_to_nobody_before_the_rewrite(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.plugin import chat_for

    service, _ = hub_service
    records = AppRecords(service.db)
    chat = await records.save(Chat(owner="human:alice", runner="fake"))
    who = Principal(kind=PrincipalKind.USER, name="alice")
    with pytest.raises(DoesNotExist, match=r"There is no chat"):
        await chat_for(records, chat.id, who)


async def test_chat_list_before_the_rewrite_does_not_show_old_spelling(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.chat import ChatList

    service, _ = hub_service
    records = AppRecords(service.db)
    await records.save(Chat(owner="human:alice", runner="fake"))
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="alice"))
    try:
        listed = await service.call("orch_chat_list", {})
    finally:
        current_principal.reset(token)
    assert isinstance(listed, ChatList)
    assert listed.items == []


async def test_a_member_called_owner_does_not_get_the_owners_chat(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.plugin import chat_for

    service, _ = hub_service
    chat = await AppRecords(service.db).save(Chat(owner="user:owner", runner="fake"))
    who = Principal(kind=PrincipalKind.USER, name="owner")
    with pytest.raises(DoesNotExist, match=r"There is no chat"):
        await chat_for(AppRecords(service.db), chat.id, who)

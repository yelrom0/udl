"""
----------------------
- test_changes_stream.py -
----------------------

/events/stream sends a `udl.changed` notice when a drawn record is written, with no content.
"""

# System Imports
import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from starlette.types import Message

# Local Imports
from support.interfaces import Harness
from support.tasks import held
from udl.config import APISettings, AutomationsSettings, WebSettings
from udl.db.changes import ChangeNotice
from udl.db.models import DownloadRecord, Site, utcnow
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.records import Workspace
from udl.interfaces.api.app import create_app
from udl.people.policy import Statement
from udl.people.records import (
    AccessNotice,
    AccessNoticeKind,
    CustomRole,
    Membership,
    PersonSession,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.people.tokens import AccessTokens
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import Chat, ChatPermission, Counter, Project, Task
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import APPS, DATABASES


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    made = Harness(
        tmp_path,
        api=APISettings(allowed_output_roots=[tmp_path / "out"]),
        automations=AutomationsSettings(enabled=False, scripts_dir=tmp_path / "scripts"),
    )
    made.registry.register(APPS, Orch)
    return made


@pytest.fixture
async def app(harness: Harness) -> AsyncIterator[FastAPI]:
    made = create_app(harness.settings, make_service=harness.service)
    async with held(made.router.lifespan_context(made)):
        yield made


async def stream(app: FastAPI, count: int, then: Any) -> list[dict[str, Any]]:
    body: list[bytes] = []
    events: list[dict[str, Any]] = []
    gone = asyncio.Event()
    started = asyncio.Event()

    async def receive() -> Message:
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            started.set()
        elif message["type"] == "http.response.body":
            body.append(message.get("body", b""))
            events[:] = _sse(b"".join(body).decode())
            if len(events) >= count:
                gone.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/events/stream",
        "raw_path": b"/events/stream",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
    }
    serving = asyncio.create_task(app(scope, receive, send))
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.sleep(0.05)
    await then()
    await asyncio.wait_for(gone.wait(), 2)
    await asyncio.wait_for(serving, 2)
    return events[:count]


def _sse(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.splitlines() if line and not line.startswith(":")
        )
        if fields:
            found.append(
                {"event": fields.get("event"), "data": json.loads(fields.get("data", "null"))}
            )
    return found


async def test_a_saved_task_sends_a_changed_notice(app: FastAPI) -> None:
    service = app.state.service

    async def happen() -> None:
        await service.db.upsert_record(Project(name="P", title="Project"))
        await service.db.upsert_record(Task(project="P", feature="F", key="T", title="Task"))

    heard = await stream(app, 2, happen)

    assert [found["event"] for found in heard] == ["udl.changed", "udl.changed"]
    assert heard[1]["data"] == {
        "workspace": "default",
        "kind": "orch_task",
        "resource": "feature:P/F",
    }


async def test_an_undrawn_record_sends_nothing(app: FastAPI) -> None:
    service = app.state.service

    async def happen() -> None:
        await service.db.upsert_record(Counter(project="P", prefix="c"))
        await service.db.upsert_record(Project(name="P", title="Project"))

    heard = await stream(app, 1, happen)

    assert heard == [
        {
            "event": "udl.changed",
            "data": {"workspace": "default", "kind": "orch_project", "resource": "project:P"},
        }
    ]


async def test_a_saved_site_and_a_download_send_their_notices(app: FastAPI) -> None:
    service = app.state.service

    async def happen() -> None:
        await service.db.upsert_site(Site.model_validate({"key": "example.com"}))
        await service.db.add_download(
            DownloadRecord.model_validate(
                {"url": "https://example.com/v/1", "site_key": "example.com"}
            )
        )

    heard = await stream(app, 2, happen)

    assert [found["data"] for found in heard] == [
        {"workspace": "default", "kind": "site", "resource": "workspace"},
        {"workspace": "default", "kind": "download", "resource": "workspace"},
    ]


async def test_a_lagged_reader_gets_the_lagged_marker(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = app.state.service

    async def lagging() -> AsyncIterator[ChangeNotice]:
        yield ChangeNotice(workspace="*", kind="*", resource="*")
        await asyncio.Event().wait()
        yield ChangeNotice(workspace="*", kind="*", resource="*")

    monkeypatch.setattr(service.db.changes, "notices", lagging)

    async def happen() -> None:
        await asyncio.sleep(0)

    heard = await stream(app, 1, happen)

    assert heard == [{"event": "lagged", "data": {"lagged": True}}]


# --- who hears what, through the stream itself ---

KEY = "s3cret"


def _hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "public_url": "http://localhost:8765",
        }
    )


@pytest.fixture
async def hub_app(tmp_path: Path) -> AsyncIterator[tuple[FastAPI, Any]]:
    made_harness = Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        hub=_hub_settings(tmp_path),
        web=WebSettings(enabled=True),
        automations=AutomationsSettings(enabled=False, scripts_dir=tmp_path / "scripts"),
    )
    made_harness.registry.register(DATABASES, SQLitePlugin)
    made_harness.registry.register(APPS, Orch)
    made = create_app(made_harness.settings, make_service=made_harness.service)
    async with held(made.router.lifespan_context(made)):
        hub = made.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="default"))
        yield made, hub


async def token_for(hub: Any, handle: str) -> str:
    issued = await AccessTokens(hub).issue(handle, "test", scopes=("read", "write"))
    return str(issued.token)


async def listen_many(
    app: FastAPI,
    tokens: list[str],
    then: Any,
    *,
    counts: list[int | None] | None = None,
    settle: float = 0.4,
    workspaces: list[str | None] | None = None,
) -> list[list[dict[str, Any]]]:
    """Open /events/stream for each token, run `then`, and collect what each arrived."""
    body: list[list[bytes]] = [[] for _ in tokens]
    events: list[list[dict[str, Any]]] = [[] for _ in tokens]
    gone = [asyncio.Event() for _ in tokens]
    started = [asyncio.Event() for _ in tokens]
    status: list[list[int]] = [[] for _ in tokens]
    serving: list[asyncio.Task[None]] = []

    for index, token in enumerate(tokens):
        workspace = None if workspaces is None else workspaces[index]

        async def receive(gone: asyncio.Event = gone[index]) -> Message:
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(
            message: Message,
            index: int = index,
            started: asyncio.Event = started[index],
        ) -> None:
            if message["type"] == "http.response.start":
                status[index].append(int(message["status"]))
                started.set()
            elif message["type"] == "http.response.body":
                body[index].append(message.get("body", b""))
                events[index][:] = _sse(b"".join(body[index]).decode())

        headers = [
            (b"host", b"127.0.0.1:8765"),
            (b"authorization", f"Bearer {token}".encode()),
        ]
        if workspace is not None:
            headers.append((b"x-udl-workspace", workspace.encode()))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/events/stream",
            "raw_path": b"/events/stream",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 8765),
        }
        serving.append(asyncio.create_task(app(scope, receive, send)))

    for one in started:
        await asyncio.wait_for(one.wait(), 2)
    assert all(one == [200] for one in status), status
    await asyncio.sleep(0.05)
    await then()
    wanted = counts if counts is not None else [None] * len(tokens)
    if any(one is not None for one in wanted):
        deadline = asyncio.get_running_loop().time() + 2
        while asyncio.get_running_loop().time() < deadline:
            if all(want is None or len(events[i]) >= want for i, want in enumerate(wanted)):
                break
            await asyncio.sleep(0.01)
    if all(one is None for one in wanted):
        await asyncio.sleep(settle)
    for one in gone:
        one.set()
    await asyncio.wait_for(asyncio.gather(*serving), 2)
    return events


async def listen(
    app: FastAPI,
    token: str,
    then: Any,
    *,
    count: int | None = None,
    settle: float = 0.4,
) -> list[dict[str, Any]]:
    return (await listen_many(app, [token], then, counts=[count], settle=settle))[0]


async def _make_watcher(
    hub: Any,
    handle: str,
    *,
    permissions: tuple[tuple[str, str], ...],
    role_name: str,
) -> str:
    await hub.upsert_record(
        User(
            handle=handle,
            display_name=handle.title(),
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    await hub.upsert_record(Membership(user=handle, workspace="default", role=Role.GUEST))
    await hub.upsert_record(
        CustomRole(
            workspace="default",
            name=role_name,
            statements=[
                Statement(effect="allow", permissions=(permission,), resources=(resource,))
                for permission, resource in permissions
            ],
        )
    )
    await hub.upsert_record(
        RoleBinding(workspace="default", subject=f"user:{handle}", role=role_name)
    )
    return await token_for(hub, handle)


async def test_somebody_without_the_right_hears_nothing_through_the_stream(
    hub_app: tuple[FastAPI, Any],
) -> None:
    app, hub = hub_app
    token = await _make_watcher(
        hub,
        "nora",
        permissions=(("events.read", "workspace"),),
        role_name="event-listener",
    )
    service = await app.state.workspace_services.get("default")
    await service.db.upsert_record(Project(name="P", title="Project"))

    async def happen() -> None:
        await service.db.upsert_record(Task(project="P", feature="F", key="T", title="Task"))

    heard = await listen(app, token, happen)
    assert heard == []


async def test_an_event_of_a_question_is_heard_by_whom_it_is_asked_of_alone(
    hub_app: tuple[FastAPI, Any],
) -> None:
    """(45.55: both may read the project and its events; the question is Kim's.)"""
    app, hub = hub_app
    kim, lee = [
        await _make_watcher(
            hub,
            handle,
            permissions=(("events.read", "workspace"), ("orch.read", "project:P")),
            role_name=f"{handle}-listens",
        )
        for handle in ("kim", "lee")
    ]
    service = await app.state.workspace_services.get("default")
    await service.db.upsert_record(Project(name="P", title="Project"))
    await service.db.upsert_record(Task(project="P", feature="F", key="T", title="Task"))

    async def happen() -> None:
        await service.call(
            "orch_ask", {"project": "P", "task": "T", "title": "Which?", "to": "user:kim"}
        )
        await service.call("emit_event", {"type": "custom.bell", "data": {}})

    def types(heard: list[dict[str, Any]]) -> set[str]:
        return {one["data"]["type"] for one in heard if one["event"] == "event"}

    kims, lees = await listen_many(app, [kim, lee], happen)
    assert types(kims) == {"orch.question.asked", "custom.bell"}
    assert types(lees) == {"custom.bell"}


async def test_a_person_hears_their_own_session_and_token_only(
    hub_app: tuple[FastAPI, Any],
) -> None:
    app, hub = hub_app
    for handle in ("alice", "bob"):
        await hub.upsert_record(
            User(
                handle=handle,
                display_name=handle.title(),
                email=f"{handle}@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user=handle, workspace="default", role=Role.MEMBER))
    alice_token = await token_for(hub, "alice")
    bob_token = await token_for(hub, "bob")
    alice = await hub.list_records(User, RecordQuery(where={"handle": "alice"}))
    assert alice
    now = utcnow()

    async def happen() -> None:
        await hub.upsert_record(
            PersonSession(
                user="alice",
                user_id=alice[0].id,
                token_hash="a" * 64,
                expires_at=now + timedelta(hours=1),
                last_seen_at=now,
            )
        )
        await AccessTokens(hub).issue("alice", "second", scopes=("read",))

    alice_heard, bob_heard = await listen_many(
        app, [alice_token, bob_token], happen, counts=[2, None], settle=0.3
    )
    assert sorted(one["data"]["kind"] for one in alice_heard) == [
        "access_token",
        "person_session",
    ]
    assert [one["event"] for one in alice_heard] == ["udl.changed", "udl.changed"]
    assert bob_heard == []


async def test_news_and_a_waiting_chat_are_heard_by_whom_they_are_for_alone(
    hub_app: tuple[FastAPI, Any],
) -> None:
    """(45.57: in whichever workspace they are, and not even a hub admin hears of another's.)"""
    app, hub = hub_app
    await hub.upsert_record(Workspace(name="acme"))
    people: dict[str, User] = {}
    for handle in ("alice", "bob", "root"):
        people[handle] = await hub.upsert_record(
            User(
                handle=handle,
                display_name=handle.title(),
                email=f"{handle}@example.com",
                status=UserStatus.ACTIVE,
                hub_admin=handle == "root",
            )
        )
        for workspace in ("default", "acme"):
            await hub.upsert_record(Membership(user=handle, workspace=workspace, role=Role.MEMBER))
    tokens = [await token_for(hub, handle) for handle in people]
    # (The harness's services share one manager, which is named after the one that is made last.)
    await app.state.workspace_services.get("acme")
    default = await app.state.workspace_services.get("default")

    async def happen() -> None:
        await hub.upsert_record(
            AccessNotice(
                user_id=people["alice"].id,
                what=AccessNoticeKind.ROLE_CHANGED,
                workspace="default",
                by="root",
            )
        )
        chat = await default.db.upsert_record(Chat(owner="user:alice", runner="claude-code"))
        await default.db.upsert_record(ChatPermission(chat=chat.id, owner=chat.owner, tool="Bash"))

    alice, bob, root = await listen_many(
        app, tokens, happen, counts=[2, None, None], workspaces=["acme", "acme", "acme"]
    )
    assert sorted((one["data"]["workspace"], one["data"]["kind"]) for one in alice) == [
        ("default", "access_notice"),
        ("default", "orch_chat_permission"),
    ]
    assert bob == []
    assert root == []


async def test_a_right_taken_away_stops_notices_after_the_cache_expires(
    hub_app: tuple[FastAPI, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app, hub = hub_app
    from udl.interfaces.api.routes import events as events_route

    assert events_route.RIGHTS_CACHE_SECONDS <= 5.0
    monkeypatch.setattr(events_route, "RIGHTS_CACHE_SECONDS", 0.05)
    token = await _make_watcher(
        hub,
        "rita",
        permissions=(
            ("events.read", "workspace"),
            ("orch.read", "project:P"),
        ),
        role_name="project-reader",
    )
    service = await app.state.workspace_services.get("default")
    await service.db.upsert_record(Project(name="P", title="Project"))
    binding = (await hub.list_records(RoleBinding, RecordQuery(where={"subject": "user:rita"})))[0]

    async def happen() -> None:
        await service.db.upsert_record(Task(project="P", feature="F", key="T1", title="One"))
        await asyncio.sleep(0.25)
        await hub.delete_record(RoleBinding, binding.id)
        await asyncio.sleep(0.15)
        await service.db.upsert_record(Task(project="P", feature="F", key="T2", title="Two"))

    heard = await listen(app, token, happen, count=1, settle=0.3)
    assert [one["data"] for one in heard if one["event"] == "udl.changed"] == [
        {"workspace": "default", "kind": "orch_task", "resource": "feature:P/F"}
    ]


async def test_a_workspace_named_hub_hears_nothing_of_other_workspaces_or_the_hub(
    hub_app: tuple[FastAPI, Any],
) -> None:
    app, hub = hub_app
    await hub.upsert_record(Workspace(name="hub"))
    await hub.upsert_record(Workspace(name="other"))
    await hub.upsert_record(
        User(
            handle="hana",
            display_name="Hana",
            email="hana@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    await hub.upsert_record(Membership(user="hana", workspace="hub", role=Role.ADMIN))
    token = await token_for(hub, "hana")

    async def happen() -> None:
        await hub.upsert_record(
            User(
                handle="someone",
                display_name="Someone",
                email="someone@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user="someone", workspace="other", role=Role.MEMBER))

    heard = (await listen_many(app, [token], happen, counts=[None], workspaces=["hub"]))[0]
    assert heard == []


async def test_an_admin_of_a_workspace_hears_that_workspace_s_new_member_only(
    hub_app: tuple[FastAPI, Any],
) -> None:
    app, hub = hub_app
    for name in ("alpha", "beta"):
        await hub.upsert_record(Workspace(name=name))
    await hub.upsert_record(
        User(
            handle="ada",
            display_name="Ada",
            email="ada@example.com",
            status=UserStatus.ACTIVE,
        )
    )
    await hub.upsert_record(Membership(user="ada", workspace="alpha", role=Role.ADMIN))
    token = await token_for(hub, "ada")

    async def happen() -> None:
        await hub.upsert_record(Membership(user="newbie", workspace="alpha", role=Role.MEMBER))
        await hub.upsert_record(Membership(user="other", workspace="beta", role=Role.MEMBER))

    heard = (await listen_many(app, [token], happen, counts=[1], workspaces=["alpha"]))[0]
    assert [one["data"] for one in heard] == [
        {"workspace": "alpha", "kind": "membership", "resource": "workspace"}
    ]


async def test_a_hub_level_record_is_heard_by_a_hub_admin_only(
    hub_app: tuple[FastAPI, Any],
) -> None:
    app, hub = hub_app
    await hub.upsert_record(
        User(
            handle="root",
            display_name="Root",
            email="root@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=True,
        )
    )
    token = await token_for(hub, "root")

    async def happen() -> None:
        await hub.upsert_record(
            User(
                handle="plain",
                display_name="Plain",
                email="plain@example.com",
                status=UserStatus.ACTIVE,
            )
        )

    heard = await listen(app, token, happen, count=1)
    assert [one["data"] for one in heard] == [
        {"workspace": "hub:", "kind": "user", "resource": "hub"}
    ]


async def test_events_stream_ended_before_its_first_item_leaves_no_listeners(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    from starlette.requests import Request

    import udl.interfaces.streams as streams
    from udl.errors import NotAllowed
    from udl.interfaces.api.routes import events as events_module
    from udl.interfaces.api.routes.events import events_stream

    async def refuse(*args: object, **kwargs: object) -> None:
        raise NotAllowed("refused")

    async def no_choices(service: object) -> None:
        return None

    async def stalled(*sources: object) -> AsyncIterator[object]:
        # The pump tasks cancelled before their first step: the sources never run.
        await asyncio.Event().wait()
        yield

    monkeypatch.setattr(streams, "_check_stream", refuse)
    monkeypatch.setattr(streams, "_audit_stream_choices", no_choices)
    monkeypatch.setattr(events_module, "_merged", stalled)
    service = app.state.service
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/events/stream",
        "raw_path": b"/events/stream",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1:8765")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 8765),
        "app": app,
    }
    for _ in range(100):
        request = Request(scope)
        stream = events_stream(request, service, types="*", runs=True)
        assert [item async for item in stream] == []
        assert service.bus.listener_count == 0
        assert service.db.changes.listener_count == 0

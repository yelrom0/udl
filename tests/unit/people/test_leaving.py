"""
------------------
- test_leaving.py -
------------------

What a deleted workspace leaves behind (32.18): `forget_workspace` takes away its memberships,
invitations, OAuth grants and token limits, and the OAuth server's in-memory codes, requests and
approved devices. What follows a renamed one (57.10): all of that, under its new name.
"""

# System Imports
import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from udl.config import Settings
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery, RecordScope, record_kinds
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.leaving import follow_workspace, forget_workspace
from udl.people.oauth_server import (
    AuthorizationCode,
    AuthorizationRequest,
    DevicePending,
    OAuthServer,
)
from udl.people.records import (
    AccessToken,
    Group,
    GroupMember,
    Invite,
    Membership,
    OAuthGrant,
    Role,
    User,
    UserStatus,
)
from udl.plugins.databases.sqlite import SQLitePlugin


def hub_settings(tmp_path: Path) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "public_url": "https://hub.example",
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


def config(tmp_path: Path) -> Settings:
    return settings(tmp_path, hub=hub_settings(tmp_path))


@pytest.fixture
async def hub(tmp_path: Path) -> AsyncIterator[DBManager]:
    found = hub_manager(
        hub_settings(tmp_path),
        registry(databases=(SQLitePlugin,)),
        clock=FakeClock(),
    )
    await found.connect()
    yield found
    await found.close()


def _token(user: str, name: str, workspaces: list[str] | None) -> AccessToken:
    raw = f"udl_pat_{name}"
    return AccessToken(
        user=user,
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        name=name,
        prefix=f"udl_pat_{name:0<8}",
        hash=hashlib.sha256(raw.encode()).hexdigest(),
        workspaces=workspaces,
        scopes=["read"],
    )


def _grant(workspace: str, tag: str) -> OAuthGrant:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    return OAuthGrant(
        user_id=UUID("00000000-0000-0000-0000-000000000001"),
        client_id="https://client.example/oauth/client.json",
        workspace=workspace,
        scopes=["read"],
        resource=f"https://hub.example/w/{workspace}/mcp",
        access_hash=hashlib.sha256(f"access-{tag}".encode()).hexdigest(),
        access_expires_at=now + timedelta(hours=1),
        refresh_hash=hashlib.sha256(f"refresh-{tag}".encode()).hexdigest(),
        refresh_expires_at=now + timedelta(days=30),
        family_hash=hashlib.sha256(f"family-{tag}".encode()).hexdigest(),
    )


async def test_forget_workspace_takes_away_memberships_invites_grants_and_tokens(
    hub: DBManager,
) -> None:
    alice = await hub.upsert_record(
        User(
            handle="alice",
            email="alice@example.com",
            status=UserStatus.ACTIVE,
            default_workspace="doomed",
        )
    )
    bob = await hub.upsert_record(
        User(
            handle="bob",
            email="bob@example.com",
            status=UserStatus.ACTIVE,
            default_workspace="kept",
        )
    )
    await hub.upsert_record(Membership(user="alice", workspace="doomed", role=Role.OWNER))
    await hub.upsert_record(Membership(user="bob", workspace="kept", role=Role.MEMBER))
    await hub.upsert_record(
        Invite(
            workspace="doomed",
            role=Role.MEMBER,
            email="doomed@example.com",
            token_hash=hashlib.sha256(b"doomed-invite").hexdigest(),
            created_by="alice",
        )
    )
    await hub.upsert_record(
        Invite(
            workspace="kept",
            role=Role.MEMBER,
            email="kept@example.com",
            token_hash=hashlib.sha256(b"kept-invite").hexdigest(),
            created_by="alice",
        )
    )
    await hub.upsert_record(_grant("doomed", "doomed"))
    await hub.upsert_record(_grant("kept", "kept"))
    only = await hub.upsert_record(_token("alice", "only", ["doomed"]))
    two = await hub.upsert_record(_token("alice", "two", ["doomed", "kept"]))
    every = await hub.upsert_record(_token("alice", "every", None))
    other = await hub.upsert_record(_token("alice", "other", ["kept"]))

    await forget_workspace(hub, "doomed")
    await forget_workspace(hub, "doomed")

    assert await hub.list_records(Membership, RecordQuery(where={"workspace": "doomed"})) == []
    assert [
        (one.user, one.role)
        for one in await hub.list_records(Membership, RecordQuery(where={"workspace": "kept"}))
    ] == [("bob", Role.MEMBER)]
    assert await hub.list_records(Invite, RecordQuery(where={"workspace": "doomed"})) == []
    assert len(await hub.list_records(Invite, RecordQuery(where={"workspace": "kept"}))) == 1
    assert await hub.list_records(OAuthGrant, RecordQuery(where={"workspace": "doomed"})) == []
    assert len(await hub.list_records(OAuthGrant, RecordQuery(where={"workspace": "kept"}))) == 1
    assert await hub.get_record(AccessToken, only.id) is None
    kept_two = await hub.get_record(AccessToken, two.id)
    assert kept_two is not None
    assert kept_two.workspaces == ["kept"]
    kept_every = await hub.get_record(AccessToken, every.id)
    assert kept_every is not None
    assert kept_every.workspaces is None
    kept_other = await hub.get_record(AccessToken, other.id)
    assert kept_other is not None
    assert kept_other.workspaces == ["kept"]
    kept_alice = await hub.get_record(User, alice.id)
    assert kept_alice is not None
    assert kept_alice.default_workspace is None
    kept_bob = await hub.get_record(User, bob.id)
    assert kept_bob is not None
    assert kept_bob.default_workspace == "kept"


async def test_forget_workspace_takes_groups_and_their_members_away_and_leaves_others(
    hub: DBManager,
) -> None:
    for workspace in ("doomed", "kept"):
        await hub.upsert_record(Group(workspace=workspace, name="editors"))
        await hub.upsert_record(
            GroupMember(workspace=workspace, group="editors", member="user:alice")
        )
    await forget_workspace(hub, "doomed")
    assert await hub.list_records(Group, RecordQuery(where={"workspace": "doomed"})) == []
    assert await hub.list_records(GroupMember, RecordQuery(where={"workspace": "doomed"})) == []
    kept_groups = await hub.list_records(Group, RecordQuery(where={"workspace": "kept"}))
    assert [group.name for group in kept_groups] == ["editors"]
    kept_members = await hub.list_records(GroupMember, RecordQuery(where={"workspace": "kept"}))
    assert [(member.group, member.member) for member in kept_members] == [("editors", "user:alice")]


async def test_forget_workspace_clears_the_given_oauth_server_s_memory(
    tmp_path: Path, hub: DBManager
) -> None:
    clock = FakeClock()
    server = OAuthServer(hub, config(tmp_path), clock=clock)
    now = clock.now()
    doomed_request = uuid4()
    kept_request = uuid4()
    server._requests = {  # pyright: ignore[reportPrivateUsage]
        doomed_request: AuthorizationRequest(
            id=doomed_request,
            client_id="client",
            client_name="Client",
            redirect_uri="http://localhost/cb",
            state=None,
            code_challenge="challenge",
            resource="https://hub.example/w/doomed/mcp",
            scopes=("read",),
            expires_at=now + timedelta(minutes=10),
        ),
        kept_request: AuthorizationRequest(
            id=kept_request,
            client_id="client",
            client_name="Client",
            redirect_uri="http://localhost/cb",
            state=None,
            code_challenge="challenge",
            resource="https://hub.example/w/kept/mcp",
            scopes=("read",),
            expires_at=now + timedelta(minutes=10),
        ),
    }

    def code(workspace: str, tag: str) -> AuthorizationCode:
        return AuthorizationCode(
            code_hash=hashlib.sha256(tag.encode()).hexdigest(),
            client_id="client",
            redirect_uri="http://localhost/cb",
            resource=f"https://hub.example/w/{workspace}/mcp",
            scopes=("read",),
            workspace=workspace,
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            user_handle="alice",
            code_challenge="challenge",
            expires_at=now + timedelta(minutes=1),
        )

    server._codes = {  # pyright: ignore[reportPrivateUsage]
        code("doomed", "doomed-code").code_hash: code("doomed", "doomed-code"),
        code("kept", "kept-code").code_hash: code("kept", "kept-code"),
    }

    def device(workspace: str, tag: str) -> DevicePending:
        return DevicePending(
            device_hash=hashlib.sha256(tag.encode()).hexdigest(),
            user_code=tag,
            client_id="udl-cli",
            name="laptop",
            scopes=("read",),
            expires_at=now + timedelta(minutes=10),
            approved=True,
            user_id=UUID("00000000-0000-0000-0000-000000000001"),
            user_handle="alice",
            workspace=workspace,
            granted_scopes=("read",),
        )

    doomed_device = device("doomed", "DOOMED")
    kept_device = device("kept", "KEPT")
    server._devices = {  # pyright: ignore[reportPrivateUsage]
        doomed_device.device_hash: doomed_device,
        kept_device.device_hash: kept_device,
    }
    server._device_codes = {  # pyright: ignore[reportPrivateUsage]
        doomed_device.user_code: doomed_device.device_hash,
        kept_device.user_code: kept_device.device_hash,
    }

    await forget_workspace(hub, "doomed", server.forget_workspace)

    assert set(server._requests) == {kept_request}  # pyright: ignore[reportPrivateUsage]
    assert set(server._codes) == {  # pyright: ignore[reportPrivateUsage]
        hashlib.sha256(b"kept-code").hexdigest()
    }
    assert set(server._devices) == {kept_device.device_hash}  # pyright: ignore[reportPrivateUsage]
    assert server._device_codes == {  # pyright: ignore[reportPrivateUsage]
        kept_device.user_code: kept_device.device_hash
    }


async def test_every_hub_kind_naming_a_workspace_is_forgotten(hub: DBManager) -> None:
    named: list[tuple[type[Record], str, Record]] = []
    for kind in record_kinds():
        if kind.scope is not RecordScope.HUB:
            continue
        fields = [
            name
            for name in ("workspace", "workspaces", "default_workspace")
            if name in kind.model_fields
        ]
        if not fields:
            continue
        values = {name: ["doomed"] if name == "workspaces" else "doomed" for name in fields}
        stored: Record = await hub.upsert_record(kind.example().model_copy(update=values))
        for name in fields:
            named.append((kind, name, stored))

    assert named, "no hub record kind names a workspace"
    await forget_workspace(hub, "doomed")

    for kind, name, stored in named:
        found = await hub.get_record(kind, stored.id)
        if found is None:
            continue
        value = found.model_dump()[name]
        if isinstance(value, list):
            assert "doomed" not in value, f"{kind.kind}.{name} still names the deleted workspace"
        else:
            assert value != "doomed", f"{kind.kind}.{name} still names the deleted workspace"


async def test_every_hub_kind_naming_a_workspace_follows_it_to_its_new_name(
    hub: DBManager,
) -> None:
    named: list[tuple[type[Record], str, Record]] = []
    for kind in record_kinds():
        if kind.scope is not RecordScope.HUB:
            continue
        fields = [
            name
            for name in ("workspace", "workspaces", "default_workspace")
            if name in kind.model_fields
        ]
        if not fields:
            continue
        values = {name: ["old", "kept"] if name == "workspaces" else "old" for name in fields}
        stored: Record = await hub.upsert_record(kind.example().model_copy(update=values))
        for name in fields:
            named.append((kind, name, stored))

    assert named, "no hub record kind names a workspace"
    await follow_workspace(hub, "old", "new")

    for kind, name, stored in named:
        found = await hub.get_record(kind, stored.id)
        assert found is not None, f"{kind.kind} is gone"
        expected = ["new", "kept"] if name == "workspaces" else "new"
        assert found.model_dump()[name] == expected, f"{kind.kind}.{name} did not follow"


async def test_what_the_new_name_already_has_wins_when_a_rename_is_finished_later(
    hub: DBManager,
) -> None:
    await hub.upsert_record(Membership(user="alice", workspace="old", role=Role.OWNER))
    await hub.upsert_record(Membership(user="alice", workspace="new", role=Role.GUEST))
    await hub.upsert_record(Membership(user="bob", workspace="old", role=Role.MEMBER))
    await follow_workspace(hub, "old", "new")
    left = await hub.list_records(Membership, RecordQuery())
    assert sorted((one.user, one.workspace, one.role) for one in left) == [
        ("alice", "new", Role.GUEST),
        ("bob", "new", Role.MEMBER),
    ]


async def test_an_oauth_grant_keeps_the_address_its_program_uses(hub: DBManager) -> None:
    grant = await hub.upsert_record(_grant("old", "old"))
    await follow_workspace(hub, "old", "new")
    found = await hub.get_record(OAuthGrant, grant.id)
    assert found is not None
    assert (found.workspace, found.resource) == ("new", "https://hub.example/w/old/mcp")

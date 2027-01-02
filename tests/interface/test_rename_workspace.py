"""
-----------------------------
- test_rename_workspace.py -
-----------------------------

Renaming a hub's workspace (57.10), `default` included: nothing it keeps is moved, its people and
programs follow it, its old name still leads to it, and nobody else can take that name.
"""

# System Imports
import asyncio
import hashlib
from datetime import timedelta
from pathlib import Path
from uuid import UUID

# Package Imports
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from tests.interface.test_hub_operations import (
    INITIALIZE,
    MCP_HEADERS,
    Hub,
    wait_until,
    write_config,
)
from typer.testing import CliRunner

# Local Imports
from support.oauth_clients import authorize, exchange, issue_code, pkce, register
from udl.audit.log import AuditLog
from udl.audit.models import AuditSwitch
from udl.config import SecretsSettings
from udl.db.manager import DBManager
from udl.db.models import Site
from udl.db.records import RecordQuery
from udl.errors import (
    AlreadyExists,
    ConfigError,
    DatabaseError,
    DoesNotExist,
    NotAllowed,
)
from udl.hub.config import WorkspaceSettings
from udl.hub.init import init_hub
from udl.hub.operations import (
    CreateWorkspaceRequest,
    DeleteWorkspaceRequest,
    ExportWorkspaceRequest,
    HubOperations,
    ImportWorkspaceRequest,
    RenameWorkspaceRequest,
    WorkspaceRequest,
)
from udl.hub.records import Workspace, WorkspaceStatus
from udl.hub.services import WorkspaceRuntimes, WorkspaceServices
from udl.interfaces.cli.app import app as cli_app
from udl.interfaces.web.sessions import SESSION_COOKIE
from udl.people.operations import ListUsersRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import AccessToken, Membership, Role, User, UserStatus
from udl.people.tokens import AccessTokens
from udl.plugins.secrets.base import SecretRef, SecretStore
from udl.plugins.secrets.memory import MemorySecretStore

ORIGIN = "http://localhost:8765"


@pytest.fixture
async def hub(tmp_path: Path) -> Hub:
    found = Hub(tmp_path, api_key="s3cret")
    await found.seed()
    return found


async def person(
    db: DBManager, handle: str, *workspaces: str, hub_admin: bool = False, role: Role = Role.OWNER
) -> User:
    user = await db.upsert_record(
        User(
            handle=handle,
            email=f"{handle}@example.com",
            status=UserStatus.ACTIVE,
            hub_admin=hub_admin,
        )
    )
    for workspace in workspaces:
        await db.upsert_record(Membership(user=handle, workspace=workspace, role=role))
    return user


def hub_db(hub: Hub) -> DBManager:
    assert hub.app is not None
    return hub.app.state.workspace_services.hub


async def stored(services: WorkspaceServices, name: str) -> Workspace | None:
    found = await services.hub.list_records(Workspace, RecordQuery(where={"name": name}))
    return found[0] if found else None


def real_services(hub: Hub, secrets: SecretStore) -> WorkspaceServices:
    """The hub's workspaces on udl's own services, as `udl serve` has them (not the test's)."""
    return WorkspaceServices(hub.settings, registry=hub.registry, clock=hub.clock, secrets=secrets)


async def rename(services: WorkspaceServices, name: str, new_name: str) -> Workspace:
    return await HubOperations(services).rename_workspace(
        RenameWorkspaceRequest(name=name, new_name=new_name)
    )


# -- what it keeps --------------------------------------------------------------------------------


async def test_a_renamed_workspace_keeps_its_database_secrets_and_id(
    tmp_path: Path, hub: Hub
) -> None:
    base = MemorySecretStore(SecretsSettings(store="memory"))
    async with real_services(hub, base) as services:
        before = await services.get("a")
        await before.db.upsert_site(Site(key="example.com"))
        await before.secrets.set(SecretRef("accounts/mail/token"), SecretStr("kept"))
        old = await stored(services, "a")
        assert old is not None

        renamed = await rename(services, "a", "personal")

        assert (renamed.name, renamed.id, renamed.status) == (
            "personal",
            old.id,
            WorkspaceStatus.ACTIVE,
        )
        assert renamed.former_names == ["a"]
        assert await stored(services, "a") is None
        after = await services.get("personal")
        assert after is not before
        assert await after.db.get_site("example.com") is not None
        secret = await after.secrets.get(SecretRef("accounts/mail/token"))
        assert secret is not None
        assert secret.get_secret_value() == "kept"
        assert await base.list() == [SecretRef("ws/a/accounts/mail/token")]
        assert after.workspace == "personal"
        assert sorted(one.name for one in (tmp_path / "workspaces").glob("*.db")) == ["a.db"]
        with pytest.raises(DoesNotExist):
            await services.get("a")


async def test_the_default_workspace_on_the_nodes_own_database_can_be_renamed(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path)
    async with await hub.services() as services:
        await services.hub.upsert_record(Workspace(name="default", node_db=True))
        before = await services.get("default")
        await before.db.upsert_site(Site(key="example.com"))
        renamed = await rename(services, "default", "personal")
        assert renamed.node_db is True
        after = await services.get("personal")
        assert after.settings.db == hub.settings.db


async def test_its_own_settings_table_and_browser_profile_follow_it(
    tmp_path: Path, hub: Hub
) -> None:
    own = WorkspaceSettings(local=True)
    hub.settings = hub.settings.model_copy(
        update={"hub": hub.settings.hub.model_copy(update={"workspaces": {"a": own}})}
    )
    async with await hub.services() as services:
        profile = (await services.get("a")).settings.browser.profile_dir
        await rename(services, "a", "personal")
        config = (await services.get("personal")).settings
        assert config.hub.workspaces == {"personal": own}
        assert config.browser.profile_dir == profile
        # (A table under the new name is the newer word.)
        newer = WorkspaceSettings(local=False)
        services.settings = services.settings.model_copy(
            update={
                "hub": services.settings.hub.model_copy(
                    update={"workspaces": {"a": own, "personal": newer}}
                )
            }
        )
        await services.close("personal")
        config = (await services.get("personal")).settings
        assert config.hub.workspaces == {"personal": newer}


async def test_a_renamed_workspace_is_deleted_with_what_it_kept_and_its_names_are_free_again(
    tmp_path: Path, hub: Hub
) -> None:
    base = MemorySecretStore(SecretsSettings(store="memory"))
    async with real_services(hub, base) as services:
        ops = HubOperations(services)
        service = await services.get("a")
        await service.db.upsert_site(Site(key="example.com"))
        await service.secrets.set(SecretRef("token"), SecretStr("gone"))
        await rename(services, "a", "personal")
        await ops.delete_workspace(DeleteWorkspaceRequest(name="personal", confirm="personal"))
        assert await base.list() == []
        await ops.create_workspace(CreateWorkspaceRequest(name="a"))
        fresh = await services.get("a")
        assert await fresh.db.get_site("example.com") is None
        assert await fresh.secrets.list() == []


# -- which names it can have ----------------------------------------------------------------------


async def test_an_old_name_stays_taken_except_for_the_workspace_that_had_it(
    tmp_path: Path, hub: Hub
) -> None:
    file = tmp_path / "export.db"
    async with await hub.services() as services:
        ops = HubOperations(services)
        await ops.export_workspace(ExportWorkspaceRequest(name="a", file=file))
        await rename(services, "default", "personal")
        for refused in (
            ops.create_workspace(CreateWorkspaceRequest(name="default")),
            ops.import_workspace(ImportWorkspaceRequest(file=file, name="default")),
            rename(services, "a", "default"),
        ):
            with pytest.raises(AlreadyExists, match="'default' was the name of 'personal'"):
                await refused
        with pytest.raises(AlreadyExists, match="There already is a workspace called 'a'"):
            await rename(services, "personal", "a")

        third = await rename(services, "personal", "home")
        assert third.former_names == ["default", "personal"]
        back = await rename(services, "home", "default")
        assert (back.name, back.former_names) == ("default", ["personal", "home"])
        assert await services.get("default")


async def test_a_name_that_is_not_one_is_refused(hub: Hub) -> None:
    async with await hub.services() as services:
        for bad in ("a" * 41, "ends-"):
            with pytest.raises(ConfigError, match="not a valid workspace name"):
                await rename(services, "a", bad)
        assert await stored(services, "a") is not None


async def test_an_unknown_a_deleting_and_a_suspended_workspace(hub: Hub) -> None:
    async with await hub.services() as services:
        with pytest.raises(DoesNotExist):
            await rename(services, "nowhere", "personal")
        await services.hub.upsert_record(
            Workspace(name="going", status=WorkspaceStatus.DELETING),
        )
        with pytest.raises(NotAllowed, match="being deleted"):
            await rename(services, "going", "personal")
        ops = HubOperations(services)
        await ops.suspend_workspace(WorkspaceRequest(name="a"))
        paused = await rename(services, "a", "personal")
        assert paused.status is WorkspaceStatus.SUSPENDED
        resumed = await ops.resume_workspace(WorkspaceRequest(name="personal"))
        assert resumed.status is WorkspaceStatus.ACTIVE


# -- when it goes wrong ---------------------------------------------------------------------------


async def test_a_rename_that_cannot_be_written_leaves_the_workspace_as_it_was(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        original = DBManager.swap_record

        async def broken(self: DBManager, old: Workspace, new: Workspace) -> bool:
            if new.name == "personal":
                raise DatabaseError("no")
            return await original(self, old, new)

        monkeypatch.setattr(DBManager, "swap_record", broken)
        with pytest.raises(DatabaseError):
            await rename(services, "a", "personal")
        kept = await stored(services, "a")
        assert kept is not None
        assert kept.status is WorkspaceStatus.ACTIVE
        assert kept.former_names == []


async def test_two_renames_at_once_leave_one_name_and_every_member(hub: Hub) -> None:
    async with await hub.services() as services:
        await person(services.hub, "alice", "a")
        answers = await asyncio.gather(
            rename(services, "a", "one"), rename(services, "a", "two"), return_exceptions=True
        )
        assert [type(answer) for answer in answers] == [Workspace, DoesNotExist]
        [member] = await services.hub.list_records(Membership, RecordQuery(where={"user": "alice"}))
        assert member.workspace == "one"


async def test_a_rename_that_stopped_halfway_finishes_when_it_is_run_again(
    hub: Hub, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with await hub.services() as services:
        await person(services.hub, "alice", "a")

        async def stops(*_: object) -> None:
            raise DatabaseError("the connection was lost")

        with monkeypatch.context() as patched:
            patched.setattr("udl.hub.operations.follow_workspace", stops)
            with pytest.raises(DatabaseError):
                await rename(services, "a", "personal")
        assert (
            await services.hub.list_records(
                Membership, RecordQuery(where={"workspace": "personal"})
            )
            == []
        )

        done = await rename(services, "a", "personal")
        assert (done.name, done.former_names) == ("personal", ["a"])
        [member] = await services.hub.list_records(Membership, RecordQuery(where={"user": "alice"}))
        assert (member.workspace, member.role) == ("personal", Role.OWNER)


async def test_hub_init_run_again_makes_no_second_default(tmp_path: Path, hub: Hub) -> None:
    async with await hub.services() as services:
        await rename(services, "default", "personal")
    found, created, names = await init_hub(hub.settings, hub.registry)
    assert (found.name, created, names) == ("personal", False, ["a", "personal"])


# -- who may, and who follows ---------------------------------------------------------------------


async def test_only_a_hub_admin_without_a_workspace_limit_may_rename(hub: Hub) -> None:
    async with await hub.services() as services:
        member = await person(services.hub, "bob", "a")
        admin = await person(services.hub, "alice", hub_admin=True)
        ops = HubOperations(services)
        request = RenameWorkspaceRequest(name="a", new_name="personal")

        def who(user: User, **fields: object) -> Principal:
            return Principal.model_validate(
                {
                    "kind": PrincipalKind.USER,
                    "name": user.handle,
                    "user_id": user.id,
                    "hub_admin": user.hub_admin,
                    **fields,
                }
            )

        for refused in (who(member), who(admin, workspaces=frozenset({"a"}))):
            token = current_principal.set(refused)
            try:
                with pytest.raises(NotAllowed, match=r"hub\.admin"):
                    await ops.call("rename_workspace", request)
            finally:
                current_principal.reset(token)
        token = current_principal.set(who(admin))
        try:
            renamed = await ops.call("rename_workspace", request)
        finally:
            current_principal.reset(token)
        assert isinstance(renamed, Workspace)
        assert renamed.name == "personal"


async def test_the_rename_is_in_the_hubs_audit_log(hub: Hub) -> None:
    async with await hub.services() as services:
        await services.hub.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        await HubOperations(services).call(
            "rename_workspace", RenameWorkspaceRequest(name="a", new_name="personal")
        )
        [entry] = await AuditLog(services.hub, "hub").entries()
        assert entry.action == "rename_workspace"
        assert entry.target is not None
        assert (entry.target.kind, entry.target.key) == ("workspace", "a")


async def test_a_hub_operation_finds_the_workspace_by_its_old_name(hub: Hub) -> None:
    async with await hub.services() as services:
        alice = await person(services.hub, "alice", "default")
        bob = await person(services.hub, "bob", "a")
        await rename(services, "default", "personal")
        ops = HubOperations(services)

        async def listed(user: User) -> list[str]:
            token = current_principal.set(
                Principal(kind=PrincipalKind.USER, name=user.handle, user_id=user.id)
            )
            try:
                answer = await ops.call("list_users", ListUsersRequest(workspace="default"))
            finally:
                current_principal.reset(token)
            return [one["handle"] for one in answer.model_dump()["users"]]

        assert await listed(alice) == ["alice"]
        # (Somebody who is not in it hears of the name they asked for, not of the new one.)
        with pytest.raises(DoesNotExist, match="No workspace called 'default'"):
            await listed(bob)


# -- through the interfaces -----------------------------------------------------------------------


async def test_the_api_renames_and_every_way_of_naming_the_old_one_still_works(hub: Hub) -> None:
    async with hub.client() as client:
        service = await app_of(hub).state.workspace_services.get("default")
        await service.db.upsert_site(Site(key="example.com"))

        answer = await client.post("/hub/workspaces/default/rename", json={"new_name": "personal"})
        assert answer.status_code == 200, answer.text
        assert answer.json()["name"] == "personal"
        listed = await client.get("/hub/workspaces")
        assert [one["name"] for one in listed.json()["workspaces"]] == ["a", "personal"]

        headers: list[dict[str, str]] = [
            {},
            {"X-UDL-Workspace": "default"},
            {"X-UDL-Workspace": "personal"},
        ]
        for named in headers:
            found = await client.get("/sites/example.com", headers=named)
            assert found.status_code == 200, (named, found.text)
        assert (
            await client.get("/sites/example.com", headers={"X-UDL-Workspace": "a"})
        ).status_code == 404
        assert (await client.get("/sites", headers={"X-UDL-Workspace": "never"})).status_code == 404
        again = await client.post("/hub/workspaces", json={"name": "default"})
        assert again.status_code == 409, again.text


async def test_mcp_answers_at_the_old_address_the_new_one_and_the_bare_one(hub: Hub) -> None:
    async with hub.client() as client:
        await client.post("/hub/workspaces/default/rename", json={"new_name": "personal"})
        for path in ("/mcp", "/w/default/mcp", "/w/personal/mcp"):
            answer = await client.post(path, json=INITIALIZE, headers=MCP_HEADERS)
            assert answer.status_code == 200, (path, answer.text)
            session = answer.headers.get("mcp-session-id")
            called = await client.post(
                path,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "list_sites", "arguments": {}},
                },
                headers={**MCP_HEADERS, **({"mcp-session-id": session} if session else {})},
            )
            assert called.status_code == 200, (path, called.text)
            assert '"isError":true' not in called.text, (path, called.text)


async def test_people_their_tokens_and_their_browsers_follow_the_workspace(hub: Hub) -> None:
    async with hub.client() as client:
        db = hub_db(hub)
        await person(db, "alice", "default")
        await person(db, "bob", "a")
        tokens = AccessTokens(db, clock=hub.clock)
        limited = await tokens.issue("alice", "cli", scopes=["read"], workspaces=["default"])
        outside = await tokens.issue("bob", "cli", scopes=["read"])
        await client.post("/hub/workspaces/default/rename", json={"new_name": "personal"})
        del client.headers["X-API-Key"]

        for name in ("default", "personal"):
            answer = await client.get(
                "/sites",
                headers={
                    "Authorization": f"Bearer {limited.token}",
                    "X-UDL-Workspace": name,
                },
            )
            assert answer.status_code == 200, (name, answer.text)
        refused = await client.get(
            "/sites",
            headers={
                "Authorization": f"Bearer {outside.token}",
                "X-UDL-Workspace": "default",
            },
        )
        assert refused.status_code == 404, refused.text
        assert "default" in refused.text
        assert "personal" not in refused.text

        await browser(client, app_of(hub), "alice")
        menu = (await client.get("/session/workspaces")).json()
        assert menu == {"workspaces": ["personal"], "renamed": {"default": "personal"}}
        await browser(client, app_of(hub), "bob")
        menu = (await client.get("/session/workspaces")).json()
        assert menu == {"workspaces": ["a"], "renamed": {}}


async def test_a_limited_token_for_another_workspace_does_not_say_the_new_name(hub: Hub) -> None:
    async with hub.client() as client:
        db = hub_db(hub)
        await person(db, "alice", "a")
        tokens = AccessTokens(db, clock=hub.clock)
        limited = await tokens.issue("alice", "cli", scopes=["read"], workspaces=["a"])
        await client.post("/hub/workspaces/default/rename", json={"new_name": "personal"})
        del client.headers["X-API-Key"]
        refused = await client.get(
            "/sites",
            headers={"Authorization": f"Bearer {limited.token}"},
        )
        assert refused.status_code == 401, refused.text
        assert "'default'" in refused.text
        assert "personal'" not in refused.text


def app_of(hub: Hub) -> FastAPI:
    assert hub.app is not None
    return hub.app


async def browser(client: httpx.AsyncClient, app: FastAPI, handle: str) -> None:
    [user] = await app.state.workspace_services.hub.list_records(
        User, RecordQuery(where={"handle": handle}, limit=1)
    )
    token = await app.state.person_sessions.sign_in(user, signed_in_with="password")
    client.cookies.set(SESSION_COOKIE, token)


async def test_a_program_connected_at_the_old_address_stays_connected(tmp_path: Path) -> None:
    hub = Hub(tmp_path, api_key="s3cret", public_url=ORIGIN)
    await hub.seed()
    async with hub.client() as client:
        del client.headers["X-API-Key"]
        app = app_of(hub)
        db = hub_db(hub)
        alice = await person(db, "alice", "default", hub_admin=True)
        await person(db, "bob", "a")
        resource = f"{ORIGIN}/w/default/mcp"
        client_id = await register(client)

        async def connect(workspace: str) -> dict[str, object]:
            verifier, challenge = pkce()
            code, _ = await issue_code(
                client,
                app,
                alice,
                client_id=client_id,
                verifier=verifier,
                challenge=challenge,
                resource=resource,
                workspace=workspace,
            )
            answer = await exchange(
                client, code=code, client_id=client_id, verifier=verifier, resource=resource
            )
            assert answer.status_code == 200, answer.text
            return answer.json()

        before = await connect("default")
        state = app.state
        ops = HubOperations(
            state.workspace_services, state.workspace_runtimes, lambda: state.oauth_server
        )
        await ops.rename_workspace(RenameWorkspaceRequest(name="default", new_name="personal"))

        async def call(token: object, **headers: str) -> httpx.Response:
            return await client.post(
                "/w/default/mcp",
                json=INITIALIZE,
                headers={**MCP_HEADERS, "Authorization": f"Bearer {token}", **headers},
            )

        assert (await call(before["access_token"])).status_code == 200
        named = {"X-UDL-Workspace": "default"}
        assert (await call(before["access_token"], **named)).status_code == 200
        other = {"X-UDL-Workspace": "a"}
        assert (await call(before["access_token"], **other)).status_code == 403
        refreshed = await client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": str(before["refresh_token"]),
                "client_id": client_id,
                "resource": resource,
            },
        )
        assert refreshed.status_code == 200, refreshed.text
        assert (await call(refreshed.json()["access_token"])).status_code == 200

        # (A program that has the old address in its settings can still be connected anew.)
        after = await connect("personal")
        assert (await call(after["access_token"])).status_code == 200

        # (Somebody who is not in it hears of the name in the address only.)
        verifier, challenge = pkce()
        start = await authorize(
            client,
            client_id=client_id,
            resource=resource,
            verifier=verifier,
            challenge=challenge,
        )
        request_id = start.headers["location"].split("#", 1)[1]
        [bob] = await db.list_records(User, RecordQuery(where={"handle": "bob"}, limit=1))
        page = await app.state.oauth_server.page_request(UUID(request_id), bob)
        assert page["refusal"] == (
            "You are not a member of workspace 'default'. Ask a hub admin to add you to it."
        )
        assert "personal" not in str(page)
        with pytest.raises(NotAllowed) as refused:
            await app.state.oauth_server.answer_request(
                UUID(request_id), bob, allow=True, workspace="a"
            )
        assert "personal" not in f"{refused.value.message} {refused.value.hint}"


def test_the_command_renames_and_the_old_name_still_runs_commands(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    runner = CliRunner()

    def udl(*arguments: str) -> str:
        done = runner.invoke(cli_app, ["--config", str(config), *arguments])
        assert done.exit_code == 0, done.output
        return done.output

    udl("workspaces", "create", "default")
    udl("sites", "set", "example.com", "--tool", "http")
    assert '"personal"' in udl("workspaces", "rename", "default", "personal", "--json")
    for named in ([], ["-W", "default"], ["-W", "personal"]):
        assert "example.com" in udl(*named, "sites", "list", "--json"), named
    refused = runner.invoke(
        cli_app, ["--config", str(config), "workspaces", "rename", "personal", "Not A Name"]
    )
    assert refused.exit_code == 2


# -- what runs ------------------------------------------------------------------------------------


async def test_its_automations_run_on_under_the_new_name(tmp_path: Path) -> None:
    hub = Hub(tmp_path, automations_enabled=True)
    await hub.seed()
    async with (
        await hub.services() as services,
        WorkspaceRuntimes(services, recheck=timedelta(seconds=0)) as runtimes,
    ):
        await wait_until(lambda: {"a", "default"} <= set(runtimes.runtimes))
        ops = HubOperations(services, runtimes)
        await ops.rename_workspace(RenameWorkspaceRequest(name="a", new_name="personal"))
        assert "a" not in runtimes.runtimes
        for _ in range(3):
            await runtimes.reconcile()
        assert set(runtimes.runtimes) == {"default", "personal"}


async def test_a_rename_by_another_process_moves_the_runtime_and_the_service(
    tmp_path: Path,
) -> None:
    hub = Hub(tmp_path, automations_enabled=True)
    await hub.seed()
    async with (
        await hub.services() as services,
        WorkspaceRuntimes(services, recheck=timedelta(hours=1)) as runtimes,
    ):
        await wait_until(lambda: {"a", "default"} <= set(runtimes.runtimes))
        old = await services.get("a")
        async with await hub.services() as elsewhere:
            await rename(elsewhere, "a", "personal")
        new = await services.get("personal")
        assert new is not old
        assert services.cached("a") is None
        await runtimes.reconcile()
        assert set(runtimes.runtimes) == {"default", "personal"}


async def test_the_tokens_of_a_workspace_are_changed_in_place(hub: Hub) -> None:
    async with await hub.services() as services:
        await person(services.hub, "alice", "a", "default")
        tokens = AccessTokens(services.hub, clock=hub.clock)
        both = await tokens.issue("alice", "both", scopes=["read"], workspaces=["a", "default"])
        await rename(services, "a", "personal")
        kept = await services.hub.get_record(AccessToken, both.access_token.id)
        assert kept is not None
        assert kept.workspaces == ["personal", "default"]
        assert kept.hash == hashlib.sha256(both.token.encode()).hexdigest()

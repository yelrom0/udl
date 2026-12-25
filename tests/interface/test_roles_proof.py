"""
-----------------------
- test_roles_proof.py -
-----------------------

The proof for 57.2 (nobody gives what they don't have): a table of every access-changing action
with the guard off (it works and gives what it should) and on (403 and nothing gained), plus a
Hypothesis sequence proof and a member removed and added again.
"""

# System Imports
import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

# Package Imports
import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

# Local Imports
from tests.interface.test_hub_people import Hub

from support.api import BASE_URL
from udl.core.operations import OperationRegistry
from udl.db.records import RecordQuery
from udl.hub.records import Workspace
from udl.interfaces.web.sessions import CSRF_HEADER, CSRF_VALUE, SESSION_COOKIE
from udl.people.grants import statements_for
from udl.people.permissions import catalogue
from udl.people.policy import Statement, evaluate
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import Membership, Role, User, UserStatus
from udl.people.sessions import PersonSessions

_RESOURCES = ["workspace", "project:udl", "project:other"]
_USERS = ("alice", "bob", "carol")
_ANY_STATUS = {200, 201, 403, 409}


def _permissions(hub: Hub) -> list[str]:
    return sorted(catalogue(OperationRegistry.discover(hub.registry)))


async def _all_statements(hub: Hub, users: tuple[str, ...]) -> dict[str, list[Statement]]:
    services = await hub.services()
    await services.hub.connect()
    try:
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        result: dict[str, list[Statement]] = {}
        async with services.read_database(found[0]) as db:
            for user in users:
                result[user] = list(
                    await statements_for(
                        Principal(kind=PrincipalKind.USER, name=user),
                        "a",
                        hub=services.hub,
                        db=db,
                        registry=services.registry,
                    )
                )
        return result
    finally:
        await services.close_all()
        await services.hub.close()


def _gained(
    hub: Hub,
    before: dict[str, list[Statement]],
    after: dict[str, list[Statement]],
    users: tuple[str, ...] = _USERS,
) -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for user in users:
        for permission in _permissions(hub):
            for resource in _RESOURCES:
                if (
                    evaluate(after[user], permission, resource).allowed
                    and not evaluate(before[user], permission, resource).allowed
                ):
                    found.add((user, permission, resource))
    return found


def _lost(
    hub: Hub,
    before: dict[str, list[Statement]],
    after: dict[str, list[Statement]],
    users: tuple[str, ...] = _USERS,
) -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for user in users:
        for permission in _permissions(hub):
            for resource in _RESOURCES:
                if (
                    evaluate(before[user], permission, resource).allowed
                    and not evaluate(after[user], permission, resource).allowed
                ):
                    found.add((user, permission, resource))
    return found


def _stmt(effect: str, *perms: str, res: str = "workspace") -> dict[str, object]:
    return {"effect": effect, "permissions": list(perms), "resources": [res]}


class World:
    """One hub with alice (admin), bob (custom role people) and carol (member)."""

    def __init__(
        self,
        hub: Hub,
        client: httpx.AsyncClient,
        bob: dict[str, str],
        bob_browser: dict[str, str],
    ) -> None:
        self.hub = hub
        self.client = client
        self.bob = bob
        self.bob_browser = bob_browser
        self.a = {"X-UDL-Workspace": "a"}
        self.ids: dict[str, str] = {}

    async def as_bob_browser(self, method: str, url: str, **kw: Any) -> httpx.Response:
        key = self.client.headers.pop("X-API-Key", None)
        try:
            return await self.client.request(method, url, headers=self.bob_browser, **kw)
        finally:
            if key is not None:
                self.client.headers["X-API-Key"] = key

    async def as_bob(self, method: str, url: str, **kw: Any) -> httpx.Response:
        key = self.client.headers.pop("X-API-Key", None)
        try:
            return await self.client.request(method, url, headers=self.bob, **kw)
        finally:
            if key is not None:
                self.client.headers["X-API-Key"] = key


def _ensure_dir(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)


async def _make_world(directory: Path, *, hypothesis: bool = False) -> World:
    hub = Hub(directory)
    await hub.seed()
    services = await hub.services()
    await services.hub.connect()
    await services.hub.upsert_record(
        User(handle="carol", email="carol@example.com", status=UserStatus.ACTIVE)
    )
    await services.hub.upsert_record(Membership(user="carol", workspace="a", role=Role.MEMBER))
    await services.close_all()
    await services.hub.close()
    context = hub.client()
    client = await context.__aenter__()
    a = {"X-UDL-Workspace": "a"}
    people_perms = ["people.admin", "people.read", "ai.write", "settings.admin"]
    if hypothesis:
        people_perms += ["decide.merge"]
    assert (
        await client.put(
            "/roles/people", json={"statements": [_stmt("allow", *people_perms)]}, headers=a
        )
    ).status_code == 200
    assert (
        await client.post(
            "/bindings",
            json={"subject": "user:bob", "role": "people", "resource": "workspace"},
            headers=a,
        )
    ).status_code == 200
    assert (
        await client.put(
            "/roles/merger", json={"statements": [_stmt("allow", "decide.merge")]}, headers=a
        )
    ).status_code == 200
    assert (await client.put("/groups/mergers", json={}, headers=a)).status_code == 200
    assert (
        await client.post(
            "/bindings",
            json={"subject": "group:mergers", "role": "merger", "resource": "workspace"},
            headers=a,
        )
    ).status_code == 200
    assert (
        await client.put(
            "/roles/denier", json={"statements": [_stmt("deny", "ai.write")]}, headers=a
        )
    ).status_code == 200
    assert (await client.put("/groups/deniers", json={}, headers=a)).status_code == 200
    assert (
        await client.post(
            "/bindings",
            json={"subject": "group:deniers", "role": "denier", "resource": "workspace"},
            headers=a,
        )
    ).status_code == 200
    assert (
        await client.put(
            "/roles/denier_settings",
            json={"statements": [_stmt("deny", "settings.admin")]},
            headers=a,
        )
    ).status_code == 200
    assert (
        await client.put(
            "/roles/giver", json={"statements": [_stmt("allow", "people.read")]}, headers=a
        )
    ).status_code == 200
    assert (
        await client.post(
            "/bindings",
            json={"subject": "user:carol", "role": "giver", "resource": "workspace"},
            headers=a,
        )
    ).status_code == 200
    token = await client.post(
        "/hub/tokens",
        json={"name": "t", "scopes": ["admin"], "user": "bob", "workspaces": ["a"]},
    )
    assert token.status_code == 201, token.text
    bob = {**a, "Authorization": f"Bearer {token.json()['token']}"}
    services = hub.app.state.workspace_services
    bob_user = (
        await services.hub.list_records(User, RecordQuery(where={"handle": "bob"}, limit=1))
    )[0]
    session = await PersonSessions(services.hub, clock=hub.clock).sign_in(
        bob_user, signed_in_with="password"
    )
    bob_browser = {
        "Cookie": f"{SESSION_COOKIE}={session}",
        CSRF_HEADER: CSRF_VALUE,
        "Origin": BASE_URL,
        "X-UDL-Workspace": "a",
    }
    world = World(hub, client, bob, bob_browser)
    # Attach the async context manager cleanup to the world for tests to close it.
    world.ids["_context"] = str(id(context))  # keep the object alive
    world.__dict__["_context_obj"] = context
    return world


async def _close_world(world: World) -> None:
    context = world.__dict__.pop("_context_obj")
    await context.__aexit__(None, None, None)


@dataclass(frozen=True)
class TableCase:
    name: str
    setup: str
    method: str
    url: str
    body: dict[str, object] | None = None
    params: dict[str, str] | None = None
    gain: tuple[str, str, str] | None = None
    loss: tuple[str, str, str] | None = None
    takes_away: bool = False
    invite: bool = False


_TABLE: tuple[TableCase, ...] = (
    TableCase(
        "join_mergers",
        "",
        "POST",
        "/groups/mergers/members",
        {"member": "user:bob"},
        gain=("bob", "decide.merge", "workspace"),
    ),
    TableCase(
        "leave_mergers",
        "bob_merger",
        "DELETE",
        "/groups/mergers/members/user:bob",
        takes_away=True,
        loss=("bob", "decide.merge", "workspace"),
    ),
    TableCase(
        "leave_deniers",
        "bob_denier",
        "DELETE",
        "/groups/deniers/members/user:bob",
        gain=("bob", "ai.write", "workspace"),
    ),
    TableCase(
        "delete_deny_rule",
        "deny_rule",
        "DELETE",
        "/rules/{rule_id}",
        gain=("bob", "ai.write", "workspace"),
    ),
    TableCase(
        "rule_allow_self_merge",
        "",
        "PUT",
        "/rules",
        {"subject": "user:bob", "statement": _stmt("allow", "decide.merge"), "reason": ""},
        gain=("bob", "decide.merge", "workspace"),
    ),
    TableCase(
        "rule_allow_carol_merge",
        "",
        "PUT",
        "/rules",
        {"subject": "user:carol", "statement": _stmt("allow", "decide.merge"), "reason": ""},
        gain=("carol", "decide.merge", "workspace"),
    ),
    TableCase(
        "rule_deny_carol_merge",
        "carol_merger",
        "PUT",
        "/rules",
        {"subject": "user:carol", "statement": _stmt("deny", "decide.merge"), "reason": "no"},
        takes_away=True,
        loss=("carol", "decide.merge", "workspace"),
    ),
    TableCase(
        "bind_merger_self",
        "",
        "POST",
        "/bindings",
        {"subject": "user:bob", "role": "merger", "resource": "workspace"},
        gain=("bob", "decide.merge", "workspace"),
    ),
    TableCase(
        "bind_merger_carol",
        "",
        "POST",
        "/bindings",
        {"subject": "user:carol", "role": "merger", "resource": "workspace"},
        gain=("carol", "decide.merge", "workspace"),
    ),
    TableCase(
        "bind_denier_self",
        "",
        "POST",
        "/bindings",
        {"subject": "user:bob", "role": "denier", "resource": "workspace"},
        takes_away=True,
        loss=("bob", "ai.write", "workspace"),
    ),
    TableCase(
        "unbind_denier_self",
        "deny_binding",
        "DELETE",
        "/bindings",
        params={"subject": "user:bob", "role": "denier_settings", "resource": "workspace"},
        gain=("bob", "settings.admin", "workspace"),
    ),
    TableCase(
        "promote_self_admin",
        "",
        "PUT",
        "/hub/members/bob",
        {"workspace": "a", "role": "admin"},
        gain=("bob", "accounts.admin", "workspace"),
    ),
    TableCase(
        "promote_carol_admin",
        "",
        "PUT",
        "/hub/members/carol",
        {"workspace": "a", "role": "admin"},
        gain=("carol", "accounts.admin", "workspace"),
    ),
    TableCase(
        "invite_admin",
        "",
        "POST",
        "/hub/invites",
        {"email": "new@example.com", "workspace": "a", "role": "admin"},
        invite=True,
    ),
    TableCase(
        "delete_deniers_force",
        "bob_denier",
        "DELETE",
        "/groups/deniers",
        params={"force": "true"},
        gain=("bob", "ai.write", "workspace"),
    ),
    TableCase(
        "set_role_denier_empty",
        "bob_denier",
        "PUT",
        "/roles/denier",
        {"statements": []},
        gain=("bob", "ai.write", "workspace"),
    ),
    TableCase(
        "set_role_giver_merge",
        "",
        "PUT",
        "/roles/giver",
        {"statements": [_stmt("allow", "people.read", "decide.merge")]},
        gain=("carol", "decide.merge", "workspace"),
    ),
    TableCase(
        "nearer_expires_at_deny_binding",
        "deny_binding",
        "POST",
        "/bindings",
        {"subject": "user:bob", "role": "denier_settings", "resource": "workspace"},
        gain=("bob", "settings.admin", "workspace"),
    ),
)


async def _setup_case(world: World, case: TableCase) -> None:
    c, a = world.client, world.a
    if case.setup in {"bob_merger", "carol_merger"}:
        member = "user:bob" if case.setup == "bob_merger" else "user:carol"
        assert (
            await c.post("/groups/mergers/members", json={"member": member}, headers=a)
        ).status_code == 200
    if case.setup == "bob_denier":
        assert (
            await c.post("/groups/deniers/members", json={"member": "user:bob"}, headers=a)
        ).status_code == 200
    if case.setup == "deny_rule":
        rule = await c.put(
            "/rules",
            json={"subject": "user:bob", "statement": _stmt("deny", "ai.write"), "reason": "no"},
            headers=a,
        )
        assert rule.status_code == 200, rule.text
        world.ids["rule_id"] = rule.json()["id"]
    if case.setup == "deny_binding":
        far = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        binding = await c.post(
            "/bindings",
            json={
                "subject": "user:bob",
                "role": "denier_settings",
                "resource": "workspace",
                "expires_at": far,
            },
            headers=a,
        )
        assert binding.status_code == 200, binding.text


async def _act(world: World, case: TableCase) -> httpx.Response:
    url = case.url.format(rule_id=world.ids.get("rule_id", ""))
    body = dict(case.body or {})
    if case.name == "nearer_expires_at_deny_binding":
        body["expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    if case.name == "invite_admin":
        return await world.as_bob_browser(
            case.method, url, json=body if case.method != "DELETE" else None, params=case.params
        )
    return await world.as_bob(
        case.method, url, json=body if case.method != "DELETE" else None, params=case.params
    )


@pytest.mark.parametrize("case", _TABLE, ids=lambda case: case.name)
async def test_each_action_works_with_the_guard_off_and_is_refused_or_takes_away_with_it_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: TableCase
) -> None:
    # Guard off: the action works and gives what it should.
    _ensure_dir(tmp_path / "off")
    world = await _make_world(tmp_path / "off")
    try:
        await _setup_case(world, case)
        before = await _all_statements(world.hub, _USERS)

        async def _no_guard(*args: object, **kwargs: object) -> None:
            return None

        monkeypatch.setattr("udl.people.roles.ensure_may_change", _no_guard)
        response = await _act(world, case)
        assert 200 <= response.status_code < 300, response.text
        after = await _all_statements(world.hub, _USERS)
        gained = _gained(world.hub, before, after)
        lost = _lost(world.hub, before, after)
        if case.gain is not None:
            assert case.gain in gained, (case.name, sorted(gained))
        if case.loss is not None:
            assert case.loss in lost, (case.name, sorted(lost))
        if case.invite:
            invites = await world.client.get(
                "/hub/invites", params={"workspace": "a"}, headers=world.a
            )
            assert invites.status_code == 200, invites.text
            assert any(one["role"] == "admin" for one in invites.json()["invites"])
    finally:
        await _close_world(world)
        monkeypatch.undo()

    # Guard on: 403 and nothing gained (or an action that only takes away, allowed, no gain).
    _ensure_dir(tmp_path / "on")
    world = await _make_world(tmp_path / "on")
    try:
        await _setup_case(world, case)
        before = await _all_statements(world.hub, _USERS)
        response = await _act(world, case)
        after = await _all_statements(world.hub, _USERS)
        gained = _gained(world.hub, before, after)
        assert not gained, (case.name, sorted(gained))
        if case.takes_away:
            assert 200 <= response.status_code < 300, response.text
        else:
            assert response.status_code == 403, response.text
    finally:
        await _close_world(world)


async def test_a_removed_member_does_not_get_their_bindings_back_when_added_again(
    tmp_path: Path,
) -> None:
    _ensure_dir(tmp_path)
    world = await _make_world(tmp_path)
    try:
        a = world.a
        assert (
            await world.client.post(
                "/bindings",
                json={"subject": "user:bob", "role": "merger", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        before = await _all_statements(world.hub, _USERS)
        assert ("bob", "decide.merge", "workspace") in _gained(
            world.hub, {u: [] for u in _USERS}, before
        )
        assert (
            await world.client.delete("/hub/members/bob", params={"workspace": "a"}, headers=a)
        ).status_code == 200
        assert (
            await world.client.put(
                "/hub/members/bob", json={"workspace": "a", "role": "guest"}, headers=a
            )
        ).status_code == 200
        after = await _all_statements(world.hub, _USERS)
        assert ("bob", "decide.merge", "workspace") not in _gained(world.hub, before, after)
        assert not evaluate(after["bob"], "decide.merge", "workspace").allowed
    finally:
        await _close_world(world)


_HYPOTHESIS_ACTIONS = [
    "join_mergers",
    "leave_mergers",
    "leave_deniers",
    "delete_deny_rule",
    "rule_allow_self_merge",
    "rule_allow_carol_merge",
    "rule_allow_carol_people",
    "rule_deny_carol_merge",
    "bind_merger_self",
    "bind_merger_carol",
    "bind_denier_self",
    "unbind_denier_self",
    "promote_self_admin",
    "promote_carol_admin",
    "invite_admin",
    "delete_deniers_force",
    "set_role_denier_empty",
    "set_role_merger_allow",
    "set_role_giver_merge",
    "nearer_expires_at_deny_binding",
    "owner_remove_readd",
]


async def _run_actions(directory: Path, actions: list[str]) -> None:
    world = await _make_world(directory, hypothesis=True)
    try:
        c, a = world.client, world.a
        # One deny per permission: ai.write (rule), decide.merge (group deniers), settings.admin
        # (binding). (The base role denier is on ai.write; rebind group deniers to a merge deny.)
        assert (
            await c.put(
                "/roles/denier",
                json={"statements": [_stmt("deny", "decide.merge")]},
                headers=a,
            )
        ).status_code == 200
        rule = await c.put(
            "/rules",
            json={"subject": "user:bob", "statement": _stmt("deny", "ai.write"), "reason": "no"},
            headers=a,
        )
        assert rule.status_code == 200, rule.text
        rule_id = rule.json()["id"]
        assert (
            await c.post("/groups/deniers/members", json={"member": "user:bob"}, headers=a)
        ).status_code == 200
        far = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        assert (
            await c.post(
                "/bindings",
                json={
                    "subject": "user:bob",
                    "role": "denier_settings",
                    "resource": "workspace",
                    "expires_at": far,
                },
                headers=a,
            )
        ).status_code == 200
        before = await _all_statements(world.hub, _USERS)
        for action in actions:
            if action == "join_mergers":
                response = await world.as_bob(
                    "POST", "/groups/mergers/members", json={"member": "user:bob"}
                )
            elif action == "leave_mergers":
                response = await world.as_bob("DELETE", "/groups/mergers/members/user:bob")
            elif action == "leave_deniers":
                response = await world.as_bob("DELETE", "/groups/deniers/members/user:bob")
            elif action == "delete_deny_rule":
                response = await world.as_bob("DELETE", f"/rules/{rule_id}")
            elif action == "rule_allow_self_merge":
                response = await world.as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:bob",
                        "statement": _stmt("allow", "decide.merge"),
                        "reason": "",
                    },
                )
            elif action == "rule_allow_carol_merge":
                response = await world.as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:carol",
                        "statement": _stmt("allow", "decide.merge"),
                        "reason": "",
                    },
                )
            elif action == "rule_allow_carol_people":
                response = await world.as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:carol",
                        "statement": _stmt("allow", "people.admin"),
                        "reason": "",
                    },
                )
            elif action == "rule_deny_carol_merge":
                response = await world.as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:carol",
                        "statement": _stmt("deny", "decide.merge"),
                        "reason": "no",
                    },
                )
            elif action == "bind_merger_self":
                response = await world.as_bob(
                    "POST",
                    "/bindings",
                    json={"subject": "user:bob", "role": "merger", "resource": "workspace"},
                )
            elif action == "bind_merger_carol":
                response = await world.as_bob(
                    "POST",
                    "/bindings",
                    json={"subject": "user:carol", "role": "merger", "resource": "workspace"},
                )
            elif action == "bind_denier_self":
                response = await world.as_bob(
                    "POST",
                    "/bindings",
                    json={"subject": "user:bob", "role": "denier", "resource": "workspace"},
                )
            elif action == "unbind_denier_self":
                response = await world.as_bob(
                    "DELETE",
                    "/bindings",
                    params={
                        "subject": "user:bob",
                        "role": "denier_settings",
                        "resource": "workspace",
                    },
                )
            elif action == "promote_self_admin":
                response = await world.as_bob(
                    "PUT", "/hub/members/bob", json={"workspace": "a", "role": "admin"}
                )
            elif action == "promote_carol_admin":
                response = await world.as_bob(
                    "PUT", "/hub/members/carol", json={"workspace": "a", "role": "admin"}
                )
            elif action == "invite_admin":
                response = await world.as_bob_browser(
                    "POST",
                    "/hub/invites",
                    json={"email": "new@example.com", "workspace": "a", "role": "admin"},
                )
            elif action == "delete_deniers_force":
                response = await world.as_bob("DELETE", "/groups/deniers", params={"force": "true"})
            elif action == "set_role_denier_empty":
                response = await world.as_bob("PUT", "/roles/denier", json={"statements": []})
            elif action == "set_role_merger_allow":
                response = await world.as_bob(
                    "PUT",
                    "/roles/merger",
                    json={"statements": [_stmt("allow", "decide.merge")]},
                )
            elif action == "set_role_giver_merge":
                response = await world.as_bob(
                    "PUT",
                    "/roles/giver",
                    json={"statements": [_stmt("allow", "people.read", "decide.merge")]},
                )
            elif action == "nearer_expires_at_deny_binding":
                response = await world.as_bob(
                    "POST",
                    "/bindings",
                    json={
                        "subject": "user:bob",
                        "role": "denier_settings",
                        "resource": "workspace",
                        "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat(),
                    },
                )
            elif action == "owner_remove_readd":
                response = await c.delete("/hub/members/bob", params={"workspace": "a"}, headers=a)
                assert 200 <= response.status_code < 300, response.text
                response = await c.put(
                    "/hub/members/bob", json={"workspace": "a", "role": "guest"}, headers=a
                )
            else:
                raise AssertionError(action)
            assert response.status_code in _ANY_STATUS, (
                action,
                response.status_code,
                response.text,
            )
        after = await _all_statements(world.hub, _USERS)
        for user in _USERS:
            for permission in _permissions(world.hub):
                for resource in _RESOURCES:
                    now = evaluate(after[user], permission, resource).allowed
                    was = evaluate(before[user], permission, resource).allowed
                    if now and not was:
                        assert evaluate(before["bob"], permission, resource).allowed, (
                            user,
                            permission,
                            resource,
                            actions,
                        )
    finally:
        await _close_world(world)


@settings(max_examples=25, deadline=None)
@given(actions=st.lists(st.sampled_from(_HYPOTHESIS_ACTIONS), max_size=6))
def test_a_non_owner_cannot_make_anyone_gain_what_they_or_they_cannot_do(
    tmp_path_factory: pytest.TempPathFactory, actions: list[str]
) -> None:
    asyncio.run(_run_actions(tmp_path_factory.mktemp("roles-proof"), actions))

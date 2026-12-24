"""
-----------------------
- test_roles_proof.py -
-----------------------

The proof for 57.2 (nobody gives what they don't have): any sequence of access-changing
operations by somebody who is not an owner leaves nobody able to do anything they could not do
before and that the one who made the changes could not do either.
"""

# System Imports
import asyncio
import tempfile
from pathlib import Path
from typing import Any

# Package Imports
import httpx
from hypothesis import given, settings
from hypothesis import strategies as st

# Local Imports
from tests.interface.test_hub_people import Hub

from udl.db.records import RecordQuery
from udl.hub.records import Workspace
from udl.people.grants import statements_for
from udl.people.policy import Statement, evaluate
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import Membership, Role, User, UserStatus

_PERMISSIONS = ["decide.merge", "ai.write", "people.admin", "people.read", "settings.admin"]
_RESOURCES = ["workspace", "project:udl", "project:other"]
_ACTIONS = [
    "join_mergers",
    "leave_mergers",
    "delete_deny_rule",
    "rule_allow_self_merge",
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
]


async def _statements(hub: Hub, user: str) -> list[Statement]:
    services = await hub.services()
    await services.hub.connect()
    try:
        found = await services.hub.list_records(
            Workspace, RecordQuery(where={"name": "a"}, limit=1)
        )
        async with services.read_database(found[0]) as db:
            return list(
                await statements_for(
                    Principal(kind=PrincipalKind.USER, name=user),
                    "a",
                    hub=services.hub,
                    db=db,
                    registry=services.registry,
                )
            )
    finally:
        await services.close_all()
        await services.hub.close()


async def _run_actions(actions: list[str]) -> None:
    directory = Path(tempfile.mkdtemp(prefix="udl-roles-proof-"))
    hub = Hub(directory)
    await hub.seed()
    async with hub.client() as c:
        a = {"X-UDL-Workspace": "a"}
        owner = c.headers["X-API-Key"]
        # carol is a plain member.
        services = await hub.services()
        await services.hub.connect()
        await services.hub.upsert_record(
            User(handle="carol", email="carol@example.com", status=UserStatus.ACTIVE)
        )
        await services.hub.upsert_record(Membership(user="carol", workspace="a", role=Role.MEMBER))
        await services.close_all()
        await services.hub.close()

        # Setup by the owner.
        def stmt(effect: str, *perms: str, res: str = "workspace") -> dict[str, object]:
            return {"effect": effect, "permissions": list(perms), "resources": [res]}

        assert (
            await c.put(
                "/roles/people",
                json={"statements": [stmt("allow", "people.admin", "people.read")]},
                headers=a,
            )
        ).status_code == 200
        assert (
            await c.post(
                "/bindings",
                json={"subject": "user:bob", "role": "people", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        assert (
            await c.put(
                "/roles/merger", json={"statements": [stmt("allow", "decide.merge")]}, headers=a
            )
        ).status_code == 200
        assert (
            await c.put("/roles/denier", json={"statements": [stmt("deny", "ai.write")]}, headers=a)
        ).status_code == 200
        assert (await c.put("/groups/mergers", json={}, headers=a)).status_code == 200
        assert (
            await c.post(
                "/bindings",
                json={"subject": "group:mergers", "role": "merger", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        assert (await c.put("/groups/deniers", json={}, headers=a)).status_code == 200
        assert (
            await c.post(
                "/bindings",
                json={"subject": "group:deniers", "role": "denier", "resource": "workspace"},
                headers=a,
            )
        ).status_code == 200
        assert (
            await c.post("/groups/deniers/members", json={"member": "user:bob"}, headers=a)
        ).status_code == 200
        rule = await c.put(
            "/rules",
            json={"subject": "user:bob", "statement": stmt("deny", "ai.write"), "reason": "no"},
            headers=a,
        )
        assert rule.status_code == 200, rule.text
        rule_id = rule.json()["id"]

        token = await c.post(
            "/hub/tokens",
            json={"name": "t", "scopes": ["admin"], "user": "bob", "workspaces": ["a"]},
        )
        assert token.status_code == 201, token.text
        bob = {**a, "Authorization": f"Bearer {token.json()['token']}"}

        before = {u: await _statements(hub, u) for u in ("alice", "bob", "carol")}

        async def as_bob(method: str, url: str, **kw: Any) -> httpx.Response:
            key = c.headers.pop("X-API-Key", None)
            try:
                return await c.request(method, url, headers=bob, **kw)
            finally:
                if key is not None:
                    c.headers["X-API-Key"] = key

        for action in actions:
            if action == "join_mergers":
                await as_bob("POST", "/groups/mergers/members", json={"member": "user:bob"})
            elif action == "leave_mergers":
                await as_bob("DELETE", "/groups/mergers/members/user:bob")
            elif action == "delete_deny_rule":
                await as_bob("DELETE", f"/rules/{rule_id}")
            elif action == "rule_allow_self_merge":
                await as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:bob",
                        "statement": stmt("allow", "decide.merge"),
                        "reason": "",
                    },
                )
            elif action == "rule_allow_carol_people":
                await as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:carol",
                        "statement": stmt("allow", "people.admin"),
                        "reason": "",
                    },
                )
            elif action == "rule_deny_carol_merge":
                await as_bob(
                    "PUT",
                    "/rules",
                    json={
                        "subject": "user:carol",
                        "statement": stmt("deny", "decide.merge"),
                        "reason": "no",
                    },
                )
            elif action == "bind_merger_self":
                await as_bob(
                    "POST",
                    "/bindings",
                    json={"subject": "user:bob", "role": "merger", "resource": "workspace"},
                )
            elif action == "bind_merger_carol":
                await as_bob(
                    "POST",
                    "/bindings",
                    json={"subject": "user:carol", "role": "merger", "resource": "workspace"},
                )
            elif action == "bind_denier_self":
                await as_bob(
                    "POST",
                    "/bindings",
                    json={"subject": "user:bob", "role": "denier", "resource": "workspace"},
                )
            elif action == "unbind_denier_self":
                await as_bob(
                    "DELETE",
                    "/bindings",
                    params={"subject": "user:bob", "role": "denier", "resource": "workspace"},
                )
            elif action == "promote_self_admin":
                await as_bob("PUT", "/hub/members/bob", json={"workspace": "a", "role": "admin"})
            elif action == "promote_carol_admin":
                await as_bob("PUT", "/hub/members/carol", json={"workspace": "a", "role": "admin"})
            elif action == "invite_admin":
                await as_bob(
                    "POST",
                    "/hub/invites",
                    json={"email": "new@example.com", "workspace": "a", "role": "admin"},
                )
            elif action == "delete_deniers_force":
                await as_bob("DELETE", "/groups/deniers", params={"force": "true"})
            elif action == "set_role_denier_empty":
                await as_bob("PUT", "/roles/denier", json={"statements": []})
            elif action == "set_role_merger_allow":
                await as_bob(
                    "PUT", "/roles/merger", json={"statements": [stmt("allow", "decide.merge")]}
                )
        del owner
        after = {u: await _statements(hub, u) for u in ("alice", "bob", "carol")}
        for user in ("alice", "bob", "carol"):
            for permission in _PERMISSIONS:
                for resource in _RESOURCES:
                    was = evaluate(before[user], permission, resource).allowed
                    now = evaluate(after[user], permission, resource).allowed
                    if now and not was:
                        assert evaluate(before["bob"], permission, resource).allowed, (
                            user,
                            permission,
                            resource,
                            actions,
                        )


@settings(max_examples=8, deadline=None)
@given(actions=st.lists(st.sampled_from(_ACTIONS), max_size=4))
def test_a_non_owner_cannot_make_anyone_gain_what_they_or_they_cannot_do(
    actions: list[str],
) -> None:
    asyncio.run(_run_actions(actions))

"""
-------------------
- test_custom_roles.py -
-------------------

Custom roles, bindings and access rules (57.2): their records, and the policy engine gathering
them for a person, an agent and its groups, limited by a binding's resource and by expiry.
"""

# System Imports
import asyncio
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

# Package Imports
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.operations import OperationRegistry, Touches
from udl.db.manager import DBManager
from udl.db.records import Record, RecordQuery, RecordScope
from udl.errors import ConfigError, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.grants import ceiling_for, permitted, statements_for
from udl.people.memberships import Memberships
from udl.people.permissions import validate_role_statements
from udl.people.policy import WORKSPACE, Statement, evaluate
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import (
    AccessRule,
    CustomRole,
    Group,
    GroupMember,
    Membership,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppRecords


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


def allow(*permissions: str, resources: tuple[str, ...] = (WORKSPACE,)) -> Statement:
    return Statement(effect="allow", permissions=permissions, resources=resources)


def deny(*permissions: str, resources: tuple[str, ...] = (WORKSPACE,)) -> Statement:
    return Statement(effect="deny", permissions=permissions, resources=resources)


async def seed_member(hub: DBManager, user: str = "alice", role: Role = Role.MEMBER) -> None:
    if not await hub.list_records(User, RecordQuery(where={"handle": user}, limit=1)):
        await hub.upsert_record(
            User(handle=user, email=f"{user}@example.com", status=UserStatus.ACTIVE)
        )
    await hub.upsert_record(Membership(user=user, workspace="acme", role=role))


def test_custom_role_binding_and_access_rule_are_hub_records() -> None:
    role = CustomRole.example()
    binding = RoleBinding.example()
    rule = AccessRule.example()
    assert role.scope is RecordScope.HUB
    assert binding.scope is RecordScope.HUB
    assert rule.scope is RecordScope.HUB
    assert CustomRole.unique == (("workspace", "name"),)
    assert RoleBinding.unique == (("workspace", "subject", "role", "resource"),)
    assert role.statements
    assert binding.subject.startswith("user:")
    assert rule.statement.effect == "deny"
    assert rule.reason


def test_a_custom_role_takes_at_most_fifty_statements_and_not_a_built_in_name() -> None:
    too_many = [allow("orch.read") for _ in range(51)]
    with pytest.raises(ValidationError, match="at most 50"):
        CustomRole(workspace="acme", name="reviewer", statements=too_many)
    with pytest.raises(ValidationError, match="built-in"):
        CustomRole(workspace="acme", name="admin", statements=[allow("orch.read")])


def test_an_access_rule_s_reason_is_at_most_500_characters() -> None:
    with pytest.raises(ValidationError):
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=deny("orch.write"),
            reason="x" * 501,
        )
    assert (
        len(
            AccessRule(
                workspace="acme",
                subject="user:alice",
                statement=deny("orch.write"),
                reason="x" * 500,
            ).reason
        )
        == 500
    )


def test_a_deny_rule_needs_a_reason_and_subjects_are_named() -> None:
    with pytest.raises(ValidationError, match="reason"):
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=deny("orch.write"),
            reason="",
        )
    assert (
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=allow("orch.write"),
            reason="",
        ).reason
        == ""
    )
    with pytest.raises(ValidationError, match="pattern"):
        RoleBinding(workspace="acme", subject="alice", role="reviewer")
    with pytest.raises(ValidationError, match="pattern"):
        AccessRule(workspace="acme", subject="alice", statement=deny("orch.write"), reason="no")


async def noop_removed(user: str, workspace: str) -> None:
    """A no-op hook for the membership tests."""


def test_workspace_records_refuse_the_hub_as_a_resource() -> None:
    with pytest.raises(ValidationError, match="hub"):
        CustomRole(
            workspace="acme",
            name="boss",
            statements=[allow("hub.admin", resources=("hub",))],
        )
    with pytest.raises(ValidationError, match="hub"):
        RoleBinding(workspace="acme", subject="user:alice", role="reviewer", resource="hub")
    with pytest.raises(ValidationError, match="hub"):
        AccessRule(
            workspace="acme",
            subject="user:alice",
            statement=allow("hub.admin", resources=("hub",)),
            reason="",
        )


async def test_a_workspace_record_cannot_give_hub_rights_even_if_it_is_already_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub, "bob", Role.MEMBER)
        rule = AccessRule.example().model_copy(
            update={
                "subject": "user:bob",
                "statement": allow("hub.admin", resources=("hub",)),
            }
        )
        role = CustomRole.example().model_copy(
            update={"statements": [allow("hub.admin", resources=("hub",))]}
        )
        binding = RoleBinding.example().model_copy(
            update={"subject": "user:bob", "resource": "hub"}
        )
        original = AppRecords.list

        async def legacy(self: AppRecords, kind: type[Record], query: RecordQuery) -> list[Record]:
            if kind is AccessRule:
                return [rule]
            if kind is CustomRole:
                return [role]
            if kind is RoleBinding:
                return [binding]
            return await original(self, kind, query)

        monkeypatch.setattr(AppRecords, "list", legacy)
        statements = await statements_for(
            Principal(kind=PrincipalKind.USER, name="bob"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert not evaluate(statements, "hub.admin", "hub").allowed


def test_a_typo_in_a_permission_is_refused_with_the_three_closest_names() -> None:
    registry = OperationRegistry.discover(orch_registry())
    with pytest.raises(ConfigError) as raised:
        validate_role_statements(
            [allow("orch.raed", resources=(WORKSPACE,))],
            registry,
        )
    message = str(raised.value)
    assert "orch.raed" in message
    assert "orch.read" in message
    assert len(raised.value.hint or "") > 0


async def test_a_role_bound_to_one_project_applies_only_there(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub)
        await hub.upsert_record(
            CustomRole(
                workspace="acme",
                name="reviewer",
                statements=[allow("decide.merge")],
            )
        )
        await hub.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="user:alice",
                role="reviewer",
                resource="project:udl",
            )
        )
        statements = await statements_for(
            Principal(kind=PrincipalKind.USER, name="alice"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(statements, "decide.merge", "project:udl").allowed
        assert not evaluate(statements, "decide.merge", "project:other").allowed
        assert not evaluate(statements, "decide.merge", WORKSPACE).allowed


async def test_statements_ask_for_bindings_and_rules_by_subject_and_load_only_bound_roles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub, "bob", Role.GUEST)
        await hub.upsert_record(
            CustomRole(workspace="acme", name="bound", statements=[allow("decide.merge")])
        )
        await hub.upsert_record(
            CustomRole(workspace="acme", name="unbound", statements=[allow("orch.write")])
        )
        await hub.upsert_record(
            RoleBinding(workspace="acme", subject="user:bob", role="bound", resource="project:udl")
        )
        await hub.upsert_record(
            RoleBinding(
                workspace="acme", subject="user:carol", role="bound", resource="project:udl"
            )
        )
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:bob",
                statement=allow("orch.read", resources=("project:udl",)),
                reason="",
            )
        )
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:carol",
                statement=allow("orch.admin", resources=("project:udl",)),
                reason="",
            )
        )
        queries: list[tuple[type[object], dict[str, object], dict[str, object]]] = []
        original = AppRecords.list

        async def spy[R: Record](self: AppRecords, kind: type[R], query: RecordQuery) -> list[R]:
            queries.append((kind, dict(query.where), dict(query.among)))
            return await original(self, kind, query)

        monkeypatch.setattr(AppRecords, "list", spy)
        statements = await statements_for(
            Principal(kind=PrincipalKind.USER, name="bob"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(statements, "decide.merge", "project:udl").allowed
        assert not evaluate(statements, "orch.write", "project:udl").allowed

        binding_where = [(where, among) for kind, where, among in queries if kind is RoleBinding]
        rule_where = [(where, among) for kind, where, among in queries if kind is AccessRule]
        role_where = [(where, among) for kind, where, among in queries if kind is CustomRole]
        assert binding_where
        assert all("subject" in where or "subject" in among for where, among in binding_where)
        assert rule_where
        assert all("subject" in where or "subject" in among for where, among in rule_where)
        assert role_where
        assert all("name" in where or "name" in among for where, among in role_where)
        for where, among in role_where:
            if "name" in where:
                assert where["name"] == "bound"
            else:
                assert among.get("name") == frozenset({"bound"})


async def test_a_role_bound_to_a_group_applies_through_the_group(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub, "alice")
        await seed_member(hub, "bob")
        await hub.upsert_record(Group(workspace="acme", name="reviewers"))
        await hub.upsert_record(
            GroupMember(workspace="acme", group="reviewers", member="user:alice")
        )
        await hub.upsert_record(
            CustomRole(workspace="acme", name="reviewer", statements=[allow("decide.merge")])
        )
        await hub.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="group:reviewers",
                role="reviewer",
                resource="project:udl",
            )
        )
        alice = await statements_for(
            Principal(kind=PrincipalKind.USER, name="alice"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        bob = await statements_for(
            Principal(kind=PrincipalKind.USER, name="bob"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(alice, "decide.merge", "project:udl").allowed
        assert not evaluate(bob, "decide.merge", "project:udl").allowed


async def test_a_deny_rule_wins_over_a_role_s_allow(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub)
        await hub.upsert_record(
            CustomRole(workspace="acme", name="reviewer", statements=[allow("decide.merge")])
        )
        await hub.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="user:alice",
                role="reviewer",
                resource="project:udl",
            )
        )
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:alice",
                statement=deny("decide.merge", resources=("project:udl",)),
                reason="No merging in this project",
            )
        )
        statements = await statements_for(
            Principal(kind=PrincipalKind.USER, name="alice"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert not evaluate(statements, "decide.merge", "project:udl").allowed


async def test_an_expired_binding_gives_nothing_at_the_exact_second(tmp_path: Path) -> None:
    registry = orch_registry()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub)
        await hub.upsert_record(
            CustomRole(workspace="acme", name="reviewer", statements=[allow("decide.merge")])
        )
        await hub.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="user:alice",
                role="reviewer",
                resource="project:udl",
                expires_at=now,
            )
        )
        who = Principal(kind=PrincipalKind.USER, name="alice")
        at = await statements_for(who, "acme", hub=hub, db=db, registry=registry, now=now)
        before = await statements_for(
            who, "acme", hub=hub, db=db, registry=registry, now=now - timedelta(seconds=1)
        )
        assert not evaluate(at, "decide.merge", "project:udl").allowed
        assert evaluate(before, "decide.merge", "project:udl").allowed


async def test_an_agent_gets_a_group_role_only_while_its_owner_can_use_it(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub)
        await hub.upsert_record(Group(workspace="acme", name="reviewers"))
        await hub.upsert_record(
            GroupMember(workspace="acme", group="reviewers", member="agent:bot")
        )
        await hub.upsert_record(
            CustomRole(workspace="acme", name="reviewer", statements=[allow("decide.merge")])
        )
        await hub.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="group:reviewers",
                role="reviewer",
                resource="project:udl",
            )
        )
        bot = Principal(
            kind=PrincipalKind.AGENT,
            name="bot",
            role="implementer",
            on_behalf_of=Principal(kind=PrincipalKind.USER, name="alice"),
        )
        refused = await statements_for(bot, "acme", hub=hub, db=db, registry=registry)
        ceiling = await ceiling_for(bot, "acme", hub=hub, db=db, registry=registry)
        touches = Touches(on=("project:udl",))
        assert not permitted(refused, "decide.merge", touches, ceiling=ceiling)
        await hub.upsert_record(
            RoleBinding(
                workspace="acme",
                subject="user:alice",
                role="reviewer",
                resource="project:udl",
            )
        )
        allowed = await statements_for(bot, "acme", hub=hub, db=db, registry=registry)
        ceiling = await ceiling_for(bot, "acme", hub=hub, db=db, registry=registry)
        assert permitted(allowed, "decide.merge", touches, ceiling=ceiling)


async def test_an_agent_gets_nothing_its_owner_cannot_do(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub, "bob", Role.GUEST)
        await hub.upsert_record(
            CustomRole(workspace="acme", name="merger", statements=[allow("decide.merge")])
        )
        for resource in ("project:udl", "project:other"):
            await hub.upsert_record(
                RoleBinding(workspace="acme", subject="user:bob", role="merger", resource=resource)
            )
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="agent:claude",
                statement=allow("decide.merge", resources=("project:*",)),
                reason="",
            )
        )
        owner = await statements_for(
            Principal(kind=PrincipalKind.USER, name="bob"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        agent = await statements_for(
            Principal(
                kind=PrincipalKind.AGENT,
                name="claude",
                role="implementer",
                on_behalf_of=Principal(kind=PrincipalKind.USER, name="bob"),
            ),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert not evaluate(owner, "decide.merge", "project:secret").allowed
        touches = Touches(on=("project:secret",))
        assert not permitted(agent, "decide.merge", touches, ceiling=owner)


async def test_an_agent_s_own_deny_still_denies(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await seed_member(hub, "bob", Role.ADMIN)
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="agent:claude",
                statement=deny("decide.merge"),
                reason="No merging here",
            )
        )
        agent = await statements_for(
            Principal(
                kind=PrincipalKind.AGENT,
                name="claude",
                role="implementer",
                on_behalf_of=Principal(kind=PrincipalKind.USER, name="bob"),
            ),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert not evaluate(agent, "decide.merge", "project:udl").allowed


_AGENT_PERMISSIONS = st.sampled_from(["decide.merge", "orch.read", "hub.admin"])
_AGENT_RESOURCES = st.sampled_from(
    ["workspace", "project:udl", "project:other", "project:secret", "project:*", "project:s*"]
)
_PROBED_RESOURCES = ("workspace", "project:udl", "project:other", "project:secret", "hub")


@given(permission=_AGENT_PERMISSIONS, resource=_AGENT_RESOURCES)
def test_whatever_is_bound_to_an_agent_never_allows_more_than_its_owner(
    permission: str, resource: str
) -> None:
    async def run() -> None:
        directory = Path(tempfile.mkdtemp(prefix="udl-agent-owner-"))
        registry = orch_registry()
        async with (
            hub_manager(hub_settings(), registry) as hub,
            DBManager(settings(directory).db, registry) as db,
        ):
            await seed_member(hub, "bob", Role.GUEST)
            await hub.upsert_record(
                CustomRole(
                    workspace="acme",
                    name="merger",
                    statements=[allow("decide.merge"), allow("orch.read")],
                )
            )
            for target in ("project:udl", "project:other"):
                await hub.upsert_record(
                    RoleBinding(
                        workspace="acme", subject="user:bob", role="merger", resource=target
                    )
                )
            await hub.upsert_record(
                AccessRule(
                    workspace="acme",
                    subject="agent:claude",
                    statement=allow(permission, resources=(resource,)),
                    reason="",
                )
            )
            owner = await statements_for(
                Principal(kind=PrincipalKind.USER, name="bob"),
                "acme",
                hub=hub,
                db=db,
                registry=registry,
            )
            agent = await statements_for(
                Principal(
                    kind=PrincipalKind.AGENT,
                    name="claude",
                    role="implementer",
                    on_behalf_of=Principal(kind=PrincipalKind.USER, name="bob"),
                ),
                "acme",
                hub=hub,
                db=db,
                registry=registry,
            )
            for target in _PROBED_RESOURCES:
                if permitted(agent, permission, Touches(on=(target,)), ceiling=owner):
                    assert evaluate(owner, permission, target).allowed

    asyncio.run(run())


_PATTERNS = st.sampled_from(
    [
        "workspace",
        "project:udl",
        "project:other",
        "project:secret",
        "project:u*",
        "project:ud*",
        "project:*",
        "*",
    ]
)
_ASKED_RESOURCES = st.sampled_from(["workspace", "project:udl", "project:other", "project:secret"])


def _pattern_matches(pattern: str, resource: str) -> bool:
    probe = Statement(effect="allow", permissions=("*",), resources=(pattern,))
    return evaluate([probe], "decide.merge", resource).allowed


@given(statement_pattern=_PATTERNS, binding_pattern=_PATTERNS, resource=_ASKED_RESOURCES)
def test_a_role_s_deny_bound_anywhere_still_denies_where_both_patterns_match(
    statement_pattern: str, binding_pattern: str, resource: str
) -> None:
    if not (
        _pattern_matches(statement_pattern, resource)
        and _pattern_matches(binding_pattern, resource)
    ):
        return

    async def run() -> None:
        directory = Path(tempfile.mkdtemp(prefix="udl-deny-bind-"))
        registry = orch_registry()
        async with (
            hub_manager(hub_settings(), registry) as hub,
            DBManager(settings(directory).db, registry) as db,
        ):
            await seed_member(hub, "bob", Role.ADMIN)
            await hub.upsert_record(
                CustomRole(
                    workspace="acme",
                    name="nomerge",
                    statements=[deny("decide.merge", resources=(statement_pattern,))],
                )
            )
            await hub.upsert_record(
                RoleBinding(
                    workspace="acme", subject="user:bob", role="nomerge", resource=binding_pattern
                )
            )
            statements = await statements_for(
                Principal(kind=PrincipalKind.USER, name="bob"),
                "acme",
                hub=hub,
                db=db,
                registry=registry,
            )
            assert not evaluate(statements, "decide.merge", resource).allowed

    asyncio.run(run())


async def test_the_last_owner_cannot_be_denied_by_a_rule(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await hub.upsert_record(
            User(handle="owner", email="owner@example.com", status=UserStatus.ACTIVE)
        )
        await seed_member(hub, "owner", Role.OWNER)
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:owner",
                statement=deny("downloads.read"),
                reason="A rule that would lock the workspace out",
            )
        )
        statements = await statements_for(
            Principal(kind=PrincipalKind.USER, name="owner"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(statements, "downloads.read", WORKSPACE).allowed


async def test_a_disabled_owner_does_not_count_as_another_owner(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await hub.upsert_record(
            User(handle="alice", email="alice@example.com", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(
            User(handle="bob", email="bob@example.com", status=UserStatus.DISABLED)
        )
        await seed_member(hub, "alice", Role.OWNER)
        await seed_member(hub, "bob", Role.OWNER)
        await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:alice",
                statement=deny("downloads.read"),
                reason="Would lock the active owner out",
            )
        )
        alice = await statements_for(
            Principal(kind=PrincipalKind.USER, name="alice"),
            "acme",
            hub=hub,
            db=db,
            registry=registry,
        )
        assert evaluate(alice, "downloads.read", WORKSPACE).allowed

        memberships = Memberships(hub, on_removed=noop_removed)
        with pytest.raises(NotAllowed, match="owner"):
            await memberships.remove("alice", "acme")
        with pytest.raises(NotAllowed, match="owner"):
            await memberships.set("alice", "acme", Role.ADMIN)


def test_resource_overlap_knows_workspace_covers_projects_in_both_orders() -> None:
    from udl.people.resources import overlaps

    assert overlaps("workspace", "project:*")
    assert overlaps("project:*", "workspace")
    assert overlaps("workspace", "project:secret*")
    assert overlaps("project:secret*", "workspace")

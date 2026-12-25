"""
---------------
- test_ceiling.py -
---------------

57.4: an agent or an automation never has more than its owner (AC-D3): its own statements
allow it AND its owner's statements allow it on the same resource now.
"""

# System Imports
from pathlib import Path

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.operations import Touches
from udl.db.manager import DBManager
from udl.errors import NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.grants import ceiling_for, owner_refusal, permitted, statements_for
from udl.people.permissions import BUILT_IN_ROLES, workspace_statements
from udl.people.policy import WORKSPACE, Statement
from udl.people.principals import Principal, PrincipalKind
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.apps.orch.records import Project, ProjectMember


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


def allow(*permissions: str, resources: tuple[str, ...] = (WORKSPACE,)) -> Statement:
    return Statement(effect="allow", permissions=permissions, resources=resources)


def test_permitted_needs_both_the_agent_and_its_owner() -> None:
    own = (allow("downloads.write"),)
    touches = Touches(on=(WORKSPACE,))
    assert permitted(own, "downloads.write", touches)
    assert not permitted(own, "downloads.write", touches, ceiling=())
    assert permitted(own, "downloads.write", touches, ceiling=(allow("downloads.write"),))
    assert not permitted(own, "downloads.write", touches, ceiling=(allow("downloads.read"),))


def test_every_built_in_agent_role_is_under_a_guest_owner() -> None:
    guest = BUILT_IN_ROLES["guest"]
    for role in (
        "agent-worker",
        "agent-supervisor",
        "agent-assigns",
        "agent-answers",
        "agent-reviews",
        "agent-plans",
        "agent-reviewer",
        "agent-admin",
    ):
        own = workspace_statements(role)
        for statement in own:
            for permission in statement.permissions:
                if permission == "*":
                    continue
                assert not permitted(own, permission, Touches(on=(WORKSPACE,)), ceiling=guest), (
                    role,
                    permission,
                )


def test_the_owner_refusal_names_the_agent_and_the_owner() -> None:
    who = Principal(kind=PrincipalKind.AGENT, name="builder", role="implementer")
    refusal = owner_refusal(who, "decide.merge", ())
    assert isinstance(refusal, NotAllowed)
    assert "builder" in refusal.message
    assert "owner may not" in refusal.message


async def test_ceiling_for_is_the_owners_statements_now(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        alice = await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        await hub.upsert_record(Membership(user="alice", workspace="acme", role=Role.OWNER))
        owner = Principal(kind=PrincipalKind.USER, name="alice")
        agent = Principal(
            kind=PrincipalKind.AGENT, name="builder", role="implementer", on_behalf_of=owner
        )

        ceiling = await ceiling_for(agent, "acme", hub=hub, db=db, registry=registry)
        assert ceiling is not None
        assert any(
            "*" in statement.permissions or "downloads.write" in statement.permissions
            for statement in ceiling
        )

        # (The owner is disabled while the agent is in the middle of its work.)
        await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
        disabled = await ceiling_for(agent, "acme", hub=hub, db=db, registry=registry)
        assert disabled == ()


async def test_an_agent_whose_owner_becomes_a_guest_can_only_read(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        DBManager(settings(tmp_path).db, registry) as db,
    ):
        await hub.upsert_record(
            User(
                handle="alice",
                display_name="Alice",
                email="a@example.com",
                status=UserStatus.ACTIVE,
            )
        )
        membership = await hub.upsert_record(
            Membership(user="alice", workspace="acme", role=Role.OWNER)
        )
        await db.upsert_record(Project(name="udl", title="udl"))
        owner = Principal(kind=PrincipalKind.USER, name="alice")
        reader = Principal(
            kind=PrincipalKind.AGENT, name="builder", role="reviewer", on_behalf_of=owner
        )
        own = await statements_for(reader, "acme", hub=hub, db=db, registry=registry)
        ceiling = await ceiling_for(reader, "acme", hub=hub, db=db, registry=registry)
        assert ceiling is not None
        touches = Touches(on=("project:udl",))
        assert permitted(own, "orch.write", touches, ceiling=ceiling, narrow="orch.review_all")

        # (Alice is made a guest with a viewer's seat in the project.)
        await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
        await db.upsert_record(ProjectMember(project="udl", user="alice", role=ProjectRole.VIEWER))
        ceiling = await ceiling_for(reader, "acme", hub=hub, db=db, registry=registry)
        assert ceiling is not None
        assert permitted(own, "orch.read", touches, ceiling=ceiling)
        assert not permitted(own, "orch.write", touches, ceiling=ceiling, narrow="orch.review_all")

"""
----------------------------------------
- test_permissions_records.py -
----------------------------------------

The records the permission policy reads (32.7): a project's decision table and a person's role
in one project.
"""

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.core.service import UDLService
from udl.db.records import RecordScope
from udl.errors import DuplicateKey
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import DecisionKind, Project, ProjectMember
from udl.people.records import ProjectRole


def test_a_project_s_decisions_default_to_maintainers() -> None:
    project = Project(name="udl", title="udl")

    assert project.decisions == {kind: ["maintainer"] for kind in DecisionKind}


def test_a_project_s_decisions_can_name_other_project_roles() -> None:
    project = Project.model_validate(
        {
            "name": "udl",
            "title": "udl",
            "decisions": {"merge": ["maintainer", "contributor"], "done": ["contributor"]},
        }
    )

    assert project.decisions[DecisionKind.MERGE] == ["maintainer", "contributor"]
    assert project.decisions[DecisionKind.DONE] == ["contributor"]
    assert project.decisions[DecisionKind.ANSWER] == ["maintainer"]


def test_a_project_member_is_a_workspace_record_unique_by_project_and_user() -> None:
    member = ProjectMember(project="udl", user="alice", role=ProjectRole.CONTRIBUTOR)

    assert ProjectMember.scope is RecordScope.CONFIG
    assert ProjectMember.indexed == ("project", "user")
    assert ProjectMember.unique == (("project", "user"),)
    assert (member.project, member.user, member.role) == (
        "udl",
        "alice",
        ProjectRole.CONTRIBUTOR,
    )


def test_a_project_member_refuses_an_unknown_role() -> None:
    with pytest.raises(ValidationError):
        ProjectMember.model_validate({"project": "udl", "user": "alice", "role": "owner"})


def test_a_project_s_decisions_refuse_a_role_it_does_not_have() -> None:
    with pytest.raises(ValidationError):
        Project.model_validate(
            {"name": "udl", "title": "udl", "decisions": {"merge": ["maintainers"]}}
        )


async def test_a_project_member_is_unique_by_project_and_user(service: UDLService) -> None:
    records = AppRecords(service.db)
    await records.save(ProjectMember(project="udl", user="alice", role=ProjectRole.VIEWER))

    with pytest.raises(DuplicateKey):
        await records.save(ProjectMember(project="udl", user="alice", role=ProjectRole.MAINTAINER))
    await records.save(ProjectMember(project="other", user="alice", role=ProjectRole.VIEWER))


async def test_a_project_s_decisions_round_trip(service: UDLService) -> None:
    records = AppRecords(service.db)
    project = await records.save(
        Project.model_validate(
            {
                "name": "decided",
                "title": "Decided",
                "decisions": {"merge": ["contributor"], "answer": ["viewer"]},
            }
        )
    )

    found = await records.get(Project, project.id)
    assert found is not None
    assert found.decisions[DecisionKind.MERGE] == ["contributor"]
    assert found.decisions[DecisionKind.ANSWER] == ["viewer"]

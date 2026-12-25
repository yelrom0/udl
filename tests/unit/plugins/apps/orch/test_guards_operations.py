"""The guards operations (62.4 step 3): list, set and remove one guard at a time."""

# Package Imports
import pytest

# Local Imports
from udl.core.models import Deleted as DeletedShape
from udl.core.operations import project_resource
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    Guard,
    Guards,
    ListGuardsRequest,
    RemoveGuardRequest,
    SetGuardRequest,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import ProjectRecords, RepoRecords


async def test_guards_operations_have_their_models_and_hints() -> None:
    offered = {op.name: op for op in Orch.operations()}

    assert offered["list_guards"].request is ListGuardsRequest
    assert offered["list_guards"].response is Guards
    assert offered["list_guards"].hints.read_only is True
    assert offered["list_guards"].hints.resource is project_resource
    assert offered["set_guard"].request is SetGuardRequest
    assert offered["set_guard"].response is Guards
    assert offered["set_guard"].hints.admin is True
    assert offered["set_guard"].hints.resource is project_resource
    assert offered["remove_guard"].request is RemoveGuardRequest
    assert offered["remove_guard"].response is DeletedShape
    assert offered["remove_guard"].hints.destructive is True
    assert offered["remove_guard"].hints.idempotent is True
    assert offered["remove_guard"].hints.admin is True
    assert offered["remove_guard"].hints.resource is project_resource


async def test_a_repos_guards_are_listed(service: UDLService) -> None:
    found = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})

    assert isinstance(found, Guards)
    assert (found.project, found.repo) == ("udl", "udl")
    assert set(found.guards) == {"gate"}
    gate = found.guards["gate"]
    assert isinstance(gate, Guard)
    assert gate.command == ["make", "check"]


async def test_setting_one_guard_keeps_the_others(service: UDLService) -> None:
    await service.call(
        "orch_set_guard",
        {
            "project": "udl",
            "repo": "udl",
            "name": "format",
            "guard": {"command": ["make", "fmt"], "step": 1, "within": 10},
        },
    )
    found = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})

    assert isinstance(found, Guards)
    assert set(found.guards) == {"gate", "format"}
    fmt = found.guards["format"]
    assert isinstance(fmt, Guard)
    assert fmt.command == ["make", "fmt"]
    assert fmt.within == 10
    gate = found.guards["gate"]
    assert isinstance(gate, Guard)
    assert gate.command == ["make", "check"]


async def test_a_repo_guard_can_be_switched_off(service: UDLService) -> None:
    found = await service.call(
        "orch_set_guard",
        {"project": "udl", "repo": "udl", "name": "format", "guard": "off"},
    )

    assert isinstance(found, Guards)
    assert found.guards["format"] == "off"


async def test_a_project_guard_cannot_be_switched_off(service: UDLService) -> None:
    with pytest.raises(NotAllowed, match="project"):
        await service.call(
            "orch_set_guard",
            {"project": "udl", "name": "format", "guard": "off"},
        )


async def test_setting_a_project_guard_leaves_repo_guards_alone(service: UDLService) -> None:
    found = await service.call(
        "orch_set_guard",
        {"project": "udl", "name": "lint", "guard": {"command": ["make", "lint"]}},
    )

    assert isinstance(found, Guards)
    assert found.repo is None
    assert set(found.guards) == {"lint"}
    lint = found.guards["lint"]
    assert isinstance(lint, Guard)
    assert lint.command == ["make", "lint"]
    repo = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})
    assert isinstance(repo, Guards)
    assert set(repo.guards) == {"gate"}


async def test_removing_a_guard_removes_only_that_one(service: UDLService) -> None:
    await service.call(
        "orch_set_guard",
        {"project": "udl", "repo": "udl", "name": "format", "guard": {"command": ["true"]}},
    )
    removed = await service.call(
        "orch_remove_guard", {"project": "udl", "repo": "udl", "name": "format"}
    )
    again = await service.call(
        "orch_remove_guard", {"project": "udl", "repo": "udl", "name": "format"}
    )
    found = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})

    assert isinstance(removed, DeletedShape)
    assert isinstance(again, DeletedShape)
    assert removed.deleted is True
    assert again.deleted is False
    assert isinstance(found, Guards)
    assert set(found.guards) == {"gate"}


async def test_a_guard_on_a_repo_that_is_not_there_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match="nope"):
        await service.call("orch_list_guards", {"project": "udl", "repo": "nope"})


async def test_an_agent_cannot_set_or_remove_a_guard(service: UDLService) -> None:
    who = Principal(kind=PrincipalKind.AGENT, name="deepseek-a", role="manager")
    token = current_principal.set(who)
    try:
        with pytest.raises(NotAllowed):
            await service.call(
                "orch_set_guard",
                {
                    "project": "udl",
                    "repo": "udl",
                    "name": "format",
                    "guard": {"command": ["true"]},
                },
            )
        with pytest.raises(NotAllowed):
            await service.call(
                "orch_remove_guard", {"project": "udl", "repo": "udl", "name": "gate"}
            )
    finally:
        current_principal.reset(token)
    repos = RepoRecords(AppRecords(service.db), ProjectRecords(AppRecords(service.db)))
    repo = await repos.repo("udl", "udl")
    assert repo is not None
    assert set(repo.guards) == {"gate"}

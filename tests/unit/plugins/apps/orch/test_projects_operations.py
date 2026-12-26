"""
-------------------------------------
- test_projects_operations.py -
-------------------------------------

The catalogue's operations (26.6): the projects and their repos, on the CLI, the API and MCP
through udl's generated adapters. `orch_list_projects` and `orch_get_project` read;
`orch_set_project`, `orch_delete_project`, `orch_set_repo` and `orch_delete_repo` are an admin's.

A project is set by its name: one that is there is edited, and what is not given is kept.
"""

# System Imports
from pathlib import Path
from typing import Any

# Package Imports
import pytest

# Local Imports
from udl.core.models import Deleted as DeletedShape
from udl.core.operations import OperationHints, project_resource
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed, ToolUnavailable
from udl.people.principals import Principal as Caller
from udl.people.principals import PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import appgit
from udl.plugins.apps.orch.models import (
    DeleteProjectRequest,
    DeleteRepoRequest,
    GetProjectRequest,
    Guard,
    ListProjectsRequest,
    Project,
    ProjectInfo,
    Projects,
    Repo,
    SetProjectRequest,
    SetRepoRequest,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import RepoRecords
from udl.plugins.integrations.base import Account, ConnectMethod

# (The operations this file is of, in the order the app offers them.)
PROJECT_OPERATIONS: list[str] = [
    "list_projects",
    "get_project",
    "set_project",
    "delete_project",
    "set_repo",
    "delete_repo",
]


def test_orch_offers_the_projects_operations() -> None:
    offered = {op.name: op for op in Orch.operations()}

    assert [name for name in offered if name in PROJECT_OPERATIONS] == PROJECT_OPERATIONS
    # (Reading a project changes nothing; setting one again replaces it; a delete is a delete.)
    assert offered["list_projects"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(read_only=True, narrow="orch.review_all")
    assert offered["get_project"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(read_only=True, narrow="orch.review_all")
    assert offered["set_project"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(admin=True)
    assert offered["delete_project"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(destructive=True, idempotent=True, admin=True)
    assert offered["set_repo"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(admin=True, resource=project_resource)
    assert offered["delete_repo"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(destructive=True, idempotent=True, admin=True, resource=project_resource)
    # (Every operation's request and answer are its own models, so the API and MCP have schemas.)
    assert offered["set_project"].request is SetProjectRequest
    assert offered["set_project"].response is Project
    assert offered["list_projects"].request is ListProjectsRequest
    assert offered["list_projects"].response is Projects
    assert offered["get_project"].response is ProjectInfo
    assert offered["delete_project"].request is DeleteProjectRequest
    assert offered["delete_project"].response is DeletedShape
    assert offered["set_repo"].request is SetRepoRequest
    assert offered["set_repo"].response is Repo
    assert offered["delete_repo"].request is DeleteRepoRequest


async def test_the_projects_operations_are_offered_as_orch_s(service: UDLService) -> None:
    names = [op.name for op in service.operations.in_namespace("orch")]
    offered = {f"orch_{name}" for name in PROJECT_OPERATIONS}

    assert [name for name in names if name in offered] == [
        f"orch_{name}" for name in PROJECT_OPERATIONS
    ]


# ---------------------------------------------------------------------------------------------
# Reading them
# ---------------------------------------------------------------------------------------------


async def test_the_projects_are_listed(service: UDLService) -> None:
    found = await service.call("orch_list_projects", {})

    assert isinstance(found, Projects)
    assert [project.name for project in found.projects] == ["udl"]
    assert found.projects[0].review_bot == "claude[bot]"


async def test_a_project_is_read_with_its_repos(service: UDLService) -> None:
    found = await service.call("orch_get_project", {"name": "udl"})

    assert isinstance(found, ProjectInfo)
    assert found.project.title == "udl"
    assert [(repo.name, repo.github) for repo in found.repos] == [("udl", "yelrom0/udl")]


async def test_a_project_that_is_not_there_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match=r"liively"):
        await service.call("orch_get_project", {"name": "liively"})


# ---------------------------------------------------------------------------------------------
# Setting them
# ---------------------------------------------------------------------------------------------


async def a_project(service: UDLService, **request: Any) -> Project:
    """The answer of `orch_set_project`, as any interface's caller gets it."""
    found = await service.call("orch_set_project", request)

    assert isinstance(found, Project)
    return found


async def test_a_project_is_created(service: UDLService) -> None:
    made = await a_project(
        service,
        name="liively",
        title="Liively",
        description="The house's own work.",
        merge="agent",
        promotion=["rc", "main"],
    )

    assert (made.name, made.merge, made.promotion) == ("liively", "agent", ["rc", "main"])
    read = await service.call("orch_get_project", {"name": "liively"})
    assert isinstance(read, ProjectInfo)
    assert read.project.description == "The house's own work."


async def test_setting_a_project_again_edits_what_is_given(service: UDLService) -> None:
    # (A project is set by its name: what the caller does not give stays as it was, so changing
    # a title is not also clearing its rules.)
    edited = await a_project(service, name="udl", title="udl, the downloader")

    assert edited.title == "udl, the downloader"
    assert edited.rules == "Never push to main."
    assert edited.review_bot == "claude[bot]"
    assert edited.description == "What udl is."


async def test_a_new_project_needs_a_title(service: UDLService) -> None:
    with pytest.raises(NotAllowed, match="title"):
        await a_project(service, name="liively")


async def test_a_project_is_deleted_with_its_repos(service: UDLService) -> None:
    found = await service.call("orch_delete_project", {"name": "udl"})

    assert isinstance(found, DeletedShape)
    assert found.deleted is True
    with pytest.raises(DoesNotExist):
        await service.call("orch_get_project", {"name": "udl"})


async def test_deleting_a_project_that_is_not_there_says_so(service: UDLService) -> None:
    found = await service.call("orch_delete_project", {"name": "liively"})

    assert isinstance(found, DeletedShape)
    assert found.deleted is False


# ---------------------------------------------------------------------------------------------
# Repos
# ---------------------------------------------------------------------------------------------


async def a_repo(service: UDLService, **request: Any) -> Repo:
    """The answer of `orch_set_repo`, as any interface's caller gets it."""
    found = await service.call("orch_set_repo", request)

    assert isinstance(found, Repo)
    return found


async def test_a_repo_is_created_in_the_only_project(service: UDLService) -> None:
    # (A project is optional while udl has one, as an account is, 11.4.)
    made = await a_repo(service, name="docs", github="yelrom0/udl-docs", account="github:yelrom0")

    assert (made.project, made.name, made.base_branch) == ("udl", "docs", "main")


async def test_setting_a_repo_again_edits_what_is_given(service: UDLService) -> None:
    edited = await a_repo(service, name="udl", base_branch="rc")

    assert edited.base_branch == "rc"
    assert edited.github == "yelrom0/udl"
    gate_guard = edited.guards["gate"]
    assert isinstance(gate_guard, Guard)
    assert gate_guard.command == ["make", "check"]


async def test_a_repo_keeps_its_named_checks_and_its_gate(service: UDLService) -> None:
    made = await a_repo(
        service,
        name="udl",
        checks={"unit": ["make", "test-unit"], "e2e": ["make", "e2e"]},
    )
    made_checks = {
        name: guard.command
        for name, guard in made.guards.items()
        if isinstance(guard, Guard) and guard.on == "request"
    }
    assert made_checks == {"unit": ["make", "test-unit"], "e2e": ["make", "e2e"]}
    made_gate = made.guards["gate"]
    assert isinstance(made_gate, Guard)
    assert made_gate.command == ["make", "check"]
    read = ProjectInfo.model_validate(await service.call("orch_get_project", {"name": "udl"}))
    read_checks = {
        name: guard.command
        for name, guard in read.repos[0].guards.items()
        if isinstance(guard, Guard) and guard.on == "request"
    }
    assert read_checks == {"unit": ["make", "test-unit"], "e2e": ["make", "e2e"]}
    kept = await a_repo(service, name="udl", base_branch="rc")
    kept_checks = {
        name: guard.command
        for name, guard in kept.guards.items()
        if isinstance(guard, Guard) and guard.on == "request"
    }
    assert kept_checks == {"unit": ["make", "test-unit"], "e2e": ["make", "e2e"]}


async def test_setting_a_gate_keeps_its_settings_and_other_guards(service: UDLService) -> None:
    repos = RepoRecords(AppRecords(service.db))
    found = await repos.repo("udl", "udl")
    assert found is not None
    await repos.save_repo(
        found.model_copy(
            update={
                "guards": {
                    "gate": Guard(
                        command=["old"],
                        title="gate",
                        on="push",
                        step=3,
                        within=7,
                        memory=1024,
                        required=False,
                    ),
                    "deploy": Guard(command=["make", "deploy"], title="deploy", on="push", step=2),
                    "unit": Guard(command=["make", "unit"], title="unit", on="request", step=4),
                }
            }
        )
    )
    edited = await a_repo(service, name="udl", gate=["new", "gate"])
    gate = edited.guards["gate"]
    assert isinstance(gate, Guard)
    assert gate.command == ["new", "gate"]
    assert (gate.step, gate.within, gate.memory, gate.required) == (3, 7, 1024, False)
    deploy = edited.guards["deploy"]
    unit = edited.guards["unit"]
    assert isinstance(deploy, Guard)
    assert isinstance(unit, Guard)
    assert deploy.command == ["make", "deploy"]
    assert unit.command == ["make", "unit"]


async def test_setting_checks_replaces_request_guards_and_keeps_same_name_settings(
    service: UDLService,
) -> None:
    repos = RepoRecords(AppRecords(service.db))
    found = await repos.repo("udl", "udl")
    assert found is not None
    await repos.save_repo(
        found.model_copy(
            update={
                "guards": {
                    "gate": Guard(command=["make", "check"], title="gate", on="push"),
                    "deploy": Guard(command=["make", "deploy"], title="deploy", on="push"),
                    "unit": Guard(
                        command=["make", "unit"], title="unit", on="request", step=2, within=5
                    ),
                    "old": Guard(command=["make", "old"], title="old", on="request"),
                }
            }
        )
    )
    edited = await a_repo(
        service, name="udl", checks={"unit": ["make", "unit2"], "lint": ["make", "lint"]}
    )
    edited_checks = {
        name: guard.command
        for name, guard in edited.guards.items()
        if isinstance(guard, Guard) and guard.on == "request"
    }
    assert set(edited_checks) == {"unit", "lint"}
    assert edited_checks == {"unit": ["make", "unit2"], "lint": ["make", "lint"]}
    unit = edited.guards["unit"]
    assert isinstance(unit, Guard)
    assert (unit.step, unit.within) == (2, 5)
    assert "old" not in edited.guards
    edited_gate = edited.guards["gate"]
    assert isinstance(edited_gate, Guard)
    assert edited_gate.command == ["make", "check"]
    deploy = edited.guards["deploy"]
    assert isinstance(deploy, Guard)
    assert deploy.command == ["make", "deploy"]


async def test_a_check_cannot_take_a_push_guards_name(service: UDLService) -> None:
    repos = RepoRecords(AppRecords(service.db))
    found = await repos.repo("udl", "udl")
    assert found is not None
    await repos.save_repo(
        found.model_copy(
            update={
                "guards": {
                    "gate": Guard(command=["make", "check"], title="gate", on="push"),
                    "deploy": Guard(command=["make", "deploy"], title="deploy", on="push"),
                }
            }
        )
    )
    with pytest.raises(NotAllowed, match="push guard"):
        await a_repo(service, name="udl", checks={"deploy": ["make", "deploy"]})


async def test_a_repo_keeps_its_test_commands(service: UDLService) -> None:
    tests = {"unit": {"argv": ["make", "test-unit"], "minutes": 5}}
    made = await a_repo(service, name="udl", tests=tests)
    assert made.tests["unit"].argv == ["make", "test-unit"]
    assert made.tests["unit"].minutes == 5
    read = ProjectInfo.model_validate(await service.call("orch_get_project", {"name": "udl"}))
    assert read.repos[0].tests["unit"].argv == ["make", "test-unit"]
    kept = await a_repo(service, name="udl", base_branch="rc")
    assert kept.tests["unit"].argv == ["make", "test-unit"]


async def test_an_agent_cannot_set_a_repos_tests(service: UDLService) -> None:
    agent = current_principal.set(
        Caller(kind=PrincipalKind.AGENT, name="deepseek-a", role="implementer")
    )
    try:
        with pytest.raises(NotAllowed):
            await a_repo(
                service,
                name="udl",
                tests={"unit": {"argv": ["make", "test-unit"], "minutes": 5}},
            )
    finally:
        current_principal.reset(agent)


async def test_a_repo_of_a_project_that_is_not_there_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match=r"liively"):
        await a_repo(service, project="liively", name="udl", github="x/y", account="github:yelrom0")


async def test_a_repo_with_an_app_account_needs_git_on_this_machine(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.db.upsert_record(
        Account(integration="github", name="work", method=ConnectMethod.APP)
    )
    monkeypatch.setenv("PATH", str(tmp_path / "no-git"))
    with pytest.raises(ToolUnavailable, match=appgit.GIT_MISSING) as caught:
        await a_repo(service, name="docs", github="acme/docs", account="github:work")
    assert caught.value.hint == appgit.GIT_MISSING_HINT
    read = ProjectInfo.model_validate(await service.call("orch_get_project", {"name": "udl"}))
    assert [repo.name for repo in read.repos] == ["udl"]

    # (An edit that moves an existing repo to an app account is refused too, and changes nothing.)
    with pytest.raises(ToolUnavailable, match=appgit.GIT_MISSING):
        await a_repo(service, name="udl", account="github:work")
    read = ProjectInfo.model_validate(await service.call("orch_get_project", {"name": "udl"}))
    assert read.repos[0].account == "github:yelrom0"


async def test_a_repo_with_an_app_account_is_saved_with_git(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.db.upsert_record(
        Account(integration="github", name="work", method=ConnectMethod.APP)
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text("#!/bin/sh\nexit 0\n")
    git.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    made = await a_repo(service, name="docs", github="acme/docs", account="github:work")
    assert made.account == "github:work"


async def test_a_repo_with_a_token_account_is_saved_without_git(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.db.upsert_record(
        Account(integration="github", name="work", method=ConnectMethod.TOKENS)
    )
    monkeypatch.setenv("PATH", str(tmp_path / "no-git"))
    made = await a_repo(service, name="docs", github="acme/docs", account="github:work")
    assert made.account == "github:work"


async def test_a_repo_is_deleted(service: UDLService) -> None:
    found = await service.call("orch_delete_repo", {"project": "udl", "name": "udl"})

    assert isinstance(found, DeletedShape)
    assert found.deleted is True
    read = await service.call("orch_get_project", {"name": "udl"})
    assert isinstance(read, ProjectInfo)
    assert read.repos == []


async def test_deleting_a_repo_that_is_not_there_says_so(service: UDLService) -> None:
    found = await service.call("orch_delete_repo", {"project": "udl", "name": "docs"})

    assert isinstance(found, DeletedShape)
    assert found.deleted is False


async def test_with_two_projects_the_one_to_work_in_is_named(service: UDLService) -> None:
    await a_project(service, name="liively", title="Liively")

    with pytest.raises(NotAllowed, match="Which project"):
        await a_repo(service, name="docs", github="x/y", account="github:yelrom0")


async def test_a_project_that_is_named_is_the_one_used(service: UDLService) -> None:
    await a_project(service, name="liively", title="Liively")

    made = await a_repo(
        service, project="liively", name="site", github="x/y", account="github:yelrom0"
    )

    assert made.project == "liively"


async def test_a_request_asks_for_a_project_by_its_name(service: UDLService) -> None:
    # (Keys, never ids: an operation takes the name its caller knows.)
    assert "name" in GetProjectRequest.model_fields
    assert "id" not in SetProjectRequest.model_fields

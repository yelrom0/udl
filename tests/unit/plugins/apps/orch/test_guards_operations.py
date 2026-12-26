"""The guards operations (62.4 step 3): list, set and remove one guard at a time."""

# System Imports
import asyncio
from pathlib import Path
from typing import Any

# Package Imports
import pytest

from udl.core.models import Deleted as DeletedShape
from udl.core.operations import project_resource
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed
from udl.hosts.shell import Host, HostTransport
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import (
    CheckGuardImageRequest,
    Guard,
    GuardImageCheck,
    Guards,
    ListGuardsRequest,
    ProjectInfo,
    RemoveGuardRequest,
    SetGuardRequest,
)
from udl.plugins.apps.orch.models import (
    Repo as RepoShape,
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
    assert offered["check_guard_image"].request is CheckGuardImageRequest
    assert offered["check_guard_image"].response is GuardImageCheck
    assert offered["check_guard_image"].hints.admin is True
    assert offered["check_guard_image"].hints.resource is project_resource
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


async def test_ten_guard_changes_at_once_all_stay(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two people setting guards of one repo at once lose none of them (one project lock)."""
    original = AppRecords.list

    async def slow(self: AppRecords, kind: Any, query: Any = None) -> Any:
        found = await original(self, kind, query)
        await asyncio.sleep(0)
        return found

    monkeypatch.setattr(AppRecords, "list", slow)
    await asyncio.gather(
        *[
            service.call(
                "orch_set_guard",
                {
                    "project": "udl",
                    "repo": "udl",
                    "name": f"g{number}",
                    "guard": {"command": ["true"]},
                },
            )
            for number in range(10)
        ]
    )
    found = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})
    assert isinstance(found, Guards)
    assert {f"g{number}" for number in range(10)} <= set(found.guards)


async def test_run_checks_refuses_a_gate_that_was_removed(service: UDLService) -> None:
    await service.call("orch_set_feature", {"key": "1", "title": "A feature"})
    await service.call("orch_set_task", {"key": "1.1", "title": "A task"})
    await service.call("orch_remove_guard", {"project": "udl", "repo": "udl", "name": "gate"})
    with pytest.raises(NotAllowed, match="gate") as caught:
        await service.call("orch_run_checks", {"key": "1.1", "check": "gate"})
    assert caught.value.hint


async def test_defaults_for_a_repo_come_from_its_checkout(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "repo"
    checkout.mkdir()
    (checkout / "Makefile").write_text("check:\n\ttrue\n")
    await service.call(
        "orch_set_repo",
        {"project": "udl", "name": "udl", "checkouts": {"local": str(checkout)}},
    )
    found = await service.call(
        "orch_list_guards", {"project": "udl", "repo": "udl", "defaults": True}
    )
    assert isinstance(found, Guards)
    assert set(found.defaults) == {"check"}
    check = found.defaults["check"]
    assert isinstance(check, Guard)
    assert check.command == ["make", "check"]
    assert found.defaults_problem is None


async def test_defaults_without_a_checkout_say_why(service: UDLService) -> None:
    found = await service.call(
        "orch_list_guards", {"project": "udl", "repo": "udl", "defaults": True}
    )
    assert isinstance(found, Guards)
    assert found.defaults == {}
    assert found.defaults_problem is not None
    assert "\n" not in found.defaults_problem


async def test_a_new_repo_starts_with_the_defaults_that_fit(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "new"
    checkout.mkdir()
    (checkout / "Makefile").write_text("check:\n\ttrue\n")
    made = await service.call(
        "orch_set_repo",
        {
            "project": "udl",
            "name": "fresh",
            "github": "acme/fresh",
            "account": "github:work",
            "checkouts": {"local": str(checkout)},
        },
    )
    assert isinstance(made, RepoShape)
    assert set(made.guards) == {"check"}
    check = made.guards["check"]
    assert isinstance(check, Guard)
    assert check.command == ["make", "check"]


async def test_a_new_repo_without_a_checkout_keeps_make_check(service: UDLService) -> None:
    made = await service.call(
        "orch_set_repo",
        {
            "project": "udl",
            "name": "plain",
            "github": "acme/plain",
            "account": "github:work",
        },
    )
    assert isinstance(made, RepoShape)
    assert set(made.guards) == {"gate"}
    gate = made.guards["gate"]
    assert isinstance(gate, Guard)
    assert gate.command == ["make", "check"]


async def test_an_existing_repo_never_changes_by_itself(
    service: UDLService, tmp_path: Path
) -> None:
    checkout = tmp_path / "old"
    checkout.mkdir()
    (checkout / "Makefile").write_text("check:\n\ttrue\n")
    await service.call(
        "orch_set_repo",
        {"project": "udl", "name": "udl", "checkouts": {"local": str(checkout)}},
    )
    listed = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})
    assert isinstance(listed, Guards)
    assert set(listed.guards) == {"gate"}


async def test_a_project_edit_and_a_guard_change_at_once_keep_both(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = AppRecords.list

    async def slow(self: AppRecords, kind: Any, query: Any = None) -> Any:
        found = await original(self, kind, query)
        await asyncio.sleep(0)
        return found

    monkeypatch.setattr(AppRecords, "list", slow)
    await asyncio.gather(
        service.call("orch_set_project", {"name": "udl", "title": "Edited"}),
        service.call(
            "orch_set_guard",
            {"project": "udl", "name": "format", "guard": {"command": ["true"]}},
        ),
    )
    listed = await service.call("orch_list_guards", {"project": "udl"})
    assert isinstance(listed, Guards)
    assert "format" in listed.guards
    project = await service.call("orch_get_project", {"name": "udl"})
    assert isinstance(project, ProjectInfo)
    assert project.project.title == "Edited"


async def test_auto_merge_and_a_guard_change_at_once_keep_both(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = AppRecords.list

    async def slow(self: AppRecords, kind: Any, query: Any = None) -> Any:
        found = await original(self, kind, query)
        await asyncio.sleep(0)
        return found

    monkeypatch.setattr(AppRecords, "list", slow)
    await asyncio.gather(
        service.call("orch_set_auto_merge", {"project": "udl", "on": False}),
        service.call(
            "orch_set_guard",
            {"project": "udl", "name": "format", "guard": {"command": ["true"]}},
        ),
    )
    listed = await service.call("orch_list_guards", {"project": "udl"})
    assert isinstance(listed, Guards)
    assert "format" in listed.guards


async def test_list_guards_answers_each_guards_last_result(service: UDLService) -> None:
    from datetime import UTC, datetime
    from uuid import uuid4

    from udl.plugins.apps.orch.guard_runs import GuardResult, GuardState
    from udl.plugins.apps.orch.models import GatePurpose, GateState
    from udl.plugins.apps.orch.records import GateJob, GateJobRecords, Task

    now = datetime.now(UTC)
    records = AppRecords(service.db)
    await records.save(Task(project="udl", feature="F-1", key="F-1.1", title="It", repo="udl"))
    job = GateJob(
        id=uuid4(),
        project="udl",
        task="F-1.1",
        agent="a",
        host="local",
        purpose=GatePurpose.PUSH,
        check="gate",
        sha="a" * 40,
        origin_sha="b" * 40,
        base="",
        state=GateState.FAILED,
        title="It",
        body="",
        queued_at=now,
        started_at=now,
        ended_at=now,
        exit_code=1,
        output="",
        guards=[
            GuardResult(
                name="gate",
                title="gate",
                source="repo",
                step=1,
                required=True,
                state=GuardState.FAILED,
                exit_code=1,
                seconds=2.5,
                ran_on="local",
            )
        ],
    )
    await GateJobRecords(records).save(job)
    found = await service.call("orch_list_guards", {"project": "udl", "repo": "udl"})
    assert isinstance(found, Guards)
    last = found.last["gate"]
    assert last.state == "failed"
    assert last.seconds == 2.5
    assert last.task == "F-1.1"
    assert last.when is not None


async def test_checking_a_guard_image_asks_only_a_machine_with_a_checkout(
    service: UDLService,
) -> None:
    await service.db.upsert_record(
        Host(name="remote", transport=HostTransport.SSH, ssh="remote", work_dir="/w")
    )
    await service.call(
        "orch_set_guard",
        {
            "project": "udl",
            "name": "box",
            "guard": {
                "run_in": "container",
                "command": ["true"],
                "image": "python@sha256:" + "a" * 64,
                "image_tag": "python:3.12",
            },
        },
    )
    # (A machine there is with no checkout, and a machine there is not at all.)
    for host in ("remote", "nowhere"):
        answer = await service.call(
            "orch_check_guard_image",
            {"project": "udl", "name": "box", "host": host},
        )
        assert isinstance(answer, GuardImageCheck)
        assert answer.problem is not None
        assert host in answer.problem
        assert "local" in answer.problem


async def test_an_unexpected_error_asking_the_machine_is_logged_not_shown(
    service: UDLService,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await service.call(
        "orch_set_guard",
        {
            "project": "udl",
            "name": "box",
            "guard": {
                "run_in": "container",
                "command": ["true"],
                "image": "python@sha256:" + "a" * 64,
                "image_tag": "python:3.12",
            },
        },
    )

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("private engine details")

    monkeypatch.setattr("udl.hosts.container.choose_engine", broken)
    with caplog.at_level("WARNING"):
        answer = await service.call(
            "orch_check_guard_image",
            {"project": "udl", "name": "box", "host": "local"},
        )
    assert isinstance(answer, GuardImageCheck)
    assert answer.problem == "the machine could not be asked"
    assert "private engine details" in caplog.text
    assert "private engine details" not in (answer.problem or "")

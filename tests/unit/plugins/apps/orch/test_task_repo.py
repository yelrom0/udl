"""
-----------------------
- test_task_repo.py -
-----------------------

The repo a task is done in (45.59): one of its project's, by its name there or by its name on
GitHub. Any other text was kept, and the task's pull could then never be merged.
"""

# System Imports
import pytest

# Local Imports
from udl.core.service import UDLService
from udl.errors import DoesNotExist
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import OwnerKind, Task
from udl.plugins.apps.orch.records import NoteRecords, Repo, RepoRecords, TaskRecords
from udl.plugins.apps.orch.task_repos import put_right_task_repos


async def repo_of(service: UDLService, **given: object) -> str | None:
    """What a task holds as its repo, once it was set with `given`."""
    found = await service.call("orch_set_task", {"key": "26.1", **given})
    assert isinstance(found, Task)
    return found.repo


@pytest.mark.parametrize("given", ["udl", "yelrom0/udl", "Yelrom0/UDL"])
async def test_a_repo_is_kept_by_its_name_in_the_project(service: UDLService, given: str) -> None:
    assert await repo_of(service, repo=given) == "udl"


async def test_a_new_task_s_repo_is_held_to_the_same_rule(service: UDLService) -> None:
    made = await service.call(
        "orch_set_task", {"feature": "26", "title": "It", "repo": "yelrom0/udl"}
    )
    assert isinstance(made, Task)
    assert made.repo == "udl"


async def test_a_repo_the_project_does_not_have_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match="There is no repo called 'yelrom0/other' in 'udl'") as e:
        await repo_of(service, repo="yelrom0/other")
    assert e.value.hint is not None
    assert "udl (yelrom0/udl)" in e.value.hint
    assert await repo_of(service, title="Projects and their repos") is None


async def test_a_github_repository_two_repos_have_is_not_guessed(service: UDLService) -> None:
    await RepoRecords(AppRecords(service.db)).save_repo(
        Repo(project="udl", name="docs", github="yelrom0/udl", account="github:yelrom0")
    )
    with pytest.raises(DoesNotExist, match="'yelrom0/udl' is more than one repo of 'udl'") as e:
        await repo_of(service, repo="yelrom0/udl")
    assert "docs (yelrom0/udl), udl (yelrom0/udl)" in (e.value.hint or "")
    assert await repo_of(service, repo="docs") == "docs"


async def test_a_project_without_repos_says_so(service: UDLService) -> None:
    await RepoRecords(AppRecords(service.db)).delete_repo("udl", "udl")
    with pytest.raises(DoesNotExist) as e:
        await repo_of(service, repo="udl")
    assert "orch_set_repo" in (e.value.hint or "")


async def test_a_task_s_repo_can_be_taken_away(service: UDLService) -> None:
    assert await repo_of(service, repo="udl") == "udl"
    assert await repo_of(service, repo="") is None


async def test_what_was_kept_before_is_put_right(service: UDLService) -> None:
    records = AppRecords(service.db)
    tasks = TaskRecords(records)

    async def hold(key: str, repo: str | None) -> None:
        found = await tasks.task("udl", key)
        assert found is not None
        await tasks.save_task(found.model_copy(update={"repo": repo}))

    await hold("26.1", "yelrom0/udl")
    await hold("26.2", "somewhere/else")
    for _ in range(2):  # (again at the next start: nothing is left to do, and nothing is said)
        await put_right_task_repos(records)

    first, second = await tasks.task("udl", "26.1"), await tasks.task("udl", "26.2")
    assert first is not None
    assert second is not None
    assert (first.repo, second.repo) == ("udl", None)
    notes = NoteRecords(records)
    assert await notes.for_owner(OwnerKind.TASK, first.id) == []
    said = [one.text for one in await notes.for_owner(OwnerKind.TASK, second.id)]
    assert said == ["'somewhere/else' is not a repo of this project, so the task has none now."]

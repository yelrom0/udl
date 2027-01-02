"""
-----------------
- task_repos.py -
-----------------

The repo a task is done in (45.59): always one of its project's, kept by its name there. People
and assistants have its name on GitHub in front of them, so that is understood too.
"""

# System Imports
from collections.abc import Sequence
from typing import TYPE_CHECKING

# Local Imports
from udl.errors import DoesNotExist
from udl.plugins.apps.orch.models import NoteKind, OwnerKind
from udl.plugins.apps.orch.records import (
    Note,
    NoteRecords,
    ProjectRecords,
    Repo,
    RepoRecords,
    TaskRecords,
)

if TYPE_CHECKING:
    from udl.plugins.apps.base import AppRecords

__all__ = ["put_right_task_repos", "task_repo"]


def _named(repos: Sequence[Repo], given: str) -> list[Repo]:
    """The repos `given` may mean: the one called that, else each with that name on GitHub."""
    called = [one for one in repos if one.name == given]
    return called or [one for one in repos if one.github.lower() == given.lower()]


async def task_repo(records: AppRecords, project: str, given: str) -> str | None:
    """The name `project` has for the repo `given`, by its name there or on GitHub (none for
    ""). Raises DoesNotExist, naming the repos there are, when it has none or several of it."""
    if not given:
        return None
    repos = await RepoRecords(records).repos(project)
    found = _named(repos, given)
    if len(found) == 1:
        return found[0].name
    there = ", ".join(f"{one.name} ({one.github})" for one in repos)
    raise DoesNotExist(
        f"{given!r} is more than one repo of {project!r}"
        if found
        else f"There is no repo called {given!r} in {project!r}",
        hint=f"Its repos are: {there}." if there else "It has none yet: add one (`orch_set_repo`).",
    )


async def put_right_task_repos(records: AppRecords) -> None:
    """Tasks that were kept with a repo their project doesn't have by that name: the name it has
    for it, or none, which a note on the task then says."""
    tasks = TaskRecords(records)
    for project in await ProjectRecords(records).projects():
        repos = await RepoRecords(records).repos(project.name)
        names = {one.name for one in repos}
        for task in await tasks.tasks(project.name):
            if not task.repo or task.repo in names:
                continue
            found = _named(repos, task.repo)
            name = found[0].name if len(found) == 1 else None
            await tasks.save_task(task.model_copy(update={"repo": name}))
            if name is None:
                await NoteRecords(records).add(
                    Note(
                        owner_kind=OwnerKind.TASK,
                        owner=task.id,
                        note_kind=NoteKind.SYSTEM,
                        text=f"{task.repo!r} is not a repo of this project, so the task has none "
                        "now.",
                    )
                )

"""
------------------------------
- test_search.py -
------------------------------

29.15: tags on tasks, and finding a task by a word of its key or title or by a tag. A tag is a
lowercase slug, kept sorted and without repeats; `orch_set_task` sets and clears them; a search
matches every word in a task's key or title and every `tag:<name>` term against the task's tags,
newest change first; and `orch_list_tasks` takes a tag to narrow it by.
"""

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.core.service import UDLService
from udl.plugins.apps.orch.models import FoundTasks, Task, Tasks


@pytest.fixture
async def tagged(service: UDLService) -> UDLService:
    """The fixture's project and two tasks: 26.1 a `bug` and a `docs` one, 26.2 a `bug` one."""
    await service.call("orch_set_task", {"key": "26.1", "tags": ["docs", "bug"]})
    await service.call("orch_set_task", {"key": "26.2", "tags": ["bug"]})
    return service


# ---------------------------------------------------------------------------------------------
# What a tag is
# ---------------------------------------------------------------------------------------------


async def test_a_task_s_tags_are_kept_sorted_and_without_repeats(service: UDLService) -> None:
    """(A set in meaning: the order it was given in is not what it says, so the same tags read
    the same on every task.)"""
    made = await service.call("orch_set_task", {"key": "26.1", "tags": ["ui", "bug", "ui"]})

    assert isinstance(made, Task)
    assert made.tags == ["bug", "ui"]


async def test_a_tag_that_is_not_a_lowercase_slug_is_refused(service: UDLService) -> None:
    with pytest.raises(ValidationError):
        await service.call("orch_set_task", {"key": "26.1", "tags": ["Bug"]})


async def test_setting_tags_replaces_them_and_an_empty_set_clears_them(
    tagged: UDLService,
) -> None:
    replaced = await tagged.call("orch_set_task", {"key": "26.2", "tags": ["docs"]})
    assert isinstance(replaced, Task)
    assert replaced.tags == ["docs"]

    cleared = await tagged.call("orch_set_task", {"key": "26.2", "tags": []})

    assert isinstance(cleared, Task)
    assert cleared.tags == []


async def test_an_edit_that_names_no_tags_keeps_them(tagged: UDLService) -> None:
    kept = await tagged.call("orch_set_task", {"key": "26.2", "title": "A new title"})

    assert isinstance(kept, Task)
    assert kept.tags == ["bug"]


# ---------------------------------------------------------------------------------------------
# Finding one
# ---------------------------------------------------------------------------------------------


async def test_an_empty_query_finds_nothing(tagged: UDLService) -> None:
    """(Nothing asked is not a search: every task would come back, which is not what a person
    who typed nothing meant.)"""
    for query in ("", "   "):
        found = await tagged.call("orch_search", {"query": query})

        assert isinstance(found, FoundTasks)
        assert found.tasks == []


async def test_a_word_of_a_title_finds_the_task(tagged: UDLService) -> None:
    found = await tagged.call("orch_search", {"query": "PROJECTS"})

    assert isinstance(found, FoundTasks)
    assert [one.key for one in found.tasks] == ["26.1"]


async def test_a_key_finds_the_task(tagged: UDLService) -> None:
    found = await tagged.call("orch_search", {"query": "26.2"})

    assert isinstance(found, FoundTasks)
    assert [one.key for one in found.tasks] == ["26.2"]


async def test_tag_bug_lists_exactly_the_tagged_tasks_newest_change_first(
    tagged: UDLService,
) -> None:
    # (26.2 was tagged last, so it is the one changed last.)
    found = await tagged.call("orch_search", {"query": "tag:bug"})

    assert isinstance(found, FoundTasks)
    assert [one.key for one in found.tasks] == ["26.2", "26.1"]
    assert found.tasks[0].tags == ["bug"]
    assert (found.tasks[0].feature, found.tasks[0].state) == ("26", "open")


async def test_several_tags_all_apply(tagged: UDLService) -> None:
    found = await tagged.call("orch_search", {"query": "tag:bug tag:docs"})

    assert isinstance(found, FoundTasks)
    assert [one.key for one in found.tasks] == ["26.1"]


async def test_a_word_beside_a_tag_still_matches_the_title(tagged: UDLService) -> None:
    """(`tag:bug` alone finds both; with `projects` beside it, only the one whose title says it.)"""
    found = await tagged.call("orch_search", {"query": "tag:bug Projects"})

    assert isinstance(found, FoundTasks)
    assert [one.key for one in found.tasks] == ["26.1"]


async def test_a_tag_nobody_carries_finds_nothing(tagged: UDLService) -> None:
    found = await tagged.call("orch_search", {"query": "tag:ui"})

    assert isinstance(found, FoundTasks)
    assert found.tasks == []


async def test_a_tag_term_is_not_a_word_of_a_title(tagged: UDLService) -> None:
    """(A bare `tag:` names no tag, so it is a word — and no title says it.)"""
    found = await tagged.call("orch_search", {"query": "tag:"})

    assert isinstance(found, FoundTasks)
    assert found.tasks == []


async def test_listing_tasks_takes_a_tag(tagged: UDLService) -> None:
    listed = await tagged.call("orch_list_tasks", {"tag": "bug"})

    assert isinstance(listed, Tasks)
    assert [one.key for one in listed.tasks] == ["26.1", "26.2"]

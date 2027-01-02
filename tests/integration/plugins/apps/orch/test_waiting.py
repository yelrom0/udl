"""
-------------------
- test_waiting.py -
-------------------

45.17: what waits on the person in a workspace, across every project they may see: the open
questions to people, the actions due, and the pulls ready to merge — by the inbox's own rule.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.interfaces import Harness
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import READY, OwnerKind, QuestionState, Waiting
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Link,
    Question,
    QuestionRecords,
    TaskRecords,
)
from udl.plugins.registry import APPS


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    found = Harness(tmp_path)
    found.registry.register(APPS, Orch)
    return found


async def _project(service: object, name: str, feature: str, task: str) -> None:
    assert service is not None
    call = service.call  # type: ignore[attr-defined]
    await call("orch_set_project", {"name": name, "title": name.title()})
    await call("orch_set_feature", {"project": name, "key": feature, "title": "Work"})
    await call(
        "orch_set_task", {"project": name, "key": task, "feature": feature, "title": f"Task {task}"}
    )


async def test_waiting_lists_questions_actions_and_ready_pulls_across_projects(
    harness: Harness,
) -> None:
    async with harness.service() as service:
        await _project(service, "alpha", "1", "1.1")
        await _project(service, "beta", "2", "2.1")
        await service.call(
            "orch_set_action", {"project": "alpha", "title": "Send the key", "when": "now"}
        )
        await service.call(
            "orch_set_action", {"project": "beta", "title": "Later thing", "when": "later"}
        )
        await service.call(
            "orch_ask",
            {"project": "alpha", "task": "1.1", "title": "Which theme?", "blocking": True},
        )
        await service.call("orch_ask", {"project": "beta", "task": "2.1", "title": "A small ask"})
        records = AppRecords(service.db)
        tasks = await TaskRecords(records).tasks("beta")
        task = tasks[0]
        await records.save(task.model_copy(update={"state": READY}))
        await records.save(
            Link(
                project="beta",
                owner_kind=OwnerKind.TASK,
                owner=task.key,
                link_kind="pull",
                url="https://github.com/acme/widgets/pull/5",
                title="Widgets",
            )
        )

        found = await service.call("orch_waiting", {})
        assert isinstance(found, Waiting)
        kinds = [(one.kind, one.project, one.key) for one in found.lines]
        assert ("question", "alpha", "Q-1") in kinds
        assert ("question", "beta", "Q-1") in kinds
        assert ("action", "alpha", "A-1") in kinds
        assert ("merge", "beta", "2.1") in kinds
        assert not any(one.title == "Later thing" for one in found.lines)
        # (A blocking question comes first.)
        assert found.lines[0].kind == "question"
        assert found.lines[0].blocking is True


async def test_waiting_leaves_out_questions_not_asked_of_people_or_answered(
    harness: Harness,
) -> None:
    async with harness.service() as service:
        await _project(service, "alpha", "1", "1.1")
        await service.call(
            "orch_ask", {"project": "alpha", "task": "1.1", "title": "Open to people"}
        )
        records = AppRecords(service.db)
        questions = QuestionRecords(records)
        await AgentRecords(records).save_agent(Agent(name="doer", title="Doer", runner="fake"))
        await questions.save_question(
            Question(project="alpha", key="Q-2", title="To an agent", to="doer")
        )
        await questions.save_question(
            Question(
                project="alpha",
                key="Q-3",
                title="Already answered",
                to="humans",
                state=QuestionState.ANSWERED,
            )
        )
        found = await service.call("orch_waiting", {})
        assert isinstance(found, Waiting)
        assert [one.title for one in found.lines] == ["Open to people"]


async def test_waiting_keeps_a_title_with_markup_as_it_is(harness: Harness) -> None:
    async with harness.service() as service:
        await _project(service, "alpha", "1", "1.1")
        title = "<b>bold</b> & <script>alert(1)</script>"
        await service.call("orch_ask", {"project": "alpha", "task": "1.1", "title": title})
        found = await service.call("orch_waiting", {})
        assert isinstance(found, Waiting)
        assert found.lines[0].title == title

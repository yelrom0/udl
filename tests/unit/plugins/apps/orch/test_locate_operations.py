"""45.39: finding a bare link's key over the projects the caller may read."""

from udl.core.service import UDLService
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import LocatedKeys
from udl.plugins.apps.orch.records import (
    Feature,
    FeatureRecords,
    Project,
    ProjectRecords,
    TaskRecords,
)
from udl.plugins.apps.orch.records import Task as TaskRecord


async def _project(service: UDLService, name: str, task: str, title: str) -> None:
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(Project(name=name, title=name))
    await FeatureRecords(records).save_feature(Feature(project=name, key="1", title="One", order=1))
    await TaskRecords(records).save_task(
        TaskRecord(project=name, feature="1", key=task, title=title)
    )


async def test_a_key_is_found_in_every_readable_project(service: UDLService) -> None:
    await _project(service, "platform", "1.1", "On platform")
    await _project(service, "other", "1.1", "On other")

    found = await service.call("orch_locate", {"kind": "task", "key": "1.1"})

    assert isinstance(found, LocatedKeys)
    assert [(one.project, one.title) for one in found.found] == [
        ("other", "On other"),
        ("platform", "On platform"),
    ]


async def test_a_missing_key_is_found_nowhere(service: UDLService) -> None:
    found = await service.call("orch_locate", {"kind": "task", "key": "9.9"})

    assert isinstance(found, LocatedKeys)
    assert found.found == []


async def test_answers_name_the_page_url_when_there_is_a_public_address(
    service: UDLService,
) -> None:
    from pydantic import AnyHttpUrl

    from udl.plugins.apps.orch.models import TaskInfo

    before = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(before, TaskInfo)
    assert before.url is None
    service.settings = service.settings.model_copy(
        update={
            "hub": service.settings.hub.model_copy(
                update={"public_url": AnyHttpUrl("https://hub.example")}
            )
        }
    )
    found = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(found, TaskInfo)
    assert found.url == "https://hub.example/ui/w/default/p/orch/tasks/26.1?project=udl"
    assert found.task.url == found.url

"""
-------------
- changes.py -
-------------

The orchestrator's own change kinds (45.30): each record kind it draws, the permission needed
to hear of it, and the resource a notice about it names.
"""

# System Imports
from typing import TYPE_CHECKING
from uuid import UUID

# Local Imports
from udl.db.changes import ChangeKind
from udl.db.records import Record
from udl.plugins.apps.orch import resources

if TYPE_CHECKING:
    from udl.db.manager import DBManager

__all__ = ["change_kinds"]


def _project(record: Record) -> str:
    name = getattr(record, "name", None)
    if isinstance(name, str) and name:
        return resources.project(name)
    project = getattr(record, "project", "")
    return resources.project(project)


async def _project_of(_db: DBManager, record: Record) -> str:
    return _project(record)


async def _feature(record: Record) -> str:
    return resources.feature(getattr(record, "project", ""), getattr(record, "key", ""))


async def _feature_of(_db: DBManager, record: Record) -> str:
    return await _feature(record)


async def _task_feature(_db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    feature = str(getattr(record, "feature", ""))
    if feature:
        return resources.feature(project, feature)
    return resources.project(project)


async def _agent(_db: DBManager, record: Record) -> str:
    return resources.agent(getattr(record, "name", ""))


async def _project_named(_db: DBManager, record: Record) -> str:
    return resources.project(getattr(record, "project", ""))


async def _task_lookup(db: DBManager, project: str, key: str) -> str:
    """The feature a task `key` of `project` belongs to, else the project."""
    from udl.db.records import RecordQuery
    from udl.plugins.apps.orch.records import Task

    if key:
        found = await db.list_records(
            Task, RecordQuery(where={"project": project, "key": key}, limit=1)
        )
        if found and found[0].feature:
            return resources.feature(project, found[0].feature)
    return resources.project(project)


async def _task_by_id(db: DBManager, task_id: object) -> str | None:
    from udl.plugins.apps.orch.records import Task

    if isinstance(task_id, UUID):
        found = await db.get_record(Task, task_id)
        if found is not None:
            return await _task_feature(db, found)
    return None


async def _link(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    owner_kind = str(getattr(record, "owner_kind", ""))
    owner = str(getattr(record, "owner", ""))
    if owner_kind == "feature" and owner:
        return resources.feature(project, owner)
    if owner_kind == "task" and owner:
        return await _task_lookup(db, project, owner)
    return resources.project(project)


async def _action(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    return resources.project(project)


async def _question(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    return resources.project(project)


async def _message(db: DBManager, record: Record) -> str | None:
    from udl.plugins.apps.orch.records import Question

    question_id = getattr(record, "question", None)
    if not isinstance(question_id, UUID):
        return None
    found = await db.get_record(Question, question_id)
    if found is None:
        return None
    return await _question(db, found)


async def _note(db: DBManager, record: Record) -> str | None:
    from udl.plugins.apps.orch.records import Feature, HumanAction, Question

    owner_kind = str(getattr(record, "owner_kind", ""))
    owner_id = getattr(record, "owner", None)
    if not isinstance(owner_id, UUID):
        return None
    if owner_kind == "task":
        return await _task_by_id(db, owner_id)
    if owner_kind == "feature":
        found = await db.get_record(Feature, owner_id)
        if found is not None:
            return await _feature(found)
        return None
    if owner_kind == "question":
        found = await db.get_record(Question, owner_id)
        return None if found is None else await _question(db, found)
    if owner_kind == "action":
        found = await db.get_record(HumanAction, owner_id)
        return None if found is None else await _action(db, found)
    return None


async def _state_change(db: DBManager, record: Record) -> str | None:
    return await _task_by_id(db, getattr(record, "task", None))


async def _wait(db: DBManager, record: Record) -> str | None:
    return await _task_by_id(db, getattr(record, "task", None))


async def _review(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    return resources.project(project)


async def _gate_job(db: DBManager, record: Record) -> str:
    return await _review(db, record)


async def _session(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if project and isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    if project:
        return resources.project(project)
    return resources.agent(getattr(record, "agent", ""))


async def _sign_in(record: Record) -> str:
    return resources.sign_in(
        str(getattr(record, "machine", "")),
        str(getattr(record, "harness", "")),
        str(getattr(record, "name", "")),
    )


async def _sign_in_of(_db: DBManager, record: Record) -> str:
    return await _sign_in(record)


async def _host_issue(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    if project:
        return resources.project(project)
    return resources.host(getattr(record, "host", ""))


async def _model_outage(_db: DBManager, record: Record) -> str:
    return resources.agent(getattr(record, "agent", ""))


async def _usage_alert(_db: DBManager, record: Record) -> str:
    return resources.agent(getattr(record, "agent", ""))


def change_kinds() -> tuple[ChangeKind, ...]:
    """The orch record kinds a page draws."""
    return (
        ChangeKind("orch_project", "orch.read", _project_of, plugin="orch"),
        ChangeKind("orch_project_member", "orch.read", _project_named, plugin="orch"),
        ChangeKind("orch_repo", "orch.read", _project_named, plugin="orch"),
        ChangeKind("orch_feature", "orch.read", _feature_of, plugin="orch"),
        ChangeKind("orch_task", "orch.read", _task_feature, plugin="orch"),
        ChangeKind("orch_link", "orch.read", _link, plugin="orch"),
        ChangeKind("orch_action", "orch.read", _action, plugin="orch"),
        ChangeKind("orch_report", "orch.read", _project_named, plugin="orch"),
        ChangeKind("orch_question", "orch.read", _question, plugin="orch"),
        ChangeKind("orch_message", "orch.read", _message, plugin="orch"),
        ChangeKind("orch_note", "orch.read", _note, plugin="orch"),
        ChangeKind("orch_state_change", "orch.read", _state_change, plugin="orch"),
        ChangeKind("orch_wait", "orch.read", _wait, plugin="orch"),
        ChangeKind("orch_review", "orch.read", _review, plugin="orch"),
        ChangeKind("orch_gate_job", "orch.read", _gate_job, plugin="orch"),
        ChangeKind("orch_agent", "orch.read", _agent, plugin="orch"),
        ChangeKind("orch_agent_session", "orch.read", _session, plugin="orch"),
        ChangeKind("sign_in", "orch.read", _sign_in_of, plugin="orch"),
        ChangeKind("orch_host_issue", "orch.read", _host_issue, plugin="orch"),
        ChangeKind("orch_model_outage", "orch.read", _model_outage, plugin="orch"),
        ChangeKind("orch_usage_alert", "orch.read", _usage_alert, plugin="orch"),
    )

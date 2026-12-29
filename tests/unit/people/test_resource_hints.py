"""
--------------------------
- test_resource_hints.py -
--------------------------

The generated resource-hint check for 57.3: every operation whose request names a project,
agent, host, account, feature, key or session says what resource it touches, and a request that
names one puts that name in its resource. An operation whose field does not name a single
resource is listed below with its reason.
"""

# System Imports
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Final
from uuid import uuid4

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.core.operations import Operation, OperationRegistry, Touches
from udl.core.service import UDLService
from udl.db.records import RecordQuery
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import records as stored
from udl.plugins.apps.orch.models import MergePolicy
from udl.plugins.registry import PluginRegistry
from udl.plugins.runners.base import SessionRef

# Operations that name one of the fields without touching one resource of that kind: each has a
# reason here, so a new operation cannot quietly say nothing.
EXCEPTIONS: Final[dict[str, str]] = {
    "orch_chat_start": "a chat with a person's own harness is the workspace's; the host starts it",
    "orch_report": "a report is about its project; the agent and session only say who wrote it",
    "orch_check_guard_image": (
        "a container guard belongs to its project; the host only says which engine looks it up"
    ),
    "orch_locate": (
        "it looks a key up across every project the caller may read; the key names no one project"
    ),
}

_RESOURCE_FIELDS: Final = frozenset(
    {"project", "agent", "host", "account", "feature", "key", "session"}
)
_NAME_OPERATIONS: Final = frozenset(
    {
        "get_action",
        "set_action",
        "run_action",
        "delete_action",
        "get_schedule",
        "set_schedule",
        "run_schedule",
        "delete_schedule",
    }
)


def _operations() -> list[Operation]:
    return list(OperationRegistry.discover(PluginRegistry.discover(builtin_only=True)))


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    """A service with one project, and a task, question, action and session to name."""
    async with UDLService(settings(tmp_path), registry=orch_registry()) as running:
        records = AppRecords(running.db)
        await records.save(
            stored.Project(
                name="udl",
                title="udl",
                description="What udl is.",
                merge=MergePolicy.HUMAN,
                review_bot="claude[bot]",
                rules="Never push to main.",
            )
        )
        await records.save(
            stored.Task(
                project="udl",
                feature="probe-feature",
                key="probe-key",
                title="A task to name",
                spec="The spec.",
            )
        )
        await records.save(
            stored.Question(
                project="udl",
                key="probe-key",
                title="A question to name",
                task="probe-key",
            )
        )
        await records.save(
            stored.HumanAction(
                project="udl",
                key="probe-key",
                title="An action to name",
                task="probe-key",
            )
        )
        await records.save(
            stored.AgentSession(
                id=uuid4(),
                agent="probe-session",
                project="probe-session",
                task="probe-key",
                ref=SessionRef(runner="fake", id="s1", cwd="/", host="local"),
            )
        )
        yield running


def test_every_operation_that_names_a_resource_declares_it() -> None:
    missing: list[str] = []
    for op in _operations():
        fields = set(op.request.model_fields) & _RESOURCE_FIELDS
        if not fields and op.name not in _NAME_OPERATIONS:
            continue
        if op.name in EXCEPTIONS:
            continue
        if op.hints.resource is None and op.hints.resource_async is None:
            missing.append(op.name)
    assert not missing, (
        "Operations whose request names a resource but declares no resource rule "
        f"(add a resource rule, or an entry in EXCEPTIONS with its reason): {sorted(missing)}"
    )


async def test_every_operation_that_names_a_resource_puts_the_name_in_it(
    service: UDLService,
) -> None:
    failures: list[str] = []
    for op in _operations():
        if op.name in EXCEPTIONS:
            continue
        fields = sorted(set(op.request.model_fields) & _RESOURCE_FIELDS)
        checks: list[tuple[str, object, str]] = []
        for field in fields:
            if field == "session":
                session = await AppRecords(service.db).list(
                    stored.AgentSession, RecordQuery(where={"agent": "probe-session"})
                )
                assert session
                checks.append((field, session[0].id, "probe-session"))
            else:
                sentinel = f"probe-{field}"
                checks.append((field, sentinel, sentinel))
        if op.name in _NAME_OPERATIONS:
            checks.append(("name", "probe-name", "probe-name"))
        for field, value, sentinel in checks:
            request = op.request.model_construct()
            object.__setattr__(request, field, value)
            if op.hints.resource_async is not None:
                resource = await op.hints.resource_async(service, request)
            elif op.hints.resource is not None:
                resource = op.hints.resource(request)
            else:
                failures.append(f"{op.name}: no resource rule for {field}")
                continue
            if isinstance(resource, Touches):
                resources = (*resource.on, *resource.beside)
            elif isinstance(resource, str):
                resources = (resource,)
            else:
                resources = tuple(resource)
            if not any(sentinel in one for one in resources):
                failures.append(f"{op.name}.{field}: {resources!r} does not name {sentinel!r}")
    assert not failures, "\n".join(failures)

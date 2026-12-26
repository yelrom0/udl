"""
---------------------
- test_permissions.py -
---------------------

Automations run for the person who last saved them (32.7): the saved user's id is kept on the
action, the subscription and the schedule; the runner sets `on_behalf_of` to that person; and
each operation an action calls is checked for them at that moment. An automation saved by the
server's key (or before there were people) runs as today.
"""

# System Imports
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.automations.bus import NewEvent
from udl.automations.models import (
    SetActionRequest,
    SetScheduleRequest,
    SetSubscriptionRequest,
)
from udl.automations.runs import ActionRun, RunStatus
from udl.automations.schedules import Schedule
from udl.automations.subscriptions import Subscription
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import Membership, ProjectRole, Role, User, UserStatus
from udl.plugins.actions.base import (
    Action,
    ActionContext,
    ActionOptions,
    ActionOutput,
    ActionPlugin,
)
from udl.plugins.actions.operation import OperationAction
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.models import MergePolicy, Question
from udl.plugins.apps.orch.records import (
    Feature,
    FeatureRecords,
    Project,
    ProjectMember,
    ProjectRecords,
    Task,
    TaskRecords,
)
from udl.plugins.registry import ACTIONS


class WhoAction(ActionPlugin[ActionOptions]):
    """An action that says who the runner ran it for."""

    name = "who"
    options_model = ActionOptions
    summary = "Says who it ran for."

    async def run(self, ctx: ActionContext[ActionOptions]) -> ActionOutput:
        who = current_principal.get()
        behalf = who.on_behalf_of if who is not None else None
        return ActionOutput(
            output={
                "kind": str(who.kind) if who is not None else None,
                "on_behalf_of": behalf.name if behalf is not None else None,
                "on_behalf_of_kind": str(behalf.kind) if behalf is not None else None,
            }
        )


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


@pytest.fixture
async def hub_service(tmp_path: Path) -> AsyncIterator[tuple[UDLService, DBManager]]:
    registry = orch_registry()
    registry.register(ACTIONS, WhoAction)
    registry.register(ACTIONS, OperationAction)
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as service,
    ):
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(
            Project(
                name="udl",
                title="udl",
                merge=MergePolicy.HUMAN,
                review_bot="claude[bot]",
                rules="Never push to main.",
            )
        )
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="Work tracking", spec="Phase 26.", order=26)
        )
        for key in ("26.1", "26.2", "26.3", "26.4"):
            await TaskRecords(records).import_task(
                Task(
                    project="udl",
                    feature="26",
                    key=key,
                    title=f"Task {key}",
                    state="in_progress",
                )
            )
        yield service, hub


async def add_user(hub: DBManager, handle: str, role: Role) -> User:
    user = await hub.upsert_record(
        User(handle=handle, display_name=handle.title(), status=UserStatus.ACTIVE)
    )
    await hub.upsert_record(Membership(user=handle, workspace="acme", role=role))
    return user


def as_user(user: User, **fields: Any) -> Any:
    return current_principal.set(
        Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
            **fields,
        )
    )


async def call(
    service: UDLService, user: User | None, operation: str, request: dict[str, Any]
) -> Any:
    token = current_principal.set(None) if user is None else as_user(user)
    try:
        return await service.call(operation, request)
    finally:
        current_principal.reset(token)


async def save_action(service: UDLService, user: User | None, request: dict[str, Any]) -> None:
    """Save an action directly (as the manager does, without the admin-operation gate)."""
    token = current_principal.set(None) if user is None else as_user(user)
    try:
        await service.automations.set_action(SetActionRequest.model_validate(request))
    finally:
        current_principal.reset(token)


async def save_subscription(
    service: UDLService, user: User | None, request: dict[str, Any]
) -> None:
    token = current_principal.set(None) if user is None else as_user(user)
    try:
        await service.automations.set_subscription(SetSubscriptionRequest.model_validate(request))
    finally:
        current_principal.reset(token)


async def save_schedule(service: UDLService, user: User | None, request: dict[str, Any]) -> None:
    token = current_principal.set(None) if user is None else as_user(user)
    try:
        await service.automations.set_schedule(SetScheduleRequest.model_validate(request))
    finally:
        current_principal.reset(token)


async def stored_action(service: UDLService, name: str) -> Action:
    found = await service.db.list_records(Action, RecordQuery(where={"name": name}))
    assert found
    return found[0]


async def stored_subscription(service: UDLService, name: str) -> Subscription:
    found = await service.db.list_records(Subscription, RecordQuery(where={"name": name}))
    assert found
    return found[0]


async def stored_schedule(service: UDLService, name: str) -> Schedule:
    found = await service.db.list_records(Schedule, RecordQuery(where={"name": name}))
    assert found
    return found[0]


async def test_the_user_who_saved_is_kept_on_action_subscription_and_schedule(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.ADMIN)

    await call(service, alice, "set_action", {"name": "hello", "plugin": "who", "options": {}})
    assert (await stored_action(service, "hello")).saved_by == alice.id

    await call(
        service,
        alice,
        "set_subscription",
        {"name": "hello-mail", "events": ["custom.hello"], "actions": ["hello"]},
    )
    assert (await stored_subscription(service, "hello-mail")).saved_by == alice.id

    await call(
        service, alice, "set_schedule", {"name": "digest", "every": "1h", "actions": ["hello"]}
    )
    assert (await stored_schedule(service, "digest")).saved_by == alice.id
    assert (await stored_subscription(service, "schedule:digest")).saved_by == alice.id

    # The server's key (or udl's own Python) saves as no person: it runs as today.
    await call(service, None, "set_action", {"name": "hello", "plugin": "who", "options": {}})
    assert (await stored_action(service, "hello")).saved_by is None
    await call(
        service,
        None,
        "set_subscription",
        {"name": "hello-mail", "events": ["custom.hello"], "actions": ["hello"]},
    )
    assert (await stored_subscription(service, "hello-mail")).saved_by is None
    await call(
        service, None, "set_schedule", {"name": "digest", "every": "1h", "actions": ["hello"]}
    )
    assert (await stored_schedule(service, "digest")).saved_by is None
    assert (await stored_subscription(service, "schedule:digest")).saved_by is None


async def test_a_member_s_action_that_calls_what_the_member_may_not_is_refused(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(
        service,
        alice,
        {
            "name": "move-done",
            "plugin": "operation",
            "options": {
                "operation": "orch_move_task",
                "arguments": {"project": "udl", "key": "26.1", "to": "done"},
            },
        },
    )
    result = await call(service, None, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "decide.done" in result.run.error.message
    task = await TaskRecords(AppRecords(service.db)).task("udl", "26.1")
    assert task is not None
    assert task.state == "in_progress"


async def test_an_action_saved_by_an_admin_and_then_changed_by_a_member_runs_as_the_member(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    admin = await add_user(hub, "admin", Role.ADMIN)
    alice = await add_user(hub, "alice", Role.MEMBER)
    options = {
        "operation": "orch_move_task",
        "arguments": {"project": "udl", "key": "26.2", "to": "done"},
    }
    await call(
        service,
        admin,
        "set_action",
        {"name": "move-done", "plugin": "operation", "options": options},
    )
    result = await call(service, admin, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.SUCCEEDED
    task = await TaskRecords(AppRecords(service.db)).task("udl", "26.2")
    assert task is not None
    assert task.state == "done"

    # The member edits the action: from then on it is theirs and is checked as theirs.
    await save_action(
        service,
        alice,
        {
            "name": "move-done",
            "plugin": "operation",
            "options": {
                "operation": "orch_move_task",
                "arguments": {"project": "udl", "key": "26.3", "to": "done"},
            },
        },
    )
    assert (await stored_action(service, "move-done")).saved_by == alice.id
    result = await call(service, None, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "decide.done" in result.run.error.message
    task = await TaskRecords(AppRecords(service.db)).task("udl", "26.3")
    assert task is not None
    assert task.state == "in_progress"


async def test_the_runner_sets_on_behalf_of_for_an_event_and_a_schedule(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(service, alice, {"name": "who", "plugin": "who", "options": {}})
    await save_subscription(
        service,
        alice,
        {"name": "on-hello", "events": ["custom.hello"], "actions": ["who"]},
    )
    published = await service.bus.publish(NewEvent(type="custom.hello", data={"name": "x"}))
    assert published is not None
    await service.bus.dispatch(published)
    await service.runner.run_due()
    await service.runner.idle()
    runs = await service.db.list_records(ActionRun, RecordQuery())
    assert len(runs) == 1
    assert runs[0].status is RunStatus.SUCCEEDED
    assert runs[0].output == {
        "kind": "system",
        "on_behalf_of": "alice",
        "on_behalf_of_kind": "user",
    }

    # An owner-saved action, run by a schedule a member saved: the schedule's saver is kept on
    # its linked subscription and the run is theirs.
    await save_action(service, None, {"name": "who-owner", "plugin": "who", "options": {}})
    await save_schedule(service, alice, {"name": "digest", "every": "1h", "actions": ["who-owner"]})
    schedule = await stored_schedule(service, "digest")
    fired = await service.scheduler.run_now(schedule, source="scheduler")
    await service.bus.dispatch(fired)
    await service.runner.run_due()
    await service.runner.idle()
    runs = [
        run
        for run in await service.db.list_records(ActionRun, RecordQuery())
        if run.action == "who-owner"
    ]
    assert len(runs) == 1
    assert runs[0].status is RunStatus.SUCCEEDED
    assert runs[0].output == {
        "kind": "system",
        "on_behalf_of": "alice",
        "on_behalf_of_kind": "user",
    }


async def test_a_disabled_or_removed_person_s_automation_stops_with_a_plain_error(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(service, alice, {"name": "who", "plugin": "who", "options": {}})
    result = await call(service, None, "run_action", {"name": "who"})
    assert result.run.status is RunStatus.SUCCEEDED
    assert result.run.output is not None
    assert result.run.output["on_behalf_of"] == "alice"

    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
    result = await call(service, None, "run_action", {"name": "who"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "no longer active" in result.run.error.message

    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.ACTIVE}))
    memberships = await hub.list_records(
        Membership, RecordQuery(where={"user": "alice", "workspace": "acme"})
    )
    for membership in memberships:
        await hub.delete_record(Membership, membership.id)
    result = await call(service, None, "run_action", {"name": "who"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "no longer a member" in result.run.error.message

    await hub.delete_record(User, alice.id)
    result = await call(service, None, "run_action", {"name": "who"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "no longer active" in result.run.error.message


async def test_a_refused_automation_raises_one_to_action_asking_admins_to_take_it_over(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.records import HumanAction

    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(service, alice, {"name": "who", "plugin": "who", "options": {}})
    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))

    for _ in range(2):
        result = await call(service, None, "run_action", {"name": "who"})
        assert result.run.status is RunStatus.FAILED

    from udl.automations.events import EventRecord
    from udl.plugins.apps.orch import actions as orch_actions

    events = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "automation.owner.missing"})
    )
    assert any(one.data.get("action") == "who" for one in events)
    for _ in range(2):
        await orch_actions.take_over_automation(AppRecords(service.db), "who")
    actions = await AppRecords(service.db).list(HumanAction, RecordQuery(where={"state": "open"}))
    mine = [one for one in actions if "who" in one.title]
    assert len(mine) == 1
    assert mine[0].project == "udl"
    assert mine[0].assignee is None


async def test_an_automation_refused_because_its_owner_lost_the_permission_asks_too(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.records import HumanAction

    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.OWNER)
    await save_action(
        service,
        alice,
        {
            "name": "move-done",
            "plugin": "operation",
            "options": {
                "operation": "orch_move_task",
                "arguments": {"project": "udl", "key": "26.1", "to": "done"},
            },
        },
    )
    membership = (
        await hub.list_records(
            Membership, RecordQuery(where={"user": "alice", "workspace": "acme"})
        )
    )[0]
    await hub.upsert_record(membership.model_copy(update={"role": Role.GUEST}))
    await AppRecords(service.db).save(
        ProjectMember(project="udl", user="alice", role=ProjectRole.VIEWER)
    )
    result = await call(service, None, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "owner may not" in result.run.error.message
    from udl.automations.events import EventRecord
    from udl.plugins.apps.orch import actions as orch_actions

    events = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "automation.owner.missing"})
    )
    assert any(one.data.get("action") == "move-done" for one in events)
    await orch_actions.take_over_automation(AppRecords(service.db), "move-done")
    actions = await AppRecords(service.db).list(HumanAction, RecordQuery(where={"state": "open"}))
    assert any("move-done" in one.title for one in actions)


async def test_a_run_keeps_the_saver_of_its_subscription_when_it_is_deleted_and_replaced(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    """(A run never becomes the owner because its subscription was deleted or replaced.)"""
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    bob = await add_user(hub, "bob", Role.ADMIN)
    await save_action(service, None, {"name": "who", "plugin": "who", "options": {}})
    await save_subscription(
        service,
        alice,
        {"name": "on-hello", "events": ["custom.hello"], "actions": ["who"]},
    )
    published = await service.bus.publish(NewEvent(type="custom.hello", data={}))
    assert published is not None
    await service.bus.dispatch(published)
    old = await stored_subscription(service, "on-hello")
    await service.db.delete_record(Subscription, old.id)
    await save_subscription(
        service,
        bob,
        {"name": "on-hello", "events": ["custom.hello"], "actions": ["who"]},
    )
    await service.runner.run_due()
    await service.runner.idle()
    runs = await service.db.list_records(ActionRun, RecordQuery())
    assert len(runs) == 1
    assert runs[0].status is RunStatus.SUCCEEDED
    assert runs[0].output == {
        "kind": "system",
        "on_behalf_of": "alice",
        "on_behalf_of_kind": "user",
    }


async def test_an_old_run_whose_subscription_is_gone_fails_instead_of_becoming_the_owner(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(service, None, {"name": "who", "plugin": "who", "options": {}})
    await save_subscription(
        service,
        alice,
        {"name": "on-hello", "events": ["custom.hello"], "actions": ["who"]},
    )
    published = await service.bus.publish(NewEvent(type="custom.hello", data={}))
    assert published is not None
    await service.bus.dispatch(published)
    run = (await service.db.list_records(ActionRun, RecordQuery()))[0]
    # (A run queued before the field existed has no saved_by; only the subscription id.)
    await service.db.upsert_record(run.model_copy(update={"saved_by": None}))
    subscription = await stored_subscription(service, "on-hello")
    await service.db.delete_record(Subscription, subscription.id)
    await service.runner.run_due()
    await service.runner.idle()
    stored = await service.db.get_record(ActionRun, run.id)
    assert stored is not None
    assert stored.status is RunStatus.FAILED
    assert stored.error is not None
    assert "gone" in stored.error.message


async def test_a_run_that_cannot_find_its_person_leaves_no_current_run_behind(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.automations.events import current_run

    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(service, alice, {"name": "who", "plugin": "who", "options": {}})
    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
    result = await call(service, None, "run_action", {"name": "who"})
    assert result.run.status is RunStatus.FAILED
    assert current_run.get() is None


async def test_a_public_or_agent_caller_without_a_person_cannot_save_an_automation(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.errors import NotAllowed

    service, _ = hub_service
    public = current_principal.set(Principal(kind=PrincipalKind.PUBLIC, name="public"))
    try:
        with pytest.raises(NotAllowed):
            await service.automations.set_action(
                SetActionRequest.model_validate({"name": "who", "plugin": "who", "options": {}})
            )
    finally:
        current_principal.reset(public)
    agent = current_principal.set(Principal(kind=PrincipalKind.AGENT, name="claude", role="admin"))
    try:
        with pytest.raises(NotAllowed):
            await service.automations.set_action(
                SetActionRequest.model_validate({"name": "who", "plugin": "who", "options": {}})
            )
    finally:
        current_principal.reset(agent)


async def test_an_automation_s_move_and_question_name_the_person_behind_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.records import StateChange

    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.ADMIN)
    automation = current_principal.set(
        Principal(
            kind=PrincipalKind.SYSTEM,
            name="automation",
            on_behalf_of=Principal(
                kind=PrincipalKind.USER,
                name="alice",
                user_id=alice.id,
                workspace="acme",
                role="admin",
            ),
        )
    )
    try:
        await service.call("orch_move_task", {"project": "udl", "key": "26.1", "to": "done"})
        question = await service.call(
            "orch_ask", {"project": "udl", "task": "26.2", "title": "Who?"}
        )
    finally:
        current_principal.reset(automation)
    task = await TaskRecords(AppRecords(service.db)).task("udl", "26.1")
    assert task is not None
    changes = await AppRecords(service.db).list(StateChange, RecordQuery(where={"task": task.id}))
    assert changes[-1].by == "user:alice"
    assert isinstance(question, Question)
    assert question.asked_by == "user:alice"


async def test_an_old_run_without_a_subscription_is_the_owner_without_a_hub(
    tmp_path: Path,
) -> None:
    """(No hub: there are no people, so a run whose subscription is gone is still the owner.)"""
    registry = orch_registry()
    registry.register(ACTIONS, WhoAction)
    registry.register(ACTIONS, OperationAction)
    async with UDLService(settings(tmp_path), registry=registry, workspace="acme") as service:
        await save_action(service, None, {"name": "who", "plugin": "who", "options": {}})
        await save_subscription(
            service,
            None,
            {"name": "on-hello", "events": ["custom.hello"], "actions": ["who"]},
        )
        published = await service.bus.publish(NewEvent(type="custom.hello", data={}))
        assert published is not None
        await service.bus.dispatch(published)
        run = (await service.db.list_records(ActionRun, RecordQuery()))[0]
        subscription = await stored_subscription(service, "on-hello")
        await service.db.delete_record(Subscription, subscription.id)
        await service.runner.run_due()
        await service.runner.idle()
        stored = await service.db.get_record(ActionRun, run.id)
        assert stored is not None
        assert stored.status is RunStatus.SUCCEEDED
        assert stored.output == {
            "kind": "owner",
            "on_behalf_of": None,
            "on_behalf_of_kind": None,
        }


async def test_an_automation_runs_under_its_access_roles_beside_the_person_who_saved_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    admin = await add_user(hub, "admin", Role.ADMIN)
    options = {
        "operation": "orch_move_task",
        "arguments": {"project": "udl", "key": "26.2", "to": "done"},
    }
    await call(
        service,
        admin,
        "set_action",
        {"name": "move-done", "plugin": "operation", "options": options},
    )
    assert (await stored_action(service, "move-done")).access == ["automation-basic"]
    result = await call(service, admin, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.SUCCEEDED

    # With no access roles, the same action (still saved by an admin) may call nothing.
    await call(
        service,
        admin,
        "set_action",
        {
            "name": "move-done",
            "plugin": "operation",
            "options": {
                "operation": "orch_move_task",
                "arguments": {"project": "udl", "key": "26.3", "to": "done"},
            },
            "access": [],
        },
    )
    assert (await stored_action(service, "move-done")).access == []
    result = await call(service, None, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "orch_move_task" in result.run.error.message
    task = await TaskRecords(AppRecords(service.db)).task("udl", "26.3")
    assert task is not None
    assert task.state == "in_progress"


async def test_an_automation_never_gets_more_than_the_person_who_saved_it(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(
        service,
        alice,
        {
            "name": "move-done",
            "plugin": "operation",
            "options": {
                "operation": "orch_move_task",
                "arguments": {"project": "udl", "key": "26.1", "to": "done"},
            },
            "access": ["admin"],
        },
    )
    assert (await stored_action(service, "move-done")).access == ["admin"]
    result = await call(service, None, "run_action", {"name": "move-done"})
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "decide.done" in result.run.error.message
    task = await TaskRecords(AppRecords(service.db)).task("udl", "26.1")
    assert task is not None
    assert task.state == "in_progress"

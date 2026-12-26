"""57.4 review: custom roles in access, no access on schedules/subscriptions, role checks on
save, owner-refusal detection by type, and the owner-missing event."""

# System Imports
import asyncio
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from support.clock import FakeClock
from support.engine import settings
from support.orch import orch_registry
from udl.automations.events import EventRecord
from udl.automations.models import SetScheduleRequest, SetSubscriptionRequest
from udl.automations.runs import RunStatus
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import ActionFailed, NotAllowed, OwnerMayNot
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.grants import statements_cache, statements_for
from udl.people.policy import WORKSPACE, Statement, evaluate
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import CustomRole, Membership, Role, User, UserStatus
from udl.plugins.actions.base import ActionContext, ActionOptions, ActionOutput, ActionPlugin
from udl.plugins.actions.operation import OperationAction
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch import actions as orch_actions
from udl.plugins.apps.orch.agents import Agent, powers_of
from udl.plugins.apps.orch.models import MergePolicy
from udl.plugins.apps.orch.records import HumanAction, Project, ProjectRecords
from udl.plugins.registry import ACTIONS


class RefuseOptions(ActionOptions):
    mode: str = "owner"


class RefuseAction(ActionPlugin[RefuseOptions]):
    name = "refuse"
    options_model = RefuseOptions
    summary = "Refuses in a chosen way."

    async def run(self, ctx: ActionContext[RefuseOptions]) -> ActionOutput:
        if ctx.options.mode == "owner":
            raise OwnerMayNot("something else entirely")
        if ctx.options.mode == "wrapped":
            raise ActionFailed("wrapped failure") from OwnerMayNot("different words")
        if ctx.options.mode == "context":
            try:
                raise OwnerMayNot("handled earlier")
            except OwnerMayNot:
                raise ActionFailed("unrelated failure") from None
        raise NotAllowed("owner may not do this")


class WhoAction(ActionPlugin[ActionOptions]):
    name = "who"
    options_model = ActionOptions
    summary = "Says who it ran for."

    async def run(self, ctx: ActionContext[ActionOptions]) -> ActionOutput:
        return ActionOutput(output={})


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
    registry.register(ACTIONS, RefuseAction)
    registry.register(ACTIONS, OperationAction)
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as service,
    ):
        yield service, hub


async def add_user(hub: DBManager, handle: str, role: Role) -> User:
    user = await hub.upsert_record(
        User(handle=handle, display_name=handle.title(), status=UserStatus.ACTIVE)
    )
    await hub.upsert_record(Membership(user=handle, workspace="acme", role=role))
    return user


async def save_action(service: UDLService, user: User | None, request: dict[str, Any]) -> None:
    from udl.automations.models import SetActionRequest

    token = current_principal.set(
        None
        if user is None
        else Principal(
            kind=PrincipalKind.USER,
            name=user.handle,
            user_id=user.id,
            workspace="acme",
        )
    )
    try:
        await service.automations.set_action(SetActionRequest.model_validate(request))
    finally:
        current_principal.reset(token)


async def run_action(service: UDLService, name: str) -> Any:
    token = current_principal.set(None)
    try:
        return await service.call("run_action", {"name": name})
    finally:
        current_principal.reset(token)


def test_schedules_and_subscriptions_do_not_accept_access() -> None:
    with pytest.raises(ValidationError):
        SetScheduleRequest.model_validate(
            {"name": "digest", "every": "1h", "access": ["automation-basic"]}
        )
    with pytest.raises(ValidationError):
        SetSubscriptionRequest.model_validate(
            {
                "name": "on-hello",
                "events": ["custom.hello"],
                "actions": ["who"],
                "access": ["automation-basic"],
            }
        )


async def test_an_action_s_role_names_are_checked_when_it_is_saved(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="planner",
            statements=[Statement(effect="allow", permissions=("orch.plan",))],
        )
    )
    await save_action(
        service, None, {"name": "ok", "plugin": "who", "options": {}, "access": ["admin"]}
    )
    await save_action(
        service, None, {"name": "mine", "plugin": "who", "options": {}, "access": ["planner"]}
    )
    with pytest.raises(NotAllowed, match="There is no role called 'typo'") as caught:
        await save_action(
            service, None, {"name": "bad", "plugin": "who", "options": {}, "access": ["typo"]}
        )
    assert "Use one of the roles there are:" in (caught.value.hint or "")


async def test_a_custom_role_in_access_gives_an_agent_and_an_automation_its_statements_and_power(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    role = await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="planner",
            statements=[Statement(effect="allow", permissions=("orch.plan", "decide.done"))],
        )
    )
    agent = Principal(kind=PrincipalKind.AGENT, name="a", roles=("planner",))
    statements = await statements_for(agent, "acme", hub=hub, db=service.db)
    assert evaluate(statements, "decide.done", "workspace").allowed
    automation = Principal(kind=PrincipalKind.SYSTEM, name="automation", roles=("planner",))
    automation_statements = await statements_for(automation, "acme", hub=hub, db=service.db)
    assert evaluate(automation_statements, "decide.done", "workspace").allowed
    assert (
        await powers_of(service, Agent(name="a", title="A", runner="fake", access=["planner"]))
    ).plan

    await hub.delete_record(CustomRole, role.id)
    assert await statements_for(agent, "acme", hub=hub, db=service.db) == ()
    assert await statements_for(automation, "acme", hub=hub, db=service.db) == ()


async def test_a_custom_role_never_lets_an_automation_do_what_its_owner_may_not(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    from udl.plugins.apps.orch.records import Feature, FeatureRecords, Task, TaskRecords

    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(
        Project(name="udl", title="udl", merge=MergePolicy.HUMAN)
    )
    await FeatureRecords(records).save_feature(
        Feature(project="udl", key="26", title="Work", spec="", order=26)
    )
    await TaskRecords(records).import_task(
        Task(project="udl", key="26.1", feature="26", title="One", spec="")
    )
    await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="planner",
            statements=[
                Statement(effect="allow", permissions=("orch.plan", "decide.done", "orch.write"))
            ],
        )
    )
    await save_action(
        service,
        alice,
        {
            "name": "plan",
            "plugin": "operation",
            "options": {
                "operation": "orch_move_task",
                "arguments": {"project": "udl", "key": "26.1", "to": "done"},
            },
            "access": ["planner"],
        },
    )
    result = await run_action(service, "plan")
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "owner may not" in result.run.error.message


@pytest.mark.parametrize("mode", ["owner", "wrapped"])
async def test_an_owner_refusal_is_recognised_by_type_and_cause_not_by_words(
    hub_service: tuple[UDLService, DBManager], mode: str
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(
        service, alice, {"name": f"refuse-{mode}", "plugin": "refuse", "options": {"mode": mode}}
    )
    result = await run_action(service, f"refuse-{mode}")
    assert result.run.status is RunStatus.FAILED
    events = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "automation.owner.missing"})
    )
    assert any(one.data.get("action") == f"refuse-{mode}" for one in events)


async def test_an_unrelated_error_that_says_owner_may_not_does_not_ask_admins(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(
        service, alice, {"name": "refuse-words", "plugin": "refuse", "options": {"mode": "words"}}
    )
    result = await run_action(service, "refuse-words")
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert result.run.error.message == "owner may not do this"
    events = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "automation.owner.missing"})
    )
    assert not any(one.data.get("action") == "refuse-words" for one in events)


async def test_an_error_raised_while_handling_an_owner_refusal_does_not_ask_admins(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(
        service,
        alice,
        {"name": "refuse-context", "plugin": "refuse", "options": {"mode": "context"}},
    )
    result = await run_action(service, "refuse-context")
    assert result.run.status is RunStatus.FAILED
    events = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "automation.owner.missing"})
    )
    assert not any(one.data.get("action") == "refuse-context" for one in events)


async def test_a_task_started_in_a_call_reads_again_once_the_call_has_ended(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    role = await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="planner",
            statements=[Statement(effect="allow", permissions=("orch.plan",))],
        )
    )
    who = Principal(kind=PrincipalKind.AGENT, name="a", roles=("planner",))
    go = asyncio.Event()
    started = asyncio.Event()

    async def child() -> tuple[Any, ...]:
        started.set()
        await go.wait()
        return await statements_for(who, "acme", hub=hub, db=service.db)

    with statements_cache():
        before = await statements_for(who, "acme", hub=hub, db=service.db)
        assert evaluate(before, "orch.plan", WORKSPACE).allowed
        task = asyncio.create_task(child())
    await started.wait()
    await hub.delete_record(CustomRole, role.id)
    go.set()
    assert await task == ()


async def test_a_call_that_goes_on_sees_a_removed_role_after_the_clock_moves_five_seconds(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    clock = FakeClock()
    role = await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="planner",
            statements=[Statement(effect="allow", permissions=("orch.plan",))],
        )
    )
    who = Principal(kind=PrincipalKind.AGENT, name="a", roles=("planner",))
    with statements_cache(clock=clock):
        before = await statements_for(who, "acme", hub=hub, db=service.db)
        assert evaluate(before, "orch.plan", WORKSPACE).allowed
        await hub.delete_record(CustomRole, role.id)
        await clock.jump(timedelta(seconds=6))
        assert await statements_for(who, "acme", hub=hub, db=service.db) == ()


async def test_two_calls_at_the_same_time_share_nothing(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, hub = hub_service
    role = await hub.upsert_record(
        CustomRole(
            workspace="acme",
            name="planner",
            statements=[Statement(effect="allow", permissions=("orch.plan",))],
        )
    )
    who = Principal(kind=PrincipalKind.AGENT, name="a", roles=("planner",))
    first_read = asyncio.Event()
    second_done = asyncio.Event()
    seen: dict[str, tuple[Any, ...]] = {}

    async def first_call() -> None:
        with statements_cache():
            seen["first_before"] = await statements_for(who, "acme", hub=hub, db=service.db)
            first_read.set()
            await second_done.wait()
            seen["first_after"] = await statements_for(who, "acme", hub=hub, db=service.db)

    async def second_call() -> None:
        await first_read.wait()
        with statements_cache():
            await hub.delete_record(CustomRole, role.id)
            seen["second"] = await statements_for(who, "acme", hub=hub, db=service.db)
        second_done.set()

    await asyncio.gather(first_call(), second_call())
    assert evaluate(seen["first_before"], "orch.plan", WORKSPACE).allowed
    assert seen["second"] == ()
    assert evaluate(seen["first_after"], "orch.plan", WORKSPACE).allowed


async def test_the_owner_missing_todo_is_in_the_first_project_by_name_and_only_one_open(
    hub_service: tuple[UDLService, DBManager],
) -> None:
    service, _ = hub_service
    records = AppRecords(service.db)
    for name in ("zeta", "alpha"):
        await ProjectRecords(records).save_project(
            Project(name=name, title=name, merge=MergePolicy.HUMAN)
        )
    await orch_actions.take_over_automation(records, "digest")
    await orch_actions.take_over_automation(records, "digest")
    actions = await records.list(HumanAction, RecordQuery(where={"state": "open"}))
    mine = [one for one in actions if "digest" in one.title]
    assert len(mine) == 1
    assert mine[0].project == "alpha"


async def test_a_failing_owner_missing_event_never_hides_the_real_error(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    await save_action(service, alice, {"name": "who", "plugin": "who", "options": {}})
    await hub.upsert_record(alice.model_copy(update={"status": UserStatus.DISABLED}))
    original = service.bus.publish

    async def failing(new: Any) -> Any:
        if getattr(new, "type", None) == "automation.owner.missing":
            raise RuntimeError("bus down")
        return await original(new)

    monkeypatch.setattr(service.bus, "publish", failing)
    result = await run_action(service, "who")
    assert result.run.status is RunStatus.FAILED
    assert result.run.error is not None
    assert "no longer active" in result.run.error.message


async def test_one_mapping_call_counts_few_queries_and_a_permission_removed_counts_next_time(
    hub_service: tuple[UDLService, DBManager], monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.people.records import AccessRule
    from udl.plugins.apps.orch.records import Feature, FeatureRecords, Task, TaskRecords

    service, hub = hub_service
    alice = await add_user(hub, "alice", Role.MEMBER)
    records = AppRecords(service.db)
    await ProjectRecords(records).save_project(
        Project(name="udl", title="udl", merge=MergePolicy.HUMAN)
    )
    await FeatureRecords(records).save_feature(
        Feature(project="udl", key="26", title="Work", spec="", order=26)
    )
    await TaskRecords(records).import_task(
        Task(project="udl", key="26.1", feature="26", title="One", spec="")
    )
    count = 0
    original_hub = hub.list_records
    original_db = service.db.list_records

    async def count_hub(kind: Any, query: Any) -> Any:
        nonlocal count
        count += 1
        return await original_hub(kind, query)

    async def count_db(kind: Any, query: Any) -> Any:
        nonlocal count
        count += 1
        return await original_db(kind, query)

    monkeypatch.setattr(hub, "list_records", count_hub)
    monkeypatch.setattr(service.db, "list_records", count_db)
    user = Principal(kind=PrincipalKind.USER, name="alice", user_id=alice.id, workspace="acme")
    token = current_principal.set(user)
    try:
        count = 0
        await service.call("orch_list_tasks", {"project": "udl"})
        member_count = count
        agent = Principal(
            kind=PrincipalKind.AGENT,
            name="bot",
            role="implementer",
            roles=("agent-worker",),
            workspace="acme",
            on_behalf_of=user,
        )
        current_principal.set(agent)
        count = 0
        await service.call("orch_list_tasks", {"project": "udl"})
        agent_count = count
        current_principal.set(user)
        rule = await hub.upsert_record(
            AccessRule(
                workspace="acme",
                subject="user:alice",
                statement=Statement(
                    effect="deny", permissions=("orch.read",), resources=("workspace",)
                ),
                reason="test",
            )
        )
        with pytest.raises(NotAllowed):
            await service.call("orch_list_tasks", {"project": "udl"})
        await hub.delete_record(AccessRule, rule.id)
        count = 0
        await service.call("orch_list_tasks", {"project": "udl"})
        again_count = count
    finally:
        current_principal.reset(token)
    assert member_count <= 10, member_count
    assert agent_count <= 13, agent_count
    assert again_count <= 10, again_count

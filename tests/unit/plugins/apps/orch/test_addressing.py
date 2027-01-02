"""
-----------------------
- test_addressing.py -
-----------------------

Who a question or a to-do is for, and who sees it (45.55): one table of people and agents
against the five kinds of address, for every read that carries one.
"""

# System Imports
from collections.abc import AsyncIterator, Awaitable, Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

# Package Imports
import pytest

# Local Imports
from support.engine import settings
from support.orch import orch_registry
from udl.automations.models import EventInfo, EventList
from udl.core.service import UDLService
from udl.db.manager import DBManager
from udl.db.models import utcnow
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import OWNER, Principal, PrincipalKind, current_principal
from udl.people.records import (
    CustomRole,
    Group,
    GroupMember,
    Membership,
    ProjectRole,
    Role,
    RoleBinding,
    User,
    UserStatus,
)
from udl.plugins.apps.base import AppEvents, AppRecords
from udl.plugins.apps.orch import addressing
from udl.plugins.apps.orch import plugin as orch_plugin
from udl.plugins.apps.orch.agents import AgentRole, SessionState
from udl.plugins.apps.orch.models import (
    Action,
    Actions,
    ActionState,
    AQuestion,
    ChatAbout,
    ChatPermissionState,
    Inbox,
    MergePolicy,
    Question,
    Questions,
    QuestionState,
    References,
    Waiting,
    WaitingLine,
)
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.reading import item_detail
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    Chat,
    ChatPermission,
    Feature,
    FeatureRecords,
    HumanAction,
    Project,
    ProjectMember,
    ProjectRecords,
    Task,
    TaskRecords,
)
from udl.plugins.apps.orch.records import Question as StoredQuestion

PEOPLE: Final = {
    "olga": Role.OWNER,
    "ada": Role.ADMIN,
    "mia": Role.MEMBER,
    "max": Role.MEMBER,
    "gil": Role.MEMBER,
    "vic": Role.GUEST,
}
"""The people of the workspace: gil is in the group `floor`, max holds the role `cashier`, mia
may answer in the project (its maintainer), and vic may only read it."""


@dataclass
class World:
    """One workspace with its people and agents, and a way to call as any of them."""

    service: UDLService
    hub: DBManager
    who: dict[str, Principal] = field(default_factory=dict[str, Principal])

    @contextmanager
    def caller(self, name: str) -> Generator[None]:
        token = current_principal.set(self.who[name])
        try:
            yield
        finally:
            current_principal.reset(token)

    async def call(self, name: str, operation: str, given: Mapping[str, object]) -> object:
        with self.caller(name):
            return await self.service.call(operation, given)


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    registry = orch_registry()
    hub_settings = HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )
    async with (
        hub_manager(hub_settings, registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as service,
    ):
        found = World(service, hub)
        records = AppRecords(service.db)
        await ProjectRecords(records).save_project(
            Project(name="udl", title="udl", merge=MergePolicy.HUMAN, rules="Rules.")
        )
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="One", spec="Spec.")
        )
        tasks = TaskRecords(records)
        await tasks.save_task(Task(project="udl", feature="26", key="26.1", title="The work"))
        for handle, role in PEOPLE.items():
            user = await hub.upsert_record(User(handle=handle, status=UserStatus.ACTIVE))
            await hub.upsert_record(Membership(user=handle, workspace="acme", role=role))
            found.who[handle] = Principal(
                kind=PrincipalKind.USER,
                name=handle,
                user_id=user.id,
                workspace="acme",
                role=role.value,
            )
        for handle, project_role in {
            "mia": ProjectRole.MAINTAINER,
            "vic": ProjectRole.VIEWER,
        }.items():
            await service.db.upsert_record(
                ProjectMember(project="udl", user=handle, role=project_role)
            )
        await hub.upsert_record(Group(workspace="acme", name="floor", title="Floor"))
        for member in ("user:gil", "agent:worker"):
            await hub.upsert_record(GroupMember(workspace="acme", group="floor", member=member))
        await hub.upsert_record(
            CustomRole(
                workspace="acme",
                name="cashier",
                title="Cashier",
                statements=[
                    Statement(effect="allow", permissions=("orch.read",), resources=("workspace",))
                ],
            )
        )
        await hub.upsert_record(
            RoleBinding(workspace="acme", subject="user:max", role="cashier", created_by="olga")
        )
        agents = AgentRecords(records)
        await agents.save_agent(
            Agent(name="boss", title="boss", runner="fake", role=AgentRole.MANAGER)
        )
        for name in ("worker", "other"):
            await agents.save_agent(
                Agent(
                    name=name,
                    title=name,
                    runner="fake",
                    role=AgentRole.IMPLEMENTER,
                    manager="boss" if name == "worker" else None,
                )
            )
        for name, role in {
            "boss": "manager",
            "worker": "implementer",
            "other": "implementer",
        }.items():
            found.who[name] = Principal(
                kind=PrincipalKind.AGENT, name=name, role=role, workspace="acme"
            )
        found.who["server"] = OWNER
        yield found


ADDRESSES: Final[dict[str, tuple[set[str], set[str]]]] = {
    # address: (who it is for, who else sees it under All)
    "humans": ({"olga", "ada", "mia", "server"}, set()),
    "user:max": ({"max"}, {"olga", "ada", "server"}),
    "agent:other": ({"other"}, {"olga", "ada", "server"}),
    "role:cashier": ({"max"}, {"olga", "ada", "server"}),
    "role:member": ({"mia", "max", "gil"}, {"olga", "ada", "server"}),
    "group:floor": ({"gil", "worker"}, {"olga", "ada", "server"}),
}
EVERYBODY: Final = (*PEOPLE, "boss", "worker", "other", "server")


async def _ask(world: World, to: str, *, by: str = "user:somebody") -> None:
    """An open question to `to`, stored as `orch_ask` stores it."""
    await world.service.db.upsert_record(
        StoredQuestion(
            project="udl",
            key="Q-1",
            asked_by=by,
            to=addressing.normalize(to),
            title="Which one?",
            text="Secret words.",
            task="26.1",
        )
    )


async def _to_do(world: World, to: str, *, by: str = "user:somebody", key: str = "A-1") -> None:
    """An open to-do for `to`, stored as `orch_set_action` stores it."""
    address = addressing.normalize(to)
    await world.service.db.upsert_record(
        HumanAction(
            project="udl",
            key=key,
            title="Do it",
            assignee=None if address == addressing.HUMANS else address,
            made_by=by,
        )
    )


@pytest.mark.parametrize("to", list(ADDRESSES))
async def test_a_question_is_listed_for_whom_it_is_meant_and_nobody_else(
    world: World, to: str
) -> None:
    await _ask(world, to)
    mine, others = ADDRESSES[to]

    for who in EVERYBODY:
        every = await world.call(who, "orch_list_questions", {"project": "udl"})
        own = await world.call(who, "orch_list_questions", {"project": "udl", "who": "me"})
        assert isinstance(every, Questions)
        assert isinstance(own, Questions)
        assert bool(own.questions) is (who in mine), f"{who}, mine"
        assert bool(every.questions) is (who in mine | others), f"{who}, all"
        assert [one.for_me for one in every.questions] in ([], [who in mine]), who


@pytest.mark.parametrize("to", list(ADDRESSES))
async def test_a_to_do_is_listed_for_whom_it_is_meant_and_nobody_else(
    world: World, to: str
) -> None:
    await _to_do(world, to)
    mine, others = ADDRESSES[to]
    if to == "humans":  # (a to-do for nobody in particular is for whoever may write)
        mine = mine | {"max", "gil"}

    for who in EVERYBODY:
        every = await world.call(who, "orch_list_actions", {"project": "udl"})
        own = await world.call(who, "orch_list_actions", {"project": "udl", "who": "me"})
        assert isinstance(every, Actions)
        assert isinstance(own, Actions)
        assert bool(own.actions) is (who in mine), f"{who}, mine"
        assert bool(every.actions) is (who in mine | others), f"{who}, all"
        assert [one.for_me for one in every.actions] in ([], [who in mine]), who


@pytest.mark.parametrize("to", list(ADDRESSES))
async def test_the_inbox_and_the_icons_hold_what_is_meant_for_the_person(
    world: World, to: str
) -> None:
    await _ask(world, to)
    await _to_do(world, to)
    mine, others = ADDRESSES[to]
    may_do = mine | ({"max", "gil"} if to == "humans" else set[str]())

    for who in (*PEOPLE, "server"):
        own = await world.call(who, "orch_inbox", {"project": "udl", "who": "me"})
        every = await world.call(who, "orch_inbox", {"project": "udl", "who": "all"})
        assert isinstance(own, Inbox)
        assert isinstance(every, Inbox)
        assert bool(own.questions) is (who in mine), f"{who}, mine"
        assert bool(own.actions) is (who in may_do), f"{who}, mine"
        # (What an agent is asked waits on that agent: the Questions page has it, not the inbox.)
        asked = to != "agent:other" and who in mine | others
        assert bool(every.questions) is asked, f"{who}, all"
        assert bool(every.actions) is (who in may_do | others), f"{who}, all"
        waiting = await world.call(who, "orch_waiting", {})
        assert isinstance(waiting, Waiting)
        kinds = {line.kind for line in waiting.lines}
        assert ("question" in kinds) is (who in mine), who
        assert ("action" in kinds) is (who in may_do), who


@pytest.mark.parametrize("to", list(ADDRESSES))
async def test_a_question_that_is_not_theirs_is_not_there(world: World, to: str) -> None:
    """(Its page, and a key of it written in a text: both as if it did not exist.)"""
    await _ask(world, to)
    mine, others = ADDRESSES[to]

    for who in EVERYBODY:
        if who in mine | others:
            found = await world.call(who, "orch_get_question", {"project": "udl", "key": "Q-1"})
            assert isinstance(found, AQuestion)
            assert found.question.text == "Secret words."
        else:
            with pytest.raises(DoesNotExist):
                await world.call(who, "orch_get_question", {"project": "udl", "key": "Q-1"})


async def test_a_reference_to_somebody_elses_question_or_to_do_says_nothing(world: World) -> None:
    await _ask(world, "user:max")
    await _to_do(world, "user:max")
    texts = {"project": "udl", "refs": ["udl:question/udl/Q-1", "udl:action/udl/A-1"]}

    seen = await world.call("max", "orch_references", texts)
    unseen = await world.call("gil", "orch_references", texts)

    assert isinstance(seen, References)
    assert isinstance(unseen, References)
    assert {one.title for one in seen.refs} == {"Which one?", "Do it"}
    assert unseen.refs == []


async def test_who_asked_and_who_made_it_keep_seeing_it(world: World) -> None:
    await _ask(world, "user:max", by="user:gil")
    await _to_do(world, "user:max", by="user:gil")

    asked = await world.call("gil", "orch_list_questions", {"project": "udl"})
    made = await world.call("gil", "orch_list_actions", {"project": "udl"})
    own = await world.call("gil", "orch_list_questions", {"project": "udl", "who": "me"})

    assert isinstance(asked, Questions)
    assert isinstance(made, Actions)
    assert isinstance(own, Questions)
    assert [(one.key, one.for_me) for one in asked.questions] == [("Q-1", False)]
    assert [(one.key, one.for_me) for one in made.actions] == [("A-1", False)]
    assert own.questions == []


async def test_an_agent_sees_what_it_asked_and_a_manager_what_its_agents_asked(
    world: World,
) -> None:
    await _ask(world, "humans", by="worker")

    for who, sees in {"worker": True, "boss": True, "other": False}.items():
        found = await world.call(who, "orch_list_questions", {"project": "udl"})
        assert isinstance(found, Questions)
        assert bool(found.questions) is sees, who


# -- asking and answering ------------------------------------------------------------------------


async def test_asking_names_who_it_is_for(world: World) -> None:
    for to, stored in {
        "user:max": "user:max",
        "agent:other": "other",
        "other": "other",
        "role:cashier": "role:cashier",
        "group:floor": "group:floor",
        "humans": "humans",
    }.items():
        found = await world.call(
            "ada", "orch_ask", {"project": "udl", "task": "26.1", "title": "Well?", "to": to}
        )
        assert isinstance(found, Question)
        assert found.to == stored


@pytest.mark.parametrize("to", ["user:nobody", "role:cashiers", "group:flor", "agent:othr", "othr"])
async def test_an_address_that_is_not_there_is_refused(world: World, to: str) -> None:
    with pytest.raises((DoesNotExist, NotAllowed)) as asked:
        await world.call(
            "ada", "orch_ask", {"project": "udl", "task": "26.1", "title": "Well?", "to": to}
        )
    with pytest.raises((DoesNotExist, NotAllowed)):
        await world.call(
            "ada", "orch_set_action", {"project": "udl", "title": "Do it", "assignee": to}
        )

    nearest = {
        "role:cashiers": "role:cashier",
        "group:flor": "group:floor",
        "agent:othr": "other",
        "othr": "other",
    }
    if to in nearest:
        assert nearest[to] in (asked.value.hint or "")


async def test_block_takes_an_address_too(world: World) -> None:
    found = await world.call(
        "ada",
        "orch_block",
        {"project": "udl", "task": "26.1", "reason": "Needs the key.", "to": "group:floor"},
    )

    assert isinstance(found, Question)
    assert (found.to, found.blocking) == ("group:floor", True)


async def test_who_it_is_for_may_answer_without_the_right_to_answer_everything(
    world: World,
) -> None:
    """(max is a member: no `decide.answer`. The question is theirs, so its answer is too. gil
    hears the same of it as of a question that was never asked.)"""
    await _ask(world, "user:max")

    said: list[str] = []
    for key in ("Q-1", "Q-99"):
        with pytest.raises(NotAllowed) as refused:
            await world.call("gil", "orch_answer", {"project": "udl", "key": key, "answer": "Me!"})
        said.append(str(refused.value))
    assert said[0] == said[1]
    found = await world.call(
        "max", "orch_answer", {"project": "udl", "key": "Q-1", "answer": "The blue one."}
    )

    assert isinstance(found, Question)
    assert (found.state, found.answered_by) == (QuestionState.ANSWERED, "user:max")


async def test_somebody_who_may_answer_still_needs_to_see_it(world: World) -> None:
    """(mia may answer in the project; what is asked of max only is not hers.)"""
    await _ask(world, "user:max")

    for operation, given in {
        "orch_answer": {"answer": "Mine"},
        "orch_reply": {"text": "Hello"},
        "orch_close_question": {"outcome": "Nothing"},
        "orch_escalate": {},
        "orch_undo_answer": {},
    }.items():
        with pytest.raises(DoesNotExist):
            await world.call("mia", operation, {"project": "udl", "key": "Q-1", **given})
    with pytest.raises(DoesNotExist):
        await world.call(
            "mia",
            "orch_add_note",
            {"project": "udl", "owner_kind": "question", "owner": "Q-1", "text": "Hello"},
        )


async def test_an_agent_answers_what_is_asked_of_its_group(world: World) -> None:
    await _ask(world, "group:floor")

    found = await world.call(
        "worker", "orch_answer", {"project": "udl", "key": "Q-1", "answer": "Done that."}
    )

    assert isinstance(found, Question)
    assert found.answered_by == "worker"


async def test_a_question_to_a_person_is_passed_up_to_everybody(world: World) -> None:
    await _ask(world, "user:max")

    found = await world.call("ada", "orch_escalate", {"project": "udl", "key": "Q-1"})

    assert isinstance(found, Question)
    assert (found.to, found.escalated) == ("humans", True)


async def test_a_to_do_for_a_group_is_gone_for_all_once_one_did_it(world: World) -> None:
    await _to_do(world, "group:floor")

    with pytest.raises(DoesNotExist):
        await world.call(
            "max", "orch_finish_action", {"project": "udl", "key": "A-1", "result": "x"}
        )
    found = await world.call(
        "worker", "orch_finish_action", {"project": "udl", "key": "A-1", "result": "Done."}
    )
    waiting = await world.call("gil", "orch_waiting", {})

    assert isinstance(found, Action)
    assert found.state is ActionState.DONE
    assert isinstance(waiting, Waiting)
    assert waiting.lines == []


async def test_a_guest_finishes_a_to_do_of_theirs_and_only_that(world: World) -> None:
    await _to_do(world, "user:vic")

    found = await world.call(
        "vic", "orch_finish_action", {"project": "udl", "key": "A-1", "result": "Done."}
    )

    assert isinstance(found, Action)
    await _to_do(world, "humans", key="A-2")
    with pytest.raises((DoesNotExist, NotAllowed)):
        await world.call(
            "vic", "orch_finish_action", {"project": "udl", "key": "A-2", "result": "x"}
        )


async def test_a_to_do_remembers_who_made_it(world: World) -> None:
    made = await world.call(
        "gil", "orch_set_action", {"project": "udl", "title": "Do it", "assignee": "role:cashier"}
    )

    assert isinstance(made, Action)
    assert (made.assignee, made.made_by) == ("role:cashier", "user:gil")
    found = await world.call("gil", "orch_list_actions", {"project": "udl"})
    assert isinstance(found, Actions)
    assert [one.key for one in found.actions] == [made.key]


# -- somebody who is not here any more ------------------------------------------------------------


async def _max_leaves(world: World) -> None:
    for one in await world.hub.list_records(Membership, RecordQuery()):
        if one.user == "max":
            await world.hub.delete_record(Membership, one.id)


async def _max_is_disabled(world: World) -> None:
    for one in await world.hub.list_records(User, RecordQuery()):
        if one.handle == "max":
            await world.hub.upsert_record(one.model_copy(update={"status": UserStatus.DISABLED}))


async def _the_group_goes(world: World) -> None:
    for one in await world.hub.list_records(Group, RecordQuery()):
        await world.hub.delete_record(Group, one.id)


async def _the_role_goes(world: World) -> None:
    for one in await world.hub.list_records(CustomRole, RecordQuery()):
        await world.hub.delete_record(CustomRole, one.id)


async def _the_agent_goes(world: World) -> None:
    for one in await world.service.db.list_records(Agent, RecordQuery()):
        if one.name == "other":
            await world.service.db.delete_record(Agent, one.id)


@pytest.mark.parametrize(
    ("to", "goes"),
    [
        ("user:max", _max_leaves),
        ("user:max", _max_is_disabled),
        ("group:floor", _the_group_goes),
        ("role:cashier", _the_role_goes),
        ("agent:other", _the_agent_goes),
    ],
)
async def test_what_was_for_somebody_who_is_gone_is_everybodys_again(
    world: World, to: str, goes: Callable[[World], Awaitable[None]]
) -> None:
    await _ask(world, to)
    await _to_do(world, to)
    await goes(world)

    questions = await world.call("mia", "orch_list_questions", {"project": "udl", "who": "me"})
    actions = await world.call("mia", "orch_list_actions", {"project": "udl", "who": "me"})

    assert isinstance(questions, Questions)
    assert isinstance(actions, Actions)
    assert [(one.for_me, one.returned) for one in questions.questions] == [(True, True)]
    assert [(one.for_me, one.returned) for one in actions.actions] == [(True, True)]


# -- the addresses themselves ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        (None, "humans"),
        ("", "humans"),
        (" humans ", "humans"),
        ("human:max", "user:max"),
        ("user:max", "user:max"),
        ("agent:other", "other"),
        ("other", "other"),
        ("role:admin", "role:admin"),
        ("group:floor", "group:floor"),
    ],
)
def test_an_address_is_written_one_way(given: str | None, kept: str) -> None:
    assert addressing.normalize(given) == kept


@pytest.mark.parametrize("given", ["user:", "role:", "group: ", "agent:"])
def test_an_address_without_a_name_is_refused(given: str) -> None:
    with pytest.raises(NotAllowed):
        addressing.normalize(given)


@pytest.mark.parametrize("name", ["humans", "role:x", "group:x", "agent:x"])
async def test_an_agent_cannot_be_called_like_an_address(world: World, name: str) -> None:
    with pytest.raises(Exception, match="cannot be called"):
        await world.call("server", "orch_set_agent", {"name": name, "title": "x", "runner": "fake"})


async def test_a_role_that_ran_out_or_is_for_another_project_does_not_count(world: World) -> None:
    await _ask(world, "role:cashier")
    (binding,) = await world.hub.list_records(RoleBinding, RecordQuery())
    for changed in (
        {"expires_at": datetime.now(UTC) - timedelta(days=1)},
        {"expires_at": None, "resource": "project:another"},
    ):
        await world.hub.upsert_record(binding.model_copy(update=changed))
        found = await world.call("max", "orch_list_questions", {"project": "udl"})
        assert isinstance(found, Questions)
        assert found.questions == []
    await world.hub.upsert_record(binding.model_copy(update={"resource": "project:udl"}))
    found = await world.call("max", "orch_list_questions", {"project": "udl"})
    assert isinstance(found, Questions)
    assert len(found.questions) == 1


async def test_a_chat_or_a_mention_reads_no_to_do_its_person_may_not(world: World) -> None:
    """(What a model is given to read is read as the person who asked it.)"""
    await _to_do(world, "user:max")
    records = AppRecords(world.service.db)

    theirs = await item_detail(world.service, records, "user:max", "action:udl:A-1")
    others = await item_detail(world.service, records, "user:gil", "action:udl:A-1")

    assert "Do it" in theirs
    assert others == ""


async def test_a_model_asked_in_a_comment_reads_what_its_person_sees(world: World) -> None:
    """(Its own key may only read the project: whose questions it sees is still its person's.)"""
    await _ask(world, "humans")
    for who, sees in {"ada": True, "gil": False}.items():
        world.who[f"model of {who}"] = Principal(
            kind=PrincipalKind.CHAT,
            name="mention",
            workspace="acme",
            read_only_project="udl",
            on_behalf_of=world.who[who],
        )
        found = await world.call(f"model of {who}", "orch_list_questions", {"project": "udl"})
        assert isinstance(found, Questions)
        assert bool(found.questions) is sees, who


async def test_what_is_waiting_takes_as_many_reads_for_a_thousand_as_for_one(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(The reads depend on the kinds of address, not on how many items, people or groups.)"""
    counted: list[str] = []
    for db in (world.service.db, world.hub):
        listing = db.list_records

        async def counting[R: Record](
            kind: type[R],
            query: RecordQuery,
            listing: Callable[..., Awaitable[list[R]]] = listing,
        ) -> list[R]:
            counted.append(kind.kind)
            return await listing(kind, query)

        monkeypatch.setattr(db, "list_records", counting)
    every = list(ADDRESSES)
    for at, to in enumerate(every):
        await _to_do(world, to, key=f"A-{at}")
    await world.call("gil", "orch_waiting", {})  # (what is read once and kept is not counted)
    counted.clear()
    await world.call("gil", "orch_waiting", {})
    few = len(counted)

    for at in range(60):
        await world.hub.upsert_record(Group(workspace="acme", name=f"g{at}"))
        await world.hub.upsert_record(
            GroupMember(workspace="acme", group=f"g{at}", member="user:gil")
        )
        await world.hub.upsert_record(User(handle=f"p{at}", status=UserStatus.ACTIVE))
        await world.hub.upsert_record(Membership(user=f"p{at}", workspace="acme", role=Role.MEMBER))
        await _to_do(world, f"group:g{at}", key=f"A-{100 + at}")
        await _to_do(world, f"user:p{at}", key=f"A-{200 + at}")
    counted.clear()
    found = await world.call("gil", "orch_waiting", {})

    assert isinstance(found, Waiting)
    assert len(found.lines) == 60 + 3  # (the groups', and humans, role:member, group:floor)
    assert len(counted) == few


async def _events(world: World, who: str, of: str) -> list[EventInfo]:
    found = await world.call(who, "list_events", {"type": of})
    assert isinstance(found, EventList)
    return found.events


async def test_the_events_of_an_item_are_heard_by_whoever_may_see_it(world: World) -> None:
    """(The events list is every member's, and an answer's words are in its event.)"""
    asked = await world.call(
        "olga",
        "orch_ask",
        {"project": "udl", "task": "26.1", "title": "Which floor?", "to": "user:max"},
    )
    assert isinstance(asked, Question)
    await world.call(
        "max", "orch_answer", {"project": "udl", "key": asked.key, "answer": "The second."}
    )
    made = await world.call(
        "olga", "orch_set_action", {"project": "udl", "title": "Open it", "assignee": "group:floor"}
    )
    assert isinstance(made, Action)

    for who, questions, actions in (
        ("max", 2, 0),
        ("gil", 0, 1),
        ("mia", 0, 0),
        ("ada", 2, 1),
        ("olga", 2, 1),
        ("server", 2, 1),
    ):
        assert len(await _events(world, who, "orch.question.*")) == questions, who
        assert len(await _events(world, who, "orch.action.*")) == actions, who
    [answered] = await _events(world, "max", "orch.question.answered")
    assert answered.data["answer"] == "The second."
    with pytest.raises(DoesNotExist, match="No event"):
        await world.call("gil", "get_event", {"id": str(answered.id)})
    assert await world.call("max", "get_event", {"id": str(answered.id)})


async def test_a_question_that_is_gone_leaves_its_events_to_owner_and_admins(world: World) -> None:
    await world.call(
        "olga",
        "orch_ask",
        {"project": "udl", "task": "26.1", "title": "Which?", "to": "user:max"},
    )
    [asked] = await world.service.db.list_records(StoredQuestion, RecordQuery())
    await world.service.db.delete_record(StoredQuestion, asked.id)

    assert await _events(world, "max", "orch.question.*") == []
    assert len(await _events(world, "ada", "orch.question.*")) == 1


async def test_every_other_event_is_heard_as_before(world: World) -> None:
    await world.call("olga", "emit_event", {"type": "custom.bell", "data": {"rang": True}})

    assert len(await _events(world, "gil", "custom.bell")) == 1


# -- a chat that asks for permission (45.57) ------------------------------------------------------


async def _chat_asks(
    world: World, *, state: SessionState = SessionState.RUNNING
) -> tuple[Chat, ChatPermission]:
    """A chat of max's whose harness asks whether it may use Bash."""
    chat = await world.service.db.upsert_record(
        Chat(owner="user:max", runner="claude-code", state=state, title="The night report")
    )
    asked = await world.service.db.upsert_record(
        ChatPermission(
            chat=chat.id,
            owner=chat.owner,
            tool="Bash",
            input={"command": "ls"},
        )
    )
    return chat, asked


async def _permissions(world: World, who: str) -> list[WaitingLine]:
    found = await world.call(who, "orch_waiting", {})
    assert isinstance(found, Waiting)
    return [line for line in found.lines if line.kind == "permission"]


async def test_a_chat_that_asks_waits_on_its_person_and_on_nobody_else(world: World) -> None:
    chat, _ = await _chat_asks(world)
    for who in (*PEOPLE, "server"):
        assert len(await _permissions(world, who)) == (1 if who == "max" else 0), who
    [line] = await _permissions(world, "max")
    assert line.key == str(chat.id)
    assert line.title == "A chat asks to use Bash: The night report"
    assert line.project is None
    assert line.blocking is True
    assert line.since is not None


async def test_the_owner_s_own_chat_waits_on_the_owner(world: World) -> None:
    chat = await world.service.db.upsert_record(
        Chat(owner="user:owner", runner="claude-code", state=SessionState.RUNNING)
    )
    await world.service.db.upsert_record(
        ChatPermission(chat=chat.id, owner=chat.owner, tool="Edit")
    )
    [line] = await _permissions(world, "server")
    assert line.title == "A chat asks to use Edit"  # (a chat nobody named says no name)
    assert await _permissions(world, "olga") == []


async def test_a_chat_about_an_item_waits_in_that_item_s_project(world: World) -> None:
    chat, _ = await _chat_asks(world)
    await world.service.db.upsert_record(
        chat.model_copy(update={"about": ChatAbout(item="task:udl:26.1")})
    )
    [line] = await _permissions(world, "max")
    assert line.project == "udl"


async def test_a_chat_waits_on_somebody_who_may_read_no_project(world: World) -> None:
    await _chat_asks(world)
    for project in await world.service.db.list_records(Project, RecordQuery()):
        await world.service.db.delete_record(Project, project.id)
    assert len(await _permissions(world, "max")) == 1


@pytest.mark.parametrize("answer", [ChatPermissionState.ALLOWED, ChatPermissionState.DENIED])
async def test_an_answered_permission_waits_no_more(
    world: World, answer: ChatPermissionState
) -> None:
    _, asked = await _chat_asks(world)
    await world.service.db.upsert_record(asked.model_copy(update={"state": answer}))
    assert await _permissions(world, "max") == []


@pytest.mark.parametrize("state", [SessionState.ENDED, SessionState.FAILED])
async def test_a_chat_that_is_over_waits_no_more(world: World, state: SessionState) -> None:
    await _chat_asks(world, state=state)
    assert await _permissions(world, "max") == []


async def test_a_permission_nobody_can_answer_any_more_waits_no_more(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(udl was stopped while the harness waited: nothing closes what it had asked.)"""
    await _chat_asks(world)
    later = utcnow() + timedelta(minutes=11)
    monkeypatch.setattr(orch_plugin, "utcnow", lambda: later)
    assert await _permissions(world, "max") == []


async def test_the_events_of_a_chat_are_heard_by_its_person_and_who_may_open_it(
    world: World,
) -> None:
    events = AppEvents(world.service.bus, "orch", Orch.event_types())
    for name in ("started", "event", "permission", "answered", "failed", "ended"):
        await events.emit(
            f"orch.chat.{name}", {"chat": "0b9a1f8e", "owner": "user:max"}, dedupe_key=name
        )
    for who in ("olga", "ada", "mia", "max", "gil", "server"):
        heard = 6 if who in {"max", "server"} else 0
        assert len(await _events(world, who, "orch.chat.*")) == heard, who

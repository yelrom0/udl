"""
----------------------
- test_model_activity.py -
----------------------

20.12: a model's activity — what is running on it now, and the recent tasks, chats and comment
answers that used it — and the models in use, read once per kind.
"""

# System Imports
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.engine import settings
from support.orch import orch_registry
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.errors import DoesNotExist
from udl.hub.config import HubSettings
from udl.hub.manager import hub_manager
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind, current_principal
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
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.model_activity import ModelRef, model_ref
from udl.plugins.apps.orch.models import (
    OPEN,
    Mention,
    MentionState,
    ModelActivity,
    ModelInUse,
    ModelsInUse,
    OwnerKind,
)
from udl.plugins.apps.orch.models import (
    Principal as OrchPrincipal,
)
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    Chat,
    Feature,
    FeatureRecords,
    HumanAction,
    MentionRun,
    Project,
    ProjectMember,
    ProjectRecords,
    Question,
    SessionRecords,
    Task,
    TaskRecords,
)
from udl.plugins.runners.base import SessionRef

NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)


def ref(host: str = "local") -> SessionRef:
    return SessionRef(runner="fake", id="s1", cwd="/work/udl", host=host)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW - timedelta(days=10))


@pytest.fixture
async def service(tmp_path: Path, clock: FakeClock) -> AsyncIterator[UDLService]:
    """The same seeded service as the orch tests' conftest, on a clock the test moves."""
    async with UDLService(settings(tmp_path), registry=orch_registry(), clock=clock) as running:
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(
            Project(name="udl", title="udl", description="What udl is.", rules="Rules.")
        )
        await FeatureRecords(records).save_feature(
            Feature(project="udl", key="26", title="Work tracking", order=26)
        )
        tasks = TaskRecords(records)
        for key, title in (("26.1", "Projects and repos"), ("26.2", "Features and tasks")):
            await tasks.save_task(
                Task(project="udl", feature="26", key=key, title=title, state=OPEN)
            )
        await AgentRecords(records).save_agent(
            Agent(name="deepseek-a", title="deepseek-a", runner="fake")
        )
        yield running


def test_a_model_is_provider_and_name_in_one_place() -> None:
    assert model_ref("openrouter/deepseek/x") == ModelRef("openrouter", "deepseek/x")
    assert model_ref("deepseek/x", provider="openrouter") == ModelRef("openrouter", "deepseek/x")
    assert model_ref("openrouter/deepseek/x", provider="openrouter") == ModelRef(
        "openrouter", "deepseek/x"
    )
    assert model_ref("opus") == ModelRef("", "opus")
    assert model_ref("opus", provider="anthropic") == ModelRef("anthropic", "opus")


async def add_task(
    service: UDLService,
    key: str,
    title: str,
    *,
    project: str = "udl",
    feature: str = "26",
    state: str = "in_progress",
    assignee: str = "deepseek-a",
) -> None:
    records = AppRecords(service.db)
    features = FeatureRecords(records)
    if await features.feature(project, feature) is None:
        await features.save_feature(Feature(project=project, key=feature, title=feature))
    tasks = TaskRecords(records)
    found = await tasks.task(project, key)
    if found is None:
        await tasks.save_task(
            Task(
                project=project,
                feature=feature,
                key=key,
                title=title,
                state=OPEN,
                assignee=assignee,
            )
        )
        found = await tasks.task(project, key)
        assert found is not None
    elif found.state == OPEN:
        found = await tasks.save_task(
            found.model_copy(update={"title": title, "assignee": assignee})
        )
    if found.state != state:
        await tasks.move(
            found,
            state,
            by=OrchPrincipal(kind="human", name="user:owner"),
        )


async def add_session(
    service: UDLService,
    *,
    agent: str = "deepseek-a",
    project: str = "udl",
    task: str,
    model: str = "openrouter/deepseek/x",
    state: SessionState = SessionState.ENDED,
    turns: int = 2,
    tokens_in: int = 100,
    tokens_out: int = 50,
    cost: Decimal | None = Decimal("0.05"),
    created_at: datetime = NOW,
    updated_at: datetime = NOW,
    switched_from: str = "",
    switched_at: datetime | None = None,
) -> AgentSession:
    return await SessionRecords(AppRecords(service.db)).save_session(
        AgentSession(
            agent=agent,
            project=project,
            task=task,
            ref=ref(),
            state=state,
            model=model,
            switched_from=switched_from,
            switched_at=switched_at,
            turns=turns,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost=cost,
            created_at=created_at,
            updated_at=updated_at,
        )
    )


async def test_a_model_s_now_and_recent_tasks_include_a_switched_session_for_each_model(
    service: UDLService,
) -> None:
    await add_task(service, "26.1", "Open one", assignee="deepseek-a")
    await add_task(service, "26.2", "Done one", state="done", assignee="deepseek-a")
    await add_session(
        service,
        task="26.1",
        state=SessionState.RUNNING,
        turns=3,
        tokens_in=200,
        tokens_out=100,
        cost=Decimal("0.10"),
        created_at=NOW,
        updated_at=NOW + timedelta(minutes=1),
    )
    await add_session(
        service,
        task="26.2",
        state=SessionState.ENDED,
        model="anthropic/claude-sonnet",
        switched_from="openrouter/deepseek/x",
        switched_at=NOW - timedelta(minutes=30),
        created_at=NOW - timedelta(hours=2),
        updated_at=NOW - timedelta(minutes=30),
    )

    found = await service.call(
        "orch_model_activity", {"model": "deepseek/x", "provider": "openrouter"}
    )
    assert isinstance(found, ModelActivity)
    assert [(row.kind, row.key) for row in found.now] == [("task", "26.1")]
    now_row = found.now[0]
    assert (now_row.title, now_row.project, now_row.agent) == ("Open one", "udl", "deepseek-a")
    assert now_row.state == "working"
    assert now_row.turns == 3
    assert now_row.tokens == 300
    assert now_row.cost == Decimal("0.10")

    assert [(row.kind, row.key, row.state) for row in found.recent] == [("task", "26.2", "ended")]
    old = found.recent[0]
    assert (old.agent, old.turns, old.tokens, old.cost) == ("deepseek-a", 2, 150, Decimal("0.05"))
    assert old.end == NOW - timedelta(minutes=30)

    switched = await service.call(
        "orch_model_activity", {"model": "claude-sonnet", "provider": "anthropic"}
    )
    assert isinstance(switched, ModelActivity)
    assert [(row.kind, row.key) for row in switched.recent] == [("task", "26.2")]
    assert switched.now == []


async def test_a_chat_is_a_row_only_for_its_own_person(service: UDLService) -> None:
    chats = AppRecords(service.db)
    owner_chat = await chats.save(
        Chat(
            owner="user:owner",
            runner="fake",
            model="openrouter/deepseek/x",
            title="A chat about the board",
            turns=4,
            tokens_in=30,
            tokens_out=20,
            cost=Decimal("0.01"),
            state=SessionState.ENDED,
            created_at=NOW,
            updated_at=NOW + timedelta(minutes=2),
        )
    )
    alice_chat = await chats.save(
        Chat(
            owner="user:alice",
            runner="fake",
            model="openrouter/deepseek/x",
            title="Alice's chat",
            state=SessionState.ENDED,
            created_at=NOW - timedelta(hours=1),
            updated_at=NOW - timedelta(hours=1),
        )
    )

    owner_token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        found = await service.call("orch_model_activity", {"model": "openrouter/deepseek/x"})
    finally:
        current_principal.reset(owner_token)
    assert isinstance(found, ModelActivity)
    assert {(row.kind, row.key) for row in found.recent} == {
        ("chat", str(owner_chat.id)),
        ("chat", str(alice_chat.id)),
    }
    row = next(row for row in found.recent if row.key == str(owner_chat.id))
    assert (row.title, row.agent, row.turns, row.tokens, row.cost) == (
        "A chat about the board",
        "user:owner",
        4,
        50,
        Decimal("0.01"),
    )
    assert "last_text" not in row.model_dump()


async def test_a_provider_chat_is_the_provider_s_model_in_activity_and_in_use(
    service: UDLService,
) -> None:
    chat = await AppRecords(service.db).save(
        Chat(
            owner="user:owner",
            runner="ai",
            provider="openrouter",
            model="deepseek/x",
            title="Provider chat",
            state=SessionState.ENDED,
            created_at=NOW,
            updated_at=NOW + timedelta(minutes=3),
        )
    )

    found = await service.call(
        "orch_model_activity", {"model": "deepseek/x", "provider": "openrouter"}
    )
    assert isinstance(found, ModelActivity)
    assert [(row.kind, row.key) for row in found.recent] == [("chat", str(chat.id))]

    models = await service.call("orch_models_in_use", {})
    assert isinstance(models, ModelsInUse)
    assert {(one.provider, one.name) for one in models.models} == {("openrouter", "deepseek/x")}
    assert models.models[0].last_used == chat.updated_at


async def test_filters_limit_and_offset(service: UDLService, clock: FakeClock) -> None:
    for index in range(3):
        await clock.advance(timedelta(days=1))
        await add_session(
            service,
            task=f"26.{index + 1}",
            model="openrouter/deepseek/x",
            state=SessionState.ENDED,
        )
    since_when = clock.now() - timedelta(hours=12)
    await clock.advance(timedelta(days=1))
    await add_session(
        service,
        task="26.9",
        model="anthropic/claude-sonnet",
        state=SessionState.ENDED,
    )

    page = await service.call(
        "orch_model_activity",
        {"model": "openrouter/deepseek/x", "limit": 2, "offset": 1},
    )
    assert isinstance(page, ModelActivity)
    assert [row.key for row in page.recent] == ["26.2", "26.1"]

    since = await service.call(
        "orch_model_activity",
        {
            "model": "openrouter/deepseek/x",
            "since": since_when,
            "kind": "task",
            "project": "udl",
        },
    )
    assert isinstance(since, ModelActivity)
    assert [row.key for row in since.recent] == ["26.3"]

    only_chats = await service.call(
        "orch_model_activity", {"model": "openrouter/deepseek/x", "kind": "chat"}
    )
    assert isinstance(only_chats, ModelActivity)
    assert only_chats.recent == []


async def test_a_comment_answer_is_a_recent_row_with_its_item_title(
    service: UDLService,
) -> None:
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "26.1")
    assert task is not None
    run = await records.save(
        MentionRun(
            project="udl",
            note=UUID(int=1),
            owner_kind=OwnerKind.TASK,
            owner=task.id,
            owner_key="26.1",
            model=Mention(provider="openrouter", model="deepseek/x", name="deepseek"),
            name="deepseek",
            asked_by="user:owner",
            state=MentionState.ANSWERED,
            started_at=NOW,
            ended_at=NOW + timedelta(minutes=4),
            tokens_in=80,
            tokens_out=20,
            cost_usd=Decimal("0.02"),
        )
    )

    found = await service.call(
        "orch_model_activity", {"model": "deepseek/x", "provider": "openrouter"}
    )
    assert isinstance(found, ModelActivity)
    assert [(row.kind, row.key, row.title) for row in found.recent] == [
        ("comment", "26.1", "Projects and repos")
    ]
    row = found.recent[0]
    assert (row.project, row.agent, row.state, row.start, row.end) == (
        "udl",
        "user:owner",
        "answered",
        NOW,
        NOW + timedelta(minutes=4),
    )
    assert (row.tokens, row.cost) == (100, Decimal("0.02"))
    assert run.id not in row.model_dump().values()

    only = await service.call(
        "orch_model_activity",
        {"model": "deepseek/x", "provider": "openrouter", "kind": "comment"},
    )
    assert isinstance(only, ModelActivity)
    assert [row.kind for row in only.recent] == ["comment"]


async def test_model_activity_asks_mention_runs_for_that_model_only(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = AppRecords(service.db)
    task = await TaskRecords(records).task("udl", "26.1")
    assert task is not None
    for index, model in enumerate(("deepseek/x", "other/y"), 1):
        await records.save(
            MentionRun(
                project="udl",
                note=UUID(int=index),
                owner_kind=OwnerKind.TASK,
                owner=task.id,
                owner_key="26.1",
                model=Mention(provider="openrouter", model=model),
                asked_by="user:owner",
                state=MentionState.ANSWERED,
                started_at=NOW,
                ended_at=NOW + timedelta(minutes=1),
                reply_to=None,
            )
        )
    queries: list[RecordQuery] = []
    original = service.db.list_records

    async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
        if kind is MentionRun:
            queries.append(query)
        return list(await original(kind, query))

    monkeypatch.setattr(service.db, "list_records", counting)
    found = await service.call(
        "orch_model_activity", {"model": "openrouter/deepseek/x", "kind": "comment"}
    )
    assert isinstance(found, ModelActivity)
    assert len(found.recent) == 1
    assert queries
    assert all(query.where.get("model_key") == "openrouter/deepseek/x" for query in queries)


async def test_model_activity_reads_the_sessions_of_open_tasks_in_one_query(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = AgentRecords(AppRecords(service.db))
    agent = await agents.agent("deepseek-a")
    assert agent is not None
    await agents.save_agent(agent.model_copy(update={"model": "openrouter/deepseek/x"}))
    for key in ("26.1", "26.2", "26.3"):
        await add_task(service, key, f"Task {key}")
        await add_session(service, task=key, state=SessionState.RUNNING)

    calls = 0
    original = service.db.list_records

    async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
        nonlocal calls
        if kind is AgentSession and (
            "task" in query.where or "agent" in query.where or "task" in query.among
        ):
            calls += 1
        return list(await original(kind, query))

    monkeypatch.setattr(service.db, "list_records", counting)
    found = await service.call("orch_model_activity", {"model": "openrouter/deepseek/x"})
    assert isinstance(found, ModelActivity)
    assert len(found.now) == 3
    assert calls == 1


async def test_models_in_use_lists_models_with_a_row_or_an_agent_on_them(
    service: UDLService,
) -> None:
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(
            name="idle-agent",
            title="idle-agent",
            runner="fake",
            model="anthropic/claude-sonnet",
        )
    )
    await add_task(service, "26.1", "Open one", assignee="deepseek-a")
    running_session = await add_session(
        service,
        task="26.1",
        state=SessionState.RUNNING,
        model="openrouter/deepseek/x",
    )
    ended_session = await add_session(
        service,
        task="26.2",
        state=SessionState.ENDED,
        model="openrouter/deepseek/x",
    )
    other_session = await add_session(
        service,
        task="26.3",
        state=SessionState.ENDED,
        model="ollama/qwen3",
    )
    await AppRecords(service.db).save(
        Chat(
            owner="user:owner",
            runner="fake",
            model="openrouter/deepseek/x",
            state=SessionState.ENDED,
            created_at=NOW - timedelta(hours=3),
            updated_at=NOW - timedelta(hours=3),
        )
    )

    found = await service.call("orch_models_in_use", {})
    assert isinstance(found, ModelsInUse)
    by_model = {(one.provider, one.name): one for one in found.models}
    assert set(by_model) == {
        ("anthropic", "claude-sonnet"),
        ("openrouter", "deepseek/x"),
        ("ollama", "qwen3"),
    }
    deepseek = by_model[("openrouter", "deepseek/x")]
    assert isinstance(deepseek, ModelInUse)
    assert deepseek.running == 1
    assert deepseek.last_used == max(running_session.updated_at, ended_session.updated_at)
    assert by_model[("anthropic", "claude-sonnet")].running == 0
    assert by_model[("ollama", "qwen3")].last_used == other_session.updated_at


async def test_models_in_use_reads_each_kind_once_whatever_the_model_count(
    service: UDLService,
) -> None:
    async def calls_with(extra: int) -> dict[str, int]:
        for index in range(extra):
            await AppRecords(service.db).save(
                Chat(
                    owner="user:owner",
                    runner="fake",
                    model=f"provider{index}/model{index}",
                    state=SessionState.ENDED,
                )
            )
        seen: dict[str, int] = {}

        async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
            seen[kind.__name__] = seen.get(kind.__name__, 0) + 1
            return list(await original(kind, query))

        original = service.db.list_records
        name = "list_records"
        setattr(service.db, name, counting)
        try:
            await service.call("orch_models_in_use", {})
        finally:
            setattr(service.db, name, original)
        return seen

    await service.call("orch_models_in_use", {})
    few = await calls_with(2)
    many = await calls_with(18)
    assert few == many
    assert few.get("Chat") == 1
    assert few.get("AgentSession") == 2
    assert few.get("Agent") == 1


async def read_records(service: UDLService, call: Awaitable[object]) -> int:
    """How many records `call` reads from the database, counting every returned row."""
    original = service.db.list_records
    reads = 0

    async def counting(kind: type[Record], query: RecordQuery) -> list[Record]:
        nonlocal reads
        found = list(await original(kind, query))
        reads += len(found)
        return found

    name = "list_records"
    setattr(service.db, name, counting)
    try:
        await call
    finally:
        setattr(service.db, name, original)
    return reads


async def test_model_activity_and_models_in_use_read_about_the_same_with_30_and_3_000_sessions(
    service: UDLService,
) -> None:
    for index in range(30):
        await add_session(
            service,
            task="26.1",
            state=SessionState.ENDED,
            model="openrouter/deepseek/x",
            created_at=NOW - timedelta(minutes=index),
            updated_at=NOW - timedelta(minutes=index),
        )
    few_activity = await read_records(
        service,
        service.call("orch_model_activity", {"model": "deepseek/x", "provider": "openrouter"}),
    )
    few_models = await read_records(service, service.call("orch_models_in_use", {}))
    for index in range(30, 3000):
        await add_session(
            service,
            task="26.1",
            state=SessionState.ENDED,
            model="openrouter/deepseek/x",
            created_at=NOW - timedelta(minutes=index),
            updated_at=NOW - timedelta(minutes=index),
        )
    many_activity = await read_records(
        service,
        service.call("orch_model_activity", {"model": "deepseek/x", "provider": "openrouter"}),
    )
    many_models = await read_records(service, service.call("orch_models_in_use", {}))
    assert many_activity <= few_activity + 100
    assert many_models <= few_models + 100


async def test_models_in_use_finds_last_used_of_an_agent_model_outside_the_newest_rows(
    service: UDLService,
) -> None:
    await AgentRecords(AppRecords(service.db)).save_agent(
        Agent(
            name="old-model-agent",
            title="old-model-agent",
            runner="fake",
            model="anthropic/claude-sonnet",
        )
    )
    old = await add_session(
        service,
        task="26.1",
        state=SessionState.ENDED,
        model="anthropic/claude-sonnet",
        created_at=NOW - timedelta(days=2),
        updated_at=NOW - timedelta(days=2),
    )
    for index in range(60):
        await add_session(
            service,
            task="26.2",
            state=SessionState.ENDED,
            model="openrouter/deepseek/x",
            created_at=NOW - timedelta(minutes=index),
            updated_at=NOW - timedelta(minutes=index),
        )
    found = await service.call("orch_models_in_use", {})
    assert isinstance(found, ModelsInUse)
    by_model = {(one.provider, one.name): one for one in found.models}
    assert by_model[("anthropic", "claude-sonnet")].last_used == old.updated_at


async def test_models_in_use_last_used_checks_visibility_like_the_rows(
    tmp_path: Path, clock: FakeClock
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(
            settings(tmp_path), registry=registry, workspace="acme", hub_db=hub, clock=clock
        ) as running,
    ):
        records = AppRecords(running.db)
        projects = ProjectRecords(records)
        await projects.save_project(Project(name="mine", title="Mine"))
        await projects.save_project(Project(name="other", title="Other"))
        features = FeatureRecords(records)
        for project in ("mine", "other"):
            await features.save_feature(Feature(project=project, key="1", title=project))
            await TaskRecords(records).save_task(
                Task(project=project, feature="1", key="1.1", title=f"{project} task", state=OPEN)
            )
        await AgentRecords(records).save_agent(
            Agent(
                name="old-model-agent",
                title="old-model-agent",
                runner="fake",
                model="anthropic/claude-sonnet",
            )
        )
        visible = await add_session(
            running,
            project="mine",
            task="1.1",
            agent="old-model-agent",
            model="anthropic/claude-sonnet",
        )
        await clock.advance(timedelta(minutes=1))
        await add_session(
            running,
            project="other",
            task="1.1",
            agent="hidden-agent",
            model="anthropic/claude-sonnet",
        )
        await clock.advance(timedelta(minutes=1))
        await records.save(
            Chat(
                owner="user:owner",
                runner="fake",
                model="anthropic/claude-sonnet",
                state=SessionState.ENDED,
            )
        )
        await clock.advance(timedelta(minutes=1))
        for index in range(60):
            await add_session(
                running,
                project="mine",
                task="1.1",
                agent=f"busy-{index}",
                model="openrouter/deepseek/x",
            )
        user = await hub.upsert_record(
            User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await running.db.upsert_record(
            ProjectMember(project="mine", user="gina", role=ProjectRole.VIEWER)
        )
        token = current_principal.set(
            Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                user_id=user.id,
                workspace="acme",
                role="guest",
            )
        )
        try:
            found = await running.call("orch_models_in_use", {})
        finally:
            current_principal.reset(token)
        assert isinstance(found, ModelsInUse)
        by_model = {(one.provider, one.name): one for one in found.models}
        assert by_model[("anthropic", "claude-sonnet")].last_used == visible.updated_at


def hub_settings() -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [{"name": "hub", "plugin": "memory", "url": "memory://", "primary": True}],
        }
    )


async def test_comment_rows_follow_the_item_s_own_reading_rule(tmp_path: Path) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as running,
    ):
        records = AppRecords(running.db)
        await ProjectRecords(records).save_project(Project(name="mine", title="Mine"))
        await FeatureRecords(records).save_feature(Feature(project="mine", key="1", title="One"))
        await TaskRecords(records).save_task(
            Task(project="mine", feature="1", key="1.1", title="Task 1.1", state=OPEN)
        )
        question = await records.save(
            Question(project="mine", key="Q-1", title="Ask 1.1", task="1.1", to="group:readers")
        )
        action = await records.save(
            HumanAction(
                project="mine", key="A-1", title="Do 1.1", task="1.1", assignee="group:readers"
            )
        )
        await hub.upsert_record(Group(workspace="acme", name="readers"))
        feature = await FeatureRecords(records).feature("mine", "1")
        assert feature is not None
        for index, (owner_kind, owner, owner_key) in enumerate(
            (
                (OwnerKind.QUESTION, question.id, "Q-1"),
                (OwnerKind.ACTION, action.id, "A-1"),
                (OwnerKind.FEATURE, feature.id, "1"),
            ),
            1,
        ):
            await records.save(
                MentionRun(
                    project="mine",
                    note=UUID(int=index),
                    owner_kind=owner_kind,
                    owner=owner,
                    owner_key=owner_key,
                    model=Mention(provider="openrouter", model="deepseek/x"),
                    asked_by="user:owner",
                    state=MentionState.ANSWERED,
                    started_at=NOW,
                    ended_at=NOW + timedelta(minutes=1),
                )
            )
        users: dict[str, User] = {}
        for handle, statements in (
            (
                "project-only",
                (
                    Statement(
                        effect="allow", permissions=("orch.read",), resources=("project:mine",)
                    ),
                    Statement(
                        effect="deny",
                        permissions=("orch.read",),
                        resources=("feature:mine/1/1.1",),
                    ),
                ),
            ),
            (
                "with-rights",
                (
                    Statement(
                        effect="allow", permissions=("orch.read",), resources=("project:mine",)
                    ),
                ),
            ),
        ):
            user = await hub.upsert_record(
                User(handle=handle, display_name=handle, status=UserStatus.ACTIVE)
            )
            users[handle] = user
            await hub.upsert_record(Membership(user=handle, workspace="acme", role=Role.GUEST))
            await hub.upsert_record(
                GroupMember(workspace="acme", group="readers", member=f"user:{handle}")
            )
            await hub.upsert_record(
                CustomRole(workspace="acme", name=handle, statements=list(statements))
            )
            await hub.upsert_record(
                RoleBinding(workspace="acme", subject=f"user:{handle}", role=handle)
            )

        async def seen(handle: str) -> list[str]:
            token = current_principal.set(
                Principal(
                    kind=PrincipalKind.USER,
                    name=handle,
                    user_id=users[handle].id,
                    workspace="acme",
                    role="guest",
                )
            )
            try:
                found = await running.call(
                    "orch_model_activity",
                    {"model": "openrouter/deepseek/x", "kind": "comment"},
                )
            finally:
                current_principal.reset(token)
            assert isinstance(found, ModelActivity)
            return [row.title for row in found.recent]

        assert await seen("project-only") == ["One"]
        assert sorted(await seen("with-rights")) == ["Ask 1.1", "Do 1.1", "One"]


async def test_a_guest_sees_only_their_project_s_activity(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as running,
    ):
        records = AppRecords(running.db)
        projects = ProjectRecords(records)
        await projects.save_project(Project(name="mine", title="Mine"))
        await projects.save_project(Project(name="other", title="Other"))
        features = FeatureRecords(records)
        for project in ("mine", "other"):
            await features.save_feature(Feature(project=project, key="1", title=project))
            await TaskRecords(records).save_task(
                Task(project=project, feature="1", key="1.1", title=f"{project} task", state=OPEN)
            )
        await add_session(running, project="mine", task="1.1", agent="mine-agent")
        await add_session(running, project="other", task="1.1", agent="other-agent")
        for number, project in ((1, "mine"), (2, "other")):
            task = await TaskRecords(records).task(project, "1.1")
            assert task is not None
            await records.save(
                MentionRun(
                    project=project,
                    note=UUID(int=number),
                    owner_kind=OwnerKind.TASK,
                    owner=task.id,
                    owner_key="1.1",
                    model=Mention(provider="openrouter", model="deepseek/x"),
                    asked_by="user:owner",
                    state=MentionState.ANSWERED,
                    started_at=NOW,
                    ended_at=NOW + timedelta(minutes=number),
                )
            )
        await AppRecords(running.db).save(
            Chat(
                owner="user:gina",
                runner="fake",
                model="openrouter/deepseek/x",
                title="Gina's chat",
                state=SessionState.ENDED,
            )
        )
        await AppRecords(running.db).save(
            Chat(
                owner="user:owner",
                runner="fake",
                model="openrouter/deepseek/x",
                title="Owner's chat",
                state=SessionState.ENDED,
            )
        )
        user = await hub.upsert_record(
            User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await running.db.upsert_record(
            ProjectMember(project="mine", user="gina", role=ProjectRole.VIEWER)
        )
        token = current_principal.set(
            Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                user_id=user.id,
                workspace="acme",
                role="guest",
            )
        )
        try:
            found = await running.call("orch_model_activity", {"model": "openrouter/deepseek/x"})
            with pytest.raises(DoesNotExist):
                await running.call(
                    "orch_model_activity",
                    {"model": "openrouter/deepseek/x", "project": "other"},
                )
        finally:
            current_principal.reset(token)
        assert isinstance(found, ModelActivity)
        assert {(row.kind, row.title) for row in found.recent} == {
            ("task", "mine task"),
            ("chat", "Gina's chat"),
            ("comment", "mine task"),
        }


async def test_paging_reads_each_source_until_it_has_a_full_page_of_visible_rows(
    tmp_path: Path, clock: FakeClock
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(
            settings(tmp_path), registry=registry, workspace="acme", hub_db=hub, clock=clock
        ) as running,
    ):
        records = AppRecords(running.db)
        projects = ProjectRecords(records)
        await projects.save_project(Project(name="mine", title="Mine"))
        await projects.save_project(Project(name="other", title="Other"))
        features = FeatureRecords(records)
        for project in ("mine", "other"):
            await features.save_feature(Feature(project=project, key="1", title=project))
            await TaskRecords(records).save_task(
                Task(project=project, feature="1", key="1.1", title=f"{project} task", state=OPEN)
            )
        for index in range(2):
            await records.save(
                Chat(
                    owner="user:gina",
                    runner="fake",
                    model="openrouter/deepseek/x",
                    title=f"Chat {index}",
                    state=SessionState.ENDED,
                )
            )
        await clock.advance(timedelta(days=1))
        await add_session(running, project="mine", task="1.1", agent="mine-agent")
        await clock.advance(timedelta(days=1))
        for index in range(50):
            await add_session(running, project="other", task="1.1", agent=f"hidden-{index}")
        user = await hub.upsert_record(
            User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await running.db.upsert_record(
            ProjectMember(project="mine", user="gina", role=ProjectRole.VIEWER)
        )
        token = current_principal.set(
            Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                user_id=user.id,
                workspace="acme",
                role="guest",
            )
        )
        try:
            found = await running.call(
                "orch_model_activity",
                {"model": "openrouter/deepseek/x", "limit": 2},
            )
        finally:
            current_principal.reset(token)
        assert isinstance(found, ModelActivity)
        assert next((row.kind, row.title) for row in found.recent) == ("task", "mine task")
        assert [row.kind for row in found.recent] == ["task", "chat"]


async def test_a_session_without_a_project_shows_only_a_task_the_reader_may_read(
    tmp_path: Path,
) -> None:
    registry = orch_registry()
    async with (
        hub_manager(hub_settings(), registry) as hub,
        UDLService(settings(tmp_path), registry=registry, workspace="acme", hub_db=hub) as running,
    ):
        records = AppRecords(running.db)
        projects = ProjectRecords(records)
        await projects.save_project(Project(name="mine", title="Mine"))
        await projects.save_project(Project(name="other", title="Other"))
        features = FeatureRecords(records)
        tasks = TaskRecords(records)
        for project in ("mine", "other"):
            await features.save_feature(Feature(project=project, key="1", title=project))
        await tasks.save_task(
            Task(project="mine", feature="1", key="1.1", title="mine task", state=OPEN)
        )
        await tasks.save_task(
            Task(project="other", feature="1", key="1.1", title="other task", state=OPEN)
        )
        await tasks.save_task(
            Task(project="other", feature="1", key="2.2", title="other only", state=OPEN)
        )
        await tasks.save_task(
            Task(project="mine", feature="1", key="3.3", title="mine only", state=OPEN)
        )
        await add_session(running, project="", task="1.1", agent="ambig", model="openrouter/ambig")
        await add_session(
            running, project="", task="2.2", agent="other-only", model="openrouter/other"
        )
        await add_session(
            running, project="", task="3.3", agent="mine-only", model="openrouter/mine"
        )
        await add_session(running, project="", task="9.9", agent="none", model="openrouter/none")

        owner_token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            owner_ambig = await running.call("orch_model_activity", {"model": "openrouter/ambig"})
            owner_other = await running.call("orch_model_activity", {"model": "openrouter/other"})
            owner_none = await running.call("orch_model_activity", {"model": "openrouter/none"})
            owner_models = await running.call("orch_models_in_use", {})
        finally:
            current_principal.reset(owner_token)
        assert isinstance(owner_ambig, ModelActivity)
        assert [(row.title, row.project) for row in owner_ambig.recent] == [("1.1", "")]
        assert isinstance(owner_other, ModelActivity)
        assert [(row.title, row.project) for row in owner_other.recent] == [("other only", "other")]
        assert isinstance(owner_none, ModelActivity)
        assert [(row.title, row.project) for row in owner_none.recent] == [("9.9", "")]
        assert isinstance(owner_models, ModelsInUse)
        assert {one.name for one in owner_models.models} == {"ambig", "other", "mine", "none"}

        user = await hub.upsert_record(
            User(handle="gina", display_name="Gina", status=UserStatus.ACTIVE)
        )
        await hub.upsert_record(Membership(user="gina", workspace="acme", role=Role.GUEST))
        await running.db.upsert_record(
            ProjectMember(project="mine", user="gina", role=ProjectRole.VIEWER)
        )
        token = current_principal.set(
            Principal(
                kind=PrincipalKind.USER,
                name=user.handle,
                user_id=user.id,
                workspace="acme",
                role="guest",
            )
        )
        try:
            ambig = await running.call("orch_model_activity", {"model": "openrouter/ambig"})
            other = await running.call("orch_model_activity", {"model": "openrouter/other"})
            mine = await running.call("orch_model_activity", {"model": "openrouter/mine"})
            none = await running.call("orch_model_activity", {"model": "openrouter/none"})
            models = await running.call("orch_models_in_use", {})
        finally:
            current_principal.reset(token)
        assert isinstance(ambig, ModelActivity)
        assert ambig.recent == []
        assert isinstance(other, ModelActivity)
        assert other.recent == []
        assert isinstance(mine, ModelActivity)
        assert [(row.title, row.project) for row in mine.recent] == [("mine only", "mine")]
        assert isinstance(none, ModelActivity)
        assert none.recent == []
        assert isinstance(models, ModelsInUse)
        assert {one.name for one in models.models} == {"mine"}

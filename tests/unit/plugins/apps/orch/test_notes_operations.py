"""
-------------------------------------
- test_notes_operations.py -
-------------------------------------

The catalogue's notes (26.6): `orch_add_note`, on the CLI, the API and MCP through udl's generated
adapters. A note is appended to a task or a feature and is never replaced: a correction is another
note (26.5).
"""

# System Imports
from typing import Any

# Package Imports
import pytest

# Local Imports
from udl.core.operations import OperationHints, project_resource
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.apps.orch.models import (
    Action,
    Actions,
    AddNoteRequest,
    AQuestion,
    FeatureInfo,
    MentionableList,
    NoteInfo,
    OwnerKind,
    Question,
    TaskInfo,
)
from udl.plugins.apps.orch.plugin import Orch


def test_orch_offers_the_notes_operation() -> None:
    offered = {op.name: op for op in Orch.operations()}

    assert "add_note" in offered
    assert offered["add_note"].hints.model_copy(
        update={"resource_async": None, "resource_exists": None}
    ) == OperationHints(narrow="orch.work", resource=project_resource)
    assert offered["add_note"].request is AddNoteRequest
    assert offered["add_note"].response is NoteInfo
    # (Its command is the one the card gives: `udl orch note <key> <text>`.)
    assert offered["add_note"].cli is not None
    assert offered["add_note"].cli.path == ("orch", "note")
    assert offered["add_note"].cli.arguments == ("owner", "text")


async def offer_runners(service: UDLService, monkeypatch: pytest.MonkeyPatch, offered: Any) -> None:
    """Make `orch_list_runners` (called through service.call) answer with `offered`."""
    from dataclasses import replace

    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    op = service.operations.get("orch_list_runners")

    async def call(_service: UDLService, request: Any) -> Any:
        return await offered(app, request)

    monkeypatch.setitem(service.operations._ops, "orch_list_runners", replace(op, method=call))  # pyright: ignore[reportPrivateUsage]


async def a_note(service: UDLService, **request: Any) -> NoteInfo:
    """The answer of `orch_add_note`, as any interface's caller gets it."""
    found = await service.call("orch_add_note", request)

    assert isinstance(found, NoteInfo)
    return found


async def test_a_note_is_written_on_a_task(service: UDLService) -> None:
    made = await a_note(
        service,
        owner_kind=OwnerKind.TASK,
        owner="26.2",
        text="Its links are scanned as it is saved.",
        note_kind="finding",
    )

    assert (made.note_kind, made.author) == ("finding", "user:owner")
    read = await service.call("orch_get_task", {"key": "26.2"})
    assert isinstance(read, TaskInfo)
    assert [note.text for note in read.notes] == ["Its links are scanned as it is saved."]


async def test_a_note_is_written_on_a_feature(service: UDLService) -> None:
    await a_note(service, owner_kind="feature", owner="26", text="Phase 26 is the critical path.")

    read = await service.call("orch_get_feature", {"key": "26"})
    assert isinstance(read, FeatureInfo)
    assert [note.text for note in read.notes] == ["Phase 26 is the critical path."]


async def test_a_note_is_appended_never_replaced(service: UDLService) -> None:
    await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="First.")
    await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="A correction.")

    read = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(read, TaskInfo)
    assert [note.text for note in read.notes] == ["First.", "A correction."]


async def test_a_note_on_what_is_not_there_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match=r"26\.9"):
        await a_note(service, owner_kind=OwnerKind.TASK, owner="26.9", text="Nothing to say.")


def test_a_note_of_no_owner_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="owner_kind"):
        AddNoteRequest.model_validate({"owner": "26.1", "text": "Nothing to say."})


async def test_a_note_is_the_owner_s_when_the_cli_writes_it(service: UDLService) -> None:
    # (No interface set a caller: the person at the keyboard, who is udl's owner.)
    made = await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="Noted.")

    assert made.author == "user:owner"
    assert made.note_kind == "progress"


async def test_an_agent_s_note_is_the_agent_s(service: UDLService) -> None:
    # (An implementer may add a note (27.2), and the note says who wrote it, not who it says.)
    caller = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name="deepseek-a", role="implementer")
    )
    try:
        made = await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="Noted.")
    finally:
        current_principal.reset(caller)

    assert made.author == "deepseek-a"


async def test_a_caller_cannot_write_a_system_note(service: UDLService) -> None:
    # (A system note is udl's own: the moves and the splits write them.)
    with pytest.raises(NotAllowed, match="system"):
        await a_note(
            service, owner_kind=OwnerKind.TASK, owner="26.1", text="Moved.", note_kind="system"
        )


def test_a_note_s_author_is_not_the_caller_s_to_say() -> None:
    with pytest.raises(ValueError, match="author"):
        AddNoteRequest.model_validate(
            {"owner_kind": "task", "owner": "26.1", "text": "By me.", "author": "user:claude"}
        )


def test_a_note_s_owner_is_a_key() -> None:
    with pytest.raises(ValueError, match="40"):
        AddNoteRequest.model_validate(
            {"owner_kind": "task", "owner": "26." + "1" * 40, "text": "A note."}
        )


async def test_a_reply_is_to_a_note_of_the_same_task(service: UDLService) -> None:
    first = await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="First.")
    reply = await a_note(
        service,
        owner_kind=OwnerKind.TASK,
        owner="26.1",
        text="A reply.",
        reply_to=str(first.id),
    )

    assert reply.reply_to == first.id
    read = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(read, TaskInfo)
    assert [(note.text, note.reply_to) for note in read.notes] == [
        ("First.", None),
        ("A reply.", first.id),
    ]


async def test_a_reply_to_a_reply_is_kept_on_the_thread_s_top_note(service: UDLService) -> None:
    first = await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="First.")
    reply = await a_note(
        service,
        owner_kind=OwnerKind.TASK,
        owner="26.1",
        text="A reply.",
        reply_to=str(first.id),
    )
    second = await a_note(
        service,
        owner_kind=OwnerKind.TASK,
        owner="26.1",
        text="A reply to the reply.",
        reply_to=str(reply.id),
    )
    assert second.reply_to == first.id
    read = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(read, TaskInfo)
    assert [(note.text, note.reply_to) for note in read.notes] == [
        ("First.", None),
        ("A reply.", first.id),
        ("A reply to the reply.", first.id),
    ]


async def test_a_reply_to_a_note_of_another_task_is_refused(service: UDLService) -> None:
    first = await a_note(service, owner_kind=OwnerKind.TASK, owner="26.1", text="First.")
    with pytest.raises(NotAllowed, match="same item"):
        await a_note(
            service,
            owner_kind=OwnerKind.TASK,
            owner="26.2",
            text="Not a reply here.",
            reply_to=str(first.id),
        )
    read = await service.call("orch_get_task", {"key": "26.2"})
    assert isinstance(read, TaskInfo)
    assert read.notes == []


async def test_a_mention_this_person_cannot_use_is_refused_before_writing(
    service: UDLService,
) -> None:
    with pytest.raises(NotAllowed, match="cannot mention"):
        await a_note(
            service,
            owner_kind=OwnerKind.TASK,
            owner="26.1",
            text="Ask @nobody.",
            mentions=["nobody"],
        )
    read = await service.call("orch_get_task", {"key": "26.1"})
    assert isinstance(read, TaskInfo)
    assert read.notes == []


async def test_at_name_in_text_is_plain_text_and_gives_no_mention(service: UDLService) -> None:
    made = await a_note(
        service, owner_kind=OwnerKind.TASK, owner="26.1", text="@sonnet are you there?"
    )
    assert made.mentions == []
    assert made.asked_by == ""


async def test_a_picked_model_is_held_as_the_mention(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.runners.base import RunnerHealth, RunnerModel
    from udl.plugins.runners.manage import RunnerStatus, RunnerStatusList

    async def offered(self: Orch, request: Any) -> RunnerStatusList:
        return RunnerStatusList(
            items=[
                RunnerStatus(
                    host="local",
                    runner="claude-code",
                    health=RunnerHealth(installed=True, signed_in=True),
                    models=[RunnerModel(id="claude-sonnet", name="sonnet")],
                )
            ]
        )

    await offer_runners(service, monkeypatch, offered)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    assert [one.name for one in listed.models] == ["sonnet"]
    made = await a_note(
        service,
        owner_kind=OwnerKind.TASK,
        owner="26.1",
        text="Ask @sonnet.",
        mentions=["sonnet"],
    )
    assert len(made.mentions) == 1
    assert made.mentions[0].model == "claude-sonnet"
    assert made.mentions[0].runner == "claude-code"
    assert made.asked_by == "user:owner"


def test_list_mentionable_is_not_a_local_operation() -> None:
    offered = {op.name: op for op in Orch.operations()}

    assert offered["list_mentionable"].hints.local is False


async def test_list_mentionable_offers_no_runners_without_local_work(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(self: Orch, request: Any) -> Any:
        raise AssertionError("runners should not be asked without local work")

    def no_local(_self: UDLService) -> bool:
        return False

    monkeypatch.setattr(Orch, "list_runners", refuse)
    monkeypatch.setattr(UDLService, "allows_local", no_local)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    assert listed.models == []


async def test_a_runner_s_models_say_whether_they_are_free(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.runners.base import RunnerHealth, RunnerModel
    from udl.plugins.runners.manage import RunnerStatus, RunnerStatusList

    async def offered(self: Orch, request: Any) -> RunnerStatusList:
        return RunnerStatusList(
            items=[
                RunnerStatus(
                    host="local",
                    runner="claude-code",
                    health=RunnerHealth(installed=True, signed_in=True),
                    models=[
                        RunnerModel(id="deepseek:free", name="deepseek-free"),
                        RunnerModel(id="claude-sonnet", name="sonnet"),
                    ],
                )
            ]
        )

    await offer_runners(service, monkeypatch, offered)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    assert [(one.name, one.costs_money) for one in listed.models] == [
        ("deepseek-free", False),
        ("sonnet", True),
    ]


async def test_a_program_that_is_not_installed_offers_no_models(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A harness names its models even where it isn't installed: choosing one there gave a chat
    that could never run (45.64)."""
    from udl.plugins.runners.base import RunnerHealth, RunnerModel
    from udl.plugins.runners.manage import RunnerStatus, RunnerStatusList

    async def offered(self: Orch, request: Any) -> RunnerStatusList:
        return RunnerStatusList(
            items=[
                RunnerStatus(
                    host=host,
                    runner="claude-code",
                    health=RunnerHealth(installed=there, signed_in=there),
                    models=[RunnerModel(id="opus", name="opus")],
                )
                for host, there in (("local", False), ("elsewhere", True))
            ]
        )

    await offer_runners(service, monkeypatch, offered)
    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    monkeypatch.setattr(
        app, "settings", app.settings.model_copy(update={"hub_url": "https://udl.example"})
    )

    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))

    assert [(one.name, one.host) for one in listed.models] == [("opus", "elsewhere")]
    assert listed.not_offered == ["claude-code@local: it isn't installed there"]


async def test_mentionable_names_are_unique_when_two_runners_share_a_model_name(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.runners.base import RunnerHealth, RunnerModel
    from udl.plugins.runners.manage import RunnerStatus, RunnerStatusList
    from udl.plugins.runners.opencode import OpenCode

    monkeypatch.setattr(OpenCode, "supports_only_udl_tools", True)

    async def offered(self: Orch, request: Any) -> RunnerStatusList:
        return RunnerStatusList(
            items=[
                RunnerStatus(
                    host="local",
                    runner="claude-code",
                    health=RunnerHealth(installed=True, signed_in=True),
                    models=[RunnerModel(id="claude-sonnet", name="sonnet")],
                ),
                RunnerStatus(
                    host="local",
                    runner="opencode",
                    health=RunnerHealth(installed=True, signed_in=True),
                    models=[RunnerModel(id="opencode-sonnet", name="sonnet")],
                ),
            ]
        )

    await offer_runners(service, monkeypatch, offered)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    names = [one.name for one in listed.models]
    assert len(names) == len(set(names)) == 2
    by_name = {one.name: one for one in listed.models}
    for name, one in by_name.items():
        made = await a_note(
            service, owner_kind=OwnerKind.TASK, owner="26.1", text=f"Ask @{name}.", mentions=[name]
        )
        assert len(made.mentions) == 1
        assert made.mentions[0].runner == one.runner
        assert made.mentions[0].model == one.model


async def test_a_provider_s_models_say_whether_they_run_here(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.ai.models import AIModel, AIModelList
    from udl.plugins.ai.providers import AIProviders

    async def models(self: AIProviders, request: Any) -> AIModelList:
        return AIModelList(
            models=[
                AIModel(provider="local", name="llama"),
                AIModel(provider="cloud", name="gpt"),
                AIModel(provider="unknown", name="mystery"),
            ]
        )

    async def local_for(self: AIProviders, name: str) -> bool | None:
        return {"local": True, "cloud": False, "unknown": None}[name]

    monkeypatch.setattr(AIProviders, "models", models)
    monkeypatch.setattr(AIProviders, "local_for", local_for)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    assert [(one.name, one.costs_money) for one in listed.models] == [
        ("llama", False),
        ("gpt", True),
        ("mystery", None),
    ]


async def test_a_runner_that_cannot_be_asked_leaves_the_provider_models(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.ai.models import AIModel, AIModelList
    from udl.plugins.ai.providers import AIProviders

    async def broken(self: Orch, request: Any) -> Any:
        raise NotAllowed("no runners")

    async def models(self: AIProviders, request: Any) -> AIModelList:
        return AIModelList(models=[AIModel(provider="cloud", name="gpt")])

    async def local_for(self: AIProviders, name: str) -> bool | None:
        return False

    await offer_runners(service, monkeypatch, broken)
    monkeypatch.setattr(AIProviders, "models", models)
    monkeypatch.setattr(AIProviders, "local_for", local_for)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    assert [one.name for one in listed.models] == ["gpt"]


async def test_a_note_hangs_on_a_question_and_is_read_back(service: UDLService) -> None:
    asked = await service.call("orch_ask", {"task": "26.1", "title": "Which theme?"})
    assert isinstance(asked, Question)
    made = await a_note(service, owner_kind="question", owner=asked.key, text="Dark.")
    read = await service.call("orch_get_question", {"key": asked.key})
    assert isinstance(read, AQuestion)
    assert [one.text for one in read.notes] == ["Dark."]
    reply = await a_note(
        service,
        owner_kind="question",
        owner=asked.key,
        text="Agreed.",
        reply_to=str(made.id),
    )
    assert reply.reply_to == made.id


async def test_a_note_hangs_on_an_action_and_is_read_back(service: UDLService) -> None:
    made = await service.call("orch_set_action", {"title": "Merge it", "when": "now"})
    assert isinstance(made, Action)
    await a_note(service, owner_kind="action", owner=made.key, text="Done soon.")
    listed = await service.call("orch_list_actions", {})
    assert isinstance(listed, Actions)
    assert [one.text for one in listed.actions[0].notes] == ["Done soon."]


async def test_a_reply_to_a_note_of_another_question_is_refused(
    service: UDLService,
) -> None:
    first = await service.call("orch_ask", {"task": "26.1", "title": "One?"})
    second = await service.call("orch_ask", {"task": "26.1", "title": "Two?"})
    assert isinstance(first, Question)
    assert isinstance(second, Question)
    note = await a_note(service, owner_kind="question", owner=first.key, text="First.")
    with pytest.raises(NotAllowed, match="same item"):
        await a_note(
            service,
            owner_kind="question",
            owner=second.key,
            text="Not a reply here.",
            reply_to=str(note.id),
        )


async def test_a_note_on_a_question_that_is_not_there_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match=r"Q-99"):
        await a_note(service, owner_kind="question", owner="Q-99", text="Nothing.")


async def test_only_the_person_who_asked_may_retry_a_mention(service: UDLService) -> None:
    from uuid import uuid4

    from udl.plugins.apps.orch.models import Mention, MentionState
    from udl.plugins.apps.orch.records import MentionRun

    run = await service.db.upsert_record(
        MentionRun(
            project="udl",
            note=uuid4(),
            owner_kind=OwnerKind.TASK,
            owner=uuid4(),
            owner_key="26.1",
            model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
            name="Opus",
            asked_by="user:alice",
            state=MentionState.FAILED,
            error="it broke",
        )
    )
    bob = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
    try:
        with pytest.raises(NotAllowed, match="Only the person who asked"):
            await service.call("orch_retry_mention", {"run": str(run.id)})
    finally:
        current_principal.reset(bob)


async def test_a_remote_runner_is_not_offered_without_hub_url_and_says_why(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.plugins.runners.base import RunnerHealth, RunnerModel
    from udl.plugins.runners.manage import RunnerStatus, RunnerStatusList

    app = await service.apps.get("orch")
    assert isinstance(app, Orch)
    monkeypatch.setattr(app, "settings", app.settings.model_copy(update={"hub_url": ""}))

    async def offered(self: Orch, request: Any) -> RunnerStatusList:
        return RunnerStatusList(
            items=[
                RunnerStatus(
                    host="other",
                    runner="claude-code",
                    health=RunnerHealth(installed=True, signed_in=True),
                    models=[RunnerModel(id="claude-sonnet", name="sonnet")],
                )
            ]
        )

    await offer_runners(service, monkeypatch, offered)
    listed = MentionableList.model_validate(await service.call("orch_list_mentionable", {}))
    assert listed.models == []
    assert any("hub_url" in reason and "other" in reason for reason in listed.not_offered)


async def test_stop_and_retry_follow_the_state_rules_without_a_worker(
    service: UDLService,
) -> None:
    from uuid import uuid4

    from udl.plugins.apps.base import AppRecords
    from udl.plugins.apps.orch.models import Mention, MentionRunInfo, MentionState
    from udl.plugins.apps.orch.records import MentionRun, MentionRunRecords, MentionTokenRecords

    runs = MentionRunRecords(AppRecords(service.db))
    tokens = MentionTokenRecords(AppRecords(service.db))

    def run(state: MentionState, **extra: Any) -> MentionRun:
        return MentionRun(
            project="udl",
            note=uuid4(),
            owner_kind=OwnerKind.TASK,
            owner=uuid4(),
            owner_key="26.1",
            model=Mention(provider="fake", host="fake", model="opus", name="Opus"),
            name="Opus",
            asked_by="user:owner",
            state=state,
            **extra,
        )

    answer_note = uuid4()
    answered = await runs.add(run(MentionState.ANSWERED, answer_note=answer_note))
    await tokens.issue(answered, "udl_chat_answered")
    stopped = await service.call("orch_stop_mention", {"run": str(answered.id)})
    assert isinstance(stopped, MentionRunInfo)
    assert stopped.state is MentionState.ANSWERED
    assert stopped.answer_note == answer_note
    retried = await service.call("orch_retry_mention", {"run": str(answered.id)})
    assert isinstance(retried, MentionRunInfo)
    assert retried.state is MentionState.ANSWERED
    assert retried.answer_note == answer_note
    assert len(await tokens.for_run(answered.id)) == 1

    waiting = await runs.add(run(MentionState.WAITING))
    await tokens.issue(waiting, "udl_chat_waiting")
    stopped = await service.call("orch_stop_mention", {"run": str(waiting.id)})
    assert isinstance(stopped, MentionRunInfo)
    assert stopped.state is MentionState.STOPPED
    assert await tokens.for_run(waiting.id) == []

    failed = await runs.add(run(MentionState.FAILED, error="it broke"))
    await tokens.issue(failed, "udl_chat_failed")
    retried = await service.call("orch_retry_mention", {"run": str(failed.id)})
    assert isinstance(retried, MentionRunInfo)
    assert retried.state is MentionState.WAITING
    assert retried.error == ""
    assert retried.answer_note is None
    assert await tokens.for_run(failed.id) == []

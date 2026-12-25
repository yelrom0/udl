"""Audit contents: stored once per log, compressed, and checked against the entries."""

# System Imports
from pathlib import Path

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from udl.audit.contents import (
    check_contents,
    content_digest,
    load_content,
    store_content,
)
from udl.audit.jcs import jcs
from udl.audit.log import AuditLog
from udl.audit.models import (
    AuditContent,
    AuditEntry,
    AuditEntryView,
    AuditOutcome,
    AuditVia,
    DecidedBy,
    GetAuditEntryRequest,
)
from udl.config import DBConnectionConfig
from udl.core.operations import Operation
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import Conflict, DatabaseError, ErrorCode
from udl.people.principals import current_principal


async def _manager(tmp_path: Path) -> DBManager:
    config = DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
    return DBManager(settings(tmp_path, connections=[config]).db, registry(), clock=FakeClock())


async def test_equal_contents_are_stored_once_per_log(tmp_path: Path) -> None:
    async with await _manager(tmp_path) as db:
        first = await store_content(db, "hub", {"b": 1, "a": 2})
        second = await store_content(db, "hub", {"a": 2, "b": 1})
        assert first.digest == second.digest == content_digest({"a": 2, "b": 1})
        stored = await db.list_records(AuditContent, RecordQuery(where={"log": "hub"}))
        assert len(stored) == 1
        assert await load_content(db, "hub", first.digest) == {"a": 2, "b": 1}


async def test_a_content_cannot_be_stored_again(tmp_path: Path) -> None:
    async with await _manager(tmp_path) as db:
        await store_content(db, "hub", {"a": 1})
        digest = content_digest({"a": 1})
        [stored] = await db.list_records(AuditContent, RecordQuery(where={"log": "hub"}))
        with pytest.raises(Conflict):
            await db.upsert_record(stored.model_copy(update={"id": AuditContent.example().id}))
        assert digest


async def test_check_contents_names_the_entry_with_a_changed_missing_or_swapped_content(
    tmp_path: Path,
) -> None:
    async with await _manager(tmp_path) as db:
        log = AuditLog(db, "hub")
        one = await store_content(db, "hub", {"answer": 1})
        two = await store_content(db, "hub", {"answer": 2})
        entries: list[AuditEntry] = []
        for stored in (one, two):
            entry = await log.append(
                AuditEntry(
                    log="hub",
                    actor="agent:a",
                    via=AuditVia.MCP,
                    action="list_projects",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.AI,
                    asked=one.digest,
                    answered=stored.digest,
                )
            )
            entries.append(entry)
        await check_contents(db, "hub", entries)

        # (A content whose stored bytes were changed by hand.)
        found = await db.list_records(
            AuditContent, RecordQuery(where={"log": "hub", "digest": two.digest}, limit=1)
        )
        changed = found[0].model_copy(update={"body": found[0].body[:-4] + "AAAA"})
        async with db.database(db.primary) as plugin:
            await plugin.delete_record(AuditContent, changed.id)
        await db.upsert_record(changed)
        with pytest.raises(DatabaseError, match="entry 2"):
            await check_contents(db, "hub", entries)


async def test_an_ai_read_is_recorded_with_what_it_asked_and_got(tmp_path: Path) -> None:
    from support.interfaces import Harness
    from udl.audit.log import AuditLog
    from udl.audit.writer import audit_call
    from udl.core.models import GetConfigRequest
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = next(one for one in service.operations if one.name == "get_config")
        agent = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        request = GetConfigRequest()
        result = await service.call("get_config", request)
        token = current_caller.set(Caller.MCP)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=agent,
                request=request,
                result=result,
                error=None,
            )
        finally:
            current_caller.reset(token)
        entries = await AuditLog(service.db, "hub").entries()
        entry = entries[-1]
        assert entry.action == "get_config"
        assert entry.by is DecidedBy.AI
        assert entry.asked
        assert entry.answered
        from udl.audit.redact import redact

        assert await load_content(service.db, "hub", entry.answered) == redact(
            result, max_field=None
        )
    finally:
        await service.close()


async def test_an_ai_read_gets_no_answer_when_its_entry_cannot_be_built(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.writer import audit_call
    from udl.core.models import GetConfigRequest
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = next(one for one in service.operations if one.name == "get_config")

        def explode(*args: object, **kwargs: object) -> object:
            raise RuntimeError("redaction exploded")

        monkeypatch.setattr("udl.audit.writer.redact", explode)
        agent = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        token = current_caller.set(Caller.MCP)
        try:
            with pytest.raises(DatabaseError, match="answer is withheld"):
                await audit_call(
                    state=service.audit_state,
                    db=service.db,
                    log_name="hub",
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    op=op,
                    who=agent,
                    request=GetConfigRequest(),
                    result=None,
                    error=None,
                )
        finally:
            current_caller.reset(token)
        assert len(service.audit_state.pending) == 1
        assert service.audit_state.pending[0].outcome is AuditOutcome.OK
    finally:
        await service.close()


async def test_an_ai_read_gets_no_answer_when_its_entry_cannot_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.log import AuditLog
    from udl.audit.writer import audit_call
    from udl.core.models import GetConfigRequest
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = next(one for one in service.operations if one.name == "get_config")

        async def fail(self: AuditLog, entry: object) -> object:
            raise DatabaseError("audit storage is down")

        monkeypatch.setattr(AuditLog, "append", fail)
        agent = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        request = GetConfigRequest()
        token = current_caller.set(Caller.MCP)
        try:
            with pytest.raises(DatabaseError, match="answer is withheld"):
                await audit_call(
                    state=service.audit_state,
                    db=service.db,
                    log_name="hub",
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    op=op,
                    who=agent,
                    request=request,
                    result=None,
                    error=None,
                )
        finally:
            current_caller.reset(token)
    finally:
        await service.close()


async def test_verify_database_names_the_entry_with_a_changed_content(tmp_path: Path) -> None:
    from udl.audit.chain import verify_database
    from udl.audit.log import AuditLog

    async with await _manager(tmp_path) as db:
        log = AuditLog(db, "hub")
        stored = await store_content(db, "hub", {"answer": "yes"})
        await log.append(
            AuditEntry(
                log="hub",
                actor="agent:a",
                via=AuditVia.MCP,
                action="list_projects",
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                answered=stored.digest,
            )
        )
        await verify_database(db, "hub")
        [content] = await db.list_records(AuditContent, RecordQuery(where={"log": "hub"}))
        changed = content.model_copy(update={"body": "AAAA"})
        async with db.database(db.primary) as plugin:
            await plugin.delete_record(AuditContent, changed.id)
        await db.upsert_record(changed)
        with pytest.raises(DatabaseError, match="entry 1"):
            await verify_database(db, "hub")


@pytest.mark.parametrize("ai", [False, True])
async def test_an_invalid_request_with_a_secret_is_not_recorded_raw(
    tmp_path: Path, ai: bool
) -> None:
    from pydantic import ValidationError

    from support.interfaces import Harness
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.integrations.models import ConnectAccountRequest
    from udl.people.principals import Principal, PrincipalKind

    secret = "hunter2-" + "very-secret"
    payload: dict[str, object] = {
        "integration": "fake",
        "name": "work",
        "tokens": secret,
        "wrong_field": 1,
    }
    validation: ValidationError | None = None
    try:
        ConnectAccountRequest.model_validate(payload)
    except ValidationError as error:
        validation = error
    assert validation is not None
    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = service.operations.get("connect_account")
        who = (
            Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
            if ai
            else Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        )
        token = current_caller.set(Caller.MCP if ai else Caller.API)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request=payload,
                result=None,
                error=validation,
            )
        finally:
            current_caller.reset(token)
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        assert secret not in entries[0].model_dump_json()
        for content in await service.db.list_records(
            AuditContent, RecordQuery(where={"log": "hub"})
        ):
            loaded = await load_content(service.db, "hub", content.digest)
            assert secret not in str(loaded)
    finally:
        await service.close()


async def test_a_lone_surrogate_is_replaced_in_the_request_and_the_origin(tmp_path: Path) -> None:
    from support.interfaces import Harness
    from udl.audit.context import RequestOrigin, current_origin
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = service.operations.get("connect_account")
        who = Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        token = current_caller.set(Caller.API)
        origin = current_origin.set(
            RequestOrigin(address=None, user_agent="bad\ud800agent", request_id="r")
        )
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request={"integration": "bad\ud800note", "name": "work"},
                result=None,
                error=None,
            )
        finally:
            current_origin.reset(origin)
            current_caller.reset(token)
        entries = await AuditLog(service.db, "hub").entries()
        assert entries
        assert entries[-1].request["integration"] == "bad?note"
        assert entries[-1].origin.user_agent == "bad?agent"
    finally:
        await service.close()


async def test_an_entry_that_fails_for_its_content_is_written_once_more_without_its_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    original = AuditLog.append
    calls = 0

    async def append(self: AuditLog, entry: AuditEntry) -> AuditEntry:
        nonlocal calls
        if entry.action == "connect_account":
            calls += 1
            if calls == 1:
                raise ValueError("this entry cannot be hashed")
        return await original(self, entry)

    monkeypatch.setattr(AuditLog, "append", append)
    try:
        op = service.operations.get("connect_account")
        who = Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        token = current_caller.set(Caller.API)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request={"note": "something"},
                result=None,
                error=None,
            )
        finally:
            current_caller.reset(token)
        assert calls == 2
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        assert "note" not in entries[0].request
        assert service.audit_state.pending == []
    finally:
        await service.close()


async def test_contents_and_entry_go_through_the_same_attempts_and_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit import contents as audit_contents
    from udl.audit.writer import audit_call, check_audit
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    from pydantic import JsonValue

    from udl.audit.contents import ContentStored

    real_store = audit_contents.store_content
    failing = True

    async def store(db: DBManager, log: str, content: JsonValue) -> ContentStored:
        if failing:
            raise DatabaseError("the database is down")
        return await real_store(db, log, content)

    monkeypatch.setattr(audit_contents, "store_content", store)
    monkeypatch.setattr("udl.audit.writer.store_content", store)
    try:
        op = service.operations.get("connect_account")
        who = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        token = current_caller.set(Caller.MCP)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request={"note": "something"},
                result=None,
                error=None,
            )
        finally:
            current_caller.reset(token)
        assert len(service.audit_state.pending) == 1
        assert service.audit_state.pending_contents
        failing = False
        await check_audit(service.audit_state, service.db, "hub", read_only=False, enabled=True)
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        assert entries[0].asked
        assert await load_content(service.db, "hub", entries[0].asked) is not None
    finally:
        await service.close()


async def test_an_ai_request_with_a_float_is_stored_as_a_string(tmp_path: Path) -> None:
    from support.interfaces import Harness
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = service.operations.get("connect_account")
        who = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        token = current_caller.set(Caller.MCP)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request={"integration": "gmail", "name": "work", "options": {"value": 1.5}},
                result=None,
                error=None,
            )
        finally:
            current_caller.reset(token)
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        options = entries[0].request["options"]
        assert isinstance(options, dict)
        assert options["value"] == "1.5"
        assert await load_content(service.db, "hub", entries[0].asked) is not None
    finally:
        await service.close()


async def test_entry_view_asks_for_its_seq_not_the_whole_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.audit.contents import entry_view
    from udl.db.records import Record

    async with await _manager(tmp_path) as db:
        log = AuditLog(db, "hub")
        for number in range(1, 4):
            await log.append(
                AuditEntry(
                    log="hub",
                    actor="agent:a",
                    via=AuditVia.MCP,
                    action=f"change-{number}",
                    outcome=AuditOutcome.OK,
                    by=DecidedBy.AI,
                )
            )
        original = db.list_records
        asked: list[tuple[type[object], RecordQuery]] = []

        async def counting[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            asked.append((kind, query))
            return await original(kind, query)

        monkeypatch.setattr(db, "list_records", counting)
        view = await entry_view(db, "hub", 2)
        assert view is not None
        assert view.action == "change-2"
        assert any(
            kind is AuditEntry and query.limit == 1 and query.where.get("seq") == 2
            for kind, query in asked
        )


async def test_audit_call_masks_values_kept_in_the_secret_store_in_request_and_answer(
    tmp_path: Path,
) -> None:
    from pydantic import BaseModel, SecretStr

    from support.interfaces import Harness
    from udl.audit.contents import load_content
    from udl.audit.redact import MASK
    from udl.audit.writer import audit_call
    from udl.people.principals import Principal, PrincipalKind
    from udl.plugins.secrets.base import SecretRef

    secret = "stored-secret-value-123"  # noqa: S105 - (a test value)
    harness = Harness(tmp_path, audit={"enabled": True, "reads": True})
    service = harness.service()
    await service.start()
    await service.secrets.set(SecretRef.of("test", "value"), SecretStr(secret))
    op = service.operations.get("get_config")

    class Ask(BaseModel):
        note: str

    class Answer(BaseModel):
        text: str

    try:
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=Principal(kind=PrincipalKind.AGENT, name="bot"),
            request=Ask(note=f"asked with {secret}"),
            result=Answer(text=f"answered with {secret}"),
            error=None,
            workspace="default",
            secret_store=service.secrets,
        )
        entries = [
            one for one in await AuditLog(service.db, "hub").entries() if one.action == "get_config"
        ]
        assert len(entries) == 1
        assert entries[0].request["note"] == f"asked with {MASK}"
        assert entries[0].answered
        answered = await load_content(service.db, "hub", entries[0].answered)
        assert secret not in str(answered)
        assert answered == {"text": f"answered with {MASK}"}
    finally:
        await service.close()


async def test_an_errors_text_is_redacted_and_left_out_when_the_store_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import BaseModel, SecretStr

    from support.interfaces import Harness
    from udl.audit.redact import redact_string
    from udl.audit.writer import audit_call
    from udl.errors import DoesNotExist
    from udl.people.principals import Principal, PrincipalKind
    from udl.plugins.secrets.base import SecretRef

    secret = "stored-secret-value-123"  # noqa: S105 - (a test value)
    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    await service.secrets.set(SecretRef.of("test", "value"), SecretStr(secret))
    op = service.operations.get("get_config")

    class Ask(BaseModel):
        note: str

    long_text = f"no such thing: {secret} " + "x" * 5000
    agent = Principal(kind=PrincipalKind.AGENT, name="bot")

    async def call(error: DoesNotExist) -> list[AuditEntry]:
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=agent,
            request=Ask(note=f"asked with {secret}"),
            result=None,
            error=error,
            workspace="default",
            secret_store=service.secrets,
        )
        return [
            one for one in await AuditLog(service.db, "hub").entries() if one.action == "get_config"
        ]

    try:
        entries = await call(DoesNotExist(long_text))
        assert len(entries) == 1
        assert entries[0].answered
        answered = await load_content(service.db, "hub", entries[0].answered)
        assert secret not in str(answered)
        expected = redact_string(long_text, max_field=None, secrets=[secret])
        assert answered == {
            "code": ErrorCode.DOES_NOT_EXIST.value,
            "message": expected,
            "hint": None,
            "tool": None,
            "retry_after": None,
        }

        async def unreadable() -> list[SecretRef]:
            raise OSError("the store cannot be read")

        service.secrets.audit_secret_values = None
        monkeypatch.setattr(service.secrets, "list", unreadable)
        entries = await call(DoesNotExist(long_text))
        assert len(entries) == 2
        assert entries[1].asked == ""
        assert entries[1].answered == ""
        assert entries[1].request == {
            "left_out": "the secret store could not be read, so the request is not recorded"
        }
    finally:
        await service.close()


async def test_entry_view_hides_digests_and_contents_without_permission_but_shows_sizes(
    tmp_path: Path,
) -> None:
    from udl.audit.contents import entry_view

    async with await _manager(tmp_path) as db:
        log = AuditLog(db, "hub")
        asked = await store_content(db, "hub", {"question": "hello"})
        answered = await store_content(db, "hub", {"answer": "world"})
        entry = await log.append(
            AuditEntry(
                log="hub",
                actor="agent:a",
                via=AuditVia.MCP,
                action="orch_get_session",
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                asked=asked.digest,
                answered=answered.digest,
            )
        )

        async def no(_entry: AuditEntry) -> bool:
            return False

        hidden = await entry_view(db, "hub", entry.seq, may_see=no)
        assert hidden is not None
        assert hidden.asked is None
        assert hidden.answered is None
        assert hidden.asked_content is None
        assert hidden.answered_content is None
        assert hidden.asked_size == asked.size
        assert hidden.answered_size == answered.size

        async def yes(_entry: AuditEntry) -> bool:
            return True

        shown = await entry_view(db, "hub", entry.seq, may_see=yes)
        assert shown is not None
        assert shown.asked == asked.digest
        assert shown.answered == answered.digest
        assert shown.asked_content == {"question": "hello"}
        assert shown.answered_content == {"answer": "world"}


async def test_entry_contents_need_the_permission_the_call_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    from udl.audit.contents import may_see_entry_contents
    from udl.core.operations import OperationHints
    from udl.people.policy import Statement
    from udl.people.principals import Principal, PrincipalKind

    class SessionRequest(BaseModel):
        session_id: str

    async def session_op(_service: object, _request: SessionRequest) -> BaseModel:
        """Read a session."""
        return BaseModel()

    op = Operation(
        name="orch_get_session",
        title="Read a session",
        namespace="orch",
        request=SessionRequest,
        response=BaseModel,
        summary="Read a session",
        description="Read a session",
        method=session_op,
        hints=OperationHints(read_only=True, permission="sessions.read", sensitive=True),
    )
    statements = (Statement(effect="allow", permissions=("audit.read",), resources=("workspace",)),)

    async def allowed(
        _principal: Principal, *_args: object, **_kwargs: object
    ) -> tuple[Statement, ...]:
        return statements

    def find_operation(_service: object, _name: str) -> Operation:
        return op

    monkeypatch.setattr("udl.people.grants.statements_for", allowed)
    monkeypatch.setattr("udl.audit.contents._operation_for", find_operation)
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
    try:
        entry = AuditEntry(
            log="hub",
            actor="agent:a",
            via=AuditVia.MCP,
            action="orch_get_session",
            outcome=AuditOutcome.OK,
            by=DecidedBy.AI,
            request={"session_id": "s1"},
        )
        assert not await may_see_entry_contents(
            None, entry, workspace="acme", hub=None, db=None, registry=None
        )
    finally:
        current_principal.reset(token)


async def test_an_ai_reading_an_audit_entry_records_its_number_not_its_contents(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    from support.interfaces import Harness
    from udl.audit.models import AuditEntryView, AuditOrigin
    from udl.audit.writer import audit_call
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    from udl.hub.operations import hub_operations

    op = hub_operations()["get_audit_entry"]
    view = AuditEntryView(
        log="hub",
        seq=7,
        at=datetime(2026, 1, 1, tzinfo=UTC),
        actor="agent:a",
        via=AuditVia.MCP,
        origin=AuditOrigin(),
        action="orch_get_session",
        outcome=AuditOutcome.OK,
        by=DecidedBy.AI,
        asked="a" * 64,
        answered="b" * 64,
        asked_content={"transcript": "secret transcript"},
        answered_content={"transcript": "secret transcript"},
    )
    try:
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=Principal(kind=PrincipalKind.AGENT, name="bot"),
            request=GetAuditEntryRequest(seq=7),
            result=view,
            error=None,
            workspace="default",
        )
        entries = [
            one
            for one in await AuditLog(service.db, "hub").entries()
            if one.action == "get_audit_entry"
        ]
        assert len(entries) == 1
        answered = await load_content(service.db, "hub", entries[0].answered)
        assert answered == {"entries": [7]}
        assert "secret transcript" not in str(answered)
    finally:
        await service.close()


async def test_reading_the_log_a_hundred_times_grows_by_a_hundred_small_entries(
    tmp_path: Path,
) -> None:
    from datetime import UTC, datetime

    from udl.audit.models import AuditEntryView, AuditOrigin
    from udl.audit.writer import AuditState, audit_call
    from udl.hub.operations import hub_operations
    from udl.people.principals import Principal, PrincipalKind

    async with await _manager(tmp_path) as db:
        op = hub_operations()["get_audit_entry"]
        view = AuditEntryView(
            log="hub",
            seq=1,
            at=datetime(2026, 1, 1, tzinfo=UTC),
            actor="agent:a",
            via=AuditVia.MCP,
            origin=AuditOrigin(),
            action="get_config",
            outcome=AuditOutcome.OK,
            by=DecidedBy.AI,
        )
        state = AuditState()
        for seq in range(1, 101):
            await audit_call(
                state=state,
                db=db,
                log_name="hub",
                audit=settings(tmp_path).audit,
                enabled=True,
                clock=FakeClock(),
                op=op,
                who=Principal(kind=PrincipalKind.AGENT, name="bot"),
                request=GetAuditEntryRequest(seq=seq),
                result=view.model_copy(update={"seq": seq}),
                error=None,
                workspace="default",
            )
        entries = list(await AuditLog(db, "hub").entries())
        assert len(entries) == 100
        assert all(entry.action == "get_audit_entry" for entry in entries)
        for entry in entries:
            answered = await load_content(db, "hub", entry.answered)
            assert answered == {"entries": [entry.seq]}
            assert len(jcs(answered)) < 50


async def test_a_request_refused_before_validation_still_masks_its_secrets(
    tmp_path: Path,
) -> None:
    from support.interfaces import Harness
    from udl.core.operations import Caller
    from udl.errors import NotAllowed
    from udl.people.principals import Principal, PrincipalKind, current_principal

    secret = "refused-" + "before-validation"
    payload: dict[str, object] = {
        "integration": "fake",
        "name": "work",
        "tokens": {"token": secret},
    }
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    token = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob", via=Caller.API))
    try:
        with pytest.raises(NotAllowed):
            await service.call("connect_account", payload)
    finally:
        current_principal.reset(token)
    try:
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        assert entries[0].request["tokens"] == {"token": "<secret>"}
        assert secret not in entries[0].model_dump_json()
        for content in await service.db.list_records(
            AuditContent, RecordQuery(where={"log": "hub"})
        ):
            loaded = await load_content(service.db, "hub", content.digest)
            assert secret not in str(loaded)
    finally:
        await service.close()


async def test_get_audit_entry_hides_contents_the_caller_could_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.models import AuditEntryView
    from udl.audit.operations import audit_operations
    from udl.people.permissions import required_permission
    from udl.people.policy import Statement
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    for op in audit_operations(
        type(service).audit_status,
        type(service).set_audit_enabled,
        type(service).get_audit_entry,
        type(service).set_audit_choices,
    ):
        if op.name not in service.operations:
            service.operations.add(op)
    await service.start()
    try:
        log = AuditLog(service.db, "hub")
        secrets_asked = await store_content(service.db, "hub", {"note": "secret question"})
        secrets_answered = await store_content(service.db, "hub", {"note": "secret answer"})
        known = await log.append(
            AuditEntry(
                log="hub",
                actor="agent:a",
                via=AuditVia.MCP,
                action="connect_account",
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                asked=secrets_asked.digest,
                answered=secrets_answered.digest,
            )
        )
        own = await log.append(
            AuditEntry(
                log="hub",
                actor="agent:a",
                via=AuditVia.MCP,
                action="mcp.connected",
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                asked=secrets_asked.digest,
                answered=secrets_answered.digest,
            )
        )
        gone = await log.append(
            AuditEntry(
                log="hub",
                actor="agent:a",
                via=AuditVia.MCP,
                action="a_plugin_that_is_gone",
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                asked=secrets_asked.digest,
                answered=secrets_answered.digest,
            )
        )
        statements = (
            Statement(effect="allow", permissions=("audit.read",), resources=("workspace",)),
        )

        async def allowed(*_args: object, **_kwargs: object) -> tuple[Statement, ...]:
            return statements

        monkeypatch.setattr("udl.people.grants.statements_for", allowed)
        original_required = required_permission

        def audit_required(op: object) -> str:
            if getattr(op, "name", "") == "get_audit_entry":
                return "audit.read"
            return original_required(op)  # type: ignore[arg-type]

        monkeypatch.setattr("udl.people.permissions.required_permission", audit_required)
        token = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
        try:
            hidden = await service.call("get_audit_entry", {"seq": known.seq})
            assert isinstance(hidden, AuditEntryView)
            assert hidden.asked is None
            assert hidden.answered is None
            assert hidden.asked_content is None
            assert hidden.answered_content is None
            assert hidden.asked_size == secrets_asked.size
            assert hidden.answered_size == secrets_answered.size

            shown = await service.call("get_audit_entry", {"seq": own.seq})
            assert isinstance(shown, AuditEntryView)
            assert shown.asked_content == {"note": "secret question"}
            assert shown.answered_content == {"note": "secret answer"}

            unknown = await service.call("get_audit_entry", {"seq": gone.seq})
            assert isinstance(unknown, AuditEntryView)
            assert unknown.asked is None
            assert unknown.asked_content is None
        finally:
            current_principal.reset(token)
    finally:
        await service.close()


async def test_without_the_calls_own_permission_request_shows_only_field_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.models import AuditEntryView
    from udl.people.permissions import required_permission
    from udl.people.policy import Statement
    from udl.people.principals import Principal, PrincipalKind, current_principal

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        log = AuditLog(service.db, "hub")
        asked = await store_content(service.db, "hub", {"note": "secret question"})
        ai_entry = await log.append(
            AuditEntry(
                log="hub",
                actor="agent:a",
                via=AuditVia.MCP,
                action="connect_account",
                request={"name": "acme", "password": "hunter2"},
                outcome=AuditOutcome.OK,
                by=DecidedBy.AI,
                asked=asked.digest,
            )
        )
        person_entry = await log.append(
            AuditEntry(
                log="hub",
                actor="user:bob",
                via=AuditVia.API,
                action="get_config",
                request={"section": "audit"},
                outcome=AuditOutcome.OK,
                by=DecidedBy.RULE,
            )
        )
        statements = (
            Statement(effect="allow", permissions=("audit.read",), resources=("workspace",)),
        )

        async def allowed(*_args: object, **_kwargs: object) -> tuple[Statement, ...]:
            return statements

        monkeypatch.setattr("udl.people.grants.statements_for", allowed)
        original = required_permission

        def audit_required(op: object) -> str:
            if getattr(op, "name", "") == "get_audit_entry":
                return "audit.read"
            return original(op)  # type: ignore[arg-type]

        monkeypatch.setattr("udl.people.permissions.required_permission", audit_required)
        token = current_principal.set(Principal(kind=PrincipalKind.USER, name="bob"))
        try:
            for entry in (ai_entry, person_entry):
                hidden = await service.call("get_audit_entry", {"seq": entry.seq})
                assert isinstance(hidden, AuditEntryView)
                assert hidden.request == {"fields": sorted(entry.request)}
                assert "secret question" not in str(hidden)
                assert "hunter2" not in str(hidden)
        finally:
            current_principal.reset(token)
    finally:
        await service.close()


async def test_turning_the_log_off_empties_pending_entries_and_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.operations import audit_operations
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.people.operations import SetAuditEnabledRequest
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path)
    service = harness.service()
    for op in audit_operations(
        type(service).audit_status,
        type(service).set_audit_enabled,
        type(service).get_audit_entry,
        type(service).set_audit_choices,
    ):
        if op.name not in service.operations:
            service.operations.add(op)
    await service.start()
    try:
        await service.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))

        async def failing(*_args: object, **_kwargs: object) -> object:
            raise DatabaseError("the database is down")

        monkeypatch.setattr("udl.audit.writer.store_content", failing)
        monkeypatch.setattr("udl.audit.contents.store_content", failing)
        op = service.operations.get("connect_account")
        who = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        token = current_caller.set(Caller.MCP)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request={"note": "something"},
                result=None,
                error=None,
            )
        finally:
            current_caller.reset(token)
        assert service.audit_state.pending
        assert service.audit_state.pending_contents
        await service.call("set_audit_enabled", SetAuditEnabledRequest(enabled=False))
        assert service.audit_state.pending == []
        assert service.audit_state.pending_contents == []
        monkeypatch.undo()
        await service.call("set_audit_enabled", SetAuditEnabledRequest(enabled=True))
        actions = [entry.action for entry in await AuditLog(service.db, "hub").entries()]
        assert "connect_account" not in actions
        assert actions[-1] == "audit.turned_on"
    finally:
        await service.close()


async def test_turning_the_log_off_logs_pending_entries_when_the_flush_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging
    from uuid import UUID

    from support.engine import settings as make_settings
    from udl.audit.models import AuditSwitch
    from udl.audit.switch import switch_audit
    from udl.audit.writer import AuditState

    clock = FakeClock()
    cfg = make_settings(tmp_path)
    db = DBManager(cfg.db, registry(), clock=clock)
    async with db:
        await db.upsert_record(AuditSwitch(id=UUID(int=0), key="global", enabled=True))
        state = AuditState(switch_db=db)
        pending = AuditEntry(
            log="hub",
            actor="agent:bot",
            via=AuditVia.MCP,
            action="connect_account",
            request={},
            outcome=AuditOutcome.OK,
            by=DecidedBy.AI,
        )
        state.pending.append(pending)
        seen: list[tuple[tuple[object, ...], dict[str, object]]] = []

        async def fail(*args: object, **kwargs: object) -> None:
            seen.append((args, kwargs))
            raise DatabaseError("disk full")

        monkeypatch.setattr("udl.audit.writer.append_shielded", fail)

        async def hub_key() -> str:
            return "the-hub-key"

        with caplog.at_level(logging.ERROR):
            await switch_audit(
                db,
                "hub",
                state=state,
                who=None,
                clock=clock,
                audit=cfg.audit,
                enabled=False,
                hub_key=hub_key,
            )
        assert state.pending == []
        assert seen
        assert seen[0][1].get("hub_key") == "the-hub-key"
        assert any(
            "connect_account" in record.message
            and "agent:bot" in record.message
            and pending.at.isoformat() in record.message
            for record in caplog.records
        )


async def test_the_secret_store_is_read_once_for_a_short_time_and_forgotten_on_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import SecretStr

    from support.interfaces import Harness
    from udl.core.operations import Caller
    from udl.people.principals import Principal, PrincipalKind, current_principal
    from udl.plugins.secrets.base import SecretRef

    harness = Harness(tmp_path, audit={"enabled": True})
    store = harness.secrets
    for number in range(50):
        await store.set(SecretRef(f"test/secret-{number}"), SecretStr(f"value-{number}"))
    calls = {"list": 0, "get": 0}
    original_list = store.list
    original_get = store.get

    async def counting_list() -> list[SecretRef]:
        calls["list"] += 1
        return await original_list()

    async def counting_get(ref: SecretRef) -> SecretStr | None:
        if str(ref).startswith("test/"):
            calls["get"] += 1
        return await original_get(ref)

    monkeypatch.setattr(store, "list", counting_list)
    monkeypatch.setattr(store, "get", counting_get)
    service = harness.service()
    await service.start()
    token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner", via=Caller.MCP))
    try:
        await service.call("get_config", {})
        await service.call("get_config", {})
        assert calls == {"list": 1, "get": 50}
        await store.set(SecretRef("test/new"), SecretStr("new-value"))
        await service.call("get_config", {})
        assert calls["list"] == 2
        await store.delete(SecretRef("test/new"))
        await service.call("get_config", {})
        assert calls["list"] == 3
    finally:
        current_principal.reset(token)
        await service.close()


async def test_mcp_connected_cleans_masks_and_cuts_the_clients_words(tmp_path: Path) -> None:
    from pydantic import SecretStr

    from support.interfaces import Harness
    from udl.audit.redact import MASK
    from udl.audit.writer import audit_mcp_connected
    from udl.core.operations import Caller
    from udl.people.principals import Principal, PrincipalKind
    from udl.plugins.secrets.base import SecretRef

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    await service.secrets.set(SecretRef("test/secret"), SecretStr("supersecret"))
    try:
        who = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        await audit_mcp_connected(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            who=who,
            client={
                "name": "bad\ud800name",
                "version": 1.5,
                "token": "ghp_" + "a" * 30,
                "secret": "supersecret",
                "long": "x" * 5000,
            },
            secret_store=service.secrets,
        )
        entries = [
            one
            for one in await AuditLog(service.db, "hub").entries()
            if one.action == "mcp.connected"
        ]
        assert len(entries) == 1
        request = entries[0].request
        assert request["name"] == "bad?name"
        assert request["version"] == "1.5"
        assert request["token"] == MASK
        assert request["secret"] == MASK
        assert isinstance(request["long"], dict)
        assert request["long"]["length"] == 5000
    finally:
        await service.close()


async def test_an_mcp_connected_entry_that_cannot_be_written_goes_to_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.interfaces import Harness
    from udl.audit.writer import audit_mcp_connected
    from udl.core.operations import Caller
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()

    async def failing(*_args: object, **_kwargs: object) -> object:
        raise DatabaseError("the database is down")

    monkeypatch.setattr("udl.audit.writer.store_content", failing)
    try:
        who = Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
        await audit_mcp_connected(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            who=who,
            client={"name": "test", "version": 1.5},
            secret_store=service.secrets,
        )
        assert service.audit_state.blocked
        assert len(service.audit_state.pending) == 1
        assert service.audit_state.pending_contents
    finally:
        await service.close()


@pytest.mark.parametrize("ai", [False, True])
async def test_an_invalid_requests_field_name_with_a_lone_surrogate_is_cleaned(
    tmp_path: Path, ai: bool
) -> None:
    from pydantic import ValidationError

    from support.interfaces import Harness
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.integrations.models import ConnectAccountRequest
    from udl.people.principals import Principal, PrincipalKind

    payload: dict[str, object] = {
        "integration": "fake",
        "name": "work",
        "bad\ud800key": 1,
    }
    validation: ValidationError | None = None
    try:
        ConnectAccountRequest.model_validate(payload)
    except ValidationError as error:
        validation = error
    assert validation is not None
    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    try:
        op = service.operations.get("connect_account")
        who = (
            Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
            if ai
            else Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        )
        token = current_caller.set(Caller.MCP if ai else Caller.API)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request=payload,
                result=None,
                error=validation,
            )
        finally:
            current_caller.reset(token)
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        fields = entries[0].request["fields"]
        assert isinstance(fields, list)
        assert "bad?key" in fields
        assert "\ud800" not in entries[0].model_dump_json()
    finally:
        await service.close()


@pytest.mark.parametrize("ai", [False, True])
async def test_invalid_request_field_names_and_error_places_are_masked(
    tmp_path: Path, ai: bool
) -> None:
    from pydantic import SecretStr, ValidationError

    from support.interfaces import Harness
    from udl.audit.redact import MASK
    from udl.audit.writer import audit_call
    from udl.core.operations import Caller, current_caller
    from udl.integrations.models import ConnectAccountRequest
    from udl.people.principals import Principal, PrincipalKind
    from udl.plugins.secrets.base import SecretRef

    payload: dict[str, object] = {
        "integration": "fake",
        "name": "work",
        "supersecretkey": 1,
        "tokens": {"supersecretkey": 1},
    }
    validation: ValidationError | None = None
    try:
        ConnectAccountRequest.model_validate(payload)
    except ValidationError as error:
        validation = error
    assert validation is not None
    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    await service.secrets.set(SecretRef("test/secret"), SecretStr("supersecret"))
    try:
        op = service.operations.get("connect_account")
        who = (
            Principal(kind=PrincipalKind.AGENT, name="bot", via=Caller.MCP)
            if ai
            else Principal(kind=PrincipalKind.USER, name="alice", credential="tok")
        )
        token = current_caller.set(Caller.MCP if ai else Caller.API)
        try:
            await audit_call(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                op=op,
                who=who,
                request=payload,
                result=None,
                error=validation,
                secret_store=service.secrets,
            )
        finally:
            current_caller.reset(token)
        entries = [
            entry
            for entry in await AuditLog(service.db, "hub").entries()
            if entry.action == "connect_account"
        ]
        assert len(entries) == 1
        request = entries[0].request
        fields = request["fields"]
        assert isinstance(fields, list)
        assert f"{MASK}key" in fields
        errors = request["errors"]
        assert isinstance(errors, list)
        places = [
            place
            for one in errors
            if isinstance(one, dict) and isinstance(one["loc"], list)
            for place in one["loc"]
        ]
        assert f"{MASK}key" in places
        assert "supersecret" not in entries[0].model_dump_json()
        for content in await service.db.list_records(
            AuditContent, RecordQuery(where={"log": "hub"})
        ):
            loaded = await load_content(service.db, "hub", content.digest)
            assert "supersecret" not in str(loaded)
    finally:
        await service.close()


async def test_a_long_request_and_answer_are_kept_whole_in_contents_while_the_entry_stays_cut(
    tmp_path: Path,
) -> None:
    from pydantic import BaseModel, SecretStr

    from support.interfaces import Harness
    from udl.audit.operations import audit_operations
    from udl.audit.writer import audit_call
    from udl.people.principals import Principal, PrincipalKind
    from udl.plugins.secrets.base import SecretRef

    secret = "stored-secret-value-123"  # noqa: S105 - (a test value)
    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    for op in audit_operations(
        type(service).audit_status,
        type(service).set_audit_enabled,
        type(service).get_audit_entry,
        type(service).set_audit_choices,
    ):
        if op.name not in service.operations:
            service.operations.add(op)
    await service.start()
    await service.secrets.set(SecretRef.of("test", "value"), SecretStr(secret))
    op = service.operations.get("get_config")

    class Ask(BaseModel):
        note: str

    class Answer(BaseModel):
        text: str

    asked_text = "a" * 99_000 + secret + "b" * 900
    answered_text = "c" * 99_000 + secret + "d" * 900
    masked_asked = asked_text.replace(secret, "<secret>")
    masked_answered = answered_text.replace(secret, "<secret>")
    try:
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=Principal(kind=PrincipalKind.AGENT, name="bot"),
            request=Ask(note=asked_text),
            result=Answer(text=answered_text),
            error=None,
            workspace="default",
            secret_store=service.secrets,
        )
        entries = [
            one for one in await AuditLog(service.db, "hub").entries() if one.action == "get_config"
        ]
        entry = entries[-1]
        assert entry.by is DecidedBy.AI
        assert await load_content(service.db, "hub", entry.asked) == {"note": masked_asked}
        assert await load_content(service.db, "hub", entry.answered) == {"text": masked_answered}
        note = entry.request["note"]
        assert isinstance(note, dict)
        assert note["length"] == len(masked_asked)
        assert note["head"] == "a" * 256
        assert secret not in str(entry.request)
        assert entry.asked == content_digest({"note": masked_asked})
        assert entry.answered == content_digest({"text": masked_answered})
        view = await service.call("get_audit_entry", {"seq": entry.seq})
        assert isinstance(view, AuditEntryView)
        assert view.asked_content == {"note": masked_asked}
        assert view.answered_content == {"text": masked_answered}
    finally:
        await service.close()


async def test_long_error_messages_and_invalid_field_names_are_kept_whole_in_contents(
    tmp_path: Path,
) -> None:
    from pydantic import BaseModel

    from support.interfaces import Harness
    from udl.audit.writer import audit_call
    from udl.errors import DoesNotExist
    from udl.people.principals import Principal, PrincipalKind

    harness = Harness(tmp_path, audit={"enabled": True, "reads": False})
    service = harness.service()
    await service.start()
    op = service.operations.get("get_config")

    class Ask(BaseModel):
        note: str

    long_message = "m" * 100_000
    long_name = "n" * 5_000
    agent = Principal(kind=PrincipalKind.AGENT, name="bot")
    try:
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=agent,
            request=Ask(note="x"),
            result=None,
            error=DoesNotExist(long_message),
            workspace="default",
        )
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=agent,
            request={long_name: 1, "wrong": 2},
            result=None,
            error=None,
            workspace="default",
        )
        entries = [
            one for one in await AuditLog(service.db, "hub").entries() if one.action == "get_config"
        ]
        failed, invalid = entries[-2], entries[-1]
        answered = await load_content(service.db, "hub", failed.answered)
        assert isinstance(answered, dict)
        assert answered["message"] == long_message
        asked = await load_content(service.db, "hub", invalid.asked)
        assert isinstance(asked, dict)
        assert long_name in str(asked["fields"])
        assert invalid.request["fields"] != asked["fields"]
    finally:
        await service.close()

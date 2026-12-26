"""The audit choices: failed switch reads, detail masking, and switch error paths."""

# System Imports
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest
from pydantic import BaseModel, SecretStr, ValidationError

# Local Imports
from support.interfaces import Harness
from udl.audit.contents import load_content
from udl.audit.context import RequestOrigin, current_correlation, current_origin
from udl.audit.log import AuditLog
from udl.audit.models import AuditEntry, AuditEntryView, AuditSwitch
from udl.audit.redact import MASK
from udl.audit.switch import switch_audit_choices
from udl.audit.writer import (
    append_shielded,
    audit_call,
    audit_mcp_connected,
    audit_switch,
    audit_switch_change,
    set_audit_switch,
    write_or_keep_small,
)
from udl.audit_choices import (
    DETAILS,
    AuditChoices,
    AuditDetailSettings,
    AuditRecordSettings,
    configured_choice_names,
    effective_choices,
)
from udl.db.records import Record, RecordQuery
from udl.errors import DatabaseError, DuplicateKey
from udl.people.operations import GetAuditStatusRequest, SetAuditChoicesRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.secrets.base import SecretRef


async def test_config_enabled_true_with_failed_switch_read_uses_least_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path, audit={"enabled": True, "details": {"request": True}})
    service = harness.service()
    await service.start()
    try:
        state = service.audit_state
        state.last_enabled = None
        state.last_choices = None
        db = state.switch_db
        assert db is not None
        original = db.list_records

        async def fail_switch[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            if kind is AuditSwitch:
                raise DatabaseError("the switch is away")
            return await original(kind, query)

        monkeypatch.setattr(db, "list_records", fail_switch)
        enabled, choices = await audit_switch(state, service.settings.audit)
        assert enabled is True
        assert choices == AuditChoices.least().model_copy(update={"request": True})
        token = current_principal.set(Principal(kind=PrincipalKind.OWNER, name="owner"))
        try:
            result = await service.call("get_config", {})
        finally:
            current_principal.reset(token)
        assert result is not None
    finally:
        await service.close()


async def test_silent_config_with_failed_switch_read_and_nothing_known_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path, audit={"enabled": None})
    service = harness.service()
    await service.start()
    try:
        state = service.audit_state
        state.last_enabled = None
        state.last_choices = None
        db = state.switch_db
        assert db is not None
        original = db.list_records

        async def fail_switch[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            if kind is AuditSwitch:
                raise DatabaseError("the switch is away")
            return await original(kind, query)

        monkeypatch.setattr(db, "list_records", fail_switch)
        with pytest.raises(DatabaseError, match="switch is away"):
            await audit_switch(state, service.settings.audit)
    finally:
        await service.close()


async def test_config_enabled_false_still_reads_the_stored_choices(tmp_path: Path) -> None:
    harness = Harness(tmp_path, audit={"enabled": False})
    service = harness.service()
    await service.start()
    try:
        await service.db.upsert_record(
            AuditSwitch(
                id=UUID(int=0),
                key="global",
                enabled=False,
                choices=AuditChoices.least(),
            )
        )
        status = await service.audit_status(GetAuditStatusRequest())
        assert status.enabled is False
        assert status.choices.address is False
        assert status.choices.streams is False
    finally:
        await service.close()


async def test_config_enabled_false_with_failed_read_uses_last_known_or_least(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path, audit={"enabled": False, "details": {"request": True}})
    service = harness.service()
    await service.start()
    try:
        state = service.audit_state
        state.last_choices = None
        db = state.switch_db
        assert db is not None
        original = db.list_records

        async def fail_switch[R: Record](kind: type[R], query: RecordQuery) -> list[R]:
            if kind is AuditSwitch:
                raise DatabaseError("the switch is away")
            return await original(kind, query)

        monkeypatch.setattr(db, "list_records", fail_switch)
        enabled, choices = await audit_switch(state, service.settings.audit)
        assert enabled is False
        assert choices == AuditChoices.least().model_copy(update={"request": True})
        assert state.last_choices is None
        state.last_choices = AuditChoices.everything()
        enabled, choices = await audit_switch(state, service.settings.audit)
        assert enabled is False
        assert choices == AuditChoices.everything()
        assert state.last_choices == AuditChoices.everything()
    finally:
        await service.close()


def test_record_reads_wins_over_audit_reads_both_ways() -> None:
    stored = AuditChoices.standard()
    record_off = AuditRecordSettings(reads=False)
    assert effective_choices(stored, record_off, AuditDetailSettings(), reads=True).reads is False
    assert "reads" in configured_choice_names(record_off, AuditDetailSettings(), reads=True)
    record_on = AuditRecordSettings(reads=True)
    assert effective_choices(stored, record_on, AuditDetailSettings(), reads=False).reads is True
    assert effective_choices(stored, AuditRecordSettings(), AuditDetailSettings(), reads=True).reads
    assert "reads" in configured_choice_names(
        AuditRecordSettings(), AuditDetailSettings(), reads=True
    )


def test_changed_is_not_a_detail_choice() -> None:
    with pytest.raises(ValidationError, match="changed"):
        AuditDetailSettings.model_validate({"changed": False})


@pytest.mark.parametrize("detail", DETAILS)
@pytest.mark.parametrize("writer", ["call", "mcp"])
async def test_each_detail_alone_masks_secret_store_values_in_both_writers(
    tmp_path: Path, detail: str, writer: str
) -> None:
    marker = "stored-secret-value-123"
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        await service.secrets.set(SecretRef.of("test", "value"), SecretStr(marker))
        who = Principal(kind=PrincipalKind.AGENT, name="bot", credential=marker)
        choices = AuditChoices(
            reads=True,
            ai_reads=True,
            **{name: name == detail for name in DETAILS},
        )
        origin = current_origin.set(
            RequestOrigin(address=marker, user_agent=marker, request_id=marker)
        )
        try:
            if writer == "call":

                class Ask(BaseModel):
                    note: str

                class Answer(BaseModel):
                    text: str

                op = service.operations.get("get_config")
                await audit_call(
                    state=service.audit_state,
                    db=service.db,
                    log_name="hub",
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    op=op,
                    who=who,
                    request=Ask(note=marker),
                    result=Answer(text=marker),
                    error=None,
                    workspace="default",
                    secret_store=service.secrets,
                    choices=choices,
                )
            else:
                await audit_mcp_connected(
                    state=service.audit_state,
                    db=service.db,
                    log_name="hub",
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    who=who,
                    client={"note": marker},
                    secret_store=service.secrets,
                    choices=choices,
                )
        finally:
            current_origin.reset(origin)
        entries = [
            one
            for one in await AuditLog(service.db, "hub").entries()
            if one.action in {"get_config", "mcp.connected"}
        ]
        assert len(entries) == 1
        entry = entries[0]
        assert marker not in entry.model_dump_json()
        if detail == "ai_contents":
            assert entry.asked
            asked = await load_content(service.db, "hub", entry.asked)
            assert marker not in str(asked)
            assert MASK in str(asked)
            if writer == "mcp":
                assert entry.answered
                answered = await load_content(service.db, "hub", entry.answered)
                assert marker not in str(answered)
        elif detail == "credential":
            assert entry.credential == MASK
        elif detail == "address":
            assert entry.origin is not None
            assert entry.origin.address == MASK
        elif detail == "program":
            assert entry.origin is not None
            assert entry.origin.user_agent == MASK
        elif detail == "links":
            assert entry.origin is not None
            assert entry.origin.request_id == MASK
        else:
            assert MASK in entry.model_dump_json()
    finally:
        await service.close()


@pytest.mark.parametrize("writer", ["call", "mcp"])
async def test_unreadable_secret_store_leaves_no_text_detail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, writer: str
) -> None:
    marker = "stored-secret-value-123"
    wording = "the secret store could not be read, so what the caller sent is not recorded"
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        await service.secrets.set(SecretRef.of("test", "value"), SecretStr(marker))
        service.secrets.audit_secret_values = None

        async def unreadable() -> list[SecretRef]:
            raise OSError("the store cannot be read")

        monkeypatch.setattr(service.secrets, "list", unreadable)
        who = Principal(
            kind=PrincipalKind.AGENT if writer == "call" else PrincipalKind.DEVICE,
            name="bot" if writer == "call" else "laptop",
            credential=marker,
        )
        choices = AuditChoices(
            reads=True,
            ai_reads=True,
            **dict.fromkeys(DETAILS, True),
        )
        origin = current_origin.set(
            RequestOrigin(address=marker, user_agent=marker, request_id=marker)
        )
        correlation = current_correlation.set(marker)
        try:
            if writer == "call":

                class Ask(BaseModel):
                    note: str

                class Answer(BaseModel):
                    text: str

                op = service.operations.get("get_config")
                await audit_call(
                    state=service.audit_state,
                    db=service.db,
                    log_name="hub",
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    op=op,
                    who=who,
                    request=Ask(note=marker),
                    result=Answer(text=marker),
                    error=None,
                    workspace="default",
                    secret_store=service.secrets,
                    choices=choices,
                )
            else:
                await audit_mcp_connected(
                    state=service.audit_state,
                    db=service.db,
                    log_name="hub",
                    audit=service.settings.audit,
                    enabled=True,
                    clock=service.clock,
                    who=who,
                    client={"note": marker},
                    secret_store=service.secrets,
                    choices=choices,
                )
        finally:
            current_origin.reset(origin)
            current_correlation.reset(correlation)
        entries = [
            one
            for one in await AuditLog(service.db, "hub").entries()
            if one.action in {"get_config", "mcp.connected"}
        ]
        assert len(entries) == 1
        entry = entries[0]
        assert marker not in entry.model_dump_json()
        assert entry.request == {"left_out": wording}
        assert entry.asked == ""
        assert entry.answered == ""
        assert entry.credential is None
        assert entry.origin is not None
        assert entry.origin.address is None
        assert entry.origin.user_agent is None
        assert entry.origin.request_id is None
        assert entry.origin.device is None
        assert entry.correlation is None
        assert entry.actor
        assert entry.action
    finally:
        await service.close()


async def test_switch_audit_choices_retries_when_creating_the_row_races(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        original_upsert = service.db.upsert_record
        attempts = 0

        async def upsert(record: Record) -> None:
            nonlocal attempts
            if isinstance(record, AuditSwitch):
                attempts += 1
                await original_upsert(
                    record.model_copy(update={"choices": AuditChoices.standard()})
                )
                raise DuplicateKey("created elsewhere")
            await original_upsert(record)

        monkeypatch.setattr(service.db, "upsert_record", upsert)
        choices, _recorded, _on, _off = await switch_audit_choices(
            service.db,
            "hub",
            state=service.audit_state,
            who=Principal(kind=PrincipalKind.OWNER, name="owner"),
            clock=service.clock,
            audit=service.settings.audit,
            request=SetAuditChoicesRequest(reads=True),
        )
        assert attempts == 1
        assert choices.reads is True
        rows = await service.db.list_records(
            AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
        )
        assert rows[0].choices.reads is True
    finally:
        await service.close()


async def test_switch_audit_choices_retries_a_lost_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        await service.db.upsert_record(
            AuditSwitch(
                id=UUID(int=0),
                key="global",
                enabled=True,
                choices=AuditChoices.standard(),
            )
        )
        original_swap = service.db.swap_record
        lost = False

        async def swap(current: Record, updated: Record) -> bool:
            nonlocal lost
            if not lost:
                lost = True
                return False
            return await original_swap(current, updated)

        monkeypatch.setattr(service.db, "swap_record", swap)
        choices, recorded, _on, _off = await switch_audit_choices(
            service.db,
            "hub",
            state=service.audit_state,
            who=Principal(kind=PrincipalKind.OWNER, name="owner"),
            clock=service.clock,
            audit=service.settings.audit,
            request=SetAuditChoicesRequest(reads=True),
        )
        assert lost is True
        assert recorded is True
        assert choices.reads is True
        rows = await service.db.list_records(
            AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
        )
        assert rows[0].choices.reads is True
    finally:
        await service.close()


async def test_switch_audit_choices_gives_up_and_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        await service.db.upsert_record(
            AuditSwitch(
                id=UUID(int=0),
                key="global",
                enabled=True,
                choices=AuditChoices.standard(),
            )
        )

        async def swap(_current: Record, _updated: Record) -> bool:
            return False

        monkeypatch.setattr(service.db, "swap_record", swap)
        with pytest.raises(DatabaseError, match="kept changing"):
            await switch_audit_choices(
                service.db,
                "hub",
                state=service.audit_state,
                who=Principal(kind=PrincipalKind.OWNER, name="owner"),
                clock=service.clock,
                audit=service.settings.audit,
                request=SetAuditChoicesRequest(reads=True),
            )
        rows = await service.db.list_records(
            AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
        )
        assert rows[0].choices == AuditChoices.standard()
        entries = await AuditLog(service.db, "hub").entries()
        assert [one for one in entries if one.action == "audit.choices_changed"] == []
    finally:
        await service.close()


async def test_switch_audit_choices_with_no_change_writes_no_entry(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        choices, recorded, on, off = await switch_audit_choices(
            service.db,
            "hub",
            state=service.audit_state,
            who=Principal(kind=PrincipalKind.OWNER, name="owner"),
            clock=service.clock,
            audit=service.settings.audit,
            request=SetAuditChoicesRequest(reads=False),
        )
        assert choices == AuditChoices.standard()
        assert recorded is False
        assert on == []
        assert off == []
        entries = await AuditLog(service.db, "hub").entries()
        assert [one for one in entries if one.action == "audit.choices_changed"] == []
    finally:
        await service.close()


async def test_set_audit_switch_retries_when_creating_the_row_races(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        original_upsert = service.db.upsert_record
        attempts = 0

        async def upsert(record: Record) -> None:
            nonlocal attempts
            if isinstance(record, AuditSwitch):
                attempts += 1
                await original_upsert(
                    record.model_copy(update={"enabled": False, "choices": AuditChoices.standard()})
                )
                raise DuplicateKey("created elsewhere")
            await original_upsert(record)

        monkeypatch.setattr(service.db, "upsert_record", upsert)
        await set_audit_switch(service.db, True, choices=AuditChoices.least())
        assert attempts == 1
        rows = await service.db.list_records(
            AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
        )
        assert rows[0].enabled is True
        assert rows[0].choices == AuditChoices.least()
    finally:
        await service.close()


async def test_set_audit_switch_does_not_write_when_nothing_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        await service.db.upsert_record(
            AuditSwitch(
                id=UUID(int=0),
                key="global",
                enabled=True,
                choices=AuditChoices.least(),
            )
        )

        async def swap(_current: Record, _updated: Record) -> bool:
            raise AssertionError("no swap should be needed")

        monkeypatch.setattr(service.db, "swap_record", swap)
        await set_audit_switch(service.db, True, choices=AuditChoices.least())
    finally:
        await service.close()


async def test_set_audit_switch_gives_up_after_eight_lost_swaps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = Harness(tmp_path)
    service = harness.service()
    await service.start()
    try:
        await service.db.upsert_record(
            AuditSwitch(
                id=UUID(int=0),
                key="global",
                enabled=False,
                choices=AuditChoices.standard(),
            )
        )

        async def swap(_current: Record, _updated: Record) -> bool:
            return False

        monkeypatch.setattr(service.db, "swap_record", swap)
        with pytest.raises(DatabaseError, match="kept changing"):
            await set_audit_switch(service.db, True)
        rows = await service.db.list_records(
            AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
        )
        assert rows[0].enabled is False
    finally:
        await service.close()


@pytest.mark.parametrize("way", ["built", "in_time"])
async def test_small_entry_never_holds_a_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    marker = "stored-secret-value-123"
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.OWNER, name="owner", credential=marker)
        op = service.operations.get("get_config")

        class Ask(BaseModel):
            note: str

        if way == "built":

            def broken_origin(*_args: object, **_kwargs: object) -> object:
                raise RuntimeError("cannot build the entry")

            monkeypatch.setattr("udl.audit.writer._origin", broken_origin)
        else:

            async def timeout_append(*_args: object, **_kwargs: object) -> object:
                raise TimeoutError("too slow")

            monkeypatch.setattr("udl.audit.writer._append_shielded", timeout_append)
        await write_or_keep_small(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=who,
            request=Ask(note="hello"),
            result=None,
            error=None,
            choices=AuditChoices.everything().model_copy(update={"credential": False}),
        )
        assert len(service.audit_state.pending) == 1
        small = service.audit_state.pending[0]
        assert small.credential is None
        assert small.left_out == []
        assert "credential" in str(small.request["left_out"])
        assert marker not in small.model_dump_json()
        monkeypatch.undo()
        await append_shielded(service.db, "hub", small)
        entries = [
            one for one in await AuditLog(service.db, "hub").entries() if one.action == "get_config"
        ]
        assert len(entries) == 1
        assert entries[0].credential is None
        assert marker not in entries[0].model_dump_json()
    finally:
        await service.close()


@pytest.mark.parametrize("action", ["audit.turned_on", "audit.turned_off", "audit.choices_changed"])
async def test_switch_change_follows_the_rule_for_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    marker = "stored-secret-value-123"
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        await service.secrets.set(SecretRef.of("test", "value"), SecretStr(marker))
        who = Principal(kind=PrincipalKind.OWNER, name="owner", credential=marker)

        async def matching() -> list[AuditEntry]:
            return [
                one for one in await AuditLog(service.db, "hub").entries() if one.action == action
            ]

        before = len(await matching())
        origin = current_origin.set(
            RequestOrigin(address=marker, user_agent=marker, request_id=marker)
        )
        try:
            await audit_switch_change(
                service.db,
                "hub",
                action=action,
                who=who,
                clock=service.clock,
                audit=service.settings.audit,
                choices=AuditChoices.everything(),
                secret_store=service.secrets,
            )
        finally:
            current_origin.reset(origin)
        entries = await matching()
        assert len(entries) == before + 1
        entry = entries[-1]
        assert entry.credential == MASK
        assert entry.origin is not None
        assert entry.origin.address == MASK
        assert entry.origin.user_agent == MASK
        assert entry.origin.request_id == MASK

        service.secrets.audit_secret_values = None

        async def unreadable() -> list[SecretRef]:
            raise OSError("the store cannot be read")

        monkeypatch.setattr(service.secrets, "list", unreadable)
        origin = current_origin.set(
            RequestOrigin(address=marker, user_agent=marker, request_id=marker)
        )
        try:
            await audit_switch_change(
                service.db,
                "hub",
                action=action,
                who=who,
                clock=service.clock,
                audit=service.settings.audit,
                choices=AuditChoices.everything(),
                secret_store=service.secrets,
            )
        finally:
            current_origin.reset(origin)
        entries = await matching()
        assert len(entries) == before + 2
        entry = entries[-1]
        assert entry.credential is None
        assert entry.origin is not None
        assert entry.origin.address is None
        assert entry.origin.user_agent is None
        assert entry.origin.request_id is None
        assert marker not in entry.model_dump_json()

        origin = current_origin.set(
            RequestOrigin(address=marker, user_agent=marker, request_id=marker)
        )
        try:
            await audit_switch_change(
                service.db,
                "hub",
                action=action,
                who=who,
                clock=service.clock,
                audit=service.settings.audit,
                choices=AuditChoices.least(),
                secret_store=service.secrets,
            )
        finally:
            current_origin.reset(origin)
        entries = await matching()
        assert len(entries) == before + 3
        entry = entries[-1]
        assert entry.credential is None
        assert entry.origin is not None
        assert entry.origin.address is None
        assert entry.origin.user_agent is None
        assert entry.origin.request_id is None
        assert marker not in entry.model_dump_json()
    finally:
        await service.close()


async def test_a_small_entry_does_not_say_credential_was_turned_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = "stored-secret-value-123"
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.OWNER, name="owner", credential=marker)
        op = service.operations.get("get_config")

        class Ask(BaseModel):
            note: str

        async def timeout_append(*_args: object, **_kwargs: object) -> object:
            raise TimeoutError("too slow")

        monkeypatch.setattr("udl.audit.writer._append_shielded", timeout_append)
        await write_or_keep_small(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=who,
            request=Ask(note="hello"),
            result=None,
            error=None,
            choices=AuditChoices.everything(),
        )
        small = service.audit_state.pending[0]
        monkeypatch.undo()
        await append_shielded(service.db, "hub", small)
        entry = [
            one for one in await AuditLog(service.db, "hub").entries() if one.action == "get_config"
        ][-1]
        token = current_principal.set(who)
        try:
            view = await service.call("get_audit_entry", {"seq": entry.seq})
        finally:
            current_principal.reset(token)
        assert isinstance(view, AuditEntryView)
        assert view.left_out == []
        assert view.left_out_text == ""
        assert "credential" not in view.left_out
        assert "credential" in str(view.request["left_out"])
        assert marker not in view.model_dump_json()
    finally:
        await service.close()


@pytest.mark.parametrize("shape", ["prefix+1", "full"])
async def test_a_personal_token_longer_than_its_prefix_is_masked_everywhere(
    tmp_path: Path, shape: str
) -> None:
    from udl.people.tokens import PREFIX_LENGTH

    prefix = "udl_pat_" + "b" * (PREFIX_LENGTH - len("udl_pat_"))
    marker = prefix + "c" if shape == "prefix+1" else prefix + "c" * 40
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.AGENT, name="bot", credential=marker)
        choices = AuditChoices(reads=True, ai_reads=True, **dict.fromkeys(DETAILS, True))
        origin = current_origin.set(RequestOrigin(request_id=marker))

        class Ask(BaseModel):
            note: str

        class Answer(BaseModel):
            text: str

        op = service.operations.get("get_config")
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
                request=Ask(note=marker),
                result=Answer(text=marker),
                error=None,
                workspace="default",
                secret_store=service.secrets,
                choices=choices,
            )
            await audit_mcp_connected(
                state=service.audit_state,
                db=service.db,
                log_name="hub",
                audit=service.settings.audit,
                enabled=True,
                clock=service.clock,
                who=Principal(kind=PrincipalKind.DEVICE, name="laptop", credential=marker),
                client={"note": marker},
                secret_store=service.secrets,
                choices=choices,
            )
        finally:
            current_origin.reset(origin)
        entries = [
            one
            for one in await AuditLog(service.db, "hub").entries()
            if one.action in {"get_config", "mcp.connected"}
        ]
        assert len(entries) == 2
        for entry in entries:
            assert marker not in entry.model_dump_json()
            assert entry.credential == MASK
            if entry.asked:
                asked = await load_content(service.db, "hub", entry.asked)
                assert marker not in str(asked)
                assert MASK in str(asked)
            if entry.answered:
                answered = await load_content(service.db, "hub", entry.answered)
                assert marker not in str(answered)
    finally:
        await service.close()


async def test_credential_choice_off_records_no_credential(tmp_path: Path) -> None:
    from udl.people.tokens import PREFIX_LENGTH

    prefix = "udl_pat_" + "d" * (PREFIX_LENGTH - len("udl_pat_"))
    harness = Harness(tmp_path, audit={"enabled": True})
    service = harness.service()
    await service.start()
    try:
        who = Principal(kind=PrincipalKind.USER, name="alice", credential=prefix)
        choices = AuditChoices(reads=True, **{name: name != "credential" for name in DETAILS})
        op = service.operations.get("get_config")
        await audit_call(
            state=service.audit_state,
            db=service.db,
            log_name="hub",
            audit=service.settings.audit,
            enabled=True,
            clock=service.clock,
            op=op,
            who=who,
            request={},
            result=None,
            error=None,
            workspace="default",
            secret_store=service.secrets,
            choices=choices,
        )
        entries = list(await AuditLog(service.db, "hub").entries())
        assert entries[-1].credential is None
    finally:
        await service.close()

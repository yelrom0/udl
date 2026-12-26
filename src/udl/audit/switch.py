"""The audit log's switch: one place for both a hub and a single udl."""

import contextlib
import logging
from collections.abc import Awaitable, Callable
from uuid import UUID

from udl.audit.models import AuditSwitch
from udl.audit.writer import AuditState, audit_switch_change, set_audit_switch
from udl.audit_choices import (
    DETAILS,
    RECORD_KINDS,
    AuditChoices,
    configured_choice_names,
    effective_choices,
)
from udl.clock import Clock
from udl.config import AuditSettings, Settings
from udl.db.manager import DBManager
from udl.db.records import RecordQuery
from udl.errors import ConfigError, DatabaseError, DuplicateKey
from udl.people.operations import SetAuditChoicesRequest
from udl.people.principals import Principal
from udl.plugins.secrets.base import SecretStore


async def checkpoints_signed(key_store: SecretStore | None) -> bool:
    """Whether the audit signing key can be kept: the secret store can be used."""
    if key_store is None:
        return True
    try:
        return key_store.unavailable() is None
    except Exception:  # noqa: BLE001 - a store that cannot be opened cannot sign
        return False


async def audit_status(
    state: AuditState,
    settings: Settings,
    *,
    key_store: SecretStore | None = None,
    keys_db: DBManager | None = None,
) -> tuple[bool, bool | None, bool | None, AuditChoices, list[str], str | None]:
    """Return (enabled, configured, signed, choices, configured_choices, warning) for the
    current switch. `signed` is None while the log is off, and False when the secret store
    cannot be used, so no checkpoints are written."""
    from udl.audit.writer import audit_switch

    enabled, choices = await audit_switch(state, settings.audit)
    configured = settings.audit.enabled
    signed = await checkpoints_signed(key_store) if enabled else None
    configured_names = configured_choice_names(
        settings.audit.record, settings.audit.details, settings.audit.reads
    )
    warning: str | None = None
    if enabled and keys_db is not None:
        from udl.audit.keys import AuditSigningKeys
        from udl.db.records import RecordQuery

        found = await keys_db.list_records(AuditSigningKeys, RecordQuery(limit=1))
        if found and found[0].warning:
            warning = found[0].warning
    return enabled, configured, signed, choices, configured_names, warning


async def switch_audit(
    db: DBManager,
    log_name: str,
    *,
    state: AuditState,
    who: Principal | None,
    clock: Clock,
    audit: AuditSettings,
    enabled: bool,
    key_store: SecretStore | None = None,
    keys_db: DBManager | None = None,
    hub_key: Callable[[], Awaitable[str]] | None = None,
) -> bool:
    """Turn the audit log on or off. Returns whether the switch entry was recorded."""
    if audit.enabled is not None:
        raise ConfigError(
            "The audit log's switch is set in the config file",
            hint="Change [audit] enabled in the config file.",
        )
    from udl.audit.writer import audit_switch

    currently, current_choices = await audit_switch(state, audit)
    if currently == enabled:
        return False
    if enabled:
        try:
            await audit_switch_change(
                db,
                log_name,
                action="audit.turned_on",
                who=who,
                clock=clock,
                audit=audit,
                choices=current_choices,
                secret_store=key_store,
            )
        except Exception as error:
            raise DatabaseError(
                f"The audit log could not be written, so it stays off: {error}",
                hint="Fix the audit log's database and try again.",
            ) from error
        await set_audit_switch(db, True)
        state.last_enabled = True
        if key_store is not None:
            from udl.audit.keys import ensure_keys

            try:
                await ensure_keys(keys_db or db, key_store, clock)
            except Exception as error:  # noqa: BLE001 - a secret store failure must not stop the switch
                logging.getLogger(__name__).warning(
                    "Could not keep the audit signing key: %s", error
                )
        return True
    await set_audit_switch(db, False)
    state.last_enabled = False
    if state.pending or state.pending_contents:
        from udl.audit.contents import store_content
        from udl.audit.writer import append_shielded

        error: Exception | None = None
        try:
            while state.pending_contents:
                content_log, content = state.pending_contents[0]
                await store_content(db, content_log, content)
                state.pending_contents.pop(0)
            while state.pending:
                key = await hub_key() if hub_key is not None else ""
                await append_shielded(db, log_name, state.pending[0], hub_key=key)
                state.pending.pop(0)
        except Exception as flush_error:  # noqa: BLE001 - turning off goes on
            error = flush_error
        if error is not None:
            logger = logging.getLogger(__name__)
            for entry in state.pending:
                logger.error(
                    "Could not write the audit entry %s by %s at %s while turning the audit "
                    "log off: %s",
                    entry.action,
                    entry.actor,
                    entry.at.isoformat(),
                    error,
                )
    recorded = False
    try:
        await audit_switch_change(
            db,
            log_name,
            action="audit.turned_off",
            who=who,
            clock=clock,
            audit=audit,
            choices=current_choices,
            secret_store=key_store,
        )
        recorded = True
    except Exception:  # noqa: BLE001 - (a broken log can still be turned off)
        recorded = False
    state.blocked = None
    state.pending.clear()
    state.pending_contents.clear()
    return recorded


async def switch_audit_choices(
    db: DBManager,
    log_name: str,
    *,
    state: AuditState,
    who: Principal | None,
    clock: Clock,
    audit: AuditSettings,
    request: SetAuditChoicesRequest,
    key_store: SecretStore | None = None,
) -> tuple[AuditChoices, bool, list[str], list[str]]:
    """Change what the audit log records. Returns the choices in force, whether the change
    was written as its own entry, and the names that went on and off."""
    configured = configured_choice_names(audit.record, audit.details, audit.reads)
    requested = [
        name for name in (*RECORD_KINDS, *DETAILS) if getattr(request, name, None) is not None
    ]
    blocked = [name for name in requested if name in configured]
    if blocked:
        raise ConfigError(
            "The audit log's choices are set in the config file: " + ", ".join(blocked),
            hint="Change [audit.record] or [audit.details] in the config file.",
        )
    preset = request.set
    updates = {name: getattr(request, name) for name in requested}

    def applied(stored: AuditChoices) -> AuditChoices:
        if preset == "least":
            new = AuditChoices.least()
        elif preset == "standard":
            new = AuditChoices.standard()
        elif preset == "everything":
            new = AuditChoices.everything()
        else:
            new = stored
        return new.model_copy(update=updates)

    stored = AuditChoices.standard()
    currently = audit.enabled if audit.enabled is not None else False
    changed_on: list[str] = []
    changed_off: list[str] = []
    new = stored
    for _attempt in range(8):
        found = await db.list_records(AuditSwitch, RecordQuery(where={"key": "global"}, limit=1))
        current = found[0] if found else None
        stored = current.choices if current is not None else AuditChoices.standard()
        currently = (
            audit.enabled
            if audit.enabled is not None
            else (current.enabled if current is not None else False)
        )
        new = applied(stored)
        changed_on = [
            name
            for name in (*RECORD_KINDS, *DETAILS)
            if getattr(new, name) and not getattr(stored, name)
        ]
        changed_off = [
            name
            for name in (*RECORD_KINDS, *DETAILS)
            if getattr(stored, name) and not getattr(new, name)
        ]
        if not changed_on and not changed_off:
            return (
                effective_choices(stored, audit.record, audit.details, audit.reads),
                False,
                [],
                [],
            )
        if current is None:
            fresh = AuditSwitch(id=UUID(int=0), key="global", enabled=False, choices=new)
            try:
                await db.upsert_record(fresh)
            except DuplicateKey:
                continue
            break
        if await db.swap_record(current, current.model_copy(update={"choices": new})):
            break
    else:
        raise DatabaseError("The audit log's choices kept changing while they were being saved")
    if key_store is not None and currently:
        from udl.audit.keys import ensure_keys

        with contextlib.suppress(Exception):  # (a secret store failure must not stop the choice)
            await ensure_keys(db, key_store, clock)
    return (
        effective_choices(new, audit.record, audit.details, audit.reads),
        currently,
        changed_on,
        changed_off,
    )

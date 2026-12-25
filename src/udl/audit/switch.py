"""The audit log's switch: one place for both a hub and a single udl."""

import contextlib

from udl.audit.models import AuditSwitch
from udl.audit.writer import AuditState, audit_enabled, audit_switch_change, set_audit_switch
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
from udl.errors import ConfigError, DatabaseError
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
    state: AuditState, settings: Settings, *, key_store: SecretStore | None = None
) -> tuple[bool, bool | None, bool | None, AuditChoices, list[str]]:
    """Return (enabled, configured, signed, choices, configured_choices) for the current switch.
    `signed` is None while the log is off, and False when the secret store cannot be used."""
    from udl.audit.writer import audit_choices as current_choices
    from udl.audit_choices import configured_choice_names

    configured = settings.audit.enabled
    enabled = configured if configured is not None else await audit_enabled(state, settings.audit)
    signed = await checkpoints_signed(key_store) if enabled else None
    choices = await current_choices(state, settings.audit)
    configured_names = configured_choice_names(
        settings.audit.record, settings.audit.details, settings.audit.reads
    )
    return enabled, configured, signed, choices, configured_names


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
) -> bool:
    """Turn the audit log on or off. Returns whether the switch entry was recorded."""
    if audit.enabled is not None:
        raise ConfigError(
            "The audit log's switch is set in the config file",
            hint="Change [audit] enabled in the config file.",
        )
    currently = await audit_enabled(state, audit)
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
            )
        except Exception as error:
            raise DatabaseError(
                f"The audit log could not be written, so it stays off: {error}",
                hint="Fix the audit log's database and try again.",
            ) from error
        await set_audit_switch(db, True)
        state.last_enabled = True
        if key_store is not None:
            import logging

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
    recorded = False
    try:
        await audit_switch_change(
            db,
            log_name,
            action="audit.turned_off",
            who=who,
            clock=clock,
            audit=audit,
        )
        recorded = True
    except Exception:  # noqa: BLE001 - (a broken log can still be turned off)
        recorded = False
    state.blocked = None
    state.pending.clear()
    return recorded


async def switch_audit_choices(
    db: DBManager,
    log_name: str,
    *,
    state: AuditState,
    who: Principal | None,
    clock: Clock,
    audit: AuditSettings,
    request: object,
    key_store: SecretStore | None = None,
) -> tuple[AuditChoices, bool]:
    """Change what the audit log records. Returns the choices in force and whether the change
    was written as its own entry."""
    from udl.audit.writer import AuditSwitch

    configured = configured_choice_names(audit.record, audit.details, audit.reads)
    requested = [
        name
        for name in (*RECORD_KINDS, *DETAILS)
        if getattr(request, name, None) is not None
    ]
    blocked = [name for name in requested if name in configured]
    if blocked:
        raise ConfigError(
            "The audit log's choices are set in the config file: " + ", ".join(blocked),
            hint="Change [audit.record] or [audit.details] in the config file.",
        )
    found = await db.list_records(
        AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
    )
    stored = found[0].choices if found else AuditChoices.standard()
    preset = getattr(request, "set", None)
    if preset == "least":
        new = AuditChoices.least()
    elif preset == "standard":
        new = AuditChoices.standard()
    elif preset == "everything":
        new = AuditChoices.everything()
    else:
        new = stored
    updates = {name: getattr(request, name) for name in requested}
    new = new.model_copy(update=updates)
    changed = [
        name
        for name in (*RECORD_KINDS, *DETAILS)
        if getattr(new, name) != getattr(stored, name)
    ]
    if not changed:
        return effective_choices(stored, audit.record, audit.details, audit.reads), False
    currently = await audit_enabled(state, audit)
    await set_audit_switch(db, currently, choices=new)
    if key_store is not None and currently:
        from udl.audit.keys import ensure_keys

        try:
            await ensure_keys(db, key_store, clock)
        except Exception:  # noqa: BLE001 - a secret store failure must not stop the choice
            pass
    return effective_choices(new, audit.record, audit.details, audit.reads), currently

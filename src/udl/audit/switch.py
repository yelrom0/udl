"""The audit log's switch: one place for both a hub and a single udl."""

from udl.audit.writer import AuditState, audit_enabled, audit_switch_change, set_audit_switch
from udl.clock import Clock
from udl.config import AuditSettings, Settings
from udl.db.manager import DBManager
from udl.errors import ConfigError, DatabaseError
from udl.people.principals import Principal


async def audit_status(state: AuditState, settings: Settings) -> tuple[bool, bool | None]:
    """Return (enabled, configured) for the current switch."""
    configured = settings.audit.enabled
    enabled = configured if configured is not None else await audit_enabled(state, settings.audit)
    return enabled, configured


async def switch_audit(
    db: DBManager,
    log_name: str,
    *,
    state: AuditState,
    who: Principal | None,
    clock: Clock,
    audit: AuditSettings,
    enabled: bool,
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

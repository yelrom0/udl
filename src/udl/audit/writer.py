"""One writer for audit entries: called by `UDLService.call` and `HubOperations.call`."""

# System Imports
import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING
from uuid import UUID

# Package Imports
import anyio
from pydantic import BaseModel, JsonValue, ValidationError

from udl.audit.contents import content_digest, store_content

# Local Imports
from udl.audit.context import current_correlation, current_origin
from udl.audit.log import AuditLog
from udl.audit.models import (
    AuditEntry,
    AuditEntryView,
    AuditOrigin,
    AuditOutcome,
    AuditSwitch,
    AuditTarget,
    AuditVia,
    DecidedBy,
)
from udl.audit.redact import (
    clean_text,
    mask_secrets,
    redact,
    redact_object,
    redact_string,
)
from udl.audit.who import decided_by
from udl.audit_choices import AuditChoices
from udl.clock import Clock
from udl.config import AuditSettings
from udl.core.contracts import PermissionService
from udl.core.operations import Caller, Operation, Touches, current_caller
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import (
    AuditAnswerWithheld,
    DatabaseError,
    DoesNotExist,
    DuplicateKey,
    ErrorCode,
    UDLError,
)
from udl.people.principals import Principal, PrincipalKind
from udl.plugins.secrets.base import SecretStore

if TYPE_CHECKING:
    from udl.db.manager import DBManager

log = logging.getLogger(__name__)

SECRET_VALUES_TTL_SECONDS: float = 30.0
"""How long the secret store's values are kept in memory for redaction."""

STORE_UNREADABLE_TEXT: str = (
    "the secret store could not be read, so what the caller sent is not recorded"
)
"""What both writers put in `request.left_out` when the secret store cannot be read."""

AUDIT_WRITE_SECONDS = 30.0
CHECKPOINT_CHECK_SECONDS = 60.0


@dataclass
class AuditState:
    """What a service or the hub remembers when its audit log cannot be written."""

    blocked: str | None = None
    pending: list[AuditEntry] = field(default_factory=list[AuditEntry])
    pending_contents: list[tuple[str, JsonValue]] = field(
        default_factory=list[tuple[str, JsonValue]]
    )
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)
    switch_db: DBManager | None = field(default=None, repr=False, compare=False)
    last_enabled: bool | None = field(default=None, repr=False, compare=False)
    last_choices: AuditChoices | None = field(default=None, repr=False, compare=False)
    checkpoint_warning: str | None = field(default=None, repr=False, compare=False)
    """The last checkpoint failure already warned about, so it is not warned on every check."""


async def audit_switch(state: AuditState, audit: AuditSettings) -> tuple[bool, AuditChoices]:
    """Read the stored switch and choices in one read, applying the config file.

    When the read fails, the last known choices are used; when none are known, the file's
    `enabled` value still decides, with `least()` choices; a silent file raises as before."""
    from udl.audit_choices import effective_choices

    stored = AuditChoices.standard()
    value = False
    db = state.switch_db
    if db is not None:
        try:
            found = await db.list_records(
                AuditSwitch, RecordQuery(where={"key": "global"}, limit=1)
            )
        except Exception:
            if audit.enabled is None:
                if state.last_enabled is None or state.last_choices is None:
                    raise
                return (
                    state.last_enabled,
                    effective_choices(state.last_choices, audit.record, audit.details, audit.reads),
                )
            fallback = (
                state.last_choices if state.last_choices is not None else AuditChoices.least()
            )
            return (
                audit.enabled,
                effective_choices(fallback, audit.record, audit.details, audit.reads),
            )
        if found:
            value = found[0].enabled
            stored = found[0].choices
    state.last_enabled = value
    state.last_choices = stored
    enabled = audit.enabled if audit.enabled is not None else value
    return enabled, effective_choices(stored, audit.record, audit.details, audit.reads)


async def audit_enabled(state: AuditState, audit: AuditSettings) -> bool:
    """Whether the audit log is on: the config file when it says, else the stored switch."""
    enabled, _choices = await audit_switch(state, audit)
    return enabled


async def audit_choices(state: AuditState, audit: AuditSettings) -> AuditChoices:
    """The choices in force: the stored ones, overridden by what the config file sets."""
    _enabled, choices = await audit_switch(state, audit)
    return choices


async def _checkpoint_due(db: DBManager, log_name: str, clock: Clock) -> bool:
    from udl.audit.chain import checkpoint_due

    try:
        return await checkpoint_due(db, log_name, clock)
    except Exception as error:  # noqa: BLE001 - a checkpoint check failure does not undo the call
        log.warning("Could not tell whether an audit checkpoint is due for %s: %s", log_name, error)
        return False


async def checkpoint_loop(
    db: DBManager,
    log_name: str,
    key_store: SecretStore,
    clock: Clock,
    stop: asyncio.Event,
    *,
    state: AuditState | None = None,
    audit: AuditSettings | None = None,
    keys_db: DBManager | None = None,
) -> None:
    """Write a checkpoint when one is due, at least hourly even when nothing more is written.
    While the log is off, or nothing new was written, the loop does nothing."""
    from udl.audit.chain import checkpoint_due

    warned = state if state is not None else AuditState()
    while not stop.is_set():
        try:
            if state is not None and audit is not None and not await audit_enabled(state, audit):
                pass
            elif await checkpoint_due(db, log_name, clock):
                await checkpoint(db, log_name, key_store, clock, state=warned, keys_db=keys_db)
        except Exception as error:  # noqa: BLE001 - a checkpoint check failure does not stop udl
            log.warning(
                "Could not check whether an audit checkpoint is due for %s: %s", log_name, error
            )
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=CHECKPOINT_CHECK_SECONDS)


async def checkpoint(
    db: DBManager,
    log_name: str,
    key_store: SecretStore,
    clock: Clock,
    *,
    state: AuditState | None = None,
    keys_db: DBManager | None = None,
) -> None:
    """Sign a checkpoint at the log's head when the log reaches a checkpoint every 1,000 entries.

    The same failure is warned about once, not on every check (an unusable secret store is
    tried again each minute, and its warning once is enough)."""
    from udl.audit.chain import write_checkpoint
    from udl.audit.keys import ensure_keys, get_signing_key

    try:
        await ensure_keys(keys_db or db, key_store, clock)
        key = await get_signing_key(key_store)
        if key is None:
            raise RuntimeError("The audit signing key is missing from the secret store")
        await write_checkpoint(db, log_name, key, clock)
    except Exception as error:  # noqa: BLE001 - a checkpoint failure does not undo the call
        said = str(error)
        if state is None or state.checkpoint_warning != said:
            if state is not None:
                state.checkpoint_warning = said
            log.warning("Could not write an audit checkpoint for %s: %s", log_name, error)
    else:
        if state is not None:
            state.checkpoint_warning = None


def _principal_label(who: Principal | None) -> str:
    if who is None:
        return "system:udl"
    return f"{who.kind}:{who.name}"


def _on_behalf_of(who: Principal | None) -> list[str]:
    found: list[str] = []
    seen: Principal | None = who.on_behalf_of if who is not None else None
    while seen is not None:
        found.append(f"{seen.kind}:{seen.name}")
        seen = seen.on_behalf_of
    return found


def _audit_via(who: Principal | None, caller: Caller | None) -> AuditVia:
    chosen = who.via if who is not None and who.via is not None else caller
    if chosen is None:
        return AuditVia.SYSTEM
    try:
        return AuditVia(chosen.value)
    except ValueError:
        return AuditVia.SYSTEM


async def finished[T](coro: Coroutine[object, object, T], *, seconds: float | None = None) -> T:
    """Run `coro` to the end whatever happens to the caller, within `seconds`; a cancellation
    that arrives meanwhile is raised once it has finished."""
    limit = AUDIT_WRITE_SECONDS if seconds is None else seconds

    async def bounded() -> T:
        async with asyncio.timeout(limit):
            return await coro

    task = asyncio.ensure_future(bounded())
    answers: list[T] = []
    cancelled: asyncio.CancelledError | None = None
    with anyio.CancelScope(shield=True):
        while True:
            try:
                answers.append(await asyncio.shield(task))
                break
            except asyncio.CancelledError as error:
                cancelled = error
                if task.done():
                    break
            except BaseException:
                if cancelled is not None:
                    raise cancelled from None
                raise
    if cancelled is not None:
        if task.done() and not task.cancelled():
            task.exception()
        raise cancelled
    if not answers:
        raise RuntimeError("the task finished without an answer")
    return answers[0]


async def _append_shielded(
    db: DBManager, log_name: str, entry: AuditEntry, *, hub_key: str = ""
) -> AuditEntry:
    """Write one entry in a task of its own so a cancelled caller cannot stop it, within a
    time limit; a cancellation that arrives meanwhile is raised once the entry is stored."""
    return await finished(AuditLog(db, log_name, hub_key=hub_key).append(entry))


async def append_shielded(
    db: DBManager, log_name: str, entry: AuditEntry, *, hub_key: str = ""
) -> AuditEntry:
    """Public wrapper for writing one entry shielded from a cancelled caller."""
    return await _append_shielded(db, log_name, entry, hub_key=hub_key)


_KIND_BY_OP: dict[str, str] = {
    "create_workspace": "workspace",
    "rename_workspace": "workspace",
    "suspend_workspace": "workspace",
    "resume_workspace": "workspace",
    "delete_workspace": "workspace",
    "export_workspace": "workspace",
    "import_workspace": "workspace",
    "set_project": "project",
    "get_project": "project",
    "delete_project": "project",
    "set_agent": "agent",
    "delete_agent": "agent",
    "pause_agent": "agent",
    "resume_agent": "agent",
    "clear_outage": "agent",
    "set_repo": "repo",
    "delete_repo": "repo",
    "set_subscription": "subscription",
    "delete_subscription": "subscription",
    "set_action": "action",
    "delete_action": "action",
    "run_action": "action",
    "set_schedule": "schedule",
    "run_schedule": "schedule",
    "delete_schedule": "schedule",
    "set_host": "host",
    "delete_host": "host",
    "set_plugin_settings": "plugin",
    "set_ai_provider": "provider",
    "delete_ai_provider": "provider",
    "connect_account": "account",
    "set_account": "account",
    "disconnect_account": "account",
    "set_site_chain": "site",
    "set_site_strategy": "site",
    "delete_site": "site",
    "set_feature": "feature",
    "get_feature": "feature",
    "set_task": "task",
    "import_chains": "chain",
    "revoke_session": "session",
    "create_token": "token",
    "revoke_token": "token",
    "revoke_oauth_grant": "grant",
    "delete_oauth_client": "client",
    "set_oauth_client": "client",
    "cancel_run": "run",
    "replay_event": "event",
}

_ID_KIND_BY_OP: dict[str, str] = {
    "cancel_download": "download",
    "cancel_run": "run",
    "cancel_fetch": "fetch",
    "retry_fetch": "fetch",
    "forget_browser": "browser",
    "replay_event": "event",
}

_FIELD_KINDS: tuple[tuple[str, str], ...] = (
    ("host", "host"),
    ("site", "site"),
    ("account", "account"),
    ("provider", "provider"),
    ("agent", "agent"),
    ("chat", "chat"),
    ("session", "session"),
    ("file", "file"),
    ("runner", "runner"),
)


def _short_name(name: str) -> str:
    for prefix in ("orch_", "plugin_", "integrations_"):
        if name.startswith(prefix):
            return name.removeprefix(prefix)
    return name


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (UUID, int, float)):
        return str(value)
    if isinstance(value, Enum):
        return str(value.value)
    return None


def _field(request: BaseModel | Mapping[str, object] | None, name: str) -> object:
    if isinstance(request, Mapping):
        return request.get(name)
    if isinstance(request, BaseModel):
        return getattr(request, name, None)
    return None


def _one_resource(resource: str | Sequence[str] | Touches) -> str:
    if isinstance(resource, str):
        return resource
    if isinstance(resource, Touches):
        return resource.on[0] if resource.on else "workspace"
    values = tuple(resource)
    return values[0] if values else "workspace"


async def _resource_for(
    op: Operation,
    request: BaseModel | Mapping[str, object] | None,
    service: PermissionService | None,
) -> str:
    if isinstance(request, BaseModel):
        if service is not None and op.hints.resource_async is not None:
            try:
                return _one_resource(await op.hints.resource_async(service, request))
            except Exception:  # noqa: BLE001 - (a failed resource check is recorded as a refusal)
                return "workspace"
        if op.hints.resource is not None:
            try:
                return _one_resource(op.hints.resource(request))
            except Exception:  # noqa: BLE001 - (a failed resource check is recorded as a refusal)
                return "workspace"
    if op.hub_rule == "hub":
        return "hub"
    return "workspace"


def _project_in_resource(resource: str) -> str | None:
    """The project named by a resource: `project:<name>` or `feature:<project>/...`."""
    if resource.startswith("project:"):
        named = resource.partition(":")[2].strip()
    elif resource.startswith("feature:"):
        named = resource.partition(":")[2].partition("/")[0].strip()
    else:
        return None
    if named and named not in ("workspace", "*"):
        return named
    return None


def _project_of(
    request: BaseModel | Mapping[str, object] | None, resource: str, workspace: str | None
) -> str | None:
    from_resource = _project_in_resource(resource)
    if from_resource is not None:
        return from_resource
    named = _text(_field(request, "project"))
    if named is not None:
        return named
    if resource == "workspace" and workspace is not None:
        return workspace
    return None


async def audit_target(
    op: Operation,
    request: BaseModel | Mapping[str, object] | None,
    *,
    service: PermissionService | None = None,
    workspace: str | None = None,
) -> AuditTarget:
    """What the operation acted on, from its resource and the request's own key."""
    short = _short_name(op.name)
    resource = await _resource_for(op, request, service)
    project = _project_of(request, resource, workspace)

    key = _text(_field(request, "key"))
    if key is not None:
        if "feature" in short:
            kind = "feature"
        elif short in ("finish_action", "drop_action", "undo_action"):
            kind = "action"
        elif short in (
            "answer",
            "undo_answer",
            "reply",
            "escalate",
            "close_question",
            "get_question",
        ):
            kind = "question"
        else:
            kind = "task"
        full = key if "/" in key else (f"{project}/{key}" if project else key)
        url = f"udl:task/{full}" if kind == "task" else None
        return AuditTarget(kind=kind, key=full, url=url)

    task = _text(_field(request, "task"))
    if task is not None:
        full = task if "/" in task else (f"{project}/{task}" if project else task)
        return AuditTarget(kind="task", key=full, url=f"udl:task/{full}")

    for field_name, kind in (
        ("user", "user"),
        ("workspace", "workspace"),
        ("username", "user"),
    ):
        value = _text(_field(request, field_name))
        if value is not None:
            return AuditTarget(kind=kind, key=value)

    for field_name, kind in (
        ("session_id", "session"),
        ("token_id", "token"),
        ("grant_id", "grant"),
        ("client_id", "client"),
        ("invite_id", "invite"),
        ("reset_id", "reset"),
    ):
        value = _text(_field(request, field_name))
        if value is not None:
            return AuditTarget(kind=kind, key=value)

    name = _text(_field(request, "name"))
    if name is not None:
        kind = _KIND_BY_OP.get(short)
        if kind is None:
            if resource.startswith("project:"):
                kind = "project"
            elif resource.startswith("feature:"):
                kind = "feature"
            elif resource == "workspace":
                kind = "workspace"
            elif resource == "hub":
                kind = "hub"
            else:
                kind = "operation"
        return AuditTarget(kind=kind, key=name)

    for field_name, kind in _FIELD_KINDS:
        value = _text(_field(request, field_name))
        if value is not None:
            return AuditTarget(kind=kind, key=value)

    request_id = _text(_field(request, "id"))
    if request_id is not None:
        return AuditTarget(kind=_ID_KIND_BY_OP.get(short, "id"), key=request_id)

    if resource.startswith("project:"):
        named = resource.partition(":")[2]
        return AuditTarget(kind="project", key=named)
    if resource.startswith("feature:"):
        named = resource.partition(":")[2]
        return AuditTarget(kind="feature", key=named)
    if resource == "workspace":
        return AuditTarget(kind="workspace", key=workspace or "default")
    if resource == "hub":
        return AuditTarget(kind="hub", key="hub")
    return AuditTarget(kind="operation", key=op.name)


def _text_reader(secrets: Sequence[str], readable: bool) -> Callable[[str | None], str | None]:
    """The one rule for every text detail: masked when the store was read, else left out."""

    def text(value: str | None) -> str | None:
        if not readable or value is None:
            return None
        return mask_secrets(clean_text(value), secrets)

    return text


def _origin(
    who: Principal | None,
    text: Callable[[str | None], str | None],
    *,
    choices: AuditChoices,
) -> AuditOrigin:
    data = current_origin.get()
    interface = _audit_via(who, current_caller.get())
    device = (
        text(_text(who.credential) or _text(who.name))
        if who is not None and who.kind is PrincipalKind.DEVICE and choices.credential
        else None
    )

    return AuditOrigin(
        address=(text(data.address) if data is not None and choices.address else None),
        user_agent=(text(data.user_agent) if data is not None and choices.program else None),
        request_id=(text(data.request_id) if data is not None and choices.links else None),
        interface=interface,
        device=device,
    )


async def _agent_session_correlation(db: DBManager, who: Principal | None) -> str | None:
    if who is None or who.kind is not PrincipalKind.AGENT:
        return None
    try:
        from udl.db.records import RecordQuery, record_kind
        from udl.plugins.apps.orch.agents import SessionState
        from udl.plugins.apps.orch.records import AgentSession

        kind = record_kind("orch_agent_session")
        if kind is not AgentSession:
            return None
        sessions: list[AgentSession] = []
        for state in (SessionState.RUNNING, SessionState.STARTING):
            sessions.extend(
                await db.list_records(
                    AgentSession,
                    RecordQuery(where={"agent": who.name, "state": state}, limit=1),
                )
            )
    except Exception:  # noqa: BLE001 - (a missing plugin or table means no session to name)
        return None
    if not sessions:
        return None
    newest = max(sessions, key=lambda one: one.created_at)
    return f"session:{newest.id}"


async def _correlation(db: DBManager, who: Principal | None) -> str | None:
    chosen = current_correlation.get()
    if chosen is not None:
        return chosen
    from udl.automations.events import current_run

    running = current_run.get()
    if running is not None:
        return f"run:{running.id}"
    if who is not None and who.kind is PrincipalKind.CHAT and who.chat is not None:
        return f"chat:{who.chat}"
    return await _agent_session_correlation(db, who)


async def audit_switch_change(
    db: DBManager,
    log_name: str,
    *,
    action: str,
    who: Principal | None,
    clock: Clock,
    audit: AuditSettings,
    request: Mapping[str, JsonValue] | None = None,
    target_key: str = "enabled",
    choices: AuditChoices,
    secret_store: SecretStore | None = None,
) -> None:
    """Append one switch entry (audit.turned_on, audit.turned_off, audit.choices_changed)."""
    secret_values: list[str] = []
    readable = True
    if secret_store is not None and choices.needs_secrets():
        secret_values, readable = await _secret_values(secret_store)
    text = _text_reader(secret_values, readable)
    via = _audit_via(who, current_caller.get())
    at = clock.now()
    retention = audit.retention
    entry = AuditEntry(
        log=log_name,
        at=at,
        actor=clean_text(_principal_label(who)),
        on_behalf_of=[clean_text(one) for one in _on_behalf_of(who)],
        via=via,
        credential=(
            text(who.credential)
            if who is not None and who.credential and choices.credential
            else None
        ),
        origin=_origin(who, text, choices=choices),
        action=action,
        request=dict(request or {}),
        target=AuditTarget(kind="audit", key=target_key),
        outcome=AuditOutcome.OK,
        by=decided_by(who, via),
        keep_until=None if retention is None else at + retention,
    )
    await _append_shielded(db, log_name, entry)


async def _record_browser_change(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    clock: Clock,
    who: Principal | None,
    action: str,
    choices: AuditChoices,
    text: Callable[[str | None], str | None],
    request: JsonObject,
    target: AuditTarget | None = None,
    asked_raw: JsonValue | None = None,
    answered_raw: JsonValue | None = None,
) -> None:
    """Append one entry for a change a signed-in person made in the browser, following the
    audit choices. The caller has already redacted (or left out) the text it passes in."""
    via = _audit_via(who, current_caller.get())
    at = clock.now()
    retention = audit.retention
    entry = AuditEntry(
        log=log_name,
        at=at,
        actor=clean_text(_principal_label(who)),
        on_behalf_of=[clean_text(one) for one in _on_behalf_of(who)],
        via=via,
        credential=(
            text(who.credential)
            if who is not None and who.credential and choices.credential
            else None
        ),
        origin=_origin(who, text, choices=choices),
        action=action,
        request=request,
        target=target,
        outcome=AuditOutcome.OK,
        by=decided_by(who, via),
        asked=content_digest(asked_raw) if asked_raw is not None else "",
        answered=content_digest(answered_raw) if answered_raw is not None else "",
        left_out=choices.left_out_details(),
        keep_until=None if retention is None else at + retention,
    )
    for attempt in range(2):
        try:
            if asked_raw is not None:
                await store_content(db, log_name, asked_raw)
            if answered_raw is not None:
                await store_content(db, log_name, answered_raw)
            await _append_shielded(db, log_name, entry)
            return
        except Exception as audit_error:  # noqa: BLE001 - the change has already been stored
            if attempt == 0:
                continue
            log.error(
                "Could not write the audit entry for %s by %s at %s: %s",
                action,
                entry.actor,
                entry.at.isoformat(),
                audit_error,
            )
            state.blocked = str(audit_error)
            if asked_raw is not None:
                state.pending_contents.append((log_name, asked_raw))
            if answered_raw is not None:
                state.pending_contents.append((log_name, answered_raw))
            state.pending.append(entry)


async def audit_mcp_connected(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    enabled: bool,
    clock: Clock,
    who: Principal | None,
    client: Mapping[str, object],
    secret_store: SecretStore | None = None,
    choices: AuditChoices | None = None,
) -> None:
    """Record an MCP client connecting (its `initialize`), following the audit choices."""
    if not enabled:
        return
    if choices is None:
        _on, choices = await audit_switch(state, audit)
    if not choices.sign_ins:
        return
    secret_values: list[str] = []
    readable = True
    if secret_store is not None and choices.needs_secrets():
        secret_values, readable = await _secret_values(secret_store)
    text = _text_reader(secret_values, readable)
    recorded: JsonObject = {}
    if choices.request:
        recorded = (
            redact_object(client, max_field=audit.max_field, secrets=secret_values)
            if readable
            else {"left_out": STORE_UNREADABLE_TEXT}
        )
    asked_raw: JsonValue | None = None
    answered_raw: JsonValue | None = None
    if choices.ai_contents and readable:
        asked_raw = redact_object(client, max_field=None, secrets=secret_values)
        answered_raw = {"connected": True}
    await _record_browser_change(
        state=state,
        db=db,
        log_name=log_name,
        audit=audit,
        clock=clock,
        who=who,
        action="mcp.connected",
        choices=choices,
        text=text,
        request=recorded,
        asked_raw=asked_raw,
        answered_raw=answered_raw,
    )


async def audit_password_added(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    clock: Clock,
    who: Principal | None,
    choices: AuditChoices | None = None,
) -> None:
    """Record that a signed-in person added a password to their account (a change): who did
    it and when, and nothing of the password, the code, the secret or the recovery codes."""
    if choices is None:
        enabled, choices = await audit_switch(state, audit)
        if not enabled:
            return
    if not choices.changes:
        return
    await _record_browser_change(
        state=state,
        db=db,
        log_name=log_name,
        audit=audit,
        clock=clock,
        who=who,
        action="account.password_added",
        choices=choices,
        text=_text_reader([], True),
        request={},
        target=AuditTarget(kind="user", key=who.name) if who is not None else None,
    )


async def audit_device_sign_in(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    clock: Clock,
    who: Principal | None,
    handle: str,
    choices: AuditChoices | None = None,
) -> None:
    """Record that a person signed in on another device (57.11): who did it, the browser that
    waited, and nothing of the code or the token."""
    if choices is None:
        enabled, choices = await audit_switch(state, audit)
        if not enabled:
            return
    if not choices.sign_ins:
        return
    await _record_browser_change(
        state=state,
        db=db,
        log_name=log_name,
        audit=audit,
        clock=clock,
        who=who,
        action="account.signed_in_with_device",
        choices=choices,
        text=_text_reader([], True),
        request={},
        target=AuditTarget(kind="user", key=handle),
    )


def _config_entry(log_name: str, *, action: str, clock: Clock, audit: AuditSettings) -> AuditEntry:
    at = clock.now()
    retention = audit.retention
    return AuditEntry(
        log=log_name,
        at=at,
        actor="config:udl",
        via=AuditVia.SYSTEM,
        action=action,
        request={},
        target=AuditTarget(kind="audit", key="enabled"),
        outcome=AuditOutcome.OK,
        by=DecidedBy.RULE,
        keep_until=None if retention is None else at + retention,
    )


async def sync_audit_config(
    db: DBManager,
    log_name: str,
    *,
    clock: Clock,
    audit: AuditSettings,
    state: AuditState,
    key_store: SecretStore | None = None,
    keys_db: DBManager | None = None,
) -> None:
    """Apply the config file's audit switch when it differs from the stored value."""
    if audit.enabled is None:
        return
    if audit.enabled and key_store is not None:
        from udl.audit.keys import ensure_keys

        try:
            await ensure_keys(keys_db or db, key_store, clock)
        except Exception as error:  # noqa: BLE001 - a secret store failure must not stop start
            log.warning("Could not keep the audit signing key: %s", error)
    found = await db.list_records(AuditSwitch, RecordQuery(where={"key": "global"}, limit=1))
    stored = found[0].enabled if found else False
    if stored == audit.enabled:
        state.last_enabled = stored
        return
    action = "audit.turned_on" if audit.enabled else "audit.turned_off"
    entry = _config_entry(log_name, action=action, clock=clock, audit=audit)
    await set_audit_switch(db, audit.enabled)
    state.last_enabled = audit.enabled
    try:
        await _append_shielded(db, log_name, entry)
    except Exception as error:  # noqa: BLE001 - (startup goes on; turning on blocks changes)
        if audit.enabled:
            log.error(
                "Could not write the audit config entry; changes are refused until it can be "
                "written: %s",
                error,
            )
            state.blocked = str(error)
            state.pending.append(entry)
        else:
            log.warning("Could not write the audit turned-off entry: %s", error)


async def set_audit_switch(
    db: DBManager,
    enabled: bool | None = None,
    *,
    choices: AuditChoices | None = None,
) -> None:
    """Change only the given field(s) of the stored switch, in one compare-and-swap write.

    Two services changing the switch and the choices at once therefore both keep their change;
    neither writes back a stale value of the field it did not mean to change."""
    for _attempt in range(8):
        found = await db.list_records(AuditSwitch, RecordQuery(where={"key": "global"}, limit=1))
        if not found:
            new = AuditSwitch(
                id=UUID(int=0),
                key="global",
                enabled=enabled if enabled is not None else False,
                choices=choices if choices is not None else AuditChoices.standard(),
            )
            try:
                await db.upsert_record(new)
                return
            except DuplicateKey as error:
                log.debug("Could not create the audit switch yet: %s", error)
                continue
        current = found[0]
        updated = current.model_copy(
            update={
                **({"enabled": enabled} if enabled is not None else {}),
                **({"choices": choices} if choices is not None else {}),
            }
        )
        if updated == current:
            return
        if await db.swap_record(current, updated):
            return
    raise DatabaseError("The audit log's switch kept changing while it was being saved")


async def check_audit(
    state: AuditState,
    db: DBManager,
    log_name: str,
    *,
    read_only: bool,
    enabled: bool,
    label: str = "This workspace's",
    hub_key: Callable[[], Awaitable[str]] | None = None,
) -> None:
    """Refuse a change while the log cannot be written; retry the pending entry first."""
    if not enabled:
        return
    if state.blocked is None or read_only:
        return
    async with state.lock:
        if not state.pending:
            state.blocked = None
            return
        try:
            while state.pending_contents:
                content_log, content = state.pending_contents[0]
                await store_content(db, content_log, content)
                state.pending_contents.pop(0)
            while state.pending:
                key = await hub_key() if hub_key is not None else ""
                await _append_shielded(db, log_name, state.pending[0], hub_key=key)
                state.pending.pop(0)
            state.blocked = None
        except Exception as audit_error:
            raise DatabaseError(
                f"{label} audit log cannot be written, so changes are refused: {audit_error}",
                hint="Fix the audit log's database and try again.",
            ) from audit_error


async def _secret_values(secret_store: SecretStore) -> tuple[list[str], bool]:
    """The secret-store values to mask, and whether the store could be read at all. When it
    cannot (no store here, a locked keyring), the caller leaves the entry's text out."""
    cached = secret_store.audit_secret_values
    now = time.monotonic()
    if cached is not None and now - cached[0] < SECRET_VALUES_TTL_SECONDS:
        return cached[1], True
    values: list[str] = []
    try:
        for ref in await secret_store.list():
            value = await secret_store.get(ref)
            if value is not None:
                text = value.get_secret_value()
                if len(text) >= 4:
                    values.append(text)
    except Exception as store_error:  # noqa: BLE001 - the entry is written without its text
        log.warning("Could not read the secret store for audit redaction: %s", store_error)
        return [], False
    secret_store.audit_secret_values = (now, values)
    return values, True


def outcome_and_code(error: BaseException | None) -> tuple[AuditOutcome, ErrorCode | None]:
    """The outcome and error code an entry records for a call that ended with `error`."""
    if error is None:
        return AuditOutcome.OK, None
    if isinstance(error, UDLError):
        if error.code in {ErrorCode.NOT_FOUND, ErrorCode.DOES_NOT_EXIST}:
            outcome = (
                AuditOutcome.REFUSED
                if isinstance(error, DoesNotExist) and error.hidden
                else AuditOutcome.NOT_FOUND
            )
        elif error.code in {
            ErrorCode.NOT_ALLOWED,
            ErrorCode.UNAUTHORIZED,
            ErrorCode.CONFLICT,
            ErrorCode.ALREADY_EXISTS,
            ErrorCode.IN_USE,
            ErrorCode.INVALID_FILTER,
        }:
            outcome = AuditOutcome.REFUSED
        else:
            outcome = AuditOutcome.FAILED
        return outcome, error.code
    if isinstance(error, ValidationError):
        return AuditOutcome.REFUSED, ErrorCode.UDL_ERROR
    return AuditOutcome.FAILED, ErrorCode.UDL_ERROR


def _small_entry(
    *,
    state: AuditState,
    log_name: str,
    audit: AuditSettings,
    clock: Clock,
    op: Operation,
    who: Principal | None,
    error: BaseException | None,
    failure: BaseException,
    reason: str,
) -> AuditEntry:
    """The small pending entry kept when the whole entry cannot be written."""
    at = clock.now()
    outcome, code = outcome_and_code(error)
    by = decided_by(who, _audit_via(who, current_caller.get()))
    minimal = AuditEntry(
        log=log_name,
        at=at,
        actor=_principal_label(who),
        on_behalf_of=_on_behalf_of(who),
        via=_audit_via(who, current_caller.get()),
        credential=None,
        action=op.name,
        request={"left_out": f"{reason}; the request and the credential are not recorded"},
        outcome=outcome,
        error=code,
        by=by,
        keep_until=None if audit.retention is None else at + audit.retention,
    )
    state.pending.append(minimal)
    state.blocked = str(failure)
    return minimal


async def write_or_keep_small(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    enabled: bool,
    clock: Clock,
    op: Operation,
    who: Principal | None,
    request: BaseModel | Mapping[str, object] | None,
    result: BaseModel | None,
    error: BaseException | None,
    service: PermissionService | None = None,
    workspace: str | None = None,
    key_store: SecretStore | None = None,
    keys_db: DBManager | None = None,
    hub_key: str = "",
    hub_key_reader: Callable[[], Awaitable[str]] | None = None,
    secret_store: SecretStore | None = None,
    choices: AuditChoices | None = None,
    seconds: float | None = None,
) -> None:
    """Write the call's entry, or keep a small pending one if it cannot be written in time.

    An AI's read answer is withheld when its entry is lost, even if only the small entry was
    kept. Every caller that writes a call's entry goes through here, so a timeout ends the same
    way as any other write failure."""

    async def write_entry() -> None:
        try:
            await audit_call(
                state=state,
                db=db,
                log_name=log_name,
                audit=audit,
                enabled=enabled,
                clock=clock,
                op=op,
                who=who,
                request=request,
                result=result,
                error=error,
                service=service,
                workspace=workspace,
                key_store=key_store,
                keys_db=keys_db,
                hub_key=hub_key,
                hub_key_reader=hub_key_reader,
                secret_store=secret_store,
                choices=choices,
            )
        except AuditAnswerWithheld:
            raise
        except Exception as write_error:
            log.error("Could not write the audit entry for %s: %s", op.name, write_error)
            reason = (
                "the entry could not be written in time"
                if isinstance(write_error, TimeoutError)
                else "the entry could not be built"
            )
            _small_entry(
                state=state,
                log_name=log_name,
                audit=audit,
                clock=clock,
                op=op,
                who=who,
                error=error,
                failure=write_error,
                reason=reason,
            )
            by = decided_by(who, _audit_via(who, current_caller.get()))
            if by is DecidedBy.AI and op.hints.read_only:
                raise AuditAnswerWithheld(
                    f"The audit log cannot be written, so the answer is withheld: {write_error}",
                    hint="Fix the audit log's database and try again.",
                ) from write_error

    await finished(write_entry(), seconds=seconds)


async def audit_call(
    *,
    state: AuditState,
    db: DBManager,
    log_name: str,
    audit: AuditSettings,
    enabled: bool,
    clock: Clock,
    op: Operation,
    who: Principal | None,
    request: BaseModel | Mapping[str, object] | None,
    result: BaseModel | None,
    error: BaseException | None,
    service: PermissionService | None = None,
    workspace: str | None = None,
    key_store: SecretStore | None = None,
    keys_db: DBManager | None = None,
    hub_key: str = "",
    hub_key_reader: Callable[[], Awaitable[str]] | None = None,
    secret_store: SecretStore | None = None,
    choices: AuditChoices | None = None,
) -> None:
    """Write one entry for a call after it happened; keep its result if the write still fails."""
    if not enabled:
        return
    if op.name == "set_audit_enabled" and getattr(request, "enabled", None) is False:
        return
    if op.name == "set_audit_choices":
        from udl.people.operations import AuditChoicesChanged

        if isinstance(result, AuditChoicesChanged) and not result.recorded:
            return
    by = decided_by(who, _audit_via(who, current_caller.get()))
    if choices is None:
        _enabled, choices = await audit_switch(state, audit)
    always = op.name in {"set_audit_enabled", "set_audit_choices", "import_workspace"}
    if not always:
        if op.name in {"stream.opened", "stream.closed"}:
            kind = "streams"
        elif op.name == "mcp.connected":
            kind = "sign_ins"
        elif op.hints.read_only and op.hints.sensitive:
            kind = "sensitive_reads"
        elif op.hints.read_only and by is DecidedBy.AI:
            kind = "ai_reads"
        elif op.hints.read_only:
            kind = "reads"
        elif by is DecidedBy.AI:
            kind = "ai_changes"
        elif by is DecidedBy.RULE:
            kind = "automations"
        else:
            kind = "changes"
        if not getattr(choices, kind):
            return
        if error is not None and not choices.refused:
            return
    secret_values: list[str] = []
    secrets_readable = True
    if secret_store is not None and choices.needs_secrets():
        secret_values, secrets_readable = await _secret_values(secret_store)
    text = _text_reader(secret_values, secrets_readable)
    validation = error if isinstance(error, ValidationError) else None

    def record_request(limit: int | None) -> tuple[dict[str, JsonValue], list[JsonValue]]:
        """The request as the entry keeps it, or whole for the contents (`limit` None)."""
        if not secrets_readable:
            return ({"left_out": STORE_UNREADABLE_TEXT}, [])
        if validation is not None:
            names: list[str] = (
                list(request.keys())
                if isinstance(request, Mapping)
                else list(type(request).model_fields)
                if isinstance(request, BaseModel)
                else []
            )
            field_names: list[JsonValue] = [
                redact_string(str(name), max_field=limit, secrets=secret_values)
                for name in sorted(names)
            ]
            errors: list[JsonValue] = []
            for one in validation.errors():
                places: list[JsonValue] = [
                    redact_string(str(part), max_field=limit, secrets=secret_values)
                    for part in one["loc"]
                ]
                errors.append({"loc": places, "type": str(one["type"])})
            return {"fields": field_names, "errors": errors}, errors
        if isinstance(request, BaseModel):
            return redact(request, max_field=limit, secrets=secret_values), []
        if isinstance(request, Mapping):
            try:
                validated = op.request.model_validate(request)
            except ValidationError as invalid:
                invalid_names: list[JsonValue] = [
                    redact_string(str(name), max_field=limit, secrets=secret_values)
                    for name in sorted(request.keys())
                ]
                errors: list[JsonValue] = []
                for one in invalid.errors():
                    places: list[JsonValue] = [
                        redact_string(str(part), max_field=limit, secrets=secret_values)
                        for part in one["loc"]
                    ]
                    errors.append({"loc": places, "type": str(one["type"])})
                return {"fields": invalid_names, "errors": errors}, errors
            return redact(validated, max_field=limit, secrets=secret_values), []
        return {}, []

    left_out = choices.left_out_details()
    entry_action = "audit.choices_changed" if op.name == "set_audit_choices" else op.name
    via = _audit_via(who, current_caller.get())
    at = clock.now()
    try:
        recorded: JsonValue
        if op.name == "set_audit_choices":
            from udl.people.operations import AuditChoicesChanged

            if isinstance(result, AuditChoicesChanged):
                recorded = {"on": list(result.changed_on), "off": list(result.changed_off)}
            else:
                recorded = {}
        elif choices.request:
            recorded, _ = record_request(audit.max_field)
        else:
            recorded = {}
        via = _audit_via(who, current_caller.get())
        at = clock.now()
        retention = audit.retention
        outcome, code = outcome_and_code(error)
        asked_raw: JsonValue | None = None
        answered_raw: JsonValue | None = None
        if by is DecidedBy.AI and choices.ai_contents and secrets_readable:
            # (What the AI asked and was answered is kept whole: `max_field` is only for the
            # entry's own request, so a long text is not replaced by its head and a hash.)
            asked_raw, whole_errors = record_request(None)
            answered_value: JsonValue
            if (
                error is None
                and isinstance(result, AuditEntryView)
                and op.name == "get_audit_entry"
            ):
                answered_value = {"entries": [result.seq]}
            elif error is None and result is not None:
                answered_value = redact(result, max_field=None, secrets=secret_values)
            elif error is None:
                answered_value = None
            elif validation is not None:
                answered_value = {"validation": whole_errors}
            elif isinstance(error, UDLError):
                answered_value = redact_object(
                    error.to_info().model_dump(mode="json"),
                    max_field=None,
                    secrets=secret_values,
                )
            else:
                answered_value = {"error": type(error).__name__}
            answered_raw = answered_value
        if op.name == "set_audit_choices":
            target: AuditTarget | None = AuditTarget(kind="audit", key="choices")
        else:
            try:
                target = await audit_target(op, request, service=service, workspace=workspace)
            except Exception as target_error:  # noqa: BLE001 - the entry is written without a target
                log.warning("Could not read the audit target for %s: %s", op.name, target_error)
                target = None
        correlation: str | None = None
        if choices.links and secrets_readable:
            try:
                correlation = text(await _correlation(db, who))
            except Exception as correlation_error:  # noqa: BLE001 - the entry is written without it
                log.warning(
                    "Could not read the audit correlation for %s: %s", op.name, correlation_error
                )
                correlation = None
        entry = AuditEntry(
            log=log_name,
            at=at,
            actor=_principal_label(who),
            on_behalf_of=_on_behalf_of(who),
            via=via,
            credential=(
                text(who.credential)
                if who is not None and who.credential and choices.credential
                else None
            ),
            action=entry_action,
            request=recorded,
            target=target,
            outcome=outcome,
            error=code,
            by=by,
            origin=_origin(who, text, choices=choices),
            left_out=left_out,
            correlation=correlation,
            keep_until=None if retention is None else at + retention,
        )
    except Exception as build_error:
        log.error("Could not build the audit entry for %s: %s", op.name, build_error)
        _small_entry(
            state=state,
            log_name=log_name,
            audit=audit,
            clock=clock,
            op=op,
            who=who,
            error=error,
            failure=build_error,
            reason="the entry could not be built",
        )
        if by is DecidedBy.AI and op.hints.read_only:
            raise AuditAnswerWithheld(
                f"The audit log cannot be written, so the answer is withheld: {build_error}",
                hint="Fix the audit log's database and try again.",
            ) from build_error
        return
    for attempt in range(2):
        try:
            if asked_raw is not None:
                entry = entry.model_copy(update={"asked": content_digest(asked_raw)})
            if answered_raw is not None:
                entry = entry.model_copy(update={"answered": content_digest(answered_raw)})
            if asked_raw is not None:
                await store_content(db, log_name, asked_raw)
            if answered_raw is not None:
                await store_content(db, log_name, answered_raw)
            key = await hub_key_reader() if hub_key_reader is not None else hub_key
            await _append_shielded(db, log_name, entry, hub_key=key)
            if key_store is not None and await _checkpoint_due(db, log_name, clock):
                await checkpoint(db, log_name, key_store, clock, state=state, keys_db=keys_db)
            if not state.pending:
                state.blocked = None
            return
        except Exception as audit_error:
            if isinstance(audit_error, TimeoutError):
                raise
            if (
                attempt == 0
                and entry.request
                and not isinstance(audit_error, (DatabaseError, OSError))
            ):
                entry = entry.model_copy(
                    update={"request": {"left_out": "the request could not be recorded"}}
                )
                continue
            if attempt == 0:
                continue
            log.error(
                "Could not write the audit entry for %s by %s at %s (%s): %s",
                op.name,
                entry.actor,
                entry.at.isoformat(),
                entry.outcome.value,
                audit_error,
            )
            state.blocked = str(audit_error)
            if by is DecidedBy.AI and op.hints.read_only:
                raise AuditAnswerWithheld(
                    f"The audit log cannot be written, so the answer is withheld: {audit_error}",
                    hint="Fix the audit log's database and try again.",
                ) from audit_error
            if asked_raw is not None:
                state.pending_contents.append((log_name, asked_raw))
            if answered_raw is not None:
                state.pending_contents.append((log_name, answered_raw))
            state.pending.append(entry)

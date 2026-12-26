"""
-----------
- changes.py -
-----------

What a page follows: when a record is saved or deleted, DBManager announces a small
`udl.changed` notice of the record's kind and the resource it belongs to — never its content.
The kinds no page draws are named here, with the reason, and send nothing.
"""

# System Imports
import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from uuid import UUID

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.db.records import Record

if TYPE_CHECKING:
    from udl.db.manager import DBManager

__all__ = [
    "COALESCE_SECONDS",
    "DRAWN",
    "UNDRAWN",
    "ChangeFeed",
    "ChangeKind",
    "ChangeNotice",
    "change_resource",
    "drawn_kinds_for",
    "permission_for",
]

COALESCE_SECONDS: Final = 0.15
"""Notices of the same kind and resource within this many seconds become one."""


class ChangeNotice(BaseModel):
    """One thing changed, with no content: what a page needs to read again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workspace: str
    kind: str
    resource: str


type ResourceOf = Callable[[DBManager, Record], Awaitable[str | None]]


@dataclass(frozen=True)
class ChangeKind:
    """One record kind a page draws: its plugin, the permission to hear of it, and its resource."""

    plugin: str
    permission: str
    resource: ResourceOf


def _workspace(_db: DBManager, _record: Record) -> Awaitable[str | None]:
    return _ready("workspace")


async def _ready(value: str | None) -> str | None:
    return value


def _project(record: Record) -> str:
    name = getattr(record, "name", None)
    if isinstance(name, str) and name:
        return f"project:{name}"
    project = getattr(record, "project", "")
    return f"project:{project}"


async def _project_of(_db: DBManager, record: Record) -> str:
    return _project(record)


async def _feature(record: Record) -> str:
    return f"feature:{getattr(record, 'project', '')}/{getattr(record, 'key', '')}"


async def _feature_of(_db: DBManager, record: Record) -> str:
    return await _feature(record)


async def _task_feature(_db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    feature = str(getattr(record, "feature", ""))
    if feature:
        return f"feature:{project}/{feature}"
    return f"project:{project}"


async def _account(_db: DBManager, record: Record) -> str:
    return f"account:{getattr(record, 'integration', '')}:{getattr(record, 'name', '')}"


async def _host(_db: DBManager, record: Record) -> str:
    return f"host:{getattr(record, 'name', '')}"


async def _ai_provider(_db: DBManager, record: Record) -> str:
    return f"ai:{getattr(record, 'name', '')}"


async def _agent(_db: DBManager, record: Record) -> str:
    return f"agent:{getattr(record, 'name', '')}"


async def _project_named(_db: DBManager, record: Record) -> str:
    return f"project:{getattr(record, 'project', '')}"


async def _task_lookup(db: DBManager, project: str, key: str) -> str:
    """The feature a task `key` of `project` belongs to, else the project."""
    from udl.db.records import RecordQuery
    from udl.plugins.apps.orch.records import Task

    if key:
        found = await db.list_records(
            Task, RecordQuery(where={"project": project, "key": key}, limit=1)
        )
        if found and found[0].feature:
            return f"feature:{project}/{found[0].feature}"
    return f"project:{project}"


async def _task_by_id(db: DBManager, task_id: object) -> str | None:
    from udl.plugins.apps.orch.records import Task

    if isinstance(task_id, UUID):
        found = await db.get_record(Task, task_id)
        if found is not None:
            return await _task_feature(db, found)
    return None


async def _link(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    owner_kind = str(getattr(record, "owner_kind", ""))
    owner = str(getattr(record, "owner", ""))
    if owner_kind == "feature" and owner:
        return f"feature:{project}/{owner}"
    if owner_kind == "task" and owner:
        return await _task_lookup(db, project, owner)
    return f"project:{project}"


async def _action(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    return f"project:{project}"


async def _question(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    return f"project:{project}"


async def _message(db: DBManager, record: Record) -> str | None:
    from udl.plugins.apps.orch.records import Question

    question_id = getattr(record, "question", None)
    if not isinstance(question_id, UUID):
        return None
    found = await db.get_record(Question, question_id)
    if found is None:
        return None
    return await _question(db, found)


async def _note(db: DBManager, record: Record) -> str | None:
    from udl.plugins.apps.orch.records import Feature, HumanAction, Question

    owner_kind = str(getattr(record, "owner_kind", ""))
    owner_id = getattr(record, "owner", None)
    if not isinstance(owner_id, UUID):
        return None
    if owner_kind == "task":
        return await _task_by_id(db, owner_id)
    if owner_kind == "feature":
        found = await db.get_record(Feature, owner_id)
        if found is not None:
            return await _feature(found)
        return None
    if owner_kind == "question":
        found = await db.get_record(Question, owner_id)
        return None if found is None else await _question(db, found)
    if owner_kind == "action":
        found = await db.get_record(HumanAction, owner_id)
        return None if found is None else await _action(db, found)
    return None


async def _state_change(db: DBManager, record: Record) -> str | None:
    return await _task_by_id(db, getattr(record, "task", None))


async def _wait(db: DBManager, record: Record) -> str | None:
    return await _task_by_id(db, getattr(record, "task", None))


async def _review(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    return f"project:{project}"


async def _gate_job(db: DBManager, record: Record) -> str:
    return await _review(db, record)


async def _session(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    task = getattr(record, "task", None)
    if project and isinstance(task, str) and task:
        return await _task_lookup(db, project, task)
    if project:
        return f"project:{project}"
    return f"agent:{getattr(record, 'agent', '')}"


async def _host_issue(db: DBManager, record: Record) -> str:
    project = str(getattr(record, "project", ""))
    if project:
        return f"project:{project}"
    return f"host:{getattr(record, 'host', '')}"


async def _model_outage(db: DBManager, record: Record) -> str:
    return f"agent:{getattr(record, 'agent', '')}"


async def _usage_alert(db: DBManager, record: Record) -> str:
    return f"agent:{getattr(record, 'agent', '')}"


DRAWN: Final[dict[str, ChangeKind]] = {
    "account": ChangeKind("udl", "accounts.read", _account),
    "host": ChangeKind("udl", "hosts.read", _host),
    "ai_provider": ChangeKind("udl", "ai.read", _ai_provider),
    "action": ChangeKind("udl", "automations.read", _workspace),
    "subscription": ChangeKind("udl", "automations.read", _workspace),
    "schedule": ChangeKind("udl", "automations.read", _workspace),
    "plugin_settings": ChangeKind("udl", "settings.read", _workspace),
    "fetch_batch": ChangeKind("udl", "downloads.read", _workspace),
    "fetch_item": ChangeKind("udl", "downloads.read", _workspace),
    "fetch_site": ChangeKind("udl", "downloads.read", _workspace),
    "orch_project": ChangeKind("orch", "orch.read", _project_of),
    "orch_project_member": ChangeKind("orch", "orch.read", _project_named),
    "orch_repo": ChangeKind("orch", "orch.read", _project_named),
    "orch_feature": ChangeKind("orch", "orch.read", _feature_of),
    "orch_task": ChangeKind("orch", "orch.read", _task_feature),
    "orch_link": ChangeKind("orch", "orch.read", _link),
    "orch_action": ChangeKind("orch", "orch.read", _action),
    "orch_question": ChangeKind("orch", "orch.read", _question),
    "orch_message": ChangeKind("orch", "orch.read", _message),
    "orch_note": ChangeKind("orch", "orch.read", _note),
    "orch_state_change": ChangeKind("orch", "orch.read", _state_change),
    "orch_wait": ChangeKind("orch", "orch.read", _wait),
    "orch_review": ChangeKind("orch", "orch.read", _review),
    "orch_gate_job": ChangeKind("orch", "orch.read", _gate_job),
    "orch_agent": ChangeKind("orch", "orch.read", _agent),
    "orch_agent_session": ChangeKind("orch", "orch.read", _session),
    "orch_host_issue": ChangeKind("orch", "orch.read", _host_issue),
    "orch_model_outage": ChangeKind("orch", "orch.read", _model_outage),
    "orch_usage_alert": ChangeKind("orch", "orch.read", _usage_alert),
}
"""The record kinds a page draws, and what a notice about one says."""


UNDRAWN: Final[dict[str, str]] = {
    "access_notice": "a person's own access notices; no page follows them live",
    "access_rule": "hub access rules; the access stream closes open pages that lose access",
    "access_token": "a secret token record; never announced",
    "audit_accepted_key": "hub audit keys; no page follows them live",
    "audit_checkpoint": "hub audit internals; no page follows them live",
    "audit_content": "hub audit content; no page follows it live",
    "audit_entry": "the audit log is append-only and has its own page reads",
    "audit_genesis": "hub audit internals; no page follows them live",
    "audit_log_keys": "hub audit keys; no page follows them live",
    "audit_signing_keys": "hub audit keys; no page follows them live",
    "audit_switch": "hub audit settings; no page follows them live",
    "custom_role": "hub people records; the people pages read them when opened",
    "event": "the event stream already sends every event",
    "group": "hub people records; the people pages read them when opened",
    "group_member": "hub people records; the people pages read them when opened",
    "invite": "hub people records; the people pages read them when opened",
    "lease": "a runtime's own lease; no page draws it",
    "membership": "hub people records; the access stream closes open pages that lose access",
    "oauth_client": "hub OAuth programs; no page follows them live",
    "oauth_grant": "a person's OAuth grants; no page follows them live",
    "orch_agent_token": "an agent's secret token; never announced",
    "orch_chat": "a person's own chat; its transcript is on the chat's own event stream",
    "orch_chat_permission": "a chat's permission prompt; it is on the chat's own event stream",
    "orch_chat_token": "a chat's secret token; never announced",
    "orch_counter": "an internal project counter; no page draws it",
    "orch_found_test": "a running test's scratch record; no page draws it",
    "orch_mention_run": "an internal mention run; its task and note changes are announced",
    "orch_mention_token": "a mention's secret token; never announced",
    "orch_name_rewrite": "an internal name rewrite; no page draws it",
    "orch_session_event": "a transcript line; it is on the session's own event stream",
    "passkey_credential": "a person's sign-in credential; never announced",
    "password_credential": "a person's sign-in credential; never announced",
    "person_preference": "a person's browser preference; no other page draws it",
    "person_session": "a person's sign-in session; never announced",
    "plugin_state": "a watcher's internal state; no page draws it",
    "remote_hub": "a remote hub link; no page follows it live",
    "role_binding": "hub people records; the access stream closes open pages that lose access",
    "run": "the run stream already sends every run change",
    "sign_in_reset": "a sign-in reset secret; never announced",
    "totp_credential": "a person's sign-in credential; never announced",
    "ui_preference": "a browser preference; no other page draws it",
    "user": "hub people records; the people pages read them when opened",
    "web_pairing": "a web pairing secret; never announced",
    "web_session": "a web session secret; never announced",
    "workspace": "a hub workspace record; no workspace page follows it live",
}
"""The kinds no page draws, each with why: they send no notice."""


async def change_resource(db: DBManager, record: Record) -> str | None:
    """The resource a change to `record` belongs to, or None when no page draws its kind."""
    kind = DRAWN.get(record.kind)
    if kind is None:
        return None
    return await kind.resource(db, record)


def permission_for(kind: str) -> str | None:
    """The permission needed to hear of a change to `kind` (None: no page draws it)."""
    found = DRAWN.get(kind)
    return None if found is None else found.permission


def drawn_kinds_for(plugin: str) -> list[str]:
    """The record kinds a generated page for `plugin` follows, sorted."""
    return sorted(kind for kind, found in DRAWN.items() if found.plugin == plugin)


class ChangeFeed:
    """A manager's change notices: coalesced for 150 ms, delivered to live listeners only."""

    def __init__(self, coalesce: float = COALESCE_SECONDS) -> None:
        self._coalesce = coalesce
        self._pending: dict[tuple[str, str, str], float] = {}
        self._timers: dict[tuple[str, str, str], asyncio.TimerHandle] = {}
        self._queues: set[asyncio.Queue[tuple[float, ChangeNotice] | None]] = set()
        self._closed = False

    def publish(self, notice: ChangeNotice, *, at: float | None = None) -> None:
        """Announce `notice`, unless the same kind and resource is already waiting."""
        if self._closed:
            return
        key = (notice.workspace, notice.kind, notice.resource)
        if key in self._pending:
            return
        loop = asyncio.get_running_loop()
        self._pending[key] = loop.time() if at is None else at
        self._timers[key] = loop.call_later(self._coalesce, self._flush, key)

    def _flush(self, key: tuple[str, str, str]) -> None:
        at = self._pending.pop(key, None)
        self._timers.pop(key, None)
        if at is None:
            return
        notice = ChangeNotice(workspace=key[0], kind=key[1], resource=key[2])
        for queue in list(self._queues):
            queue.put_nowait((at, notice))

    async def notices(self) -> AsyncGenerator[ChangeNotice]:
        """Every notice published after this listener started."""
        started = asyncio.get_running_loop().time()
        queue: asyncio.Queue[tuple[float, ChangeNotice] | None] = asyncio.Queue()
        self._queues.add(queue)
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                at, notice = item
                if at >= started:
                    yield notice
        finally:
            self._queues.discard(queue)

    @property
    def is_closed(self) -> bool:
        """Whether this feed was closed."""
        return self._closed

    def close(self) -> None:
        """Stop timers and wake every listener (the manager is closing)."""
        self._closed = True
        for handle in self._timers.values():
            handle.cancel()
        self._timers.clear()
        self._pending.clear()
        for queue in list(self._queues):
            queue.put_nowait(None)

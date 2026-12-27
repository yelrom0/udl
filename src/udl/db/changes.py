"""
-----------
- changes.py -
-----------

What a page follows: when a record is saved or deleted, DBManager announces a small
`udl.changed` notice of the record's kind and the resource it belongs to — never its content.
The kinds no page draws are named here, with the reason, and send nothing. Plugins declare
their own kinds in `change_kinds()` beside `event_types()`.
"""

# System Imports
import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final
from uuid import UUID
from weakref import WeakKeyDictionary

# Package Imports
from pydantic import BaseModel, ConfigDict

# Local Imports
from udl.db.records import Record

if TYPE_CHECKING:
    from udl.db.manager import DBManager
    from udl.plugins.registry import PluginRegistry

log = logging.getLogger(__name__)

__all__ = [
    "ANNOUNCED",
    "COALESCE_SECONDS",
    "DRAWN",
    "HUB_WORKSPACE",
    "UNDRAWN",
    "ChangeFeed",
    "ChangeKind",
    "ChangeNotice",
    "Listening",
    "change_resource",
    "drawn_kinds",
    "drawn_kinds_for",
    "permission_for",
]

COALESCE_SECONDS: Final = 0.15
"""Notices of the same kind and resource within this many seconds become one."""

LISTENER_LIMIT: Final = 1024
"""How many notices one live listener may have waiting before it is told to read again."""

HUB_WORKSPACE: Final = "hub:"
"""The notice workspace for the hub's own records: not a workspace name (those are lowercase
letters, digits and hyphens), so a workspace called `hub` keeps its own notices."""


class ChangeNotice(BaseModel):
    """One thing changed, with no content: what a page needs to read again."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workspace: str
    kind: str
    resource: str


class Listening[T]:
    """A live listener: registered when it is made, and forgotten when it ends or is closed.

    Closing works whether or not it was ever read, and twice does no harm. `aclosing(…)` and
    `await listener.aclose()` both use it."""

    def __init__(self, source: AsyncGenerator[T], forget: Callable[[], None]) -> None:
        self._source = source
        self._forget = forget
        self._closed = False

    def __aiter__(self) -> Listening[T]:
        return self

    async def __anext__(self) -> T:
        try:
            return await anext(self._source)
        except StopAsyncIteration:
            self._finish()
            raise
        except asyncio.CancelledError:
            self._finish()
            raise

    def _finish(self) -> None:
        if not self._closed:
            self._closed = True
            self._forget()

    async def aclose(self) -> None:
        if self._closed:
            return
        try:
            await self._source.aclose()
        finally:
            self._finish()


type ResourceOf = Callable[[DBManager, Record], Awaitable[str | None]]


@dataclass(frozen=True)
class ChangeKind:
    """One record kind a page draws: its kind, the permission to hear of it, and its resource.

    `plugin` is the plugin whose generated pages follow it (udl's own for core records).
    `own` marks a person's own record: only they (and a hub admin) hear of it.
    `workspace_only` marks a kind whose resource is always `workspace` (no record read needed
    to work it out)."""

    kind: str
    permission: str
    resource: ResourceOf
    plugin: str = "udl"
    own: bool = False
    workspace_only: bool = False


def _workspace(_db: DBManager, _record: Record) -> Awaitable[str | None]:
    return _ready("workspace")


async def _ready(value: str | None) -> str | None:
    return value


def _hub(_db: DBManager, _record: Record) -> Awaitable[str | None]:
    return _ready("hub")


def _hub_workspace(_db: DBManager, _record: Record) -> Awaitable[str | None]:
    return _ready("workspace")


def _own_resource(record: Record) -> str:
    user_id = getattr(record, "user_id", None)
    if isinstance(user_id, UUID):
        return f"user:{user_id}"
    user = getattr(record, "user", None)
    if isinstance(user, str) and user:
        return f"user:{user}"
    return "user:unknown"


def _own(_db: DBManager, record: Record) -> Awaitable[str | None]:
    return _ready(_own_resource(record))


async def _account(_db: DBManager, record: Record) -> str:
    return f"account:{getattr(record, 'integration', '')}:{getattr(record, 'name', '')}"


async def _host(_db: DBManager, record: Record) -> str:
    return f"host:{getattr(record, 'name', '')}"


async def _ai_provider(_db: DBManager, record: Record) -> str:
    return f"ai:{getattr(record, 'name', '')}"


DRAWN: Final[dict[str, ChangeKind]] = {
    "account": ChangeKind("account", "accounts.read", _account),
    "host": ChangeKind("host", "hosts.read", _host),
    "ai_provider": ChangeKind("ai_provider", "ai.read", _ai_provider),
    "action": ChangeKind("action", "automations.read", _workspace, workspace_only=True),
    "subscription": ChangeKind("subscription", "automations.read", _workspace, workspace_only=True),
    "schedule": ChangeKind("schedule", "automations.read", _workspace, workspace_only=True),
    "plugin_settings": ChangeKind(
        "plugin_settings", "settings.read", _workspace, workspace_only=True
    ),
    "fetch_batch": ChangeKind("fetch_batch", "downloads.read", _workspace, workspace_only=True),
    "fetch_item": ChangeKind("fetch_item", "downloads.read", _workspace, workspace_only=True),
    "fetch_site": ChangeKind("fetch_site", "downloads.read", _workspace, workspace_only=True),
    "user": ChangeKind("user", "hub.admin", _hub),
    "workspace": ChangeKind("workspace", "hub.admin", _hub),
    "oauth_client": ChangeKind("oauth_client", "hub.admin", _hub),
    "membership": ChangeKind("membership", "people.read", _hub_workspace),
    "invite": ChangeKind("invite", "people.read", _hub_workspace),
    "group": ChangeKind("group", "people.read", _hub_workspace),
    "group_member": ChangeKind("group_member", "people.read", _hub_workspace),
    "custom_role": ChangeKind("custom_role", "people.read", _hub_workspace),
    "role_binding": ChangeKind("role_binding", "people.read", _hub_workspace),
    "access_rule": ChangeKind("access_rule", "people.read", _hub_workspace),
    "person_session": ChangeKind("person_session", "people.read", _own, own=True),
    "passkey_credential": ChangeKind("passkey_credential", "people.read", _own, own=True),
    "oauth_grant": ChangeKind("oauth_grant", "people.read", _own, own=True),
    "person_preference": ChangeKind("person_preference", "people.read", _own, own=True),
    "access_token": ChangeKind("access_token", "people.read", _own, own=True),
}
"""The record kinds udl's own pages draw, and what a notice about one says."""


ANNOUNCED: Final[dict[str, ChangeKind]] = {
    "site": ChangeKind("site", "downloads.read", _workspace, workspace_only=True),
    "strategy": ChangeKind("strategy", "downloads.read", _workspace, workspace_only=True),
    "download": ChangeKind("download", "downloads.read", _workspace, workspace_only=True),
}
"""Things DBManager announces in its own methods: sites, strategies and downloads (not records)."""


UNDRAWN: Final[dict[str, str]] = {
    "access_notice": "a person's own access notices; no page follows them live",
    "audit_accepted_key": "hub audit keys; no page follows them live",
    "audit_checkpoint": "hub audit internals; no page follows them live",
    "audit_content": "hub audit content; no page follows it live",
    "audit_entry": "the audit log is append-only and has its own page reads",
    "audit_genesis": "hub audit internals; no page follows them live",
    "audit_log_keys": "hub audit keys; no page follows them live",
    "audit_signing_keys": "hub audit keys; no page follows them live",
    "audit_switch": "hub audit settings; no page follows them live",
    "event": "the event stream already sends every event",
    "lease": "a runtime's own lease; no page draws it",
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
    "password_credential": "a person's sign-in credential; never announced",
    "plugin_state": "a watcher's internal state; no page draws it",
    "remote_hub": "a remote hub link; no page follows it live",
    "run": "the run stream already sends every run change",
    "sign_in_reset": "a sign-in reset secret; never announced",
    "totp_credential": "a person's sign-in credential; never announced",
    "ui_preference": "a browser preference; no other page draws it",
    "web_pairing": "a web pairing secret; never announced",
    "web_session": "a web session secret; never announced",
}
"""The kinds no page draws, each with why: they send no notice."""


def _declared(registry: PluginRegistry | None) -> dict[str, ChangeKind]:
    """Every kind declared by a registered plugin (its `change_kinds()`)."""
    found: dict[str, ChangeKind] = {}
    if registry is None:
        return found
    for info, cls in registry.entries():
        method: Any = getattr(cls, "change_kinds", None)
        if method is None:
            continue
        declared: Sequence[ChangeKind] = method()
        for value in declared:
            plugin = value.plugin if value.plugin != "udl" else info.name
            found[value.kind] = ChangeKind(
                value.kind,
                value.permission,
                value.resource,
                plugin=plugin,
                own=value.own,
                workspace_only=value.workspace_only,
            )
    return found


_DRAWN_CACHE: WeakKeyDictionary[PluginRegistry, tuple[int, dict[str, ChangeKind]]] = (
    WeakKeyDictionary()
)


def drawn_kinds(registry: PluginRegistry | None = None) -> dict[str, ChangeKind]:
    """Every record kind a page draws: udl's own and every registered plugin's."""
    if registry is None:
        return dict(DRAWN)
    version = getattr(registry, "version", 0)
    cached = _DRAWN_CACHE.get(registry)
    if cached is not None and cached[0] == version:
        return dict(cached[1])
    found = {**DRAWN, **_declared(registry)}
    _DRAWN_CACHE[registry] = (version, found)
    return dict(found)


async def change_resource(db: DBManager, record: Record) -> str | None:
    """The resource a change to `record` belongs to, or None when no page draws its kind."""
    kind = db.change_kind(record.kind)
    if kind is None:
        return None
    return await kind.resource(db, record)


def permission_for(kind: str, registry: PluginRegistry | None = None) -> str | None:
    """The permission needed to hear of a change to `kind` (None: no page draws it)."""
    found = drawn_kinds(registry).get(kind) or ANNOUNCED.get(kind)
    return None if found is None else found.permission


def drawn_kinds_for(plugin: str, registry: PluginRegistry | None = None) -> list[str]:
    """The record kinds a generated page for `plugin` follows, sorted."""
    return sorted(kind for kind, found in drawn_kinds(registry).items() if found.plugin == plugin)


@dataclass(eq=False)
class _Listener:
    """One live reader's bounded queue and the notices already waiting in it."""

    queue: asyncio.Queue[ChangeNotice | None]
    waiting: dict[ChangeNotice, float]
    started: float
    lagged: bool = False


@dataclass
class _Pending:
    """One committed write waiting for its resource to be worked out (no DB read on save)."""

    workspace: str
    kind: str
    record: Record | None
    db: DBManager | None
    resource: str | None
    at: float


class ChangeFeed:
    """A manager's change notices: remembered on save, resolved and coalesced 150 ms later,
    delivered to live listeners only."""

    def __init__(self, coalesce: float = COALESCE_SECONDS) -> None:
        self._coalesce = coalesce
        self._pending: dict[tuple[str, str, object], _Pending] = {}
        self._timer: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._queues: set[_Listener] = set()
        self._closed = False

    def remember(
        self, workspace: str, record: Record, db: DBManager, *, at: float | None = None
    ) -> None:
        """Remember a saved record's kind; its resource is worked out after the delay."""
        if self._closed:
            return
        key = (workspace, record.kind, record.id)
        moment = asyncio.get_running_loop().time() if at is None else at
        existing = self._pending.get(key)
        if existing is not None:
            existing.record = record
            existing.db = db
            existing.at = moment
            return
        self._pending[key] = _Pending(workspace, record.kind, record, db, None, moment)
        self._schedule()

    def remember_deleted(
        self, workspace: str, record: Record, db: DBManager, *, at: float | None = None
    ) -> None:
        """Remember a deleted record (the copy read before the delete) like a saved one."""
        self.remember(workspace, record, db, at=at)

    def remember_workspace(self, workspace: str, kind: str, *, at: float | None = None) -> None:
        """Remember a change whose resource is always `workspace` (no record to read)."""
        if self._closed:
            return
        key = (workspace, kind, "workspace")
        moment = asyncio.get_running_loop().time() if at is None else at
        existing = self._pending.get(key)
        if existing is not None:
            existing.at = moment
            return
        self._pending[key] = _Pending(workspace, kind, None, None, "workspace", moment)
        self._schedule()

    def publish(self, notice: ChangeNotice, *, at: float | None = None) -> None:
        """Announce a known notice, unless the same kind and resource is already waiting."""
        if self._closed:
            return
        key = (notice.workspace, notice.kind, notice.resource)
        moment = asyncio.get_running_loop().time() if at is None else at
        existing = self._pending.get(key)
        if existing is not None:
            existing.at = moment
            return
        self._pending[key] = _Pending(
            notice.workspace, notice.kind, None, None, notice.resource, moment
        )
        self._schedule()

    def _schedule(self) -> None:
        if self._timer is None:
            self._timer = asyncio.get_running_loop().call_later(self._coalesce, self._flush)

    def _flush(self) -> None:
        self._timer = None
        if not self._pending or self._closed:
            return
        batch = list(self._pending.values())
        self._pending.clear()
        task = asyncio.create_task(self._deliver_batch(batch))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _resolve(self, item: _Pending) -> ChangeNotice | None:
        if item.resource is not None:
            return ChangeNotice(workspace=item.workspace, kind=item.kind, resource=item.resource)
        if item.record is None or item.db is None:
            return None
        try:
            resource = await change_resource(item.db, item.record)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.warning("Could not work out the resource of a %s change", item.kind, exc_info=True)
            return None
        if resource is None:
            return None
        return ChangeNotice(workspace=item.workspace, kind=item.kind, resource=resource)

    async def _deliver_batch(self, batch: list[_Pending]) -> None:
        resolved = await asyncio.gather(*(self._resolve(item) for item in batch))
        seen: dict[tuple[str, str, str], float] = {}
        for item, notice in zip(batch, resolved, strict=True):
            if notice is None:
                continue
            key = (notice.workspace, notice.kind, notice.resource)
            if key not in seen or item.at > seen[key]:
                seen[key] = item.at
        for (workspace, kind, resource), at in seen.items():
            self._enqueue(at, ChangeNotice(workspace=workspace, kind=kind, resource=resource))

    def _enqueue(self, at: float, notice: ChangeNotice) -> None:
        for listener in list(self._queues):
            if at < listener.started:
                continue
            if notice in listener.waiting:
                listener.waiting[notice] = max(listener.waiting[notice], at)
                continue
            if listener.queue.full():
                listener.lagged = True
                continue
            listener.waiting[notice] = at
            listener.queue.put_nowait(notice)

    def notices(self) -> Listening[ChangeNotice]:
        """Every notice published after this listener started: the listener is registered at
        the call, so nothing published after it returns is missed before the first read."""
        started = asyncio.get_running_loop().time()
        listener = _Listener(
            asyncio.Queue(maxsize=LISTENER_LIMIT),
            {},
            started,
        )
        self._queues.add(listener)

        def forget() -> None:
            self._queues.discard(listener)

        async def found() -> AsyncGenerator[ChangeNotice]:
            try:
                while True:
                    if listener.queue.empty() and listener.lagged:
                        listener.lagged = False
                        yield ChangeNotice(workspace="*", kind="*", resource="*")
                        continue
                    item = await listener.queue.get()
                    if item is None:
                        break
                    at = listener.waiting.pop(item, None)
                    if at is not None and at >= started:
                        yield item
            finally:
                forget()

        return Listening(found(), forget)

    @property
    def listener_count(self) -> int:
        """How many `notices()` listeners are open now."""
        return len(self._queues)

    @property
    def is_closed(self) -> bool:
        """Whether this feed was closed."""
        return self._closed

    def close(self) -> None:
        """Stop timers and tasks and wake every listener (the manager is closing)."""
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        self._pending.clear()
        for listener in list(self._queues):
            listener.waiting.clear()
            if listener.queue.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    listener.queue.get_nowait()
            listener.queue.put_nowait(None)

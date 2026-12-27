"""
--------------
- manager.py -
--------------

DBManager: the configured database connections ([db] in the config), used as one database
"""

# System Imports
import contextlib
import copy
import logging
from collections.abc import Awaitable, Callable, Collection, Hashable, Iterable, Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import chain
from types import TracebackType
from typing import NoReturn, Self
from uuid import UUID

from udl.clock import Clock, SystemClock

# Local Imports
from udl.config import DBConnectionConfig, DBSettings, ReadPolicy, WritePolicy
from udl.db.changes import ANNOUNCED, HUB_WORKSPACE, ChangeFeed, ChangeKind, drawn_kinds
from udl.db.models import (
    DownloadQuery,
    DownloadRecord,
    Outcome,
    Site,
    SiteQuery,
    Strategy,
    download_order,
    strategy_order,
)
from udl.db.records import Lease, Record, RecordQuery, RecordScope, newest_first
from udl.errors import Conflict, DatabaseError, DoesNotExist, DuplicateKey, NotAllowed
from udl.plugins.databases.base import DatabasePlugin
from udl.plugins.registry import DATABASES, PluginRegistry

log = logging.getLogger(__name__)


class DBRole(StrEnum):
    """What a manager's databases are: a standalone node's (every kind), the hub's (hub-level
    records only) or a workspace's (everything but hub-level records)."""

    STANDALONE = "standalone"
    HUB = "hub"
    WORKSPACE = "workspace"


def _first_of_each[T](items: Iterable[T], key: Callable[[T], Hashable]) -> list[T]:
    """`items` without repeats (by `key`), keeping the first of each."""
    found: dict[Hashable, T] = {}
    for item in items:
        found.setdefault(key(item), item)
    return list(found.values())


class DBManager:
    """Several named database connections, used as one.

    Connections are consulted in priority order (lower first). The primary connection is the one
    marked `primary`, else the highest-priority writable one.

    Reads:
    - get_site: the highest-priority connection that has the site.
    - strategies_for, by read policy. `first`: the highest-priority connection that has any for
      the site. `merge`: every connection's, keeping the highest-priority copy of each
      (site, url_pattern, tool), a tag chain's apart from a plain strategy's.
    - list_sites / list_downloads: every connection's, keeping the highest-priority copy of each.

    Records (udl.db.records) of `config` kinds are read like downloads (get_record from the
    highest-priority connection that has it, list_records from every connection, keeping the
    highest-priority copy of each) and written like everything else. Those of `runtime` kinds
    (leases among them) are read from and written to the primary connection only: one runtime
    owns them. Records are stamped with the time from the manager's clock.

    Writes go to the write policy's connections, never to a read-only one; the primary (or the
    highest-priority one, when the primary is not written) leads and its answer is returned.

    A connection that fails (to connect, or later) is skipped with a warning, unless it is the
    primary or, for a write, the leading connection: then the operation raises DatabaseError,
    and a failed write is not attempted anywhere else.
    """

    def __init__(
        self,
        settings: DBSettings,
        registry: PluginRegistry,
        *,
        clock: Clock | None = None,
        role: DBRole = DBRole.STANDALONE,
    ) -> None:
        self._clock: Clock = clock or SystemClock()
        self._role = role
        self._registry = registry
        self._read_policy = settings.read_policy
        self._connections = sorted(settings.connections, key=lambda c: c.priority)
        self._databases = {c.name: registry.get(DATABASES, c.plugin)(c) for c in self._connections}
        names = [c.name for c in self._connections]
        writable = [c.name for c in self._connections if not c.read_only]
        marked = [c.name for c in self._connections if c.primary]
        self._primary = (marked or writable or names)[0]

        if settings.write_policy == WritePolicy.ALL:
            writers = writable
        elif settings.write_policy == WritePolicy.PRIMARY:
            writers = [self._primary] if self._primary in writable else []
        else:
            writers = list(settings.write_policy)
        # The primary first, then in priority order.
        self._writers = sorted(writers, key=lambda name: (name != self._primary, names.index(name)))
        self._live: set[str] = set()
        self.workspace: str = HUB_WORKSPACE if role is DBRole.HUB else "default"
        """The workspace whose pages hear of this manager's changes."""
        self.changes = ChangeFeed()
        """The change notices of this manager's writes, for live pages."""
        self._owns_changes = True

    @property
    def connections(self) -> list[DBConnectionConfig]:
        """The configured connections, in priority order."""
        return list(self._connections)

    @property
    def primary(self) -> str:
        """The primary connection's name."""
        return self._primary

    def is_connected(self, name: str) -> bool:
        """Whether the connection called `name` is connected (and has not failed to)."""
        return name in self._live

    def only(self, names: Collection[str]) -> Self:
        """A view that reads from, and writes to, only the connections called `names`: writes
        go to the writable ones among them, whatever the write policy. Its primary is this
        manager's if named, else the highest-priority writable one. It shares this manager's
        databases, so connect and close this manager, not the view. Raises DoesNotExist when a
        name is not a connection's."""
        unknown = sorted(set(names) - set(self._databases))
        if unknown or not names:
            what = f"named {', '.join(unknown)}" if unknown else "was named"
            known = ", ".join(c.name for c in self._connections)
            raise DoesNotExist(
                f"No database connection {what}", hint=f"The connections are: {known}."
            )
        view = copy.copy(self)
        view._connections = [c for c in self._connections if c.name in names]
        listed = [c.name for c in view._connections]
        writable = [c.name for c in view._connections if not c.read_only]
        view._primary = self._primary if self._primary in names else (writable or listed)[0]
        view._writers = sorted(
            writable, key=lambda name: (name != view._primary, listed.index(name))
        )
        return view

    def database(self, name: str) -> DatabasePlugin:
        """The database of the connection called `name`."""
        try:
            return self._databases[name]
        except KeyError:
            raise DatabaseError(f"No database connection named {name!r}") from None

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    async def connect(self) -> None:
        opened: list[str] = []
        try:
            for connection in self._connections:
                try:
                    await self._databases[connection.name].connect()
                except Exception as e:  # noqa: BLE001 - only the primary's failure is fatal
                    self._failed(connection.name, e, fatal=connection.name == self._primary)
                else:
                    self._live.add(connection.name)
                    opened.append(connection.name)
        except BaseException:
            for name in opened:
                self._live.discard(name)
                with contextlib.suppress(Exception):
                    await self._databases[name].close()
            raise

    def share_changes(self, feed: ChangeFeed, workspace: str) -> None:
        """Use `feed` for this manager's change notices (a workspace hub's shared feed)."""
        self.changes = feed
        self.workspace = workspace
        self._owns_changes = False

    async def close(self) -> None:
        self._live.clear()
        if self._owns_changes:
            self.changes.close()
        for database in self._databases.values():
            await database.close()

    def _failed(self, name: str, error: Exception, *, fatal: bool) -> None:
        if fatal:
            self._raise(name, error)
        log.warning("Skipping the %r database, which failed: %s", name, error)

    def _raise(self, name: str, error: Exception) -> NoReturn:
        if isinstance(error, DatabaseError):
            raise error
        raise DatabaseError(f"The {name!r} database failed: {error}") from error

    def _check_connected(self) -> None:
        if self._primary not in self._live:
            raise DatabaseError("The databases are not connected")

    def _check_scope(self, kind: type[Record]) -> None:
        """Refuse a kind that does not belong in this manager's database: a workspace's database
        keeps no hub-level records, and the hub's keeps no workspace ones (an append-only audit
        log is kept in the hub's database too). A standalone node keeps both."""
        if self._role is DBRole.HUB and kind.scope is not RecordScope.HUB and not kind.append_only:
            raise DatabaseError(
                f"{kind.kind} records belong to a workspace, not the hub's database",
                hint="Store workspace records in the workspace's database.",
            )
        if self._role is DBRole.WORKSPACE and kind.scope is RecordScope.HUB:
            raise DatabaseError(
                f"{kind.kind} records are the hub's, not a workspace's",
                hint="Store hub-level records in the hub's database.",
            )

    def _check_workspace_data(self, what: str) -> None:
        """Refuse workspace data (sites, strategies, downloads) in the hub's database."""
        if self._role is DBRole.HUB:
            raise DatabaseError(
                f"{what} belong to a workspace, not the hub's database",
                hint="Store workspace data in the workspace's database.",
            )

    # -----------------------------------------------------------------------------------------
    # Reads
    # -----------------------------------------------------------------------------------------

    async def _read[T](
        self,
        read: Callable[[DatabasePlugin], Awaitable[T]],
        *,
        until: Callable[[T], bool] = lambda _: False,
    ) -> list[T]:
        """Each live connection's answer, in priority order, up to the first that is `until`."""
        self._check_connected()
        answers: list[T] = []
        for connection in self._connections:
            if connection.name not in self._live:
                continue
            try:
                answer = await read(self._databases[connection.name])
            except Exception as e:  # noqa: BLE001 - only the primary's failure is fatal
                self._failed(connection.name, e, fatal=connection.name == self._primary)
                continue
            answers.append(answer)
            if until(answer):
                break
        return answers

    async def get_site(self, key: str) -> Site | None:
        self._check_workspace_data("Sites")
        answers = await self._read(lambda db: db.get_site(key), until=lambda s: s is not None)
        return next((site for site in answers if site is not None), None)

    async def list_sites(self, query: SiteQuery) -> list[Site]:
        self._check_workspace_data("Sites")
        answers = await self._read(lambda db: db.list_sites(_from_start(query)))
        sites = _first_of_each(chain.from_iterable(answers), key=lambda site: site.key)
        return query.page(sorted(sites, key=lambda site: site.key))

    async def strategies_for(self, site_key: str) -> list[Strategy]:
        self._check_workspace_data("Strategies")

        def read(db: DatabasePlugin) -> Awaitable[list[Strategy]]:
            return db.strategies_for(site_key)

        if self._read_policy == ReadPolicy.FIRST:
            found = [strategies for strategies in await self._read(read, until=bool) if strategies]
            return found[0] if found else []
        answers = await self._read(read)
        strategies = _first_of_each(
            chain.from_iterable(answers),
            key=lambda s: (s.site_key, s.url_pattern, s.tool, s.chain is not None),
        )
        return sorted(strategies, key=strategy_order)

    async def get_download(self, download_id: UUID) -> DownloadRecord | None:
        self._check_workspace_data("Downloads")
        answers = await self._read(
            lambda db: db.get_download(download_id), until=lambda r: r is not None
        )
        return next((record for record in answers if record is not None), None)

    async def list_downloads(self, query: DownloadQuery) -> list[DownloadRecord]:
        self._check_workspace_data("Downloads")
        answers = await self._read(lambda db: db.list_downloads(_from_start(query)))
        records = _first_of_each(chain.from_iterable(answers), key=lambda record: record.id)
        return query.page(sorted(records, key=download_order, reverse=True))

    async def get_record[R: Record](self, kind: type[R], record_id: UUID) -> R | None:
        self._check_scope(kind)
        if kind.scope is RecordScope.RUNTIME:
            return await self._on_primary(lambda db: db.get_record(kind, record_id))
        answers = await self._read(
            lambda db: db.get_record(kind, record_id), until=lambda r: r is not None
        )
        return next((record for record in answers if record is not None), None)

    async def list_records[R: Record](self, kind: type[R], query: RecordQuery) -> list[R]:
        self._check_scope(kind)
        if kind.scope is RecordScope.RUNTIME:
            return await self._on_primary(lambda db: db.list_records(kind, query))
        self._check_connected()
        live = [
            connection.name for connection in self._connections if connection.name in self._live
        ]
        if len(live) == 1:
            name = live[0]
            try:
                return await self._databases[name].list_records(kind, query)
            except Exception as e:  # noqa: BLE001 - only the primary's failure is fatal
                self._failed(name, e, fatal=name == self._primary)
                return []
        field = query.order_field(kind)
        answers = await self._read(lambda db: db.list_records(kind, query.from_start()))
        records = _first_of_each(chain.from_iterable(answers), key=lambda record: record.id)
        if field is None:
            ordered = sorted(records, key=newest_first, reverse=True)
        else:
            ordered = sorted(
                records,
                key=lambda record: (
                    getattr(record, field) is not None,
                    getattr(record, field),
                    record.created_at,
                    record.id,
                ),
                reverse=True,
            )
        return query.page(ordered)

    async def count_records[R: Record](self, kind: type[R], query: RecordQuery) -> int:
        """How many records of `kind` match `query`, without reading their text."""
        self._check_scope(kind)
        if kind.scope is RecordScope.RUNTIME:
            return await self._on_primary(lambda db: db.count_records(kind, query))
        self._check_connected()
        live = [
            connection.name for connection in self._connections if connection.name in self._live
        ]
        if len(live) == 1:
            name = live[0]
            try:
                return await self._databases[name].count_records(kind, query)
            except Exception as e:  # noqa: BLE001 - only the primary's failure is fatal
                self._failed(name, e, fatal=name == self._primary)
                return 0
        answers = await self._read(lambda db: db.record_ids(kind, query))
        ids: set[UUID] = set()
        for answer in answers:
            ids.update(answer)
        return len(ids)

    async def oldest_record_at[R: Record](
        self, kind: type[R], query: RecordQuery, field: str
    ) -> datetime | None:
        """The smallest `field` among the records of `kind` matching `query`, without reading
        their text; None when none match."""
        self._check_scope(kind)
        if kind.scope is RecordScope.RUNTIME:
            return await self._on_primary(lambda db: db.oldest_record_at(kind, query, field))
        answers = await self._read(lambda db: db.oldest_record_at(kind, query, field))
        found = [one for one in answers if one is not None]
        return min(found) if found else None

    async def _on_primary[T](self, work: Callable[[DatabasePlugin], Awaitable[T]]) -> T:
        """`work` on the primary connection alone (a runtime's records are there)."""
        self._check_connected()
        try:
            return await work(self._databases[self._primary])
        except Exception as e:  # noqa: BLE001 - re-raised as DatabaseError
            self._raise(self._primary, e)

    # -----------------------------------------------------------------------------------------
    # Writes
    # -----------------------------------------------------------------------------------------

    def _writing(self) -> list[str]:
        """The live write connections, the leading one first."""
        self._check_connected()
        names = [name for name in self._writers if name in self._live]
        if not names:
            raise DatabaseError(
                "No database connection to write to",
                hint="Every connection is read-only or unavailable. Check [db] in the config.",
            )
        return names

    async def _write[T](self, write: Callable[[DatabasePlugin], Awaitable[T]]) -> T:
        """Write to each live write connection, the leading one first. Returns its answer."""
        lead, *others = self._writing()
        try:
            answer = await write(self._databases[lead])
        except Exception as e:  # noqa: BLE001 - re-raised as DatabaseError
            self._raise(lead, e)
        for name in others:
            try:
                await write(self._databases[name])
            except Exception as e:  # noqa: BLE001 - only the leading connection's failure is fatal
                self._failed(name, e, fatal=False)
        return answer

    async def upsert_site(self, site: Site) -> Site:
        self._check_workspace_data("Sites")
        saved = await self._write(lambda db: db.upsert_site(site))
        self._announce("site")
        return saved

    async def delete_site(self, key: str) -> bool:
        self._check_workspace_data("Sites")
        deleted = await self._write(lambda db: db.delete_site(key))
        if deleted:
            self._announce("site")
        return deleted

    async def upsert_strategy(self, strategy: Strategy) -> Strategy:
        self._check_workspace_data("Strategies")
        saved = await self._write(lambda db: db.upsert_strategy(strategy))
        self._announce("strategy")
        return saved

    async def record_outcome(self, strategy_id: UUID, outcome: Outcome) -> Strategy | None:
        self._check_workspace_data("Strategies")
        found = await self._write(lambda db: db.record_outcome(strategy_id, outcome))
        if found is not None:
            self._announce("strategy")
        return found

    async def add_download(self, record: DownloadRecord) -> None:
        self._check_workspace_data("Downloads")
        await self._write(lambda db: db.add_download(record))
        self._announce("download")

    async def update_download(self, record: DownloadRecord) -> None:
        self._check_workspace_data("Downloads")
        await self._write(lambda db: db.update_download(record))
        self._announce("download")

    async def _check_append_only_new(self, records: Sequence[Record]) -> None:
        """Refuse an append-only write that would overwrite an existing record or reuse one of
        its keys."""
        kind = type(records[0])
        seen_ids: set[UUID] = set()
        seen_keys: set[tuple[tuple[str, ...], tuple[object, ...]]] = set()
        for record in records:
            if record.id in seen_ids:
                raise Conflict(
                    f"Audit entry {record.id} appears twice in one write; audit entries are "
                    "append-only",
                    hint="Write a new entry instead of storing an existing one again.",
                )
            seen_ids.add(record.id)
            if await self.get_record(kind, record.id) is not None:
                raise Conflict(
                    f"Audit entry {record.id} is already stored; audit entries are append-only",
                    hint="Write a new entry instead of storing an existing one again.",
                )
            for together in kind.unique:
                values = tuple(getattr(record, field) for field in together)
                if any(value is None for value in values):
                    continue
                key = (together, values)
                if key in seen_keys:
                    raise Conflict(
                        "Another audit entry in this write already uses "
                        f"{dict(zip(together, values, strict=True))}",
                        hint="Write a new entry instead.",
                    )
                seen_keys.add(key)
                where = {field: getattr(record, field) for field in together}
                if await self.list_records(kind, RecordQuery(where=where, limit=1)):
                    raise Conflict(
                        "An audit entry with "
                        f"{dict(zip(together, values, strict=True))} already exists",
                        hint="Write a new entry instead.",
                    )

    async def upsert_record[R: Record](self, record: R) -> R:
        """Store a record, stamped with the clock's time (a stored one keeps its created_at)."""
        self._check_scope(type(record))
        if type(record).append_only:
            await self._check_append_only_new([record])
        now = self._clock.now()
        stamped = record.model_copy(update={"created_at": now, "updated_at": now})
        try:
            saved = await self._record_write(type(record), lambda db: db.upsert_record(stamped))
        except DuplicateKey as e:
            if type(record).append_only:
                raise Conflict(
                    "That audit entry already exists; audit entries are append-only",
                    hint="Write a new entry instead of storing an existing one again.",
                ) from e
            raise
        await self._changed(saved)
        return saved

    async def update_record(self, record: Record) -> bool:
        """Replace a record only when it is still stored, stamped with the clock's time in
        updated_at (its created_at is the caller's, as it was read). Returns whether it was.
        A runtime-scoped record is written to the primary connection only. For any other kind,
        the leading write connection decides: only when its `update_record` answers true do the
        other write connections get `upsert_record` of the same stamped record, so a secondary
        that lacks it is repaired. A secondary's failure is logged, as in `_write`. Audit
        entries are append-only and cannot be updated."""
        self._check_scope(type(record))
        if type(record).append_only:
            raise Conflict(
                "Audit entries are append-only and cannot be updated",
                hint="Write a new entry instead.",
            )

        now = self._clock.now()
        stamped = record.model_copy(update={"updated_at": now})
        if type(record).scope is RecordScope.RUNTIME:
            updated = await self._on_primary(lambda db: db.update_record(stamped))
            if updated:
                await self._changed(stamped)
            return updated
        lead, *others = self._writing()
        try:
            updated = await self._databases[lead].update_record(stamped)
        except Exception as e:  # noqa: BLE001 - re-raised as DatabaseError
            self._raise(lead, e)
        if not updated:
            return False
        for name in others:
            try:
                await self._databases[name].upsert_record(stamped)
            except Exception as e:  # noqa: BLE001 - only the leading connection's failure is fatal
                self._failed(name, e, fatal=False)
        await self._changed(stamped)
        return True

    async def upsert_records[R: Record](self, records: Sequence[R]) -> list[R]:
        """Store records as one write — all of them, or none — stamped with the clock's time (a
        stored one keeps its created_at). Every record in a batch is of one scope, so the batch
        goes to one connection. Raises DatabaseError when they are not."""
        if not records:
            return []
        scopes = {type(record).scope for record in records}
        if len(scopes) > 1:
            named = ", ".join(sorted(scope.value for scope in scopes))
            raise DatabaseError(
                f"A batch of records cannot mix scopes ({named}): it is one write, on one "
                "connection"
            )
        self._check_scope(type(records[0]))
        if type(records[0]).append_only:
            await self._check_append_only_new(records)
        now = self._clock.now()
        stamped = [
            record.model_copy(update={"created_at": now, "updated_at": now}) for record in records
        ]
        try:
            saved = await self._record_write(
                type(records[0]), lambda db: db.upsert_records(stamped)
            )
        except DuplicateKey as e:
            if type(records[0]).append_only:
                raise Conflict(
                    "An audit entry in that write already exists; audit entries are append-only",
                    hint="Write new entries instead.",
                ) from e
            raise
        for record in saved:
            await self._changed(record)
        return saved

    async def swap_record[R: Record](self, old: R, new: R) -> bool:
        """Replace `old` with `new` only if the stored record still has `old`'s id, created_at
        and updated_at, stamped with the clock's time (a later time than `old.updated_at`).
        Returns whether it did."""
        if type(new) is not type(old):
            raise TypeError("swap_record needs records of the same kind")
        if new.id != old.id:
            raise ValueError("swap_record needs records with the same id")
        if type(old).append_only:
            raise Conflict(
                "Audit entries are append-only and cannot be updated",
                hint="Write a new entry instead.",
            )
        now = self._clock.now()
        updated_at = now if now > old.updated_at else old.updated_at + timedelta(microseconds=1)
        stamped = new.model_copy(update={"created_at": old.created_at, "updated_at": updated_at})
        swapped = await self._record_write(type(old), lambda db: db.swap_record(old, stamped))
        if swapped:
            await self._changed(stamped)
        return swapped

    async def delete_record(self, kind: type[Record], record_id: UUID) -> bool:
        if kind.append_only:
            raise NotAllowed(
                "Audit entries are append-only and cannot be deleted",
                hint="Entries expire only when their keep_until time has passed.",
            )
        change = self.change_kind(kind.kind)
        old = None
        if change is not None and not change.workspace_only:
            old = await self.get_record(kind, record_id)
        deleted = await self._record_write(kind, lambda db: db.delete_record(kind, record_id))
        if deleted and change is not None:
            if change.workspace_only:
                self.changes.remember_workspace(self._record_workspace(kind.scope, None), kind.kind)
            elif old is not None:
                self.changes.remember_deleted(self._notice_workspace(old), old, self)
        return deleted

    async def prune_records(self, kind: type[Record], before: datetime) -> int:
        if kind.append_only:
            raise NotAllowed(
                "Audit entries are append-only and cannot be pruned by record age",
                hint="Entries expire only when their keep_until time has passed.",
            )
        change = self.change_kind(kind.kind)
        old: list[Record] = []
        more = False
        if change is not None and not change.workspace_only:
            offset = 0
            while len(old) < 2000:
                page = await self.list_records(
                    kind, RecordQuery(until=before, limit=500, offset=offset)
                )
                old.extend(page)
                offset += len(page)
                if len(page) < 500:
                    break
            if len(old) >= 2000:
                extra = await self.list_records(
                    kind, RecordQuery(until=before, limit=1, offset=2000)
                )
                more = bool(extra)
        deleted = await self._record_write(kind, lambda db: db.prune_records(kind, before))
        if deleted and change is not None:
            if change.workspace_only:
                self.changes.remember_workspace(self._record_workspace(kind.scope, None), kind.kind)
            elif more:
                self.changes.remember_workspace(self._record_workspace(kind.scope, None), kind.kind)
            else:
                for record in old:
                    self.changes.remember_deleted(self._notice_workspace(record), record, self)
        return deleted

    def change_kind(self, kind: str) -> ChangeKind | None:
        """The drawn kind of record called `kind`, or None when no page draws it."""
        return drawn_kinds(self._registry).get(kind)

    def _record_workspace(self, scope: RecordScope, _record: Record | None) -> str:
        """The workspace whose pages hear of a change: a hub record that belongs to a
        workspace goes to that workspace, and the hub's own to the hub."""
        if scope is RecordScope.HUB:
            if _record is not None:
                name = getattr(_record, "workspace", None)
                if isinstance(name, str) and name:
                    return name
            return HUB_WORKSPACE
        return self.workspace

    def _notice_workspace(self, record: Record) -> str:
        return self._record_workspace(type(record).scope, record)

    def _announce(self, kind: str) -> None:
        """Announce a change to a thing DBManager keeps itself (a site, strategy or download)."""
        if kind in ANNOUNCED:
            self.changes.remember_workspace(self.workspace, kind)

    async def _changed(self, record: Record) -> None:
        """Remember a committed write; its resource is worked out later, off the caller's path."""
        if self.change_kind(record.kind) is None:
            return
        self.changes.remember(self._notice_workspace(record), record, self)

    async def _record_write[T](
        self, kind: type[Record], write: Callable[[DatabasePlugin], Awaitable[T]]
    ) -> T:
        self._check_scope(kind)
        if kind.scope is RecordScope.RUNTIME:
            return await self._on_primary(write)
        return await self._write(write)

    async def claim_lease(self, name: str, holder: str, ttl: timedelta) -> Lease | None:
        """Claim a lease (in the primary connection, at the clock's time: see DatabasePlugin)."""
        self._check_scope(Lease)
        now = self._clock.now()
        return await self._on_primary(lambda db: db.claim_lease(name, holder, ttl, now=now))

    async def release_lease(self, name: str, holder: str) -> bool:
        self._check_scope(Lease)
        return await self._on_primary(lambda db: db.release_lease(name, holder))


def _from_start[Q: SiteQuery | DownloadQuery](query: Q) -> Q:
    """`query` from the first item up to the end of its page: from each connection, that holds
    everything the merged page can need."""
    end = None if query.limit is None else query.offset + query.limit
    return query.model_copy(update={"offset": 0, "limit": end})

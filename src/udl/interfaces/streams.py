"""
-------------
- streams.py -
-------------

What a server-sent-events stream asks for (32.7): a permission of its own before it starts, and
the same permission again at least once a minute while it is open, so that a removed member's
stream stops.
"""

# System Imports
import asyncio
import contextlib
import hashlib
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from typing import TypeIs

# Package Imports
from fastapi import Request
from pydantic import BaseModel, JsonValue
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from udl.audit.jcs import jcs
from udl.audit.writer import AUDIT_WRITE_SECONDS, finished
from udl.audit_choices import AuditChoices
from udl.core.contracts import PermissionService
from udl.core.operations import Touches
from udl.core.service import UDLService
from udl.errors import NotAllowed, UDLError, Unauthorized
from udl.interfaces.api.deps import ServiceDep
from udl.people.access_changes import AccessWatcher, wait_for_access, watch_access_changes
from udl.people.grants import require_permission
from udl.people.policy import WORKSPACE
from udl.people.principals import Principal, current_principal

STREAM_RECHECK_SECONDS = 60.0
"""How often an open stream asks for its permission again."""

log = logging.getLogger(__name__)


def _is_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _is_tuple(value: object) -> TypeIs[tuple[object, ...]]:
    return isinstance(value, tuple)


def _is_dict(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _jsonable(value: object) -> JsonValue:
    if isinstance(value, BaseModel):
        return _jsonable(value.model_dump(mode="json"))
    if isinstance(value, float):
        return str(value)
    if isinstance(value, (str, bool, int)) or value is None:
        return value
    if _is_list(value) or _is_tuple(value):
        return [_jsonable(one) for one in value]
    if _is_dict(value):
        return {str(key): _jsonable(one) for key, one in value.items()}
    return str(value)


def stream_digest(items: Sequence[object]) -> str:
    """The SHA-256 of every item a stream sent, in order."""
    hasher = hashlib.sha256()
    for item in items:
        hasher.update(jcs(_jsonable(item)))
    return hasher.hexdigest()


def _stream_name(request: Request, permission: str) -> str:
    url: object = getattr(request, "url", None)
    path: object = getattr(url, "path", None)
    return path if isinstance(path, str) else permission


async def _audit_stream(
    service: PermissionService,
    opened: bool,
    name: str,
    permission: str,
    *,
    items: int = 0,
    digest: str = "",
) -> bool:
    from udl.audit.operations import StreamAuditRequest

    if not isinstance(service, UDLService):
        return False
    request = StreamAuditRequest(stream=name, permission=permission, items=items, digest=digest)
    return await service.audit_stream(opened, request)


async def _audit_stream_choices(service: PermissionService) -> AuditChoices | None:
    if not isinstance(service, UDLService):
        return None
    return await service.stream_audit_choices()


type ResourceFor = Callable[
    [Request, PermissionService], Awaitable[str | tuple[str, ...] | Touches]
]


async def _authenticate_stream(request: Request) -> None:
    """Who is asking for the stream, set in `current_principal` (or refused)."""
    from udl.interfaces.web.sessions import authenticate, tokens_for_request

    await authenticate(request.app.state.settings, request, tokens=tokens_for_request(request))


async def _check_stream(
    request: Request,
    service: PermissionService,
    permission: str,
    *,
    resource: str | tuple[str, ...] | Touches = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> None:
    """Authenticate the stream's caller, pick its resource, and ask for the permission."""
    await _authenticate_stream(request)
    chosen = resource if resource_for is None else await resource_for(request, service)
    await require_permission(service, permission, chosen)


def stream_permission(
    permission: str,
    *,
    resource: str | tuple[str, ...] | Touches = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> Callable[..., Awaitable[None]]:
    """A FastAPI dependency that checks `permission` before a stream answers its headers."""

    async def dependency(request: Request, service: ServiceDep) -> None:
        await _check_stream(
            request, service, permission, resource=resource, resource_for=resource_for
        )

    return dependency


async def guarded_stream[T](
    request: Request,
    service: PermissionService,
    permission: str,
    source: AsyncGenerator[T],
    *,
    resource: str | tuple[str, ...] | Touches = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> AsyncGenerator[T]:
    """Yield from `source`, re-asking the stream's permission at least once a minute."""
    iterator = source
    name = _stream_name(request, permission)
    count = 0
    digest = hashlib.sha256()
    watcher = watch_access_changes(current_principal.get())

    async def next_item() -> T:
        return await anext(iterator)

    async def allowed() -> bool:
        watcher.reset()
        try:
            await _check_stream(
                request, service, permission, resource=resource, resource_for=resource_for
            )
        except UDLError:
            return False
        return True

    next_task: asyncio.Task[T] | None = None
    logging_on = False
    digest_on = False
    try:
        loop = asyncio.get_running_loop()
        # (Listen before the opening check answers, so an event that arrives meanwhile is kept.)
        next_task = asyncio.create_task(next_item())
        audit_choices = await _audit_stream_choices(service)
        logging_on = audit_choices is not None
        digest_on = audit_choices is not None and audit_choices.ai_contents
        if logging_on:
            await finished(
                _audit_stream(service, True, name, permission),
                seconds=AUDIT_WRITE_SECONDS * 4,
            )
        if not await allowed():
            return
        deadline = loop.time() + STREAM_RECHECK_SECONDS
        while True:
            other_done, recheck = await wait_for_access(watcher, deadline, next_task)
            if recheck:
                if not await allowed():
                    return
                deadline = loop.time() + STREAM_RECHECK_SECONDS
            if not other_done:
                continue
            try:
                item = next_task.result()
            except StopAsyncIteration:
                return
            while watcher.changed:
                if not await allowed():
                    return
                deadline = loop.time() + STREAM_RECHECK_SECONDS
            yield item
            count += 1
            if digest_on:
                try:
                    digest.update(jcs(_jsonable(item)))
                except Exception as error:  # noqa: BLE001 - a digest failure never ends the stream
                    log.warning("Could not digest a stream item for the audit log: %s", error)
            next_task = asyncio.create_task(next_item())
    finally:
        watcher.close()

        async def clean_up() -> None:
            if next_task is not None:
                next_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                    await next_task
            with contextlib.suppress(Exception):
                await iterator.aclose()

        async def close_stream() -> None:
            try:
                await finished(clean_up(), seconds=AUDIT_WRITE_SECONDS)
            except Exception as error:  # noqa: BLE001 - a cleanup failure must not lose the close entry
                log.warning("Could not clean up the stream %s: %s", name, error)
            if logging_on:
                try:
                    await _audit_stream(
                        service,
                        False,
                        name,
                        permission,
                        items=count,
                        digest=digest.hexdigest() if digest_on else "",
                    )
                except Exception as error:  # noqa: BLE001 - a close entry failure must not break closing
                    log.warning("Could not write the audit entry for closing %s: %s", name, error)

        await finished(close_stream(), seconds=AUDIT_WRITE_SECONDS * 4)


class _McpAccessEnded(Exception):
    pass


def _is_group(error: object) -> TypeIs[BaseExceptionGroup[BaseException]]:
    return isinstance(error, BaseExceptionGroup)


def _other_errors(error: BaseException) -> list[BaseException]:
    """The app's own errors in `error`, leaving out the `_McpAccessEnded` this stream raised."""
    if isinstance(error, _McpAccessEnded):
        return []
    if _is_group(error):
        others: list[BaseException] = []
        for inner in error.exceptions:
            others.extend(_other_errors(inner))
        return others
    return [error]


class McpAccessStream:
    """An open MCP request that ends when the access behind it ends.

    `recheck(watcher)` authenticates again and returns the fresh principal or the refusal.
    `refuse(error)` answers the caller when nothing has started yet. `send` is the request's
    send; on a GET the stream is cancelled and its refusal sent, on a POST the call runs to its
    end and only its answer is withheld."""

    def __init__(
        self,
        app: ASGIApp,
        scope: Scope,
        receive: Receive,
        method: str,
        send: Send,
        recheck: Callable[[AccessWatcher], Awaitable[Principal | Unauthorized | NotAllowed]],
        refuse: Callable[[Unauthorized | NotAllowed], Awaitable[None]],
        restore: Callable[[], None],
        service_for: Callable[[], Awaitable[UDLService]] | None = None,
    ) -> None:
        self.app = app
        self.scope = scope
        self.receive = receive
        self.method = method
        self.send = send
        self.recheck = recheck
        self.refuse = refuse
        self.restore = restore
        self.service_for = service_for
        self.audit_name = str(scope.get("path") or "mcp")
        self.logging_on = False
        self.digest_on = False
        self.items = 0
        self.digest = hashlib.sha256()
        self.started = False
        self.finished = False
        self.ended = False
        self.refusal: Unauthorized | NotAllowed | None = None
        self.watcher = watch_access_changes(current_principal.get())
        self.loop = asyncio.get_running_loop()
        self.deadline = self.loop.time() + STREAM_RECHECK_SECONDS

    async def _finish_end(self) -> None:
        if self.started and not self.finished:
            self.finished = True
            await self.send({"type": "http.response.body", "body": b"", "more_body": False})
        elif not self.started and self.refusal is not None:
            await self.refuse(self.refusal)

    async def _end_access(self, error: Unauthorized | NotAllowed, *, now: bool) -> None:
        self.ended = True
        self.refusal = error
        if now:
            await self._finish_end()

    async def _tracked_send(self, message: Message) -> None:
        if self.ended:
            return
        while self.watcher.changed:
            fresh = await self.recheck(self.watcher)
            if not isinstance(fresh, Principal):
                if self.method == "GET":
                    await self._end_access(fresh, now=False)
                    raise _McpAccessEnded(fresh)
                await self._end_access(fresh, now=False)
                return
            current_principal.set(fresh)
            self.deadline = self.loop.time() + STREAM_RECHECK_SECONDS
        if message["type"] == "http.response.start":
            self.started = True
        elif message["type"] == "http.response.body" and not message.get("more_body", False):
            self.finished = True
        await self.send(message)
        if self.logging_on and message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            if chunk:
                self.items += 1
                if self.digest_on:
                    try:
                        self.digest.update(jcs(_jsonable(chunk.decode("utf-8", "replace"))))
                    except Exception as error:  # noqa: BLE001 - never ends the stream
                        log.warning(
                            "Could not digest an MCP stream item for the audit log: %s", error
                        )

    async def _audit(self, opened: bool, *, items: int = 0, digest: str = "") -> bool:
        if self.service_for is None:
            return False
        service = await self.service_for()
        return await _audit_stream(
            service, opened, self.audit_name, "mcp.connect", items=items, digest=digest
        )

    async def _audit_on(self) -> AuditChoices | None:
        if self.service_for is None:
            return None
        service = await self.service_for()
        return await _audit_stream_choices(service)

    async def _run_app(self) -> None:
        await self.app(self.scope, self.receive, self._tracked_send)

    async def _stop_app(self, app_task: asyncio.Task[None]) -> None:
        """Stop the app and take whatever it raises because of it; log its own errors."""
        if not app_task.done():
            app_task.cancel()
        try:
            await app_task
        except asyncio.CancelledError:
            pass
        except BaseException as error:
            for other in _other_errors(error):
                log.error("MCP stream app failed: %s", other, exc_info=other)

    async def run(self) -> None:
        app_task: asyncio.Task[None] | None = None
        try:
            if self.method == "GET":
                # (The check before the app starts; the loop checks once more once the watcher
                # exists, on purpose: a change between here and the loop would be lost.)
                fresh = await self.recheck(self.watcher)
                if not isinstance(fresh, Principal):
                    await self.refuse(fresh)
                    return
                current_principal.set(fresh)
                self.deadline = self.loop.time() + STREAM_RECHECK_SECONDS
                audit_choices = await self._audit_on()
                self.logging_on = audit_choices is not None
                self.digest_on = audit_choices is not None and audit_choices.ai_contents
                if self.logging_on:
                    await finished(self._audit(True), seconds=AUDIT_WRITE_SECONDS * 4)
            app_task = asyncio.create_task(self._run_app())
            while True:
                other_done, changed = await wait_for_access(self.watcher, self.deadline, app_task)
                if changed:
                    fresh = await self.recheck(self.watcher)
                    if not isinstance(fresh, Principal):
                        if self.method == "GET":
                            await self._stop_app(app_task)
                            await self._end_access(fresh, now=True)
                            return
                        await self._end_access(fresh, now=False)
                        with contextlib.suppress(Exception):
                            await app_task
                        await self._finish_end()
                        return
                    current_principal.set(fresh)
                    self.deadline = self.loop.time() + STREAM_RECHECK_SECONDS
                if other_done:
                    if self.ended:
                        await self._stop_app(app_task)
                    else:
                        await app_task
                    if self.ended and not self.finished:
                        await self._finish_end()
                    return
        finally:

            async def clean_up() -> None:
                if app_task is not None and not app_task.done():
                    app_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await app_task

            async def close_stream() -> None:
                try:
                    await finished(clean_up(), seconds=AUDIT_WRITE_SECONDS)
                except Exception as error:  # noqa: BLE001 - a cleanup failure must not lose the close entry
                    log.warning("Could not clean up the MCP stream %s: %s", self.audit_name, error)
                if self.logging_on:
                    try:
                        await self._audit(
                            False,
                            items=self.items,
                            digest=self.digest.hexdigest() if self.digest_on else "",
                        )
                    except Exception as error:  # noqa: BLE001 - a close entry failure must not break
                        log.warning(
                            "Could not write the audit entry for closing %s: %s",
                            self.audit_name,
                            error,
                        )

            try:
                await finished(close_stream(), seconds=AUDIT_WRITE_SECONDS * 4)
            finally:
                self.watcher.close()
                self.restore()

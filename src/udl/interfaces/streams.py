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

# Local Imports
from udl.audit.jcs import jcs
from udl.core.contracts import PermissionService
from udl.core.service import UDLService
from udl.errors import UDLError
from udl.interfaces.api.deps import ServiceDep
from udl.people.grants import require_permission
from udl.people.policy import WORKSPACE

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


type ResourceFor = Callable[[Request, PermissionService], Awaitable[str]]


async def _authenticate_stream(request: Request) -> None:
    """Who is asking for the stream, set in `current_principal` (or refused)."""
    from udl.interfaces.web.sessions import authenticate, tokens_for_request

    await authenticate(request.app.state.settings, request, tokens=tokens_for_request(request))


async def _check_stream(
    request: Request,
    service: PermissionService,
    permission: str,
    *,
    resource: str = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> None:
    """Authenticate the stream's caller, pick its resource, and ask for the permission."""
    await _authenticate_stream(request)
    chosen = resource if resource_for is None else await resource_for(request, service)
    await require_permission(service, permission, chosen)


def stream_permission(
    permission: str,
    *,
    resource: str = WORKSPACE,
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
    resource: str = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> AsyncGenerator[T]:
    """Yield from `source`, re-asking the stream's permission at least once a minute."""
    iterator = source
    name = _stream_name(request, permission)
    logging_on = await _audit_stream(service, True, name, permission)
    count = 0
    digest = hashlib.sha256()

    async def next_item() -> T:
        return await anext(iterator)

    next_task: asyncio.Task[T] | None = None
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + STREAM_RECHECK_SECONDS
        next_task = asyncio.create_task(next_item())
        while True:
            timeout = max(0.0, deadline - loop.time())
            wait_task = asyncio.create_task(asyncio.sleep(timeout))
            done, _ = await asyncio.wait(
                {next_task, wait_task}, return_when=asyncio.FIRST_COMPLETED
            )
            if wait_task in done:
                try:
                    await _check_stream(
                        request, service, permission, resource=resource, resource_for=resource_for
                    )
                except UDLError:
                    return
                deadline = loop.time() + STREAM_RECHECK_SECONDS
                if next_task not in done:
                    continue
            else:
                wait_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await wait_task
            try:
                item = next_task.result()
            except StopAsyncIteration:
                return
            count += 1
            if logging_on:
                try:
                    digest.update(jcs(_jsonable(item)))
                except Exception as error:  # noqa: BLE001 - a digest failure never ends the stream
                    log.warning("Could not digest a stream item for the audit log: %s", error)
            yield item
            next_task = asyncio.create_task(next_item())
    finally:
        if next_task is not None:
            next_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await next_task
        with contextlib.suppress(Exception):
            await iterator.aclose()
        try:
            await _audit_stream(
                service, False, name, permission, items=count, digest=digest.hexdigest()
            )
        except Exception as error:  # noqa: BLE001 - a close entry failure must not break closing
            log.warning("Could not write the audit entry for closing %s: %s", name, error)

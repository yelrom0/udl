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
from collections.abc import AsyncGenerator, Awaitable, Callable

# Package Imports
from fastapi import Request

# Local Imports
from udl.core.contracts import PermissionService
from udl.errors import UDLError
from udl.interfaces.api.deps import ServiceDep
from udl.people.access_changes import wait_for_access, watch_access_changes
from udl.people.grants import require_permission
from udl.people.policy import WORKSPACE
from udl.people.principals import current_principal

STREAM_RECHECK_SECONDS = 60.0
"""How often an open stream asks for its permission again."""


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
    try:
        loop = asyncio.get_running_loop()
        if not await allowed():
            return
        deadline = loop.time() + STREAM_RECHECK_SECONDS
        next_task = asyncio.create_task(next_item())
        while True:
            other_done, recheck = await wait_for_access(watcher, deadline, next_task)
            if recheck:
                if not await allowed():
                    return
                deadline = loop.time() + STREAM_RECHECK_SECONDS
            if not other_done:
                continue
            if watcher.changed:
                if not await allowed():
                    return
                deadline = loop.time() + STREAM_RECHECK_SECONDS
            try:
                item = next_task.result()
            except StopAsyncIteration:
                return
            if watcher.changed:
                if not await allowed():
                    return
                deadline = loop.time() + STREAM_RECHECK_SECONDS
            yield item
            next_task = asyncio.create_task(next_item())
    finally:
        watcher.close()
        if next_task is not None:
            next_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await next_task
        with contextlib.suppress(Exception):
            await iterator.aclose()

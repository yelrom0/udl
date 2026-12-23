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
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable

# Package Imports
from fastapi import Request
from fastapi.sse import EventSourceResponse
from starlette.routing import BaseRoute

# Local Imports
from udl.core.contracts import PermissionService
from udl.errors import UDLError
from udl.interfaces.api.deps import ServiceDep
from udl.people.grants import require_permission
from udl.people.policy import WORKSPACE

STREAM_RECHECK_SECONDS = 60.0
"""How often an open stream asks for its permission again."""


type ResourceFor = Callable[[Request, PermissionService], Awaitable[str]]


async def check_stream_permission(
    request: Request, service: PermissionService, permission: str, resource: str = WORKSPACE
) -> None:
    """Refuse the stream unless the request's caller has `permission` on `resource`."""
    from udl.interfaces.web.sessions import authenticate, tokens_for_request

    principal = await authenticate(
        request.app.state.settings, request, tokens=tokens_for_request(request)
    )
    request.state.stream_principal = principal
    await require_permission(service, permission, resource)


def stream_permission(
    permission: str,
    *,
    resource: str = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> Callable[..., Awaitable[None]]:
    """A FastAPI dependency that checks `permission` before a stream answers its headers."""

    async def dependency(request: Request, service: ServiceDep) -> None:
        chosen = resource if resource_for is None else await resource_for(request, service)
        await check_stream_permission(request, service, permission, chosen)

    return dependency


async def guarded_stream[T](
    request: Request,
    service: PermissionService,
    permission: str,
    source: AsyncGenerator[T],
    *,
    resource: str = WORKSPACE,
    resource_for: ResourceFor | None = None,
) -> AsyncIterator[T]:
    """Yield from `source`, re-asking the stream's permission at least once a minute."""
    iterator = source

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
                    chosen = (
                        resource if resource_for is None else await resource_for(request, service)
                    )
                    await check_stream_permission(request, service, permission, chosen)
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
            yield item
            next_task = asyncio.create_task(next_item())
    finally:
        if next_task is not None:
            next_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await next_task
        with contextlib.suppress(Exception):
            await iterator.aclose()


def is_stream_route(route: BaseRoute) -> bool:
    """Whether `route` is a server-sent-events stream."""
    return getattr(route, "response_class", None) is EventSourceResponse

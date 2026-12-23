"""
-----------
- stopping.py -
-----------

The middleware that lets a server told to stop end its open responses promptly (42.12).

Live streams (`text/event-stream`) are cancelled at once; any other request gets a short grace to
finish and is then cancelled. A response that has started ends cleanly with an empty final body;
one that has not started gets a 503 in udl's usual error shape.
"""

# System Imports
import asyncio
import logging
from contextlib import suppress
from typing import Final

# Package Imports
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from udl.errors import ErrorCode, ErrorInfo

log = logging.getLogger(__name__)

STOP_GRACE: Final[float] = 3.0
_STOPPING_BODY: Final[bytes] = (
    ErrorInfo(code=ErrorCode.UDL_ERROR, message="udl is stopping, try again")
    .model_dump_json()
    .encode()
)


async def _refuse(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 503,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(_STOPPING_BODY)).encode()),
            ],
        }
    )
    await send({"type": "http.response.body", "body": _STOPPING_BODY, "more_body": False})


class _Progress:
    """What the response has done so far; tracked_send updates it as the app runs."""

    def __init__(self) -> None:
        self.started = False
        self.finished = False
        self.is_sse = False


class StopRequests:
    """An ASGI middleware that cancels open requests when `stopping` is set."""

    def __init__(self, app: ASGIApp, stopping: asyncio.Event, *, grace: float = STOP_GRACE) -> None:
        self.app = app
        self.stopping = stopping
        self.grace = grace

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.stopping.is_set():
            await _refuse(send)
            return

        progress = _Progress()
        response_started = asyncio.Event()

        async def tracked_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                progress.started = True
                for name, value in message.get("headers", []):
                    if name.lower() == b"content-type" and value.lower().startswith(
                        b"text/event-stream"
                    ):
                        progress.is_sse = True
                response_started.set()
            elif message["type"] == "http.response.body" and not message.get("more_body", False):
                progress.finished = True
            await send(message)

        async def run_app() -> None:
            await self.app(scope, receive, tracked_send)

        app_task = asyncio.create_task(run_app())
        stop_task = asyncio.create_task(self.stopping.wait())
        started_task: asyncio.Task[bool] | None = None
        try:
            done, _ = await asyncio.wait({app_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            if app_task in done:
                await app_task
                return
            stop_task.cancel()
            with suppress(asyncio.CancelledError):
                await stop_task
            if app_task.done():
                await app_task
                return
            if progress.is_sse:
                await self._cancel(app_task, progress, send)
                return

            started_task = asyncio.create_task(response_started.wait())
            deadline = asyncio.get_running_loop().time() + self.grace
            while not app_task.done():
                if progress.is_sse:
                    break
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    break
                waiters: set[asyncio.Task[object]] = {app_task}
                if not progress.started:
                    waiters.add(started_task)
                done, _ = await asyncio.wait(
                    waiters, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                if app_task in done:
                    break
                if progress.is_sse and progress.started:
                    break
            if app_task.done():
                await app_task
            else:
                await self._cancel(app_task, progress, send)
        finally:
            for task in (stop_task, started_task):
                if task is not None and not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            if not app_task.done():
                app_task.cancel()
                with suppress(asyncio.CancelledError):
                    await app_task

    async def _cancel(self, task: asyncio.Task[None], progress: _Progress, send: Send) -> None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("A request failed while stopping")
        if progress.started:
            if not progress.finished:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
        else:
            await _refuse(send)

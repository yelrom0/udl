"""Request body limits (61.8): a request's body is bounded before it is kept in memory.

Routes that need no credential (`/auth/*`, `/session*`, `/oauth/*`) allow 64 KB; every other
route allows 4 MB. A Content-Length over the limit is refused before a byte is read; without
one (or with a wrong one), the bytes are counted while they are read and the reading stops at
the limit.
"""

# System Imports
from typing import Final

# Package Imports
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from udl.errors import ErrorCode, ErrorInfo

BODY_LIMIT_AUTH: Final = 64 * 1024
BODY_LIMIT_OTHER: Final = 4 * 1024 * 1024
BODY_MEMORY_CAP: Final = 64 * 1024 * 1024


def limit_for_path(path: str) -> int:
    """The body limit for a request path: 64 KB without a credential, 4 MB elsewhere."""
    if path.startswith(("/auth/", "/oauth/")) or path == "/session" or path.startswith("/session/"):
        return BODY_LIMIT_AUTH
    return BODY_LIMIT_OTHER


def _limit_name(limit: int) -> str:
    if limit == BODY_LIMIT_AUTH:
        return "64 KB"
    return "4 MB"


class _BodyTooLarge(BaseException):
    """Raised through the app's body read; not an Exception, so FastAPI's own error handler
    cannot turn it into a 500 before this middleware answers 413."""


class _OverCapacity(BaseException):
    """Raised when the bodies being held would go over the server's shared memory cap."""


class BodyLimit:
    """An ASGI middleware that bounds every HTTP request's body (lifespan and WebSockets pass
    through). It is outside every other middleware and route, so no route can be forgotten."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self._in_use = 0

    @property
    def held_bytes(self) -> int:
        """How many bytes above the free 64 KB this middleware is holding right now."""
        return self._in_use

    async def _refuse(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        name = _limit_name(limit)
        info = ErrorInfo(
            code=ErrorCode.REQUEST_TOO_LARGE,
            message=f"This request's body is larger than the {name} allowed here",
            hint=f"Send at most {name}.",
        )
        response = JSONResponse(
            info.model_dump(mode="json"),
            status_code=413,
            headers={"Connection": "close"},
        )
        await response(scope, receive, send)

    async def _busy(self, scope: Scope, receive: Receive, send: Send) -> None:
        info = ErrorInfo(
            code=ErrorCode.SERVER_BUSY,
            message="udl is holding as much request body as it can right now; try again",
            hint="Retry in a second.",
        )
        response = JSONResponse(
            info.model_dump(mode="json"),
            status_code=503,
            headers={"Connection": "close", "Retry-After": "1"},
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for_path(scope.get("path", ""))
        headers = Headers(scope=scope)
        declared = headers.get("content-length")
        if declared is not None:
            try:
                length = int(declared.strip())
            except ValueError:
                length = None
            if length is not None and length > limit:
                await self._refuse(scope, receive, send, limit)
                return
        total = 0
        counted = 0
        started = False
        overflowed = False
        over_capacity = False

        def release() -> None:
            nonlocal counted
            if counted:
                self._in_use -= counted
                counted = 0

        async def limited_receive() -> Message:
            nonlocal total, counted, overflowed, over_capacity
            if overflowed:
                raise _BodyTooLarge
            if over_capacity:
                raise _OverCapacity
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > limit:
                    overflowed = True
                    release()
                    raise _BodyTooLarge
                # (Bodies up to 64 KB are never counted; only what is above that counts
                # against the shared cap.)
                now_counted = max(total - BODY_LIMIT_AUTH, 0)
                delta = now_counted - counted
                if delta > 0 and self._in_use + delta > BODY_MEMORY_CAP:
                    over_capacity = True
                    release()
                    raise _OverCapacity
                if delta:
                    self._in_use += delta
                    counted = now_counted
            return message

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracked_send)
        except _BodyTooLarge:
            if started:
                # (The answer has already started: there is no room for a 413, so the
                # connection just ends.)
                return
            await self._refuse(scope, receive, send, limit)
        except _OverCapacity:
            if started:
                return
            await self._busy(scope, receive, send)
        finally:
            release()

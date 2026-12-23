"""Request body limits (61.8): a request's body is bounded before it is kept in memory.

Routes that need no credential (`/auth/*`, `/session*`, `/oauth/*`) allow 64 KB; every other
route allows 4 MB once the caller is known. The first 64 KB of a body are free; before a request
may hold more, udl asks whether it knows the caller (a 401 with Connection: close otherwise). A
Content-Length over the limit is refused before a byte is read; without one (or with a wrong
one), the bytes are counted while they are read and the reading stops at the limit.
"""

# System Imports
from collections.abc import Awaitable, Callable
from typing import Final, TypeGuard

# Package Imports
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Local Imports
from udl.errors import RequestTooLarge, ServerBusy, Unauthorized
from udl.interfaces.security import API_KEY_HEADER

BODY_LIMIT_AUTH: Final = 64 * 1024
BODY_LIMIT_OTHER: Final = 4 * 1024 * 1024
BODY_MEMORY_CAP: Final = 64 * 1024 * 1024


def limit_for_path(path: str) -> int:
    """The body limit for a request path: 64 KB without a credential, 4 MB elsewhere."""
    if (
        path.startswith("/auth/")
        or path.startswith("/oauth/")
        or path == "/session"
        or path.startswith("/session/")
    ):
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


class _UnknownCaller(BaseException):
    """Raised when a request that would hold more than 64 KB has no credential udl knows."""


def _is_group(error: BaseException) -> TypeGuard[BaseExceptionGroup[BaseException]]:
    return isinstance(error, BaseExceptionGroup)


def _body_error(error: BaseException) -> BaseException | None:
    """The body-limit error in `error`, unwrapping a (Base)ExceptionGroup whose every error is
    one; None when there is none or the group also holds another error."""
    if isinstance(error, (_BodyTooLarge, _OverCapacity, _UnknownCaller)):
        return error
    if _is_group(error):
        found: list[BaseException] = []
        for item in error.exceptions:
            inner = _body_error(item)
            if inner is None:
                return None
            found.append(inner)
        if found:
            return found[0]
    return None


class BodyLimit:
    """An ASGI middleware that bounds every HTTP request's body (lifespan and WebSockets pass
    through). It is outside every other middleware and route, so no route can be forgotten."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        caller_known: Callable[[Scope], Awaitable[bool]] | None = None,
        memory_cap: int = BODY_MEMORY_CAP,
    ) -> None:
        self.app = app
        self._caller_known = caller_known
        self._memory_cap = memory_cap
        self._in_use = 0

    @property
    def held_bytes(self) -> int:
        """How many bytes above the free 64 KB this middleware is holding right now."""
        return self._in_use

    async def _refuse(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        name = _limit_name(limit)
        info = RequestTooLarge(
            f"This request's body is larger than the {name} allowed here",
            hint=f"Send at most {name}.",
        ).to_info()
        response = JSONResponse(
            info.model_dump(mode="json"),
            status_code=413,
            headers={"Connection": "close"},
        )
        await response(scope, receive, send)

    async def _busy(self, scope: Scope, receive: Receive, send: Send) -> None:
        info = ServerBusy(
            "udl is holding as much request body as it can right now; try again",
            hint="Retry in a second.",
        ).to_info()
        response = JSONResponse(
            info.model_dump(mode="json"),
            status_code=503,
            headers={"Connection": "close", "Retry-After": "1"},
        )
        await response(scope, receive, send)

    async def _unauthorized(self, scope: Scope, receive: Receive, send: Send) -> None:
        info = Unauthorized(
            "This request would hold more than 64 KB of body, so it needs a credential udl knows",
            hint="Send the API key, a personal or agent token, or sign in with a session cookie.",
        ).to_info()
        response = JSONResponse(
            info.model_dump(mode="json"),
            status_code=401,
            headers={"Connection": "close", "WWW-Authenticate": API_KEY_HEADER},
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for_path(scope.get("path", ""))
        headers = Headers(scope=scope)
        declared = headers.get("content-length")
        declared_length: int | None = None
        if declared is not None:
            try:
                length = int(declared.strip())
            except ValueError:
                length = None
            if length is not None and length > limit:
                await self._refuse(scope, receive, send, limit)
                return
            declared_length = length
        total = 0
        counted = 0
        started = False
        overflowed = False
        over_capacity = False
        caller_checked = False
        caller_ok = False

        def release() -> None:
            nonlocal counted
            if counted:
                self._in_use -= counted
                counted = 0

        async def check_caller() -> None:
            nonlocal caller_checked, caller_ok
            if caller_checked:
                if not caller_ok:
                    release()
                    raise _UnknownCaller
                return
            caller_checked = True
            if self._caller_known is None or await self._caller_known(scope):
                caller_ok = True
                return
            release()
            raise _UnknownCaller

        async def limited_receive() -> Message:
            nonlocal total, counted, overflowed, over_capacity
            if overflowed:
                raise _BodyTooLarge
            if over_capacity:
                raise _OverCapacity
            if (
                declared_length is not None
                and declared_length > BODY_LIMIT_AUTH
                and limit > BODY_LIMIT_AUTH
            ):
                await check_caller()
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > limit:
                    overflowed = True
                    release()
                    raise _BodyTooLarge
                if limit > BODY_LIMIT_AUTH and total > BODY_LIMIT_AUTH:
                    await check_caller()
                # (Bodies up to 64 KB are never counted; only what is above that counts
                # against the shared cap.)
                now_counted = max(total - BODY_LIMIT_AUTH, 0)
                delta = now_counted - counted
                if delta > 0 and self._in_use + delta > self._memory_cap:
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
            kind: type[BaseException] | None = None
            try:
                await self.app(scope, limited_receive, tracked_send)
            except BaseException as exc:
                found = _body_error(exc)
                if found is None:
                    raise
                kind = type(found)
                # (Break the frame -> exception -> traceback -> frame cycle before the response
                # is awaited, so a refused body's frames are freed at once.)
                exc = None
                found = None
            if kind is not None:
                if started:
                    # (The answer has already started: there is no room for another, so the
                    # connection just ends.)
                    return
                if issubclass(kind, _BodyTooLarge):
                    await self._refuse(scope, receive, send, limit)
                elif issubclass(kind, _OverCapacity):
                    await self._busy(scope, receive, send)
                else:
                    await self._unauthorized(scope, receive, send)
        finally:
            release()

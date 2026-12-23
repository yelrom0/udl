"""
-------------
- events.py -
-------------

/events/stream: what happens, as it happens (server-sent events), for the web UI and any client
that wants to follow events and runs live

/orch/sessions/{session}/stream: one agent session, as it happens (27.9): the same notices, kept
to the session's own, so a client watching a turn does not sift every event udl has.

/orch/chats/{chat}/stream: one of a person's chats, as it happens (27.11): the same, kept to the
chat's own.
"""

# System Imports
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing
from typing import Annotated
from uuid import UUID

# Package Imports
from fastapi import APIRouter, Depends, Query, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

# Local Imports
from udl.automations.bus import BusNotice, NoticeKind
from udl.automations.models import EventInfo, RunInfo
from udl.core.contracts import PermissionService
from udl.interfaces.api.deps import ServiceDep
from udl.interfaces.streams import guarded_stream, stream_permission

router = APIRouter(tags=["events"])


async def _session_stream_resource(request: Request, service: PermissionService) -> str:
    """The project of the session a stream names, or the workspace when it has none."""
    from udl.people.policy import WORKSPACE
    from udl.plugins.apps.base import AppRecords
    from udl.plugins.apps.orch.records import AgentSession

    session = await AppRecords(service.db).get(AgentSession, request.path_params["session"])
    if session is not None and session.project:
        return f"project:{session.project}"
    return WORKSPACE


@router.get(
    "/events/stream",
    response_class=EventSourceResponse,
    operation_id="events_stream",
    summary="What happens, as it happens: events and runs.",
    description="Server-sent events, from now on: `event` (an EventInfo) for each event as it "
    "is stored and as it is dispatched, `run` (a RunInfo) for each change to a run, and "
    "`lagged` when this client fell behind and missed some (reload what it shows). A comment "
    "every 15 seconds keeps the connection open. The stream is live only: a client that "
    "reconnects reloads its lists rather than resuming.",
    dependencies=[Depends(stream_permission("events.read"))],
)
async def events_stream(
    request: Request,
    service: ServiceDep,
    types: Annotated[
        str, Query(description="Only events whose type this glob matches (e.g. gmail.*).")
    ] = "*",
    runs: Annotated[bool, Query(description="Send the runs' changes too.")] = True,
) -> AsyncIterable[ServerSentEvent]:
    async def notices() -> AsyncGenerator[ServerSentEvent]:
        async with aclosing(service.bus.notices(types=types, runs=runs)) as found:
            async for notice in found:
                yield _sent(notice)

    async for sent in guarded_stream(request, service, "events.read", notices()):
        yield sent


@router.get(
    "/orch/sessions/{session}/stream",
    response_class=EventSourceResponse,
    operation_id="orch_session_stream",
    summary="One agent's session, as it happens.",
    description="Server-sent events, from now on, of one session's own: `event` (an EventInfo) "
    "for each `orch.session.*` event it published — that it started, each thing its runner said, "
    "and that it failed or ended. A limit is `orch.agent.limited` (the agent's, not the "
    "session's), so it is not on this stream: the session's state and `limited_until` are. Live "
    "only: a client that reconnects reloads the transcript (`orch_get_session`) rather than "
    "resuming.",
    dependencies=[
        Depends(stream_permission("sessions.read", resource_for=_session_stream_resource))
    ],
)
async def orch_session_stream(
    request: Request, service: ServiceDep, session: UUID
) -> AsyncIterable[ServerSentEvent]:
    async def notices() -> AsyncGenerator[ServerSentEvent]:
        async with aclosing(service.bus.notices(types="orch.session.*", runs=False)) as found:
            async for notice in found:
                if notice.event is None or notice.event.data.get("session") != str(session):
                    continue
                yield _sent(notice)

    async for sent in guarded_stream(
        request,
        service,
        "sessions.read",
        notices(),
        resource_for=_session_stream_resource,
    ):
        yield sent


@router.get(
    "/orch/chats/{chat}/stream",
    response_class=EventSourceResponse,
    operation_id="orch_chat_stream",
    summary="One chat, as it happens.",
    description="Server-sent events, from now on, of one chat's own: `event` (an EventInfo) for "
    "each `orch.chat.*` event it published — that it started, each thing its harness said, what "
    "it asked to do, and that it answered, failed or ended. Live only: a client that reconnects "
    "reloads the chat (`orch_chat_get`) rather than resuming.",
    dependencies=[Depends(stream_permission("orch.read"))],
)
async def orch_chat_stream(
    request: Request, service: ServiceDep, chat: UUID
) -> AsyncIterable[ServerSentEvent]:
    async def notices() -> AsyncGenerator[ServerSentEvent]:
        async with aclosing(service.bus.notices(types="orch.chat.*", runs=False)) as found:
            async for notice in found:
                if notice.event is None or notice.event.data.get("chat") != str(chat):
                    continue
                yield _sent(notice)

    async for sent in guarded_stream(request, service, "orch.read", notices()):
        yield sent


def _sent(notice: BusNotice) -> ServerSentEvent:
    """A notice, as the server-sent event it is."""
    if notice.event is not None:
        return ServerSentEvent(event="event", data=EventInfo.of(notice.event))
    if notice.run is not None:
        return ServerSentEvent(event="run", data=RunInfo.of(notice.run))
    return ServerSentEvent(event=NoticeKind.LAGGED, data={"lagged": True})

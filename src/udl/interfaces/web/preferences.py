"""
-----------------
- preferences.py -
-----------------

What the web UI remembers (45.6), kept in udl: a signed-in person's preferences in the hub's
database (PersonPreference, by user_id), and the owner's on the primary connection
(UIPreference). Only the browser reads and writes them, through `/session/preferences`.
"""

# System Imports
import asyncio
import json
import re
from typing import Final

# Package Imports
from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

# Local Imports
from udl.config import Settings
from udl.db.manager import DBManager
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import DatabaseError, DuplicateKey, NotAllowed
from udl.hub.records import Workspace, WorkspaceStatus
from udl.interfaces.security import no_tokens
from udl.interfaces.web.records import UIPreference
from udl.interfaces.web.sessions import authenticate, tokens_for_request
from udl.people.principals import PrincipalKind, current_principal
from udl.people.records import PREFERENCE_KEY_PATTERN, Membership, PersonPreference

MAX_KEYS: Final = 100
"""How many preferences one person (or the owner) may keep."""

MAX_VALUE_BYTES: Final = 16 * 1024
"""The largest value one preference may have, as JSON, in bytes."""

_TRIES: Final = 4


def _check_key(key: str) -> None:
    if re.fullmatch(PREFERENCE_KEY_PATTERN, key) is None:
        raise ValueError("A preference key is 1 to 80 lowercase letters, digits, '.', '_' or '-'")


class PreferenceBody(BaseModel):
    """The body of `PUT /session/preferences/{key}`."""

    model_config = ConfigDict(extra="forbid")

    value: JsonObject


def _check_value(value: JsonObject) -> None:
    try:
        encoded = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise ValueError("A preference value must be JSON") from error
    if len(encoded) > MAX_VALUE_BYTES:
        raise ValueError(f"A preference value is at most {MAX_VALUE_BYTES} bytes of JSON")


class Preferences:
    """One signed-in browser's web UI preferences. It chooses the record kind by who is signed
    in: a person's are PersonPreference in the hub's database, the owner's are UIPreference on
    the primary connection."""

    def __init__(self, db: DBManager, *, hub: DBManager | None = None) -> None:
        self.db = db
        self.hub = hub

    def _kind(
        self,
    ) -> tuple[type[PersonPreference] | type[UIPreference], DBManager, dict[str, object]]:
        principal = current_principal.get()
        if principal is None:
            raise NotAllowed("Preferences need a signed-in browser")
        if principal.kind is PrincipalKind.USER:
            if principal.user_id is None:
                raise NotAllowed("A person's preferences need their account")
            if self.hub is None:
                raise NotAllowed(
                    "This udl has no people accounts",
                    hint="A person's preferences are kept in the hub's database.",
                )
            return PersonPreference, self.hub, {"user_id": principal.user_id}
        if principal.kind is PrincipalKind.OWNER:
            return UIPreference, self.db, {}
        raise NotAllowed("Preferences are only for a signed-in browser")

    async def all(self) -> dict[str, JsonObject]:
        """Every preference this browser has, as {key: value}."""
        kind, db, where = self._kind()
        found = await db.list_records(kind, RecordQuery(where=where))
        return {record.key: record.value for record in sorted(found, key=lambda one: one.key)}

    async def set(self, key: str, value: JsonObject) -> None:
        """Store one preference (replacing it when it is there)."""
        _check_key(key)
        _check_value(value)
        kind, db, where = self._kind()
        for _ in range(_TRIES):
            found = await db.list_records(kind, RecordQuery(where={**where, "key": key}, limit=1))
            if found:
                old = found[0]
                if await db.swap_record(old, old.model_copy(update={"value": value})):
                    return
                continue
            if len(await db.list_records(kind, RecordQuery(where=where))) >= MAX_KEYS:
                raise ValueError(f"At most {MAX_KEYS} preferences may be kept")
            record = kind.model_validate({**where, "key": key, "value": value})
            try:
                saved = await db.upsert_record(record)
            except DuplicateKey:
                continue
            ordered = sorted(
                await db.list_records(kind, RecordQuery(where=where)),
                key=lambda one: (one.created_at, one.id),
            )
            if len(ordered) > MAX_KEYS:
                # (Another request inserted at the same time. The one past the 100th withdraws
                # its own record; the one inside the 100 lets that happen before deciding.)
                if any(one.id == saved.id for one in ordered[MAX_KEYS:]):
                    await db.delete_record(kind, saved.id)
                    raise ValueError(f"At most {MAX_KEYS} preferences may be kept")
                await asyncio.sleep(0)
                ordered = sorted(
                    await db.list_records(kind, RecordQuery(where=where)),
                    key=lambda one: (one.created_at, one.id),
                )
                if len(ordered) > MAX_KEYS:
                    await db.delete_record(kind, saved.id)
                    raise ValueError(f"At most {MAX_KEYS} preferences may be kept")
            return
        raise DatabaseError("A preference could not be saved after several tries")

    async def forget(self, key: str) -> None:
        """Remove one preference (one that is not there is nothing to do)."""
        _check_key(key)
        kind, db, where = self._kind()
        found = await db.list_records(kind, RecordQuery(where={**where, "key": key}))
        for record in found:
            await db.delete_record(kind, record.id)


def _preferences_for(request: Request) -> Preferences:
    service = request.app.state.service
    workspace_services = getattr(request.app.state, "workspace_services", None)
    hub = workspace_services.hub if workspace_services is not None else None
    return Preferences(service.db, hub=hub)


def add_preference_routes(app: FastAPI, settings: Settings) -> None:
    """`GET /session/preferences`, `PUT /session/preferences/{key}` and
    `DELETE /session/preferences/{key}` on `app`: only a signed-in browser (a person's cookie,
    the owner's cookie, or an open standalone udl), with the same checks as other browser
    writes. No operation, CLI command or MCP tool."""

    async def signed_in(request: Request) -> None:
        principal = await authenticate(settings, request, tokens=tokens_for_request(request))
        if principal.kind not in (PrincipalKind.OWNER, PrincipalKind.USER):
            raise NotAllowed(
                "Preferences are only for a signed-in browser",
                hint="Sign in to the web UI, or use the owner's API key.",
            )

    async def list_preferences(request: Request) -> Response:
        await signed_in(request)
        return JSONResponse(await _preferences_for(request).all())

    async def list_workspaces(request: Request) -> Response:
        """The workspaces this signed-in caller may open, sorted, and what each old name of a
        renamed one (`renamed`) leads to."""
        await signed_in(request)
        workspace_services = getattr(request.app.state, "workspace_services", None)
        if workspace_services is None:
            return JSONResponse({"workspaces": ["default"], "renamed": {}})
        hub = workspace_services.hub
        records = await hub.list_records(Workspace, RecordQuery(where={}))
        active = sorted(
            record.name for record in records if record.status is WorkspaceStatus.ACTIVE
        )
        principal = current_principal.get()
        if (
            principal is not None
            and principal.kind is PrincipalKind.USER
            and not principal.hub_admin
        ):
            memberships = await hub.list_records(
                Membership, RecordQuery(where={"user": principal.name})
            )
            allowed = {membership.workspace for membership in memberships}
            active = [name for name in active if name in allowed]
        renamed = {
            former: record.name
            for record in records
            if record.name in active
            for former in record.former_names
        }
        return JSONResponse({"workspaces": active, "renamed": renamed})

    async def set_preference(request: Request) -> Response:
        await signed_in(request)
        key = request.path_params["key"]
        try:
            body = PreferenceBody.model_validate(await request.json())
        except ValueError:
            return JSONResponse({"detail": 'A preference is {"value": {...}}'}, 400)
        try:
            await _preferences_for(request).set(key, body.value)
        except ValueError as error:
            return JSONResponse({"detail": str(error)}, 400)
        return Response(status_code=204)

    async def forget_preference(request: Request) -> Response:
        await signed_in(request)
        key = request.path_params["key"]
        try:
            await _preferences_for(request).forget(key)
        except ValueError as error:
            return JSONResponse({"detail": str(error)}, 400)
        return Response(status_code=204)

    for route in (
        Route("/session/workspaces", no_tokens(list_workspaces), methods=["GET"]),
        Route("/session/preferences", no_tokens(list_preferences), methods=["GET"]),
        Route("/session/preferences/{key}", no_tokens(set_preference), methods=["PUT"]),
        Route("/session/preferences/{key}", no_tokens(forget_preference), methods=["DELETE"]),
    ):
        app.router.routes.insert(0, route)

"""62.12: sign-ins follow the rights of every other credential."""

# System Imports
import hashlib
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from support.clock import FakeClock
from support.interfaces import Harness
from udl.errors import NotAllowed
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import PersonSession
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.registry import APPS

SIGN_IN_OPERATIONS = (
    "orch_add_sign_in",
    "orch_rename_sign_in",
    "orch_remove_sign_in",
    "orch_runner_login",
    "orch_runner_login_reply",
    "orch_runner_logout",
)

BROWSER_ONLY = {
    "orch_add_sign_in",
    "orch_remove_sign_in",
    "orch_runner_login",
    "orch_runner_login_reply",
    "orch_runner_logout",
}


async def _browser(harness: Harness, clock: FakeClock, *, admin: bool) -> Principal:
    sid = uuid4()
    now = clock.now()
    await harness.db.upsert_record(
        PersonSession(
            id=sid,
            user="alice" if admin else "bob",
            user_id=uuid4(),
            token_hash=hashlib.sha256(sid.bytes).hexdigest(),
            expires_at=now + timedelta(hours=12),
            last_seen_at=now,
            confirmed_at=now,
        )
    )
    return Principal(
        kind=PrincipalKind.USER,
        name="alice" if admin else "bob",
        hub_admin=admin,
        scopes=None,
        credential=str(sid),
    )


async def test_sign_in_hints_are_the_hints_of_a_credential(tmp_path: Path) -> None:
    harness = Harness(tmp_path, clock=FakeClock())
    harness.registry.register(APPS, Orch)
    async with harness.service() as service:
        hints = {name: service.operations.get(name).hints for name in SIGN_IN_OPERATIONS}
    for name in BROWSER_ONLY:
        assert hints[name].admin is True, name
        assert hints[name].browser_only is True, name
    for name in (*BROWSER_ONLY - {"orch_runner_logout"}, "orch_rename_sign_in"):
        assert hints[name].mcp is False, name
    assert hints["orch_rename_sign_in"].admin is True
    assert hints["orch_rename_sign_in"].browser_only is False


async def test_sign_in_operations_follow_credential_rights(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = Harness(tmp_path, clock=clock)
    harness.registry.register(APPS, Orch)
    async with harness.service() as service:
        service.hub_db = harness.db
        admin_browser = await _browser(harness, clock, admin=True)
        member_browser = await _browser(harness, clock, admin=False)
        admin_token = Principal(
            kind=PrincipalKind.USER,
            name="alice",
            hub_admin=True,
            scopes=frozenset({"read", "write", "admin"}),
        )
        member_token = Principal(
            kind=PrincipalKind.USER,
            name="bob",
            hub_admin=False,
            scopes=frozenset({"read", "write"}),
        )
        agent = Principal(kind=PrincipalKind.AGENT, name="worker", role="reviewer")
        for name in SIGN_IN_OPERATIONS:
            # (A personal token never signs in, adds, signs out or removes a sign-in.)
            token = current_principal.set(
                admin_token if name != "orch_rename_sign_in" else member_token
            )
            try:
                with pytest.raises(NotAllowed):
                    await service.call(name, {})
            finally:
                current_principal.reset(token)
            # (An agent's token never does either.)
            token = current_principal.set(agent)
            try:
                with pytest.raises(NotAllowed):
                    await service.call(name, {})
            finally:
                current_principal.reset(token)
            # (A member in a browser may not either.)
            token = current_principal.set(member_browser)
            try:
                with pytest.raises(NotAllowed, match=r"orch\.admin"):
                    await service.call(name, {})
            finally:
                current_principal.reset(token)
            # (An admin in a browser gets past the rights and the request's own checks.)
            token = current_principal.set(admin_browser)
            try:
                with pytest.raises(ValidationError):
                    await service.call(name, {})
            finally:
                current_principal.reset(token)
        # (An admin's personal token still cannot use a browser-only sign-in operation.)
        token = current_principal.set(admin_token)
        try:
            with pytest.raises(NotAllowed, match="is done in a browser"):
                await service.call("orch_add_sign_in", {})
        finally:
            current_principal.reset(token)

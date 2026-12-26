"""Whoever is marked `browser_only` refuses a token, an agent and a chat, whichever plugin it is of."""  # noqa: E501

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
from udl.errors import ConfirmationRequired, NotAllowed, UDLError
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.people.records import PersonSession
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import INTEGRATIONS

NOT_IN_A_BROWSER = {
    "a hub admin's token": Principal(
        kind=PrincipalKind.USER,
        name="alice",
        hub_admin=True,
        scopes=frozenset({"read", "write", "admin"}),
    ),
    "an agent": Principal(kind=PrincipalKind.AGENT, name="worker", role="reviewer"),
    "a chat": Principal(kind=PrincipalKind.CHAT, name="user:alice"),
}


@pytest.mark.parametrize("who", list(NOT_IN_A_BROWSER))
async def test_every_browser_only_operation_of_a_service_is_refused_outside_a_browser(
    tmp_path: Path, who: str
) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    async with harness.service() as service:
        marked = [op.name for op in service.operations if op.hints.browser_only]
        assert "github_make_signing_key" in marked  # (the loop is never empty)
        token = current_principal.set(NOT_IN_A_BROWSER[who])
        try:
            for name in marked:
                # (Before its request is even read: an empty one is refused the same way.)
                with pytest.raises(NotAllowed, match="is done in a browser"):
                    await service.call(name, {})
        finally:
            current_principal.reset(token)


async def _person_session(
    harness: Harness, clock: FakeClock, *, confirmed: bool
) -> tuple[Principal, str]:
    sid = uuid4()
    now = clock.now()
    await harness.db.upsert_record(
        PersonSession(
            id=sid,
            user="alice",
            user_id=uuid4(),
            token_hash=hashlib.sha256(sid.bytes).hexdigest(),
            expires_at=now + timedelta(hours=12),
            last_seen_at=now,
            confirmed_at=now if confirmed else now - timedelta(minutes=11),
        )
    )
    who = Principal(
        kind=PrincipalKind.USER,
        name="alice",
        hub_admin=True,
        scopes=None,
        credential=str(sid),
    )
    return who, str(sid)


async def test_old_confirmation_refuses_every_browser_only_operation_and_makes_no_key(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    harness = Harness(tmp_path, clock=clock)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    async with harness.service() as service:
        service.hub_db = harness.db
        who, _ = await _person_session(harness, clock, confirmed=False)
        marked = [op.name for op in service.operations if op.hints.browser_only]
        token = current_principal.set(who)
        try:
            for name in marked:
                with pytest.raises(ConfirmationRequired):
                    await service.call(name, {})
        finally:
            current_principal.reset(token)
        refs = await service.secrets.list()
        assert not [ref for ref in refs if "signing-key" in str(ref)]


async def test_a_recent_confirmation_is_not_refused_for_confirmation(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = Harness(tmp_path, clock=clock)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    async with harness.service() as service:
        service.hub_db = harness.db
        who, _ = await _person_session(harness, clock, confirmed=True)
        token = current_principal.set(who)
        try:
            with pytest.raises((UDLError, ValidationError)) as caught:
                await service.call("github_make_signing_key", {"account": "github:one"})
        finally:
            current_principal.reset(token)
        assert not isinstance(caught.value, ConfirmationRequired)


async def test_the_owner_is_not_asked_to_confirm(tmp_path: Path) -> None:
    clock = FakeClock()
    harness = Harness(tmp_path, clock=clock)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    async with harness.service() as service:
        service.hub_db = harness.db
        owner = Principal(kind=PrincipalKind.OWNER, name="owner")
        token = current_principal.set(owner)
        try:
            with pytest.raises((UDLError, ValidationError)) as caught:
                await service.call("github_make_signing_key", {"account": "github:one"})
        finally:
            current_principal.reset(token)
        assert not isinstance(caught.value, ConfirmationRequired)

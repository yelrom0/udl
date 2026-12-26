"""A GitHub account's signing key: made and removed by a person, read by who may see it."""

# System Imports
import json
import logging
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.github import BASE, TOKEN, FakeGitHub
from support.interfaces import Harness
from udl.core.operations import Caller, current_caller
from udl.core.service import UDLService
from udl.db.records import RECORD_KINDS, RecordQuery
from udl.errors import NotAllowed
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.integrations.base import ConnectMethod
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import INTEGRATIONS

REPO = "acme/widgets"


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    fake = FakeGitHub()
    clock = FakeClock()
    fake.now = clock.now
    harness = Harness(tmp_path, clock=clock)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    harness.http = fake.http()
    async with harness.service() as found:
        for name in ("one", "two"):
            await found.connect_account(
                ConnectAccountRequest(
                    integration="github",
                    name=name,
                    method=ConnectMethod.TOKENS,
                    tokens={"token": SecretStr(TOKEN)},
                    options={"repos": [REPO], "api_url": BASE},
                )
            )
        yield found


async def test_a_key_is_made_and_its_public_half_shown(service: UDLService) -> None:
    before = await service.call("github_signing_key", {"account": "github:one"})
    assert before.model_dump()["public_key"] is None

    made = await service.call("github_make_signing_key", {"account": "github:one"})
    shown = await service.call("github_signing_key", {"account": "github:one"})

    assert str(made.model_dump()["public_key"]).startswith("ssh-ed25519 AAAA")
    assert shown == made
    assert "private" not in shown.model_dump_json().lower()


async def test_an_existing_key_is_replaced_only_when_asked(service: UDLService) -> None:
    first = await service.call("github_make_signing_key", {"account": "github:one"})
    with pytest.raises(NotAllowed, match="already"):
        await service.call("github_make_signing_key", {"account": "github:one"})
    second = await service.call(
        "github_make_signing_key", {"account": "github:one", "replace": True}
    )
    assert second.model_dump()["public_key"] != first.model_dump()["public_key"]


@pytest.mark.parametrize("name", ["github_make_signing_key", "github_remove_signing_key"])
async def test_an_agent_makes_and_removes_no_key(service: UDLService, name: str) -> None:
    token = current_principal.set(
        Principal(kind=PrincipalKind.AGENT, name="worker", role="implementer")
    )
    try:
        with pytest.raises(NotAllowed):
            await service.call(name, {"account": "github:one"})
    finally:
        current_principal.reset(token)


async def test_two_accounts_have_two_different_keys(service: UDLService) -> None:
    one = await service.call("github_make_signing_key", {"account": "github:one"})
    two = await service.call("github_make_signing_key", {"account": "github:two"})
    assert one.model_dump()["public_key"] != two.model_dump()["public_key"]


async def test_removing_leaves_no_key_and_removing_twice_is_no_error(service: UDLService) -> None:
    await service.call("github_make_signing_key", {"account": "github:one"})
    await service.call("github_remove_signing_key", {"account": "github:one"})
    found = await service.call("github_signing_key", {"account": "github:one"})
    assert found.model_dump()["public_key"] is None
    await service.call("github_remove_signing_key", {"account": "github:one"})
    assert not [ref for ref in await service.secrets.list() if "signing-key" in str(ref)]


async def test_a_token_account_without_a_key_is_not_told_to_delete_one(
    service: UDLService,
) -> None:
    done = await service.call("disconnect_account", {"account": "github:two"})
    note = str(done.model_dump().get("notice") or "").lower()
    assert "signing key" not in note


async def test_the_disconnect_note_links_to_the_accounts_own_github(
    service: UDLService,
) -> None:
    await service.call("github_make_signing_key", {"account": "github:one"})
    await service.set_account(
        SetAccountRequest(
            account="github:one", options={"api_url": "https://ghe.example.com/api/v3"}
        )
    )
    done = await service.call("disconnect_account", {"account": "github:one"})
    note = str(done.model_dump().get("notice") or "")
    assert "https://ghe.example.com/settings/ssh" in note


async def test_disconnecting_deletes_the_key_and_says_to_delete_it_on_github(
    service: UDLService,
) -> None:
    await service.call("github_make_signing_key", {"account": "github:one"})
    done = await service.call("disconnect_account", {"account": "github:one"})
    note = str(done.model_dump().get("notice") or "").lower()
    assert "github" in note
    assert "delete" in note
    assert not [ref for ref in await service.secrets.list() if "signing-key" in str(ref)]


async def test_two_makes_at_once_leave_one_key_and_refuse_the_other(service: UDLService) -> None:
    import asyncio

    first, second = await asyncio.gather(
        service.call("github_make_signing_key", {"account": "github:one"}),
        service.call("github_make_signing_key", {"account": "github:one"}),
        return_exceptions=True,
    )
    found = [one for one in (first, second) if not isinstance(one, BaseException)]
    failed = [one for one in (first, second) if isinstance(one, NotAllowed)]
    assert len(found) == 1
    assert len(failed) == 1
    shown = await service.call("github_signing_key", {"account": "github:one"})
    assert shown.model_dump()["public_key"] == found[0].model_dump()["public_key"]


async def test_an_unreadable_stored_key_is_an_error_without_its_content(
    service: UDLService,
) -> None:
    from pydantic import SecretStr

    from udl.errors import PluginFailed
    from udl.plugins.secrets.base import SecretRef

    account = await service.accounts.get("github:one")
    assert account is not None
    await service.secrets.set(
        SecretRef.of("accounts", account.id, "signing-key"), SecretStr("not json secret-text")
    )
    with pytest.raises(PluginFailed) as caught:
        await service.call("github_signing_key", {"account": "github:one"})
    assert "secret-text" not in str(caught.value)


MAKE = "github_make_signing_key"
REMOVE = "github_remove_signing_key"


def _people() -> dict[str, Principal]:
    return {
        "a token": Principal(
            kind=PrincipalKind.USER,
            name="alice",
            hub_admin=True,
            scopes=frozenset({"read", "write", "admin"}),
        ),
        "a chat": Principal(kind=PrincipalKind.CHAT, name="user:alice"),
        "an implementer": Principal(kind=PrincipalKind.AGENT, name="worker", role="implementer"),
        "a manager": Principal(kind=PrincipalKind.AGENT, name="boss", role="manager"),
        "a reviewer": Principal(kind=PrincipalKind.AGENT, name="judge", role="reviewer"),
    }


@pytest.mark.parametrize("who", list(_people()))
async def test_only_a_person_in_the_browser_makes_replaces_and_removes_a_key(
    service: UDLService, who: str
) -> None:
    made = await service.call(MAKE, {"account": "github:one"})  # (the server's own key may)
    token = current_principal.set(_people()[who])
    try:
        for name, body in (
            (MAKE, {"account": "github:two"}),
            (MAKE, {"account": "github:one", "replace": True}),
            (REMOVE, {"account": "github:one"}),
        ):
            with pytest.raises(NotAllowed):
                await service.call(name, body)
    finally:
        current_principal.reset(token)
    assert await service.call("github_signing_key", {"account": "github:one"}) == made
    two = await service.call("github_signing_key", {"account": "github:two"})
    assert two.model_dump()["public_key"] is None


@pytest.mark.parametrize("caller", [Caller.MCP, Caller.AUTOMATION])
async def test_mcp_and_automations_make_no_key(service: UDLService, caller: Caller) -> None:
    token = current_caller.set(caller)
    try:
        for name in (MAKE, REMOVE):
            with pytest.raises(NotAllowed):
                await service.call(name, {"account": "github:one"})
    finally:
        current_caller.reset(token)


async def test_the_private_half_is_in_no_record_event_log_error_or_answer(
    service: UDLService, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    said: list[str] = []
    private: list[str] = []

    async def keep() -> None:
        account = await service.accounts.get("github:one")
        kept = await service.accounts.kept_secret(account, "signing-key")
        assert kept is not None
        text = json.loads(kept)["private_key"]
        private.extend(line for line in text.splitlines() if line and not line.startswith("-----"))

    said.append((await service.call(MAKE, {"account": "github:one"})).model_dump_json())
    await keep()
    with pytest.raises(NotAllowed) as caught:
        await service.call(MAKE, {"account": "github:one"})
    said.append(repr(caught.value))
    again = await service.call(MAKE, {"account": "github:one", "replace": True})
    said.append(again.model_dump_json())
    await keep()
    said.append(
        (await service.call("github_signing_key", {"account": "github:one"})).model_dump_json()
    )
    said.append((await service.call(REMOVE, {"account": "github:one"})).model_dump_json())
    said.append((await service.call(MAKE, {"account": "github:one"})).model_dump_json())
    await keep()
    said.append(str(await service.call("disconnect_account", {"account": "github:one"})))
    for kind in RECORD_KINDS.values():
        for one in await service.db.list_records(kind, RecordQuery()):
            said.append(one.model_dump_json())
    everything = "\n".join([*said, caplog.text])

    assert len(private) >= 9  # (three keys, each of several lines)
    for line in private:
        assert line not in everything, line[:12]

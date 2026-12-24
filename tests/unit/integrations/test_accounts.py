"""
--------------------
- test_accounts.py -
--------------------

Accounts: named per integration (gmail:work), each with credentials of its own in the secret
store; a handle gives them fresh (an expired OAuth token refreshed once, however many ask at
once) or raises ReauthRequired (refused, or missing as on an account synced from another
machine), marking the account needs_reauth and saying so once per streak; and each integration
is made once per service, from its plugin settings
"""

# System Imports
import asyncio
import json
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.accounts import Fakes, callback_query, connected, issued, with_fake_integration
from support.actions import FakeAction, FakeActionOptions
from support.clock import FakeClock
from support.integrations import FakeAccountOptions, FakeSettings, FakeTokens
from support.interfaces import Harness
from support.secrets import FakeResolver
from udl.automations.bus import NewEvent
from udl.automations.events import AccountEventData, EventRecord
from udl.automations.models import RunActionRequest, SubscriptionTestRequest
from udl.automations.subscriptions import Subscription
from udl.core.models import SetPluginSettingsRequest
from udl.core.service import UDLService
from udl.db.records import Record, RecordQuery
from udl.errors import (
    ConfigError,
    DatabaseError,
    DoesNotExist,
    DuplicateKey,
    ReauthRequired,
    SecretStoreError,
    UDLError,
)
from udl.integrations.accounts import AccountRef
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.plugins.actions.base import Action
from udl.plugins.integrations.base import (
    Account,
    AccountStatus,
    ConnectMethod,
)
from udl.plugins.registry import ACTIONS
from udl.plugins.secrets.base import SecretRef
from udl.plugins.secrets.memory import MemorySecretStore
from udl.plugins.secrets.resolvers import ResolvingStore


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def harness(tmp_path: Path, clock: FakeClock) -> Harness:
    return Harness(tmp_path, clock=clock)


@pytest.fixture
def fakes(harness: Harness) -> Fakes:
    return with_fake_integration(harness)


@pytest.fixture
async def service(harness: Harness, fakes: Fakes) -> AsyncIterator[UDLService]:
    async with harness.service() as found:
        yield found


@pytest.fixture
def resolver(harness: Harness) -> FakeResolver:
    return FakeResolver(harness.settings.secrets)


@pytest.fixture
async def resolving_service(
    harness: Harness, fakes: Fakes, resolver: FakeResolver, clock: FakeClock
) -> AsyncIterator[UDLService]:
    """A service whose secret store reads `fake://` references through `resolver`."""
    harness.secrets = ResolvingStore(
        MemorySecretStore(harness.settings.secrets),
        [resolver],
        clock=clock,
        cache_ttl=timedelta(minutes=5),
    )
    async with harness.service() as found:
        yield found


async def needs_reauth_events(service: UDLService) -> list[AccountEventData]:
    found = await service.db.list_records(
        EventRecord, RecordQuery(where={"type": "udl.account.needs_reauth"})
    )
    return [AccountEventData.model_validate(event.data) for event in found]


# ---------------------------------------------------------------------------------------------
# Naming accounts
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "integration", "found"),
    [
        ("gmail:work", None, ("gmail", "work")),
        ("gmail:work", "gmail", ("gmail", "work")),
        ("work", "gmail", ("gmail", "work")),
        ("slack:acme-corp.1", None, ("slack", "acme-corp.1")),
    ],
)
def test_an_account_is_integration_colon_name_or_its_name_where_the_integration_is_known(
    text: str, integration: str | None, found: tuple[str, str]
) -> None:
    ref = AccountRef.parse(text, integration)

    assert (ref.integration, ref.name) == found
    assert str(ref) == f"{found[0]}:{found[1]}"


@pytest.mark.parametrize(
    ("text", "integration", "problem"),
    [
        ("work", None, "names no integration"),
        ("slack:acme", "gmail", "is not a gmail account"),
        ("gmail:", None, "is not an account"),
        ("gmail:a:b", None, "is not an account"),
        (":work", None, "is not an account"),
    ],
)
def test_what_is_not_an_account_is_a_config_error(
    text: str, integration: str | None, problem: str
) -> None:
    with pytest.raises(ConfigError, match=problem):
        AccountRef.parse(text, integration)


async def test_account_names_are_unique_per_integration(service: UDLService) -> None:
    await connected(service, "work")
    await connected(service, "work", integration="other")

    with pytest.raises(DuplicateKey):
        await connected(service, "work")


async def test_an_account_is_found_by_its_name(service: UDLService) -> None:
    work = await connected(service, "work")

    assert (await service.accounts.get("fake:work")).id == work.id
    assert (await service.accounts.get("work", integration="fake")).id == work.id
    assert await service.accounts.find("fake", "home") is None


async def test_an_unknown_account_does_not_exist_and_the_error_names_the_others(
    service: UDLService,
) -> None:
    await connected(service, "work")
    await connected(service, "home")

    with pytest.raises(DoesNotExist, match="No fake account called 'play'") as raised:
        await service.accounts.get("fake:play")

    assert raised.value.hint is not None
    assert "fake:home, fake:work" in raised.value.hint


async def test_accounts_are_listed_by_integration_then_name(service: UDLService) -> None:
    for integration, name in (("fake", "work"), ("other", "a"), ("fake", "home")):
        await connected(service, name, integration=integration)

    every = [account.ref for account in await service.accounts.list()]
    fake = [account.ref for account in await service.accounts.list("fake")]

    assert every == ["fake:home", "fake:work", "other:a"]
    assert fake == ["fake:home", "fake:work"]


async def test_the_bus_knows_accounts_by_name(service: UDLService) -> None:
    work = await connected(service, "work")
    home = await connected(service, "home")
    await service.db.upsert_record(Action(name="hello", plugin="fake"))
    await service.db.upsert_record(
        Subscription(
            name="work-only",
            events=["fake.thing.happened"],
            accounts=["fake:work"],
            actions=["hello"],
        )
    )

    assert await service.accounts.names() == {work.id: "fake:work", home.id: "fake:home"}
    queued: dict[str, int] = {}
    for account in (work, home):
        event = await service.bus.publish(
            NewEvent(
                type="fake.thing.happened",
                data={"thing": "t1", "text": "Hi"},
                source="fake",
                account_id=account.id,
                dedupe_key=f"{account.id}:t1",
            )
        )
        assert event is not None
        queued[account.name] = len(await service.bus.dispatch(event))
    assert queued == {"work": 1, "home": 0}


async def publish_thing(service: UDLService, account: Account, thing: str = "t1") -> EventRecord:
    event = await service.bus.publish(
        NewEvent(
            type="fake.thing.happened",
            data={"thing": thing, "text": "Hi"},
            source="fake",
            account_id=account.id,
            dedupe_key=f"{account.id}:{thing}",
        )
    )
    assert event is not None
    return event


async def test_an_account_connected_after_a_dispatch_is_known_at_the_next(
    service: UDLService,
) -> None:
    await service.db.upsert_record(Action(name="hello", plugin="fake"))
    await service.db.upsert_record(
        Subscription(name="work-only", events=["fake.*"], accounts=["fake:work"], actions=["hello"])
    )
    home = await connected(service, "home")
    await service.bus.dispatch(await publish_thing(service, home))  # (it knows home now)

    work = await connected(service, "work")

    assert len(await service.bus.dispatch(await publish_thing(service, work))) == 1


async def test_a_subscription_is_tried_on_the_events_of_its_accounts(service: UDLService) -> None:
    work = await connected(service, "work")
    home = await connected(service, "home")
    await publish_thing(service, work, "t1")
    await publish_thing(service, home, "t2")

    report = await service.try_subscription(
        SubscriptionTestRequest(events=["fake.thing.happened"], accounts=["fake:work"])
    )

    assert sorted((found.event.data["thing"], found.failed) for found in report.events) == [
        ("t1", None),
        ("t2", "its account"),
    ]


async def test_a_run_s_templates_see_its_event_s_account(
    harness: Harness, service: UDLService
) -> None:
    harness.registry.register(ACTIONS, FakeAction)
    work = await connected(service, "work")
    action = await service.db.upsert_record(
        Action(name="say", plugin="fake", options={"output": "{{ event.account }}"})
    )

    run = await service.runner.run_now(action, await publish_thing(service, work))
    shown = await service.run_action(RunActionRequest(name="say", event=run.event_id, dry_run=True))

    assert run.output == "fake:work"
    assert shown.options == {**FakeActionOptions(output="fake:work").model_dump(mode="json")}


# ---------------------------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------------------------


async def test_credentials_are_kept_in_the_secret_store_never_in_the_account(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    tokens = issued(fakes.server, clock)

    account = await connected(service, credentials=tokens)

    ref = SecretRef.of("accounts", account.id, "credentials")
    assert account.secret_ref == ref
    kept = await service.secrets.get(ref)
    assert kept is not None
    assert (
        json.loads(kept.get_secret_value())["access_token"]
        == tokens.access_token.get_secret_value()
    )
    stored = await service.db.get_record(Account, account.id)
    assert stored is not None
    assert tokens.access_token.get_secret_value() not in stored.model_dump_json()


async def test_each_account_has_credentials_of_its_own(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    work_tokens, home_tokens = issued(fakes.server, clock), issued(fakes.server, clock)
    work = await connected(service, "work", credentials=work_tokens)
    home = await connected(service, "home", credentials=home_tokens)

    assert await (await service.accounts.handle(work)).tokens() == work_tokens
    assert await (await service.accounts.handle(home)).tokens() == home_tokens


async def test_tokens_an_account_was_given_are_its_credentials(service: UDLService) -> None:
    given = FakeTokens(api_key=SecretStr("key-1234"))
    account = await connected(service, method=ConnectMethod.TOKENS, credentials=given)

    assert await (await service.accounts.handle(account)).credentials() == given


async def test_tokens_given_as_a_reference_are_identified_with_the_secret_and_kept_as_it(
    resolving_service: UDLService,
) -> None:
    """(30.4: a token given as `fake://…` is read when it is used, never kept as its secret.)"""
    service = resolving_service

    connection = await service.connect_account(
        ConnectAccountRequest.model_validate(
            {
                "integration": "fake",
                "name": "bot",
                "tokens": {"api_key": "fake://allowed/api-key"},
            }
        )
    )

    assert connection.account.identity is not None
    assert connection.account.identity.display == "API key ...-key"
    stored = await service.accounts.get("fake:bot")
    assert stored.secret_ref is not None
    assert isinstance(service.secrets, ResolvingStore)
    kept = await service.secrets.wrapped.get(stored.secret_ref)
    assert kept is not None
    assert json.loads(kept.get_secret_value()) == {"api_key": "fake://allowed/api-key"}
    assert "resolved:allowed/api-key" not in kept.get_secret_value()


async def test_credentials_of_an_account_connected_with_a_reference_are_resolved(
    resolving_service: UDLService,
) -> None:
    service = resolving_service
    await service.connect_account(
        ConnectAccountRequest.model_validate(
            {
                "integration": "fake",
                "name": "bot",
                "tokens": {"api_key": "fake://allowed/api-key"},
            }
        )
    )
    stored = await service.accounts.get("fake:bot")

    assert await (await service.accounts.handle(stored)).credentials() == FakeTokens(
        api_key=SecretStr("resolved:allowed/api-key")
    )


async def test_a_reconnect_reads_a_changed_reference_afresh_and_identifies_with_the_new_value(
    resolving_service: UDLService, resolver: FakeResolver
) -> None:
    """(30.4: a reconnect reads the reference afresh, so a token rotated in 1Password is
    identified with its new value even while the old one is still cached.)"""
    service = resolving_service
    request = ConnectAccountRequest.model_validate(
        {
            "integration": "fake",
            "name": "bot",
            "tokens": {"api_key": "fake://allowed/api-key"},
        }
    )
    await service.connect_account(request)
    stored = await service.accounts.get("fake:bot")
    assert await (await service.accounts.handle(stored)).credentials() == FakeTokens(
        api_key=SecretStr("resolved:allowed/api-key")
    )
    resolver.value = "the-new-token-99"

    connection = await service.connect_account(request.model_copy(update={"reconnect": True}))

    assert connection.account.identity is not None
    assert connection.account.identity.display == "API key ...n-99"


async def test_credentials_after_a_reconnect_give_the_new_value_and_are_cached_after(
    resolving_service: UDLService, resolver: FakeResolver
) -> None:
    """(30.4: after a reconnect the credentials are the new value; then they are kept for the
    cache TTL, so the watcher's asks do not read 1Password every minute.)"""
    service = resolving_service
    request = ConnectAccountRequest.model_validate(
        {
            "integration": "fake",
            "name": "bot",
            "tokens": {"api_key": "fake://allowed/api-key"},
        }
    )
    await service.connect_account(request)
    resolver.value = "the-new-token-99"
    await service.connect_account(request.model_copy(update={"reconnect": True}))
    stored = await service.accounts.get("fake:bot")

    first = await (await service.accounts.handle(stored)).credentials()
    resolver.value = "rotated-again"
    second = await (await service.accounts.handle(stored)).credentials()

    assert first == second == FakeTokens(api_key=SecretStr("the-new-token-99"))
    assert resolver.asked == ["allowed/api-key"] * 3


async def test_a_resolver_that_fails_leaves_the_account_connected(
    resolving_service: UDLService, resolver: FakeResolver, clock: FakeClock
) -> None:
    service = resolving_service
    await service.connect_account(
        ConnectAccountRequest.model_validate(
            {
                "integration": "fake",
                "name": "bot",
                "tokens": {"api_key": "fake://allowed/api-key"},
            }
        )
    )
    stored = await service.accounts.get("fake:bot")
    await clock.advance(timedelta(minutes=6))  # (what connect resolved is no longer cached)
    resolver.fails = True

    with pytest.raises(SecretStoreError, match="down"):
        await (await service.accounts.handle(stored)).credentials()

    health = await service.accounts.check("fake:bot")
    assert not health.ok
    assert "the fake resolver is down" in health.problems[0]
    again = await service.accounts.get("fake:bot")
    assert again.status is AccountStatus.CONNECTED
    assert await needs_reauth_events(service) == []


async def test_a_reference_outside_the_allow_list_is_refused_at_connect_and_saves_nothing(
    resolving_service: UDLService, resolver: FakeResolver
) -> None:
    service = resolving_service

    with pytest.raises(ConfigError, match="refused"):
        await service.connect_account(
            ConnectAccountRequest.model_validate(
                {
                    "integration": "fake",
                    "name": "bot",
                    "tokens": {"api_key": "fake://outside/api-key"},
                }
            )
        )

    assert await service.db.list_records(Account, RecordQuery()) == []
    assert resolver.asked == []


async def test_oauth_tokens_are_never_resolved(
    resolving_service: UDLService, fakes: Fakes, clock: FakeClock, resolver: FakeResolver
) -> None:
    service = resolving_service
    tokens = issued(fakes.server, clock)
    weird = tokens.model_copy(update={"access_token": SecretStr("fake://allowed/x/y")})
    account = await connected(service, credentials=weird)

    assert await (await service.accounts.handle(account)).credentials() == weird
    assert resolver.asked == []


async def test_an_account_that_needs_no_login_has_no_credentials(service: UDLService) -> None:
    account = await connected(service, method=ConnectMethod.NONE, options={"source": "x"})

    assert await (await service.accounts.handle(account)).credentials() is None


async def test_a_handle_s_options_are_its_integration_s(service: UDLService) -> None:
    account = await connected(service, options={"label": "Work"})

    handle = await service.accounts.handle(account)

    assert handle.options == FakeAccountOptions(label="Work")


async def test_a_handle_on_options_its_integration_refuses_is_a_config_error(
    service: UDLService,
) -> None:
    account = await connected(service, options={"colour": "red"})

    with pytest.raises(ConfigError, match="options are not valid"):
        await service.accounts.handle(account)


async def test_an_expired_token_is_refreshed_once_however_many_ask(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    tokens = issued(fakes.server, clock, expires_in=timedelta(seconds=30))
    account = await connected(service, credentials=tokens)
    handle = await service.accounts.handle(account)

    found = await asyncio.gather(*(handle.tokens() for _ in range(5)))

    assert fakes.server.refreshed == 1
    assert len({tokens.access_token.get_secret_value() for tokens in found}) == 1
    assert found[0].access_token != tokens.access_token
    assert found[0].refresh_token == tokens.refresh_token  # (kept: none came)
    again = await (await service.accounts.handle(account)).tokens()
    assert again == found[0]  # (saved)


async def test_a_token_that_does_not_expire_soon_is_not_refreshed(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    tokens = issued(fakes.server, clock, expires_in=timedelta(minutes=5))
    account = await connected(service, credentials=tokens)

    assert await (await service.accounts.handle(account)).tokens() == tokens
    assert fakes.server.refreshed == 0


async def test_a_refused_refresh_marks_the_account_needs_reauth_and_says_so_once(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    account = await connected(
        service, credentials=issued(fakes.server, clock, expires_in=timedelta(0))
    )
    fakes.server.revoke_refresh_tokens()  # (the user took the access back)
    handle = await service.accounts.handle(account)

    for _ in range(2):
        with pytest.raises(ReauthRequired):
            await handle.credentials()

    found = await service.accounts.get(account.ref)
    assert found.status is AccountStatus.NEEDS_REAUTH
    assert found.last_error is not None
    assert found.last_error.code == "reauth_required"
    [said] = await needs_reauth_events(service)
    assert (said.account, said.account_id, said.integration) == ("fake:work", account.id, "fake")


async def test_missing_credentials_are_as_good_as_refused(service: UDLService) -> None:
    # (An account synced from another machine has no credentials in this one's store.)
    account = await connected(
        service, secret_ref=SecretRef("accounts/00000000-0000-4000-8000-000000000009/credentials")
    )

    with pytest.raises(ReauthRequired, match="has no credentials for fake:work"):
        await (await service.accounts.handle(account)).credentials()

    assert (await service.accounts.get(account.ref)).status is AccountStatus.NEEDS_REAUTH
    assert len(await needs_reauth_events(service)) == 1


async def test_a_connected_account_is_never_saved_without_its_credentials(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[SecretRef | None, SecretStr | None]] = []
    original = service.accounts.save

    async def spy(account: Account) -> Account:
        saved = await original(account)
        if saved.status is AccountStatus.CONNECTED:
            kept = None if saved.secret_ref is None else await service.secrets.get(saved.secret_ref)
            seen.append((saved.secret_ref, kept))
        return saved

    monkeypatch.setattr(service.accounts, "save", spy)

    await service.connect_account(
        ConnectAccountRequest.model_validate(
            {"integration": "fake", "name": "bot", "tokens": {"api_key": "key-1234"}}
        )
    )

    assert seen
    assert all(ref is not None and kept is not None for ref, kept in seen)


async def test_credentials_just_stored_are_deleted_when_the_account_save_is_refused(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    stored_id = None
    original = service.accounts.save

    async def refuse(account: Account) -> Account:
        nonlocal stored_id
        if account.secret_ref is not None:
            stored_id = account.id
            raise DuplicateKey("taken meanwhile")
        return await original(account)

    monkeypatch.setattr(service.accounts, "save", refuse)

    with pytest.raises(UDLError):
        await service.connect_account(
            ConnectAccountRequest.model_validate(
                {"integration": "fake", "name": "bot", "tokens": {"api_key": "key-1234"}}
            )
        )

    assert stored_id is not None
    assert await service.secrets.get(SecretRef.of("accounts", stored_id, "credentials")) is None


async def test_a_failed_reconnect_keeps_the_old_credentials(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = FakeTokens(api_key=SecretStr("old-key"))
    await connected(service, "bot", method=ConnectMethod.TOKENS, credentials=old)
    original = service.accounts.save
    original_set = service.secrets.set
    stored = False

    async def store(ref: SecretRef, value: SecretStr) -> None:
        nonlocal stored
        await original_set(ref, value)
        stored = True

    async def refuse(account: Account) -> Account:
        if stored and account.secret_ref is not None:
            raise DuplicateKey("taken meanwhile")
        return await original(account)

    monkeypatch.setattr(service.secrets, "set", store)
    monkeypatch.setattr(service.accounts, "save", refuse)

    with pytest.raises(UDLError):
        await service.connect_account(
            ConnectAccountRequest.model_validate(
                {
                    "integration": "fake",
                    "name": "bot",
                    "tokens": {"api_key": "new-key"},
                    "reconnect": True,
                }
            )
        )

    found = await service.accounts.get("fake:bot")
    assert await (await service.accounts.handle(found)).credentials() == old


async def test_a_stale_needs_reauth_does_not_mark_an_account_connected_again(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    await connected(service, "work", credentials=issued(fakes.server, clock))
    stale = await service.accounts.get("fake:work")
    await clock.advance(timedelta(seconds=1))
    fresh = issued(fakes.server, clock)
    await service.accounts.keep_credentials(
        stale.model_copy(update={"connected_at": clock.now()}), fresh
    )

    await service.accounts.needs_reauth(stale, ReauthRequired("Refused"))

    found = await service.accounts.get("fake:work")
    assert found.status is AccountStatus.CONNECTED
    assert found.last_error is None
    assert await needs_reauth_events(service) == []
    assert await (await service.accounts.handle(found)).credentials() == fresh


async def test_an_account_connected_again_starts_a_new_streak(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    account = await connected(service)  # (no credentials)
    with pytest.raises(ReauthRequired):
        await (await service.accounts.handle(account)).credentials()

    again = await service.accounts.keep_credentials(
        (await service.accounts.get(account.ref)).model_copy(
            update={"status": AccountStatus.CONNECTED}
        ),
        issued(fakes.server, clock, expires_in=timedelta(0)),
    )
    await service.accounts.save(again)
    fakes.server.revoke_refresh_tokens()
    with pytest.raises(ReauthRequired):
        await (await service.accounts.handle(again)).credentials()

    assert len(await needs_reauth_events(service)) == 2


async def test_an_integration_that_finds_the_credentials_refused_marks_the_account(
    service: UDLService,
) -> None:
    account = await connected(service, method=ConnectMethod.NONE, options={"source": "x"})

    await service.accounts.needs_reauth(account, ReauthRequired("Refused"))
    await service.accounts.needs_reauth(account, ReauthRequired("Refused again"))

    found = await service.accounts.get(account.ref)
    assert found.status is AccountStatus.NEEDS_REAUTH
    assert found.last_error is not None
    assert found.last_error.message == "Refused"
    assert len(await needs_reauth_events(service)) == 1


async def test_credentials_in_the_middle_of_a_connection_never_mark_it(
    service: UDLService, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.accounts.callback_url = "http://localhost/accounts/callback"
    connection = await service.connect_account(
        ConnectAccountRequest(integration="fake", name="work", method=ConnectMethod.OAUTH)
    )
    assert connection.authorization_url is not None
    entered, release = asyncio.Event(), asyncio.Event()
    original_set = service.secrets.set

    async def wait_in_set(ref: SecretRef, value: SecretStr) -> None:
        entered.set()
        await release.wait()
        await original_set(ref, value)

    monkeypatch.setattr(service.secrets, "set", wait_in_set)
    completing = asyncio.create_task(
        service.accounts.complete(
            callback_query(fakes.server.approve(connection.authorization_url))
        )
    )
    await entered.wait()
    pending = await service.accounts.get("fake:work")
    assert pending.status is AccountStatus.PENDING
    middle = asyncio.create_task((await service.accounts.handle(pending)).credentials())
    for _ in range(5):
        await asyncio.sleep(0)
    assert not middle.done()
    assert await needs_reauth_events(service) == []
    release.set()
    done = await completing
    credentials = await middle

    assert done.account.status is AccountStatus.CONNECTED
    assert credentials is not None
    found = await service.accounts.get("fake:work")
    assert found.status is AccountStatus.CONNECTED
    assert found.last_error is None
    assert await needs_reauth_events(service) == []


async def test_credentials_in_the_middle_of_a_reconnection_give_the_new_credentials(
    service: UDLService, fakes: Fakes, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    service.accounts.callback_url = "http://localhost/accounts/callback"
    old = issued(fakes.server, clock)
    before = await connected(service, "work", credentials=old)
    assert before.connected_at is not None
    handle = await service.accounts.handle(before)
    await clock.advance(timedelta(seconds=1))
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="fake", name="work", method=ConnectMethod.OAUTH, reconnect=True
        )
    )
    assert connection.authorization_url is not None
    entered, release = asyncio.Event(), asyncio.Event()
    original_set = service.secrets.set

    async def wait_in_set(ref: SecretRef, value: SecretStr) -> None:
        entered.set()
        await release.wait()
        await original_set(ref, value)

    monkeypatch.setattr(service.secrets, "set", wait_in_set)
    completing = asyncio.create_task(
        service.accounts.complete(
            callback_query(fakes.server.approve(connection.authorization_url))
        )
    )
    await entered.wait()
    middle = asyncio.create_task(handle.credentials())
    for _ in range(5):
        await asyncio.sleep(0)
    assert not middle.done()
    assert await needs_reauth_events(service) == []
    release.set()
    done = await completing
    credentials = await middle

    assert done.account.status is AccountStatus.CONNECTED
    assert credentials is not None
    assert credentials != old
    found = await service.accounts.get("fake:work")
    assert found.status is AccountStatus.CONNECTED
    assert found.last_error is None
    assert found.connected_at is not None
    assert found.connected_at > before.connected_at
    assert credentials == await (await service.accounts.handle(found)).credentials()
    assert await needs_reauth_events(service) == []


async def test_checking_an_account_still_being_connected_does_not_mark_it(
    service: UDLService,
) -> None:
    await connected(service, "work", method=ConnectMethod.OAUTH, status=AccountStatus.PENDING)

    health = await service.accounts.check("fake:work")

    assert not health.ok
    assert "still being connected" in health.problems[0]
    found = await service.accounts.get("fake:work")
    assert found.status is AccountStatus.PENDING
    assert found.last_error is None
    assert await needs_reauth_events(service) == []


async def test_needs_reauth_does_not_mark_an_account_still_being_connected(
    service: UDLService,
) -> None:
    account = await connected(
        service, "work", method=ConnectMethod.OAUTH, status=AccountStatus.PENDING
    )

    await service.accounts.needs_reauth(account, ReauthRequired("Refused"))

    found = await service.accounts.get("fake:work")
    assert found.status is AccountStatus.PENDING
    assert found.last_error is None
    assert await needs_reauth_events(service) == []


async def test_a_handle_on_an_account_that_is_gone_is_refused(service: UDLService) -> None:
    account = await connected(service, method=ConnectMethod.TOKENS)
    handle = await service.accounts.handle(account)
    await service.accounts.remove(account)

    with pytest.raises(ReauthRequired, match="no longer connected"):
        await handle.credentials()


async def test_removing_an_account_forgets_its_credentials(
    service: UDLService, fakes: Fakes, clock: FakeClock
) -> None:
    account = await connected(service, credentials=issued(fakes.server, clock))
    assert account.secret_ref is not None

    assert await service.accounts.remove(account)

    assert await service.secrets.get(account.secret_ref) is None
    assert await service.accounts.find("fake", "work") is None
    assert not await service.accounts.remove(account)


# ---------------------------------------------------------------------------------------------
# Integrations
# ---------------------------------------------------------------------------------------------


async def test_a_request_reading_credentials_during_disconnect_sees_it_gone(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = await connected(
        service, method=ConnectMethod.TOKENS, credentials=FakeTokens(api_key=SecretStr("key-1234"))
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.secrets.delete_prefix

    async def slow_delete(ref: SecretRef) -> None:
        entered.set()
        await release.wait()
        await original(ref)

    monkeypatch.setattr(service.secrets, "delete_prefix", slow_delete)
    disconnecting = asyncio.create_task(service.accounts.disconnect(account.ref))
    await entered.wait()
    handle = await service.accounts.handle(account)
    reading = asyncio.create_task(handle.credentials())
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(ReauthRequired, match="is no longer connected"):
        await reading
    assert (await disconnecting).deleted
    assert await service.accounts.find("fake", "work") is None
    assert await needs_reauth_events(service) == []


async def test_a_token_refresh_that_ends_after_the_disconnect_leaves_nothing_behind(
    service: UDLService, fakes: Fakes, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = await connected(
        service, credentials=issued(fakes.server, clock, expires_in=timedelta(0))
    )
    handle = await service.accounts.handle(account)
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.secrets.set

    async def slow_set(ref: SecretRef, value: SecretStr) -> None:
        entered.set()
        await release.wait()
        await original(ref, value)

    monkeypatch.setattr(service.secrets, "set", slow_set)
    refreshing = asyncio.create_task(handle.credentials())
    await entered.wait()
    disconnecting = asyncio.create_task(service.accounts.disconnect(account.ref))
    await asyncio.sleep(0)
    release.set()
    await refreshing
    assert (await disconnecting).deleted
    assert await service.accounts.find("fake", "work") is None
    assert account.secret_ref is not None
    assert await service.secrets.get(account.secret_ref) is None
    assert await needs_reauth_events(service) == []


async def test_a_connection_that_expires_while_it_is_disconnected_does_not_bring_it_back(
    service: UDLService, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = await connected(
        service,
        method=ConnectMethod.OAUTH,
        status=AccountStatus.PENDING,
        connected_at=None,
        pending_until=clock.now() - timedelta(seconds=1),
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.db.list_records

    async def slow_list[K: Record](kind: type[K], query: RecordQuery) -> list[K]:
        found = await original(kind, query)
        if kind is Account and not entered.is_set():
            entered.set()
            await release.wait()
        return found

    monkeypatch.setattr(service.db, "list_records", slow_list)
    expiring = asyncio.create_task(service.accounts.find("fake", "work"))
    await entered.wait()
    assert (await service.accounts.disconnect(account.ref)).deleted
    release.set()
    await expiring

    assert await service.accounts.find("fake", "work") is None
    assert await needs_reauth_events(service) == []


async def test_set_account_at_the_same_moment_as_disconnect_does_not_bring_it_back(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    await connected(
        service, method=ConnectMethod.TOKENS, credentials=FakeTokens(api_key=SecretStr("key-1234"))
    )
    entered, release = asyncio.Event(), asyncio.Event()
    original = service.accounts.get
    calls = 0

    async def slow_get(ref: str) -> Account:
        nonlocal calls
        calls += 1
        found = await original(ref)
        if calls == 1:
            entered.set()
            await release.wait()
        return found

    monkeypatch.setattr(service.accounts, "get", slow_get)
    changing = asyncio.create_task(
        service.accounts.change(SetAccountRequest(account="fake:work", enabled=False))
    )
    await entered.wait()
    assert (await service.accounts.disconnect("fake:work")).deleted
    release.set()

    with pytest.raises(DoesNotExist):
        await changing
    assert await service.accounts.find("fake", "work") is None


async def test_disconnecting_twice_at_once_deletes_it_once(service: UDLService) -> None:
    await connected(
        service, method=ConnectMethod.TOKENS, credentials=FakeTokens(api_key=SecretStr("key-1234"))
    )

    results = await asyncio.gather(
        service.accounts.disconnect("fake:work"), service.accounts.disconnect("fake:work")
    )

    assert sorted(result.deleted for result in results) == [False, True]


async def test_keep_credentials_for_a_removed_account_does_not_bring_it_back(
    service: UDLService,
) -> None:
    account = await connected(service, method=ConnectMethod.TOKENS)
    assert (await service.accounts.disconnect(account.ref)).deleted

    with pytest.raises(DoesNotExist):
        await service.accounts.keep_credentials(account, FakeTokens(api_key=SecretStr("key-1234")))

    assert await service.accounts.find("fake", "work") is None


async def test_saving_and_changing_answer_the_record_as_stored(
    service: UDLService, clock: FakeClock
) -> None:
    account = await connected(service)
    await clock.advance(timedelta(seconds=2))

    saved = await service.accounts.save(account.model_copy(update={"enabled": False}))
    in_db = await service.db.get_record(Account, account.id)
    assert in_db is not None
    assert saved == in_db
    assert saved.updated_at == in_db.updated_at

    await clock.advance(timedelta(seconds=2))
    changed = await service.accounts.change(SetAccountRequest(account=account.ref, enabled=True))
    again = await service.db.get_record(Account, account.id)
    assert again is not None
    assert changed == again
    assert changed.updated_at == again.updated_at


async def test_a_gone_account_is_not_found_listed_or_got(
    service: UDLService, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = await connected(
        service,
        method=ConnectMethod.OAUTH,
        status=AccountStatus.PENDING,
        connected_at=None,
        pending_until=clock.now() - timedelta(seconds=1),
    )
    await service.db.delete_record(Account, account.id)  # (as another udl removes it)
    original = service.db.list_records

    async def stale_list[K: Record](kind: type[K], query: RecordQuery) -> list[K]:
        if kind is Account:
            return [account]  # (the list read before the other udl removed it)
        return await original(kind, query)

    monkeypatch.setattr(service.db, "list_records", stale_list)

    assert await service.accounts.find("fake", "work") is None
    with pytest.raises(DoesNotExist, match="No fake account called 'work'"):
        await service.accounts.get("fake:work")
    assert await service.accounts.list() == []


async def test_an_integration_is_made_once_per_service_from_its_settings(
    tmp_path: Path, clock: FakeClock
) -> None:
    harness = Harness(tmp_path, clock=clock, integrations={"fake": {"client_id": "from-the-file"}})
    with_fake_integration(harness)
    async with harness.service() as service:
        made = await service.integrations.get("fake")

        assert made is await service.integrations.get("fake")
        assert made.settings == FakeSettings(client_id="from-the-file")
        assert made.clock is clock

        await service.set_plugin_settings(
            SetPluginSettingsRequest(name="fake", values={"client_id": "set-here"})
        )
        again = await service.integrations.get("fake")

        assert again is not made
        assert again.settings.client_id == "set-here"


async def test_an_unknown_integration_does_not_exist(service: UDLService) -> None:
    with pytest.raises(DoesNotExist, match="No integration called 'nope'") as raised:
        await service.integrations.get("nope")

    assert raised.value.hint is not None
    assert "fake" in raised.value.hint


async def test_an_account_that_is_gone_has_no_name(service: UDLService) -> None:
    assert await service.accounts.name_of(uuid4()) is None
    assert await service.accounts.name_of(None) is None


async def test_marking_an_account_that_is_gone_needs_reauth_does_nothing(
    service: UDLService,
) -> None:
    account = await connected(service)
    await service.accounts.remove(account)

    await service.accounts.needs_reauth(account, ReauthRequired("Refused"))

    assert await needs_reauth_events(service) == []


async def test_what_happens_to_an_account_is_said_if_it_can_be(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(new: NewEvent) -> EventRecord | None:
        raise DatabaseError("The database went away")

    monkeypatch.setattr(service.bus, "publish", fail)

    await service.accounts.tell("udl.account.connected", await connected(service))

    assert "Could not publish udl.account.connected for fake:work" in caplog.text

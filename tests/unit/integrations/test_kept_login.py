"""A kept login udl can't read any more says to connect the account again."""

# System Imports
import logging
import traceback
from collections.abc import AsyncIterator
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.accounts import Fakes, connected, issued, with_fake_integration
from support.clock import FakeClock
from support.integrations import FakeTokens
from support.interfaces import Harness
from udl.core.service import UDLService
from udl.errors import ReauthRequired
from udl.integrations.models import ConnectAccountRequest
from udl.plugins.integrations.base import AccountStatus, ConnectMethod

MARK = "MARK-1234"
BROKEN = ['{"token": "MARK-1234"', '{"other": "MARK-1234"}']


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


@pytest.mark.parametrize("method", [ConnectMethod.TOKENS, ConnectMethod.OAUTH, ConnectMethod.APP])
@pytest.mark.parametrize("bad", BROKEN)
async def test_an_unreadable_kept_login_asks_to_connect_it_again(
    service: UDLService,
    fakes: Fakes,
    clock: FakeClock,
    caplog: pytest.LogCaptureFixture,
    method: ConnectMethod,
    bad: str,
) -> None:
    if method is ConnectMethod.APP:
        fakes.plugin.app_model = FakeTokens
        credentials = FakeTokens(api_key=SecretStr("right"))
    elif method is ConnectMethod.TOKENS:
        credentials = FakeTokens(api_key=SecretStr("right"))
    else:
        credentials = issued(fakes.server, clock)
    account = await connected(service, method=method, credentials=credentials)
    assert account.secret_ref is not None
    await service.secrets.set(account.secret_ref, SecretStr(bad))
    caplog.set_level(logging.DEBUG)

    with pytest.raises(ReauthRequired) as caught:
        await (await service.accounts.handle(account)).credentials()

    assert MARK not in str(caught.value)
    assert MARK not in "".join(traceback.format_exception(caught.value))
    assert MARK not in caplog.text
    stored = await service.accounts.get("fake:work")
    assert stored.status is AccountStatus.NEEDS_REAUTH
    assert stored.last_error is not None
    assert MARK not in stored.last_error.model_dump_json()


async def test_connecting_an_unreadable_login_again_with_a_right_token_works(
    service: UDLService,
) -> None:
    account = await connected(
        service, method=ConnectMethod.TOKENS, credentials=FakeTokens(api_key=SecretStr("old"))
    )
    assert account.secret_ref is not None
    await service.secrets.set(account.secret_ref, SecretStr(BROKEN[0]))
    with pytest.raises(ReauthRequired):
        await (await service.accounts.handle(account)).credentials()

    await service.connect_account(
        ConnectAccountRequest(
            integration="fake",
            name="work",
            method=ConnectMethod.TOKENS,
            tokens={"api_key": SecretStr("right")},
            reconnect=True,
        )
    )

    assert await (await service.accounts.handle(account)).credentials() == FakeTokens(
        api_key=SecretStr("right")
    )


@pytest.mark.parametrize("method", [ConnectMethod.TOKENS, ConnectMethod.OAUTH, ConnectMethod.APP])
@pytest.mark.parametrize("bad", BROKEN)
async def test_disconnecting_an_unreadable_login_works_and_leaves_no_secret(
    service: UDLService,
    fakes: Fakes,
    clock: FakeClock,
    method: ConnectMethod,
    bad: str,
) -> None:
    if method is ConnectMethod.APP:
        fakes.plugin.app_model = FakeTokens
        credentials = FakeTokens(api_key=SecretStr("right"))
    elif method is ConnectMethod.TOKENS:
        credentials = FakeTokens(api_key=SecretStr("right"))
    else:
        credentials = issued(fakes.server, clock)
    account = await connected(service, method=method, credentials=credentials)
    assert account.secret_ref is not None
    await service.secrets.set(account.secret_ref, SecretStr(bad))

    result = await service.accounts.disconnect("fake:work")

    assert result.deleted
    assert await service.secrets.get(account.secret_ref) is None

"""A GitHub App account: manifest flow, installation tokens, and only udl's needed permissions."""

# System Imports
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from support.github import BASE, FakeGitHub
from support.interfaces import Harness
from udl.core.service import UDLService
from udl.errors import ConfigError, NotAllowed, ReauthRequired
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.plugins.integrations.base import AccountStatus, ConnectMethod
from udl.plugins.integrations.github import app as github_app
from udl.plugins.integrations.github.plugin import GitHubIntegration, PullDetail
from udl.plugins.registry import INTEGRATIONS

REPO = "acme/widgets"


@pytest.fixture
def fake() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def harness(tmp_path: Path, fake: FakeGitHub, clock: FakeClock) -> Harness:
    fake.now = clock.now
    found = Harness(tmp_path, clock=clock)
    found.registry.register(INTEGRATIONS, GitHubIntegration)
    found.http = fake.http()
    return found


@pytest.fixture
async def service(harness: Harness) -> AsyncIterator[UDLService]:
    async with harness.service() as found:
        found.accounts.callback_url = "http://127.0.0.1:8765/accounts/callback"
        yield found


async def connect_app(service: UDLService, fake: FakeGitHub) -> str:
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="work",
            method=ConnectMethod.APP,
            options={"api_url": BASE, "app_name": "udl-test", "app_workflows": False},
        )
    )
    assert connection.authorization_url is not None
    assert connection.manifest is not None
    state = parse_qs(urlsplit(connection.authorization_url).query)["state"][0]
    fake.manifest("code-1", connection.manifest)
    done = await service.accounts.complete({"code": "code-1", "state": state})
    assert done.account.status is AccountStatus.CONNECTED
    return str(done.account.id)


async def test_the_app_is_created_from_the_manifest_and_its_installations_listed(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])

    found = await service.call("github_installations", {"account": "github:work"})
    assert isinstance(found, github_app.GitHubInstallations)

    installations = found.installations
    assert [one.id for one in installations] == [42]
    assert installations[0].repos == [REPO]


async def test_an_installation_token_asks_for_one_repo_and_only_the_needed_permission(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))

    found = await service.call(
        "github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}
    )
    assert isinstance(found, PullDetail)

    assert found.number == 7
    assert all(one["repositories"] == ["widgets"] for one in fake.token_requests)
    assert any(one["permissions"] == {"pull_requests": "read"} for one in fake.token_requests)


async def test_a_suspended_installation_needs_connecting_again(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    fake.suspend(42)

    with pytest.raises(ReauthRequired):
        await service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7})


async def test_a_repo_taken_away_is_refused(service: UDLService, fake: FakeGitHub) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    fake.take_repo(42, REPO)

    with pytest.raises(NotAllowed):
        await service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7})


async def test_an_expired_manifest_code_is_refused(service: UDLService, fake: FakeGitHub) -> None:
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github", name="work", method=ConnectMethod.APP, options={"api_url": BASE}
        )
    )
    state = parse_qs(urlsplit(connection.authorization_url or "").query)["state"][0]
    with pytest.raises(NotAllowed):
        await service.accounts.complete({"code": "missing", "state": state})


async def test_tokens_are_reused_until_five_minutes_before_they_expire(
    service: UDLService, fake: FakeGitHub, clock: FakeClock
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))

    await service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7})
    await service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7})
    first = len(fake.token_requests)
    assert first > 0
    await service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7})
    assert len(fake.token_requests) == first
    await clock.advance(timedelta(minutes=56))
    await service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7})
    assert len(fake.token_requests) == first * 2


async def test_only_a_browser_caller_may_start_or_disconnect_an_app(
    service: UDLService, fake: FakeGitHub
) -> None:
    from udl.people.principals import Principal, PrincipalKind, current_principal

    token = current_principal.set(Principal(kind=PrincipalKind.AGENT, name="agent"))
    try:
        with pytest.raises(NotAllowed):
            await service.call(
                "connect_account",
                {
                    "integration": "github",
                    "name": "work",
                    "method": "app",
                    "options": {"api_url": BASE},
                },
            )
    finally:
        current_principal.reset(token)
    account_id = await connect_app(service, fake)
    assert account_id
    token = current_principal.set(
        Principal(kind=PrincipalKind.USER, name="alice", scopes=("read",))
    )
    try:
        with pytest.raises(NotAllowed):
            await service.call("disconnect_account", {"account": "github:work"})
    finally:
        current_principal.reset(token)


async def test_the_manifest_code_is_validated_and_never_shown(
    service: UDLService, fake: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="work",
            method=ConnectMethod.APP,
            options={"api_url": BASE},
        )
    )
    assert connection.authorization_url is not None
    state = parse_qs(urlsplit(connection.authorization_url).query)["state"][0]
    with pytest.raises((NotAllowed, ConfigError)) as raised:
        await service.accounts.complete({"code": "bad/code", "state": state})
    assert "bad/code" not in raised.value.message
    assert "bad/code" not in (raised.value.hint or "")
    assert "bad/code" not in caplog.text


async def test_app_names_and_owners_are_validated(service: UDLService) -> None:
    from udl.errors import ConfigError

    with pytest.raises(ConfigError):
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.APP,
                options={"api_url": BASE, "app_name": "x" * 35},
            )
        )
    with pytest.raises(ConfigError):
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.APP,
                options={"api_url": BASE, "app_owner": "bad--owner"},
            )
        )


async def test_forgetting_an_app_drops_its_cached_tokens(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    integration = await service.integrations.get("github")
    assert isinstance(integration, GitHubIntegration)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    await service.call("github_installations", {"account": "github:work"})
    assert integration._app_tokens
    await service.call("disconnect_account", {"account": "github:work"})
    assert not integration._app_tokens

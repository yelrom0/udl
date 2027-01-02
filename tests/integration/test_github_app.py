"""A GitHub App account: manifest flow, installation tokens, and only udl's needed permissions."""

# System Imports
# System Imports
import asyncio
import inspect
import logging
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

# Package Imports
import pytest
from pydantic import JsonValue, SecretStr

# Local Imports
from support.clock import FakeClock
from support.github import BASE, TEST_PEM, TOKEN, FakeGitHub, check_run_body
from support.interfaces import Harness
from udl.core.service import UDLService
from udl.db.models import JsonObject
from udl.db.records import RECORD_KINDS, RecordQuery
from udl.errors import ConfigError, DoesNotExist, NotAllowed, PluginFailed, ReauthRequired
from udl.integrations.models import ConnectAccountRequest, SetAccountRequest
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.integrations.base import Account, AccountStatus, ConnectMethod
from udl.plugins.integrations.base import AccountStatus as Status
from udl.plugins.integrations.github import app as github_app
from udl.plugins.integrations.github.app import GitHubAppCredentials, convert_manifest
from udl.plugins.integrations.github.client import GitHubClient, app_permissions, new_client
from udl.plugins.integrations.github.plugin import GitHubIntegration, PullDetail, ReviewThread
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


async def test_the_app_manifest_does_not_ask_for_issues(
    service: UDLService, fake: FakeGitHub
) -> None:
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="work",
            method=ConnectMethod.APP,
            options={"api_url": BASE, "app_name": "udl-test", "app_workflows": False},
        )
    )
    assert connection.manifest is not None
    permissions = connection.manifest["default_permissions"]
    assert isinstance(permissions, dict)
    assert "issues" not in permissions


@pytest.mark.parametrize(
    ("options", "page"),
    [
        (
            {"api_url": "https://ghe.example.com/api/v3", "app_owner": "acme"},
            "https://ghe.example.com/organizations/acme/settings/apps/new",
        ),
        (
            {"api_url": "https://ghe.example.com/api/v3/"},
            "https://ghe.example.com/settings/apps/new",
        ),
        (
            {"api_url": "https://api.github.com", "app_owner": "acme"},
            "https://github.com/organizations/acme/settings/apps/new",
        ),
    ],
)
async def test_an_app_is_created_on_its_servers_web_address(
    service: UDLService, options: JsonObject, page: str
) -> None:
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="work",
            method=ConnectMethod.APP,
            options=options,
        )
    )
    assert connection.authorization_url is not None
    assert connection.authorization_url.startswith(f"{page}?state=")


async def test_an_enterprise_apps_disconnect_note_links_to_its_server(service: UDLService) -> None:
    integration = await service.integrations.get("github")
    assert isinstance(integration, GitHubIntegration)
    account = Account(
        integration="github",
        name="work",
        method=ConnectMethod.APP,
        options={"api_url": "https://ghe.example.com/api/v3", "app_owner": "acme"},
    )
    credentials = GitHubAppCredentials(
        app_id=1, client_id="", slug="udl-test", private_key=SecretStr("key")
    )
    note = await integration.disconnect_note(account, credentials)
    assert "https://ghe.example.com/organizations/acme/settings/apps/udl-test" in (note or "")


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


async def test_a_pull_with_an_unknown_author_keeps_the_author_unknown(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    pull = fake.pulls[REPO][0]
    fake.pulls[REPO][0] = pull.model_copy(
        update={"user": pull.user.model_copy(update={"login": ""})}
    )
    found = await service.call(
        "github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}
    )
    assert isinstance(found, PullDetail)
    assert found.author == ""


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
        Principal(kind=PrincipalKind.USER, name="alice", scopes=frozenset({"read"}))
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


@pytest.mark.parametrize("method", [ConnectMethod.APP, ConnectMethod.TOKENS])
@pytest.mark.parametrize("option", ["app_id", "app_slug", "client_id"])
async def test_an_option_udl_fills_is_refused_when_connecting(
    service: UDLService, method: ConnectMethod, option: str
) -> None:
    value: JsonValue = 123 if option == "app_id" else "udl-test"
    with pytest.raises(ConfigError, match=option):
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=method,
                options={"api_url": BASE, option: value},
                tokens={"token": SecretStr(TOKEN)} if method is ConnectMethod.TOKENS else None,
            )
        )


@pytest.mark.parametrize("option", ["app_id", "app_slug", "client_id"])
async def test_an_option_udl_fills_is_refused_when_changing(
    service: UDLService, option: str
) -> None:
    await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="work",
            method=ConnectMethod.TOKENS,
            options={"api_url": BASE, "repos": [REPO]},
            tokens={"token": SecretStr(TOKEN)},
        )
    )
    value: JsonValue = 123 if option == "app_id" else "udl-test"

    with pytest.raises(ConfigError, match=option):
        await service.set_account(SetAccountRequest(account="github:work", options={option: value}))


@pytest.mark.parametrize(
    ("option", "value"),
    [("app_owner", "acme"), ("app_name", "udl-test"), ("app_workflows", False)],
)
async def test_an_app_option_is_refused_with_a_token(
    service: UDLService, option: str, value: JsonValue
) -> None:
    with pytest.raises(ConfigError, match=option):
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.TOKENS,
                options={"api_url": BASE, option: value},
                tokens={"token": SecretStr(TOKEN)},
            )
        )


async def test_an_app_does_not_name_its_repositories_when_connecting(
    service: UDLService,
) -> None:
    with pytest.raises(ConfigError, match="repos") as refused:
        await service.connect_account(
            ConnectAccountRequest(
                integration="github",
                name="work",
                method=ConnectMethod.APP,
                options={"api_url": BASE, "repos": [REPO]},
            )
        )
    assert refused.value.hint is not None
    assert "installed" in refused.value.hint


async def test_an_app_account_chooses_its_repositories_after_it_is_installed(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    fake.install_app(next(iter(fake.apps)), 42, "acme", [REPO])

    changed = await service.set_account(
        SetAccountRequest(account="github:work", options={"repos": [REPO]})
    )

    assert changed.options["repos"] == [REPO]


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
    assert integration.app_tokens
    await service.call("disconnect_account", {"account": "github:work"})
    assert not integration.app_tokens


async def test_a_valid_manifest_code_is_masked_in_every_log_line(
    fake: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:

    caplog.set_level(logging.DEBUG)
    with pytest.raises(NotAllowed):
        await convert_manifest(fake.http(), BASE, "SECRETCODE")
    assert "SECRETCODE" not in caplog.text
    assert "/app-manifests/<code>/conversions" in caplog.text

    caplog.clear()
    manifest: JsonObject = {
        "name": "udl-test",
        "url": "https://example.test",
        "hook_attributes": {"url": "https://example.test/hook"},
        "redirect_url": "https://example.test/callback",
        "public": False,
        "default_permissions": {"contents": "read"},
        "default_events": [],
    }
    fake.manifest("SECRETCODE", manifest)
    credentials, _ = await convert_manifest(fake.http(), BASE, "SECRETCODE")
    assert credentials.app_id
    assert "SECRETCODE" not in caplog.text
    assert "/app-manifests/<code>/conversions" in caplog.text


async def test_an_app_cannot_be_connected_again_by_an_agent(
    service: UDLService, fake: FakeGitHub
) -> None:

    await connect_app(service, fake)
    token = current_principal.set(Principal(kind=PrincipalKind.AGENT, name="agent"))
    try:
        with pytest.raises(NotAllowed):
            await service.call(
                "connect_account",
                {
                    "integration": "github",
                    "name": "work",
                    "method": "app",
                    "reconnect": True,
                    "options": {"api_url": BASE},
                },
            )
    finally:
        current_principal.reset(token)


async def test_installations_and_repos_follow_all_three_pages(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    repos = [f"acme/r{index}" for index in range(65)]
    fake.install_app(app_id, 42, "acme", repos)
    for extra in range(1, 65):
        fake.installations[1000 + extra] = {
            "id": 1000 + extra,
            "app_id": app_id,
            "account": f"org{extra}",
            "repos": [],
            "suspended": True,
        }
    found = await service.call("github_installations", {"account": "github:work"})
    assert isinstance(found, github_app.GitHubInstallations)
    assert len(found.installations) == 65
    main = next(one for one in found.installations if one.id == 42)
    assert len(main.repos) == 65
    assert set(main.repos) == set(repos)


async def test_an_app_installed_anew_is_found_after_the_old_id_is_forgotten(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    first = await service.call(
        "github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}
    )
    assert isinstance(first, PullDetail)
    del fake.installations[42]
    fake.install_app(app_id, 99, "acme", [REPO])
    second = await service.call(
        "github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}
    )
    assert isinstance(second, PullDetail)
    assert second.number == 7


async def test_the_annotations_of_failed_checks_are_read_at_once(
    service: UDLService, fake: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    fake.set_checks(
        "abc1234",
        check_run_body("first", "failure"),
        check_run_body("second", "failure"),
        check_run_body("fine", "success"),
    )
    started = 0
    both = asyncio.Event()

    async def at_once(self: GitHubClient, repo: str, run_id: int) -> list[str]:
        nonlocal started
        started += 1
        if started == 2:
            both.set()
        await asyncio.wait_for(both.wait(), timeout=1)
        return [f"note for {run_id}"]

    monkeypatch.setattr(GitHubClient, "check_annotations", at_once)
    found = await service.call(
        "github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}
    )
    assert isinstance(found, PullDetail)
    assert [check.name for check in found.checks] == ["first", "second", "fine"]
    assert [check.output.startswith("note for ") for check in found.checks] == [
        True,
        True,
        False,
    ]


async def test_an_app_closes_a_review_thread_with_the_rights_github_wants_for_it(
    service: UDLService, fake: FakeGitHub
) -> None:
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(SetAccountRequest(account="github:work", options={"repos": [REPO]}))
    opened = fake.review_comment("This leaks")

    closed = await service.call(
        "github_close_thread",
        {
            "account": "github:work",
            "repo": REPO,
            "number": 7,
            "thread": fake.thread_id(opened),
            "reply": "It is closed now.",
        },
    )

    assert isinstance(closed, ReviewThread)
    assert closed.closed
    assert fake.closed_threads == {fake.thread_id(opened)}
    # (Each token may do what its call needs, and no more.)
    asked = [one["permissions"] for one in fake.token_requests]
    assert {"pull_requests": "read"} in asked
    assert {"contents": "write", "pull_requests": "write"} in asked


def test_every_known_github_call_has_a_permission_and_unknown_ones_are_refused() -> None:

    assert app_permissions("GET", "https://api.github.com/repos/a/b/pulls") == {
        "pull_requests": "read"
    }
    assert app_permissions("POST", "https://api.github.com/repos/a/b/pulls") == {
        "pull_requests": "write"
    }
    assert app_permissions("PUT", "https://api.github.com/repos/a/b/pulls/1/merge") == {
        "pull_requests": "write",
        "contents": "write",
    }
    assert app_permissions("GET", "https://api.github.com/repos/a/b/issues/1") == {"issues": "read"}
    assert app_permissions("GET", "https://api.github.com/repos/a/b/issues/1/comments") == {
        "pull_requests": "read"
    }
    assert app_permissions("GET", "https://api.github.com/repos/a/b/branches/main") == {
        "contents": "read"
    }
    assert app_permissions("GET", "https://api.github.com/repos/a/b/git/trees/main") == {
        "contents": "read"
    }
    with pytest.raises(ConfigError):
        app_permissions("GET", "https://api.github.com/repos/a/b/unknown")
    with pytest.raises(ConfigError):
        app_permissions("DELETE", "https://api.github.com/repos/a/b/pulls/1")


async def test_every_public_github_client_call_has_a_permission(
    fake: FakeGitHub,
) -> None:

    client = new_client(SecretStr("token"), api_url=BASE, http=fake.http())
    assert isinstance(client, GitHubClient)
    calls = {
        "user": (),
        "get_repo": ("acme", "widgets"),
        "list_pulls": ("acme/widgets",),
        "pulls_page": ("acme/widgets",),
        "get_pull": ("acme/widgets", 7),
        "get_commit": ("acme/widgets", "abc"),
        "get_issue": ("acme/widgets", 1),
        "get_branch": ("acme/widgets", "main"),
        "list_paths": ("acme/widgets", "main"),
        "list_reviews": ("acme/widgets", 7),
        "pulls_if_changed": ("acme/widgets", None),
        "open_pull": ("acme/widgets", "branch", "main", "Title"),
        "update_pull": ("acme/widgets", 7, "Title"),
        "merge_pull": ("acme/widgets", 7),
        "list_check_runs": ("acme/widgets", "abc"),
        "checks_if_changed": ("acme/widgets", "abc", None),
        "check_annotations": ("acme/widgets", 1),
        "comments_if_changed": ("acme/widgets", 7, None),
        "review_comments_if_changed": ("acme/widgets", 7, None),
        "list_comments": ("acme/widgets", 7),
        "add_comment": ("acme/widgets", 7, "body"),
        "list_review_comments": ("acme/widgets", 7),
        "rerun_failed_jobs": ("acme/widgets", 1),
        "review_threads": ("acme/widgets", 7),
        "answer_review_comment": ("acme/widgets", 7, 8700, "body"),
        "close_thread": ("acme/widgets", "PRRT_8700"),
    }
    for name, method in inspect.getmembers(client, inspect.iscoroutinefunction):
        if name.startswith("_") or name in {"paginate", "token"}:
            continue
        assert name in calls, f"new public call {name} needs a permission test"
        caught: BaseException | None = None
        try:
            await method(*calls[name])
        except Exception as error:  # noqa: BLE001 - every call is asked against the fake
            caught = error
        if caught is not None:
            assert "no permission is known" not in str(caught).lower(), name
            assert "has no permission" not in str(caught).lower(), name


async def test_reconnecting_an_app_account_over_mcp_is_refused_and_the_old_one_still_works(
    service: UDLService, fake: FakeGitHub
) -> None:

    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    token = current_principal.set(Principal(kind=PrincipalKind.AGENT, name="agent-1"))
    try:
        with pytest.raises(NotAllowed):
            await service.connect_account(
                ConnectAccountRequest(
                    integration="github",
                    name="work",
                    method=ConnectMethod.APP,
                    reconnect=True,
                )
            )
        with pytest.raises(NotAllowed):
            await service.call("disconnect_account", {"account": "github:work"})
    finally:
        current_principal.reset(token)
    found = await service.call("github_installations", {"account": "github:work"})
    assert isinstance(found, github_app.GitHubInstallations)


async def test_bad_or_reused_or_expired_state_and_no_code_leave_no_connected_account(
    service: UDLService, fake: FakeGitHub, clock: FakeClock
) -> None:

    with pytest.raises(NotAllowed):
        await service.accounts.complete({"code": "code-x", "state": "unknown"})
    connection = await service.connect_account(
        ConnectAccountRequest(
            integration="github", name="work", method=ConnectMethod.APP, options={"api_url": BASE}
        )
    )
    assert connection.authorization_url is not None
    assert connection.manifest is not None
    state = parse_qs(urlsplit(connection.authorization_url).query)["state"][0]
    fake.manifest("code-1", connection.manifest)
    done = await service.accounts.complete({"code": "code-1", "state": state})
    assert done.account.status is Status.CONNECTED
    with pytest.raises(NotAllowed):
        await service.accounts.complete({"code": "code-1", "state": state})
    # a second flow, expired
    second = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="other",
            method=ConnectMethod.APP,
            options={"api_url": BASE, "app_name": "udl-other"},
        )
    )
    assert second.authorization_url is not None
    assert second.manifest is not None
    second_state = parse_qs(urlsplit(second.authorization_url).query)["state"][0]
    fake.manifest("code-2", second.manifest)
    await clock.advance(timedelta(hours=2))
    with pytest.raises(NotAllowed):
        await service.accounts.complete({"code": "code-2", "state": second_state})
    found = await service.accounts.get("github:other")
    assert found.status is not Status.CONNECTED
    # person says no: GitHub comes back without a code
    third = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="third",
            method=ConnectMethod.APP,
            options={"api_url": BASE, "app_name": "udl-third"},
        )
    )
    assert third.authorization_url is not None
    third_state = parse_qs(urlsplit(third.authorization_url).query)["state"][0]
    with pytest.raises((NotAllowed, ConfigError)):
        await service.accounts.complete({"state": third_state})
    assert (await service.accounts.get("github:third")).status is not Status.CONNECTED
    # name taken: GitHub refuses the exchange
    existing_name = next(iter(fake.apps.values()))["name"]
    fourth = await service.connect_account(
        ConnectAccountRequest(
            integration="github",
            name="fourth",
            method=ConnectMethod.APP,
            options={"api_url": BASE, "app_name": existing_name},
        )
    )
    assert fourth.authorization_url is not None
    assert fourth.manifest is not None
    fourth_state = parse_qs(urlsplit(fourth.authorization_url).query)["state"][0]
    fake.manifest("code-4", fourth.manifest)
    with pytest.raises((NotAllowed, ConfigError)):
        await service.accounts.complete({"code": "code-4", "state": fourth_state})
    assert (await service.accounts.get("github:fourth")).status is not Status.CONNECTED


async def test_two_calls_at_once_for_one_repo_ask_github_once_and_for_two_twice(
    service: UDLService, fake: FakeGitHub
) -> None:

    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO, "acme/gadgets"])
    await service.set_account(
        __import__("udl.integrations.models", fromlist=["SetAccountRequest"]).SetAccountRequest(
            account="github:work", options={"repos": [REPO]}
        )
    )
    before = len(fake.token_requests)
    await asyncio.gather(
        service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}),
        service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 8}),
    )
    assert len(fake.token_requests) == before + 3
    fake.repos["acme/gadgets"] = __import__("support.github", fromlist=["repo_body"]).repo_body(
        "acme/gadgets"
    )
    fake.pulls["acme/gadgets"] = [
        __import__("support.github", fromlist=["pull_body"]).pull_body("acme/gadgets", 1)
    ]
    await service.set_account(
        __import__("udl.integrations.models", fromlist=["SetAccountRequest"]).SetAccountRequest(
            account="github:work", options={"repos": [REPO, "acme/gadgets"]}
        )
    )
    before = len(fake.token_requests)
    await asyncio.gather(
        service.call("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}),
        service.call(
            "github_get_pull", {"account": "github:work", "repo": "acme/gadgets", "number": 1}
        ),
    )
    assert len(fake.token_requests) == before + 3


async def test_the_private_key_tokens_and_manifest_code_are_in_no_record_log_or_error(
    service: UDLService, fake: FakeGitHub, caplog: pytest.LogCaptureFixture
) -> None:

    caplog.set_level(logging.DEBUG)
    await connect_app(service, fake)
    app_id = next(iter(fake.apps))
    fake.install_app(app_id, 42, "acme", [REPO])
    await service.set_account(
        __import__("udl.integrations.models", fromlist=["SetAccountRequest"]).SetAccountRequest(
            account="github:work", options={"repos": [REPO]}
        )
    )
    errors: list[str] = []
    for name, body in (
        ("github_get_pull", {"account": "github:work", "repo": REPO, "number": 7}),
        ("disconnect_account", {"account": "github:work"}),
    ):
        try:
            await service.call(name, body)
        except (NotAllowed, ConfigError, PluginFailed, DoesNotExist) as error:
            errors.append(str(error))
    said: list[str] = []
    for kind in RECORD_KINDS.values():
        for one in await service.db.list_records(kind, RecordQuery()):
            said.append(one.model_dump_json())
    said += [caplog.text, "\n".join(errors)]
    everything = "\n".join(said)
    secrets = [TEST_PEM, "code-1", *fake.installation_tokens.keys()]
    for secret in secrets:
        assert secret not in everything, secret[:20]


async def test_a_personal_token_is_refused_at_every_app_step(
    service: UDLService, fake: FakeGitHub
) -> None:

    await connect_app(service, fake)
    token = current_principal.set(
        Principal(kind=PrincipalKind.USER, name="alice", scopes=frozenset({"read", "write"}))
    )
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
        with pytest.raises(NotAllowed):
            await service.connect_account(
                ConnectAccountRequest(
                    integration="github",
                    name="work",
                    method=ConnectMethod.APP,
                    reconnect=True,
                )
            )
        with pytest.raises(NotAllowed):
            await service.call("disconnect_account", {"account": "github:work"})
    finally:
        current_principal.reset(token)

"""
------------------
- test_plugin.py -
------------------

The github integration: who a token is (and that it may write each of the account's
repositories), what checking it says, each operation against the fake GitHub (the repositories
an account names, and only those), merging being the person's own (no MCP tool, and a confirm
that says which pull), and the watcher: what happens to a pull, each published once, reading a
repository again only when GitHub says it changed
"""

# System Imports
import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.clock import FakeClock
from support.generated import hints
from support.github import BASE, LOGIN, TOKEN, FakeGitHub, check_run_body
from support.integrations import MemoryState, RecordingSink, StubHandle
from udl.errors import ConfigError, DoesNotExist, NotAllowed, ReauthRequired
from udl.plugins.integrations.base import Account, AccountStatus, ConnectMethod
from udl.plugins.integrations.github.client import GitHubClient
from udl.plugins.integrations.github.kept import MAX_AGE
from udl.plugins.integrations.github.models import GhCheckRun, GhCommit
from udl.plugins.integrations.github.plugin import (
    CloseThreadRequest,
    CommentRequest,
    GetBranchRequest,
    GetCommitRequest,
    GetIssueRequest,
    GetPullRequest,
    GitHubIntegration,
    GitHubOptions,
    GitHubSettings,
    GitHubState,
    GitHubToken,
    ListPathsRequest,
    ListPullsRequest,
    MergePullRequest,
    OpenPullRequest,
    PullCursor,
    RerunRequest,
)

REPO = "acme/widgets"


@pytest.fixture
def fake() -> FakeGitHub:
    """A GitHub with a token, a repository and two open pulls."""
    return FakeGitHub()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def github(fake: FakeGitHub, clock: FakeClock) -> GitHubIntegration:
    """The integration, on the fake and a clock that stands still."""
    return GitHubIntegration(GitHubSettings(), http=fake.http(), clock=clock)


def options() -> GitHubOptions:
    """An account's options: the fake's repository, and its API."""
    return GitHubOptions(repos=[REPO], api_url=BASE)


def handle(
    found: GitHubOptions | None = None, *, token: str | None = TOKEN, refused: bool = False
) -> StubHandle[GitHubOptions]:
    """An account of the fake, connected with `token` (None: with none)."""
    account = Account(
        integration="github",
        name="work",
        method=ConnectMethod.TOKENS,
        status=AccountStatus.CONNECTED,
    )
    credentials = None if token is None else GitHubToken(token=SecretStr(token))
    return StubHandle(account, found or options(), credentials, refused=refused)


def failing_run(name: str = "pytest", run: int = 555) -> GhCheckRun:
    """A check run that failed, of the Actions run `run`."""
    return GhCheckRun(
        name=name,
        status="completed",
        conclusion="failure",
        html_url=f"https://github.com/acme/widgets/actions/runs/{run}",
    )


# ---------------------------------------------------------------------------------------------
# Who an account is
# ---------------------------------------------------------------------------------------------


async def test_identify_says_whose_token_it_is(github: GitHubIntegration) -> None:
    found = await github.identify(GitHubToken(token=SecretStr(TOKEN)), options())

    assert found.id == "99"
    assert found.display == f"{LOGIN} ({REPO})"


async def test_an_account_must_name_its_repositories(github: GitHubIntegration) -> None:
    with pytest.raises(ConfigError, match="names the repositories"):
        await github.identify(GitHubToken(token=SecretStr(TOKEN)), GitHubOptions(api_url=BASE))


async def test_a_token_that_may_not_write_is_refused(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = fake.repos[REPO]
    assert found.permissions is not None
    fake.repos[REPO] = found.model_copy(
        update={"permissions": found.permissions.model_copy(update={"push": False})}
    )

    with pytest.raises(NotAllowed, match="cannot work in every one"):
        await github.identify(GitHubToken(token=SecretStr(TOKEN)), options())


async def test_a_repository_it_cannot_see_is_refused(github: GitHubIntegration) -> None:
    with pytest.raises(NotAllowed, match="cannot work in"):
        await github.identify(
            GitHubToken(token=SecretStr(TOKEN)),
            GitHubOptions(repos=["acme/elsewhere"], api_url=BASE),
        )


async def test_a_connected_account_is_healthy(github: GitHubIntegration) -> None:
    health = await github.check(handle())

    assert health.ok
    assert health.problems == []


async def test_checking_says_what_is_broken(github: GitHubIntegration, fake: FakeGitHub) -> None:
    del fake.repos[REPO]

    health = await github.check(handle())

    assert health.ok is False
    assert health.problems
    assert "acme/widgets" in health.problems[0]


# ---------------------------------------------------------------------------------------------
# The operations
# ---------------------------------------------------------------------------------------------


def test_the_options_say_which_fields_are_for_an_app_and_which_udl_fills() -> None:
    for field in ("app_owner", "app_name", "app_workflows"):
        assert hints(GitHubOptions, field)["methods"] == ["app"]
    assert hints(GitHubOptions, "repos")["methods"] == ["tokens"]
    for field in ("app_id", "app_slug", "client_id"):
        assert hints(GitHubOptions, field)["filled"] is True


def test_merging_is_no_tool_for_an_agent() -> None:
    specs = {spec.name: spec for spec in GitHubIntegration.operation_specs()}

    assert specs["merge_pull"].hints.mcp is False
    assert specs["merge_pull"].hints.destructive
    browser_only = {
        "merge_pull",
        "make_signing_key",
        "remove_signing_key",
    }
    assert all(spec.hints.mcp for name, spec in specs.items() if name not in browser_only)


async def test_the_pulls_are_listed_a_page_at_a_time(github: GitHubIntegration) -> None:
    page = await github.list_pulls(handle(), ListPullsRequest(repo=REPO, limit=1))

    assert [pull.number for pull in page.items] == [7]
    assert page.next_page == "2"

    rest = await github.list_pulls(handle(), ListPullsRequest(repo=REPO, page="2", limit=1))

    assert [pull.number for pull in rest.items] == [8]
    assert rest.next_page is None


async def test_a_page_that_is_not_a_number_is_refused(github: GitHubIntegration) -> None:
    with pytest.raises(ConfigError, match="is not a page"):
        await github.list_pulls(handle(), ListPullsRequest(repo=REPO, page="the next one"))


async def test_a_pull_is_read_with_its_checks_and_comments(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.set_checks("abc1234", check_run_body("pytest", "failure"))
    fake.comment_as("Please fix the test")
    fake.review_comment("This line is wrong", path="src/app.py", line=42)

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert (found.number, found.state, found.head, found.base) == (
        7,
        "open",
        "feat/widgets",
        "main",
    )
    assert found.mergeable is True
    assert [(check.name, check.conclusion) for check in found.checks] == [("pytest", "failure")]
    assert [(note.author, note.body) for note in found.comments] == [
        ("human", "Please fix the test")
    ]
    assert [(note.path, note.line) for note in found.review_comments] == [("src/app.py", 42)]


async def test_a_pull_is_read_with_its_reviews(github: GitHubIntegration, fake: FakeGitHub) -> None:
    submitted = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    fake.reviews["acme/widgets#7"] = [
        {
            "id": 3,
            "state": "CHANGES_REQUESTED",
            "user": {"login": "human", "id": 12},
            "body": "Please fix",
            "submitted_at": submitted.isoformat(),
        }
    ]

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert [(one.state, one.author, one.body, one.submitted_at) for one in found.reviews] == [
        ("CHANGES_REQUESTED", "human", "Please fix", submitted)
    ]


async def test_what_a_pull_needs_is_asked_for_at_once(
    github: GitHubIntegration, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Everything but the pull itself waits for everything else here: one after the other, the
    first would wait forever."""
    asked = ("get_commit", "list_check_runs", "list_comments", "list_review_comments")
    together = asyncio.Barrier(len(asked) + 1)
    for name in (*asked, "list_reviews"):
        real = getattr(GitHubClient, name)

        async def waiting(
            client: GitHubClient, *args: object, real: Callable[..., Any] = real
        ) -> object:
            await together.wait()
            return await real(client, *args)

        monkeypatch.setattr(GitHubClient, name, waiting)

    async with asyncio.timeout(10):
        found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.number == 7


async def test_what_could_not_be_read_of_a_pull_is_udl_s_own_error(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.fail[f"GET /repos/{REPO}/issues/7/comments"] = 403

    with pytest.raises(NotAllowed):
        await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))


# A pull that was read a moment ago (45.56): a list of pulls takes that, a merge never does.


def lately(number: int = 7) -> GetPullRequest:
    """A pull as a list asks for it: one read within the last minute will do."""
    return GetPullRequest(repo=REPO, number=number, max_age=60)


async def test_a_list_takes_a_pull_that_was_read_within_the_minute(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    first = await github.get_pull(handle(), lately())
    fake.calls.clear()
    await clock.advance(timedelta(seconds=59))

    assert await github.get_pull(handle(), lately()) == first
    assert fake.calls == []

    await clock.advance(timedelta(seconds=2))
    await github.get_pull(handle(), lately())
    assert f"GET /repos/{REPO}/pulls/7" in fake.calls


async def test_a_pull_is_asked_for_afresh_unless_told_otherwise(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """(What a merge is decided on is what GitHub says now.)"""
    await github.get_pull(handle(), lately())
    fake.push("def5678")

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.head_sha == "def5678"
    fake.calls.clear()
    assert (await github.get_pull(handle(), lately())).head_sha == "def5678"
    assert fake.calls == [], "a fresh answer is kept too"


async def test_two_lists_at_once_read_a_pull_once(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    await asyncio.gather(*(github.get_pull(handle(), lately()) for _ in range(5)))

    assert fake.calls.count(f"GET /repos/{REPO}/pulls/7") == 1


async def test_another_pull_or_account_has_its_own(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    await github.get_pull(handle(), lately())
    fake.calls.clear()

    assert (await github.get_pull(handle(), lately(8))).number == 8
    other = handle()
    other.account = other.account.model_copy(update={"name": "home"})
    await github.get_pull(other, lately())

    assert fake.calls.count(f"GET /repos/{REPO}/pulls/8") == 1
    assert fake.calls.count(f"GET /repos/{REPO}/pulls/7") == 1


async def test_a_pull_that_could_not_be_read_is_asked_for_again(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    with pytest.raises(DoesNotExist):
        await github.get_pull(handle(), lately(99))
    fake.open_pull(number=99, head="feat/late")

    assert (await github.get_pull(handle(), lately(99))).number == 99


@pytest.mark.parametrize("what", ["comment", "rerun", "merge", "open", "close"])
async def test_what_udl_does_to_a_pull_is_seen_at_once(
    github: GitHubIntegration, fake: FakeGitHub, what: str
) -> None:
    fake.set_checks("abc1234", failing_run())
    opened = fake.review_comment("This leaks")
    await github.get_pull(handle(), lately())
    if what == "close":
        await github.close_thread(handle(), closing(fake.thread_id(opened), "Fixed."))
    elif what == "comment":
        await github.comment(handle(), CommentRequest(repo=REPO, number=7, body="Thanks"))
    elif what == "rerun":
        await github.rerun_checks(handle(), RerunRequest(repo=REPO, number=7))
    elif what == "merge":
        await github.merge_pull(
            handle(),
            MergePullRequest(repo=REPO, number=7, sha="abc1234", confirm="acme/widgets#7"),
        )
    else:
        await github.open_pull(
            handle(), OpenPullRequest(repo=REPO, title="Anew", head="feat/widgets", base="main")
        )
    fake.calls.clear()

    await github.get_pull(handle(), lately())

    assert f"GET /repos/{REPO}/pulls/7" in fake.calls


async def test_a_pull_that_changes_while_it_is_read_is_not_kept(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """(The answer may be from before the change, so the next one to ask reads it again.)"""
    fake.delay = 0.01
    reading = asyncio.create_task(github.get_pull(handle(), lately()))
    await asyncio.sleep(0.005)
    await github.comment(handle(), CommentRequest(repo=REPO, number=7, body="Thanks"))
    await reading
    fake.calls.clear()

    await github.get_pull(handle(), lately())

    assert f"GET /repos/{REPO}/pulls/7" in fake.calls


async def test_an_issue_is_read(github: GitHubIntegration, fake: FakeGitHub) -> None:
    updated = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)
    fake.add_issue(
        REPO,
        12,
        title="Something broke",
        body="It says something.",
        author="human",
        updated_at=updated,
    )

    found = await github.get_issue(handle(), GetIssueRequest(repo=REPO, number=12))

    assert (found.repo, found.number, found.title, found.state) == (
        REPO,
        12,
        "Something broke",
        "open",
    )
    assert (found.body, found.author, found.updated_at, found.is_pull) == (
        "It says something.",
        "human",
        updated,
        False,
    )
    assert found.html_url == "https://github.com/acme/widgets/issues/12"


async def test_a_pull_read_as_an_issue_says_it_is_a_pull(
    github: GitHubIntegration,
) -> None:
    found = await github.get_issue(handle(), GetIssueRequest(repo=REPO, number=7))

    assert found.is_pull is True
    assert found.title == "Add a widget"


async def test_a_commit_is_read_with_its_message_and_author(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    committed = datetime(2026, 12, 24, 8, 0, tzinfo=UTC)
    fake.add_commit(
        REPO, "0edfd354", message="First line\n\nThe body", author="Dev", committed_at=committed
    )

    found = await github.get_commit(handle(), GetCommitRequest(repo=REPO, sha="0edfd354"))

    assert (found.sha, found.title, found.message, found.author, found.committed_at) == (
        "0edfd354",
        "First line",
        "First line\n\nThe body",
        "Dev",
        committed,
    )
    assert found.html_url == "https://github.com/acme/widgets/commit/0edfd354"


async def test_a_branch_is_read_with_its_head_and_files(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.set_branch(REPO, "feat/x", "abc123", ["src/a.py", "README.md"])

    branch = await github.get_branch(handle(), GetBranchRequest(repo=REPO, branch="feat/x"))
    paths = await github.list_paths(handle(), ListPathsRequest(repo=REPO, ref="abc123"))

    assert (branch.repo, branch.name, branch.sha) == (REPO, "feat/x", "abc123")
    assert (paths.repo, paths.ref, paths.paths, paths.truncated) == (
        REPO,
        "abc123",
        ["src/a.py", "README.md"],
        False,
    )


async def test_paths_without_a_ref_are_the_default_branch_s(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.set_branch(REPO, "main", "abc123", ["src/a.py"])

    paths = await github.list_paths(handle(), ListPathsRequest(repo=REPO))

    assert paths.ref == "main"
    assert paths.paths == ["src/a.py"]


async def test_a_pull_is_read_with_when_its_head_was_committed(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """(27.6 needs it: a review bot's first comment counts only if it was written after the
    head's commit.)"""
    committed = datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    fake.commits["acme/widgets@abc1234"] = committed

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.head_committed_at == committed


@pytest.mark.parametrize(
    ("reason", "words"),
    [
        (
            "unknown_key",
            "GitHub doesn't know the signing key: add its public half to the account "
            "(Accounts → this account → Signing key).",
        ),
        (
            "no_user",
            "The committer's address isn't a confirmed address of the GitHub account that has "
            "the key.",
        ),
        (
            "unverified_email",
            "The committer's address isn't a confirmed address of the GitHub account that has "
            "the key.",
        ),
        (
            "bad_email",
            "The committer's address isn't a confirmed address of the GitHub account that has "
            "the key.",
        ),
        ("gpgverify_error", "GitHub doesn't show the commit as verified (`gpgverify_error`)."),
    ],
)
async def test_a_pull_says_why_its_head_is_not_verified(
    github: GitHubIntegration, fake: FakeGitHub, reason: str, words: str
) -> None:
    fake.verifications["acme/widgets@abc1234"] = GhCommit.Verification(
        verified=False, reason=reason
    )

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.head_unverified == words


async def test_a_verified_unsigned_or_unstated_head_has_no_unverified_words(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))
    assert found.head_unverified is None

    fake.verifications["acme/widgets@abc1234"] = GhCommit.Verification(
        verified=True, reason="valid"
    )
    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))
    assert found.head_unverified is None

    fake.verifications["acme/widgets@abc1234"] = GhCommit.Verification(
        verified=False, reason="unsigned"
    )
    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))
    assert found.head_unverified is None


async def test_a_pull_is_read_with_when_its_checks_started(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """(27.6 needs it: a review bot's first comment counts only if it was written after the head
    was pushed, and its earliest check's start is when it was.)"""
    fake.set_checks("abc1234", check_run_body("pytest", "success"))

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.checks[0].started_at is not None


async def test_a_repository_the_account_does_not_name_is_refused(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.repos["acme/elsewhere"] = fake.repos[REPO].model_copy(
        update={"full_name": "acme/elsewhere"}
    )

    with pytest.raises(NotAllowed, match="not one of this github account's"):
        await github.get_pull(handle(), GetPullRequest(repo="acme/elsewhere", number=7))


async def test_a_pull_is_opened_into_the_default_branch(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = await github.open_pull(
        handle(), OpenPullRequest(repo=REPO, head="feat/new", title="A new one", body="Why")
    )

    assert (found.number, found.title, found.base) == (9, "A new one", "main")
    assert fake.pull_of(REPO, 9).head.ref == "feat/new"


async def test_a_repository_is_named_as_the_account_names_it(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """GitHub's own names are not case-sensitive, so neither is the account's."""
    found = await github.get_pull(handle(), GetPullRequest(repo="ACME/Widgets", number=7))

    assert found.number == 7


async def test_a_pull_already_open_for_that_head_is_moved_to_a_base(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = await github.open_pull(
        handle(),
        OpenPullRequest(repo=REPO, head="feat/widgets", title="A better title", base="develop"),
    )

    assert (found.number, found.base) == (7, "develop")
    assert len(fake.pulls[REPO]) == 2


async def test_a_pull_already_open_for_that_head_is_updated(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = await github.open_pull(
        handle(), OpenPullRequest(repo=REPO, head="feat/widgets", title="A better title")
    )

    assert found.number == 7
    assert found.title == "A better title"
    assert len(fake.pulls[REPO]) == 2  # (no second pull for the same head)


async def test_an_update_that_names_no_title_or_body_leaves_them(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """(A second push is not a reason to wipe what a person wrote in the description, 27.5.)"""
    before = fake.pull_of(REPO, 7)

    found = await github.open_pull(handle(), OpenPullRequest(repo=REPO, head="feat/widgets"))

    assert found.number == 7
    assert found.title == before.title
    assert fake.pull_of(REPO, 7).body == before.body


async def test_a_pull_is_commented_on(github: GitHubIntegration, fake: FakeGitHub) -> None:
    found = await github.comment(handle(), CommentRequest(repo=REPO, number=7, body="Looks good"))

    assert (found.author, found.body) == (LOGIN, "Looks good")
    assert [note.body for note in fake.comments["acme/widgets#7"]] == ["Looks good"]


# A pull's review threads (45.61): a repository may want every one closed before a merge.


def closing(thread: str, reply: str | None = None, *, number: int = 7) -> CloseThreadRequest:
    """Asking for a thread of a pull to be closed."""
    return CloseThreadRequest(repo=REPO, number=number, thread=thread, reply=reply)


async def test_a_pull_is_read_with_its_review_threads(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    first = fake.review_comment("This leaks", path="src/app.py", line=12, login="claude[bot]")
    fake.review_comment("Fixed in abc1234", login="dev", reply_to=first.id)
    fake.review_comment("Confirmed.", login="claude[bot]", reply_to=first.id)
    second = fake.review_comment("A typo", path="README.md", line=3)
    fake.review_comment("Here too", reply_to=second.id)
    fake.closed_threads.add(fake.thread_id(second))

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.threads is not None
    one, two = found.threads
    assert (one.id, one.path, one.line, one.closed) == (
        fake.thread_id(first),
        "src/app.py",
        12,
        False,
    )
    assert (one.author, one.body, one.html_url) == ("claude[bot]", "This leaks", first.html_url)
    # (The last answer of somebody else: what its author says afterwards isn't an answer.)
    assert (one.answered_by, one.answer) == ("dev", "Fixed in abc1234")
    assert (two.closed, two.answered_by, two.answer) == (True, "", None)


async def test_a_pull_with_nothing_on_its_diff_costs_no_request_for_threads(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.threads == []
    assert "POST /graphql" not in fake.calls


async def test_a_pull_is_read_all_the_same_when_github_will_not_give_its_threads(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.review_comment("This leaks")
    fake.graphql_errors = [{"type": "FORBIDDEN", "message": "Resource not accessible"}]

    found = await github.get_pull(handle(), GetPullRequest(repo=REPO, number=7))

    assert found.threads is None
    assert [note.body for note in found.review_comments] == ["This leaks"]


async def test_an_answered_thread_is_closed(github: GitHubIntegration, fake: FakeGitHub) -> None:
    opened = fake.review_comment("This leaks", login="claude[bot]")
    fake.review_comment("Fixed in abc1234", login="dev", reply_to=opened.id)

    closed = await github.close_thread(handle(), closing(fake.thread_id(opened)))

    assert (closed.id, closed.closed, closed.answer) == (
        fake.thread_id(opened),
        True,
        "Fixed in abc1234",
    )
    assert fake.closed_threads == {fake.thread_id(opened)}
    assert len(fake.review_comments["acme/widgets#7"]) == 2


async def test_a_thread_nobody_answered_is_closed_with_an_answer_only(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    opened = fake.review_comment("This leaks", path="src/app.py", line=12, login="claude[bot]")

    with pytest.raises(NotAllowed, match=r"nobody answered .*src/app\.py:12"):
        await github.close_thread(handle(), closing(fake.thread_id(opened)))
    with pytest.raises(NotAllowed, match="nobody answered"):
        await github.close_thread(handle(), closing(fake.thread_id(opened), "  "))
    assert fake.closed_threads == set()

    closed = await github.close_thread(
        handle(), closing(fake.thread_id(opened), "Fixed in abc1234")
    )

    assert (closed.closed, closed.answered_by, closed.answer) == (
        True,
        LOGIN,
        "Fixed in abc1234",
    )
    said = fake.review_comments["acme/widgets#7"][-1]
    assert (said.body, said.in_reply_to_id) == ("Fixed in abc1234", opened.id)


@pytest.mark.parametrize(("author", "answered_by"), [("claude[bot]", LOGIN), (LOGIN, "")])
async def test_an_answer_is_written_once_when_closing_is_tried_again(
    github: GitHubIntegration, fake: FakeGitHub, author: str, answered_by: str
) -> None:
    """(Also in a thread that udl's own account opened: an answer is somebody else's, and what
    its author adds isn't one.)"""
    opened = fake.review_comment("This leaks", login=author)
    asked = closing(fake.thread_id(opened), "Fixed in abc1234")
    fake.threads_stay = True
    with pytest.raises(NotAllowed):
        await github.close_thread(handle(), asked)
    fake.threads_stay = False

    closed = await github.close_thread(handle(), asked)

    assert (closed.closed, closed.answered_by) == (True, answered_by)
    answers = [note.body for note in fake.review_comments["acme/widgets#7"][1:]]
    assert answers == ["Fixed in abc1234"]


async def test_a_closed_thread_stays_as_it_is(github: GitHubIntegration, fake: FakeGitHub) -> None:
    opened = fake.review_comment("This leaks")
    fake.closed_threads.add(fake.thread_id(opened))
    fake.calls.clear()

    closed = await github.close_thread(handle(), closing(fake.thread_id(opened), "Once more"))

    assert closed.closed
    assert fake.calls == ["POST /graphql"]  # (read, and nothing written)


async def test_a_thread_of_another_pull_is_not_closed(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """GitHub closes any thread whose id it is given: which pull it is on is udl's to check."""
    elsewhere = fake.review_comment("Not yours", number=8)
    fake.review_comment("Yours")

    with pytest.raises(DoesNotExist, match="acme/widgets#7 has no review thread"):
        await github.close_thread(handle(), closing(fake.thread_id(elsewhere), "Done"))
    with pytest.raises(NotAllowed, match="not one of"):
        await github.close_thread(
            handle(),
            CloseThreadRequest(
                repo="acme/elsewhere", number=8, thread=fake.thread_id(elsewhere), reply="Done"
            ),
        )

    assert fake.closed_threads == set()


async def test_a_pulls_failed_checks_are_run_again(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.set_checks("abc1234", failing_run("pytest", 555), failing_run("ruff", 556))

    found = await github.rerun_checks(handle(), RerunRequest(repo=REPO, number=7))

    assert found.runs == [555, 556]
    assert sorted(found.checks) == ["pytest", "ruff"]
    assert sorted(fake.reruns) == ["acme/widgets@555", "acme/widgets@556"]


async def test_a_pull_with_no_failed_check_has_nothing_to_run_again(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    fake.set_checks("abc1234", check_run_body("pytest", "success"))

    with pytest.raises(NotAllowed, match="no failed check"):
        await github.rerun_checks(handle(), RerunRequest(repo=REPO, number=7))


async def test_a_merge_says_which_pull_it_is(github: GitHubIntegration) -> None:
    with pytest.raises(ConfigError, match="confirm=acme/widgets#7"):
        await github.merge_pull(
            handle(),
            MergePullRequest(repo=REPO, number=7, sha="abc1234", confirm="acme/widgets#8"),
        )


async def test_a_pull_is_merged_by_its_reviewed_commit(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    found = await github.merge_pull(
        handle(),
        MergePullRequest(repo=REPO, number=7, sha="abc1234", confirm="acme/widgets#7"),
    )

    assert found.merged is True
    assert fake.merged == ["acme/widgets#7"]


async def test_a_merge_of_another_commit_merges_nothing(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    with pytest.raises(NotAllowed, match="Head branch was modified"):
        await github.merge_pull(
            handle(),
            MergePullRequest(repo=REPO, number=7, sha="other", confirm="acme/widgets#7"),
        )

    assert fake.merged == []


# ---------------------------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------------------------


async def until(check: Callable[[], bool], clock: FakeClock) -> None:
    """Move the clock on, a second at a time, until `check()` (or fail after 5 minutes)."""
    for _ in range(300):
        if check():
            return
        await clock.advance(timedelta(seconds=1))
    raise AssertionError("it never happened")


def watching(
    github: GitHubIntegration,
    account: StubHandle[GitHubOptions],
    sink: RecordingSink,
    state: MemoryState,
) -> asyncio.Task[None]:
    """The integration's watcher, running until the test cancels it."""
    return asyncio.create_task(github.watch(account, sink, state))


async def test_the_first_look_is_a_baseline(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    """What is already there when a repository is watched first is not news (a new automation
    would otherwise be told of every pull there ever was)."""
    fake.set_checks("abc1234", check_run_body("pytest", "failure"))
    fake.comment_as("An old comment")
    sink = RecordingSink(GitHubIntegration)
    state = MemoryState(GitHubIntegration.state_model)
    task = watching(github, handle(), sink, state)
    try:
        await until(lambda: bool(state.saved), clock)
        await clock.advance(timedelta(seconds=180))
    finally:
        task.cancel()
        await asyncio.wait([task])

    assert sink.emitted == []
    saved = state.saved[-1]
    assert isinstance(saved, GitHubState)
    assert set(saved.pulls) == {"acme/widgets#7", "acme/widgets#8"}
    assert saved.pulls["acme/widgets#7"].checks != ""


async def test_the_watcher_publishes_what_happens_to_a_pull(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    sink = RecordingSink(GitHubIntegration)
    state = MemoryState(GitHubIntegration.state_model)
    task = watching(github, handle(), sink, state)
    try:
        await until(lambda: bool(state.saved), clock)  # (the baseline: nothing published)

        fake.push("def5678", number=7)
        await until(lambda: any(e.event_type == "github.pr.updated" for e in sink.emitted), clock)

        fake.set_checks("def5678", check_run_body("pytest", None))
        await until(lambda: bool(fake.checks), clock)
        fake.finish_check("def5678", "failure")
        await until(
            lambda: any(e.event_type == "github.pr.checks_finished" for e in sink.emitted), clock
        )

        fake.comment_as("Please fix the test")
        await until(lambda: any(e.event_type == "github.pr.commented" for e in sink.emitted), clock)

        fake.review_comment("This line is wrong")
        await until(
            lambda: len([e for e in sink.emitted if e.event_type == "github.pr.commented"]) == 2,
            clock,
        )

        fake.merge(number=7)
        await until(lambda: any(e.event_type == "github.pr.merged" for e in sink.emitted), clock)
    finally:
        task.cancel()
        await asyncio.wait([task])

    kinds = [emitted.event_type for emitted in sink.emitted]
    assert kinds.count("github.pr.updated") == 1
    assert kinds.count("github.pr.checks_finished") == 1
    assert kinds.count("github.pr.commented") == 2  # (one on the conversation, one on the diff)
    assert kinds.count("github.pr.merged") == 1
    checks = next(e for e in sink.emitted if e.event_type == "github.pr.checks_finished")
    assert checks.data["conclusion"] == "failure"
    assert checks.data["failed"] == ["pytest"]
    assert checks.data["head_sha"] == "def5678"
    comment = next(e for e in sink.emitted if e.event_type == "github.pr.commented")
    assert (comment.data["author"], comment.data["is_bot"]) == ("human", False)
    assert (comment.data["path"], comment.data["line"]) == (None, None)
    review = [e for e in sink.emitted if e.event_type == "github.pr.commented"][-1]
    assert (review.data["path"], review.data["line"]) == ("src/app.py", 42)
    merged = next(e for e in sink.emitted if e.event_type == "github.pr.merged")
    assert merged.data["merged_by"] == LOGIN
    assert len({emitted.dedupe_key for emitted in sink.emitted}) == len(sink.emitted)


async def test_a_rerun_s_verdict_is_published(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    """A rerun runs the failed jobs again: the pull itself does not change, and its checks do."""
    sink = RecordingSink(GitHubIntegration)
    state = MemoryState(GitHubIntegration.state_model)
    task = watching(github, handle(), sink, state)
    try:
        await until(lambda: bool(state.saved), clock)
        fake.set_checks("abc1234", failing_run("pytest", 555))
        await until(
            lambda: any(e.event_type == "github.pr.checks_finished" for e in sink.emitted), clock
        )

        await github.rerun_checks(handle(), RerunRequest(repo=REPO, number=7))
        fake.set_checks("abc1234", check_run_body("pytest", None))
        await clock.advance(timedelta(seconds=180))
        fake.finish_check("abc1234", "success")
        await until(
            lambda: (
                len([e for e in sink.emitted if e.event_type == "github.pr.checks_finished"]) == 2
            ),
            clock,
        )
    finally:
        task.cancel()
        await asyncio.wait([task])

    verdicts = [
        (e.data["conclusion"], e.data["failed"])
        for e in sink.emitted
        if e.event_type == "github.pr.checks_finished"
    ]
    assert verdicts == [("failure", ["pytest"]), ("success", [])]
    assert len(fake.reruns) == 1


@pytest.mark.parametrize("what", ["push", "comment", "check"])
async def test_what_the_watcher_sees_is_no_longer_kept(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock, what: str
) -> None:
    """The one pull that changed is read again, and the other isn't."""
    fake.set_checks("abc1234", check_run_body("pytest", None))
    state = MemoryState(GitHubIntegration.state_model)
    task = watching(github, handle(), RecordingSink(GitHubIntegration), state)
    try:
        await until(lambda: bool(state.saved), clock)
        for number in (7, 8):
            await github.get_pull(
                handle(), GetPullRequest(repo=REPO, number=number, max_age=MAX_AGE)
            )
        looks = len(state.saved)
        if what == "push":
            fake.push("def5678")
        elif what == "comment":
            fake.comment("Please fix it")
        else:
            fake.finish_check("abc1234", "success")
        await until(lambda: len(state.saved) > looks, clock)
        fake.calls.clear()

        for number in (7, 8):
            await github.get_pull(
                handle(), GetPullRequest(repo=REPO, number=number, max_age=MAX_AGE)
            )
    finally:
        task.cancel()
        await asyncio.wait([task])

    assert f"GET /repos/{REPO}/pulls/7" in fake.calls
    assert f"GET /repos/{REPO}/pulls/8" not in fake.calls


async def test_a_pull_nothing_happened_to_costs_no_rate_limit(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    """Every ask about a pull that did not change is a 304, and a 304 costs no rate limit: a
    watcher may ask every minute and leave the hour's 5000 calls to the merges and comments."""
    state = MemoryState(GitHubIntegration.state_model)
    task = watching(github, handle(), RecordingSink(GitHubIntegration), state)
    try:
        await until(lambda: bool(state.saved), clock)
        fake.conditionals.clear()

        await clock.advance(timedelta(seconds=180))
    finally:
        task.cancel()
        await asyncio.wait([task])

    assert fake.conditionals
    assert set(fake.conditionals) == {304}


async def test_a_comment_on_a_later_page_is_published(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    """A pull's comments are paged, and a new one lands on the last page: a 304 from page one says
    nothing about it, so a list longer than a page is read whole."""
    fake.page_size = 2
    for text in ("one", "two", "three"):
        fake.comment_as(text)
    state = MemoryState(GitHubIntegration.state_model)
    sink = RecordingSink(GitHubIntegration)
    task = watching(github, handle(), sink, state)
    try:
        await until(lambda: bool(state.saved), clock)  # (the baseline)
        fake.comment_as("four")

        await until(lambda: any(e.event_type == "github.pr.commented" for e in sink.emitted), clock)
    finally:
        task.cancel()
        await asyncio.wait([task])

    said = [e.data["body"] for e in sink.emitted if e.event_type == "github.pr.commented"]
    # (The digest says the list changed; each comment's dedupe key is what keeps the old ones
    # from being published twice.)
    assert "four" in said


async def test_a_pull_opened_after_an_empty_first_look_is_published(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    """A repository with no pulls at its first look is not a baseline for the ones it gets after:
    the first of them is news."""
    fake.pulls[REPO].clear()
    state = MemoryState(GitHubIntegration.state_model)
    sink = RecordingSink(GitHubIntegration)
    task = watching(github, handle(), sink, state)
    try:
        await until(lambda: bool(state.saved), clock)
        fake.open_pull(title="The first one")

        await until(lambda: any(e.event_type == "github.pr.opened" for e in sink.emitted), clock)
    finally:
        task.cancel()
        await asyncio.wait([task])

    opened = [e for e in sink.emitted if e.event_type == "github.pr.opened"]
    assert [e.data["title"] for e in opened] == ["The first one"]


async def test_a_pull_that_is_open_cannot_be_made_a_draft(
    github: GitHubIntegration, fake: FakeGitHub
) -> None:
    """GitHub's REST API changes a pull's title, body, base and state, not whether it is a draft
    (that needs GraphQL), so a draft asked for an open pull is refused rather than ignored."""
    with pytest.raises(NotAllowed, match="draft"):
        await github.open_pull(
            handle(), OpenPullRequest(repo=REPO, head="feat/widgets", title="A", draft=True)
        )

    assert not [call for call in fake.calls if call.startswith(("PATCH", "POST"))]


async def test_a_pull_whose_head_moved_is_left_to_the_repository(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    """Its checks were read, then its head moved: what they say is another commit's, and the
    repository's own look says what the push did."""
    pull = fake.pull_of(REPO, 7)
    fake.pulls[REPO][0] = pull.model_copy(
        update={"head": pull.head.model_copy(update={"sha": "def5678"})}
    )
    fake.set_checks("abc1234", check_run_body("pytest", "failure"))
    state = MemoryState(GitHubIntegration.state_model)
    state.saved.append(
        GitHubState(
            pulls={
                "acme/widgets#7": PullCursor(
                    head_sha="abc1234", state="open", updated_at=pull.updated_at
                ),
                "acme/widgets#8": PullCursor(
                    head_sha="9999999",
                    state="open",
                    updated_at=fake.pull_of(REPO, 8).updated_at,
                ),
            }
        )
    )
    sink = RecordingSink(GitHubIntegration)
    task = watching(github, handle(), sink, state)
    try:
        await until(lambda: bool(state.saved) and len(state.saved) > 1, clock)
    finally:
        task.cancel()
        await asyncio.wait([task])

    assert [e.event_type for e in sink.emitted] == []
    saved = state.saved[-1]
    assert isinstance(saved, GitHubState)
    assert saved.pulls["acme/widgets#7"].head_sha == "abc1234"


async def test_the_watcher_goes_on_from_where_it_was(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    state = MemoryState(GitHubIntegration.state_model)
    first = RecordingSink(GitHubIntegration)
    task = watching(github, handle(), first, state)
    await until(lambda: bool(state.saved), clock)
    task.cancel()
    await asyncio.wait([task])

    fake.open_pull(number=9, head="feat/another")
    again = RecordingSink(GitHubIntegration)
    task = watching(github, handle(), again, state)
    try:
        await until(lambda: len(again.emitted) >= 1, clock)
        await clock.advance(timedelta(seconds=180))
    finally:
        task.cancel()
        await asyncio.wait([task])

    assert [emitted.event_type for emitted in again.emitted] == ["github.pr.opened"]
    assert again.emitted[0].data["number"] == 9


async def test_a_github_account_without_a_token_says_how_to_connect_it_again(
    github: GitHubIntegration,
) -> None:
    sink = RecordingSink(GitHubIntegration)
    state = MemoryState(GitHubIntegration.state_model)

    with pytest.raises(ReauthRequired) as raised:
        async with asyncio.timeout(1):
            await github.watch(handle(token=None), sink, state)

    assert raised.value.hint == ("Connect it again: `udl accounts add github <name> --reconnect`.")


async def test_the_watcher_stops_when_the_credentials_are_refused(
    github: GitHubIntegration, clock: FakeClock
) -> None:
    sink = RecordingSink(GitHubIntegration)
    state = MemoryState(GitHubIntegration.state_model)

    with pytest.raises(ReauthRequired, match="credentials were refused"):
        async with asyncio.timeout(1):
            await github.watch(handle(refused=True), sink, state)


async def test_its_state_is_the_etags_and_the_pulls_it_saw(
    github: GitHubIntegration, fake: FakeGitHub, clock: FakeClock
) -> None:
    fake.set_checks("abc1234", check_run_body("pytest", "failure"))
    state = MemoryState(GitHubIntegration.state_model)
    task = watching(github, handle(), RecordingSink(GitHubIntegration), state)
    await until(lambda: bool(state.saved), clock)
    task.cancel()
    await asyncio.wait([task])

    saved = state.saved[-1]
    assert isinstance(saved, GitHubState)
    assert set(saved.etags) == {REPO}
    assert set(saved.pulls) == {"acme/widgets#7", "acme/widgets#8"}
    cursor = saved.pulls["acme/widgets#7"]
    assert (cursor.head_sha, cursor.state) == ("abc1234", "open")
    assert cursor.checks_etag is not None
    assert cursor.comments_etag is not None
    assert cursor.checks != ""


@pytest.mark.parametrize("value", ["feat/..", "/feat/x", "feat%2e/x", "feat?x", "feat#x"])
async def test_the_operations_refuse_an_unsafe_branch_or_ref(
    github: GitHubIntegration, value: str
) -> None:
    with pytest.raises(ConfigError):
        await github.get_branch(handle(), GetBranchRequest(repo=REPO, branch=value))
    with pytest.raises(ConfigError):
        await github.list_paths(handle(), ListPathsRequest(repo=REPO, ref=value))


@pytest.mark.parametrize("sha", ["abc", "g" * 7, "a" * 41])
async def test_the_operation_refuses_a_sha_that_is_not_7_to_40_hex(
    github: GitHubIntegration, sha: str
) -> None:
    with pytest.raises(ConfigError):
        await github.get_commit(handle(), GetCommitRequest(repo=REPO, sha=sha))

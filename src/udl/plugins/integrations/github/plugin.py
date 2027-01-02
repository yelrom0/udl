"""
-------------
- plugin.py -
-------------

The github integration: the pull requests of the repositories an account names, as operations
(list them, read one, open one, comment, run a pull's failed checks again, merge it), and as a
watcher that publishes what happens to them (github.pr.opened, .updated, .checks_finished,
.commented, .merged and .closed), each once, reading each repository again only when GitHub
says it changed (the pulls' ETag) and each pull only when it was updated.

An account is connected with a fine-grained personal access token (ConnectMethod.TOKENS): it
must be able to see each of the account's repositories and to write their pull requests, which
connecting it checks (identify), so an account that is connected can open a pull and merge one.
The token is kept in the secret store, never in the account.

Merging is no MCP tool (OperationHints.mcp=False): it is destructive and the person's own, so
an agent is never offered it, and it refuses an MCP or automation caller itself. (The
orchestrator's `orch_merge` is one: it merges only what is ready and reviewed, and calls this as
udl, 45.52.)
"""

# System Imports
import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import string
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Annotated, Any, Final
from urllib.parse import urlsplit

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, SecretStr

from udl.automations.events import EventType
from udl.clock import Clock, pause

# Local Imports
from udl.core.markdown import Markdown
from udl.errors import ConfigError, DoesNotExist, NotAllowed, ReauthRequired, UDLError
from udl.http import HttpClientFactory
from udl.plugins.integrations.base import (
    Account,
    AccountHandle,
    AccountHealth,
    AccountIdentity,
    AccountOptions,
    ConnectMethod,
    Credentials,
    Duration,
    EventSink,
    FileOnly,
    Integration,
    IntegrationSettings,
    ItemsPage,
    JsonObject,
    OperationHints,
    StateStore,
    UISpec,
    account_resource,
    integration_operation,
    ui_field,
)
from udl.plugins.integrations.github.app import (
    AppTokens,
    GitHubAppCredentials,
    GitHubInstallations,
    convert_manifest,
)
from udl.plugins.integrations.github.client import (
    DEFAULT_API_URL,
    GitHubClient,
    MergeMethod,
    PullStateFilter,
    check_reference,
    check_sha,
    new_client,
    repo_name,
    web_base,
)
from udl.plugins.integrations.github.events import (
    EVENT_TYPES,
    ChecksFinished,
    PullClosed,
    PullCommented,
    PullEvent,
    PullMerged,
    PullOpened,
    PullUpdated,
)
from udl.plugins.integrations.github.kept import MAX_AGE, KeptPulls
from udl.plugins.integrations.github.models import (
    GhBranch,
    GhCheckRun,
    GhComment,
    GhCommit,
    GhIssue,
    GhPull,
    GhRepo,
    GhReview,
    GhReviewComment,
    GhReviewThread,
    GhTree,
)

from . import signing

log = logging.getLogger(__name__)

__all__ = [
    "GitHubAppCredentials",
    "GitHubIntegration",
    "GitHubOptions",
    "GitHubSettings",
    "GitHubState",
    "GitHubToken",
]

# An Actions run's page, which is where a check run's id is: /actions/runs/12345.
_RUN: Final = re.compile(r"/actions/runs/(\d+)")


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


class _NoRequest(_Model):
    """A request with no fields."""


# ---------------------------------------------------------------------------------------------
# What an account is
# ---------------------------------------------------------------------------------------------


class GitHubSettings(IntegrationSettings):
    """The github integration's settings."""

    poll_every: Duration = timedelta(seconds=60)
    """How often the watcher asks each repository what changed."""


class GitHubOptions(AccountOptions):
    """A github account's options."""

    repos: list[Annotated[str, Field(pattern=r"^[^/\s]+/[^/\s]+$")]] = Field(
        default_factory=list[Annotated[str, Field(pattern=r"^[^/\s]+/[^/\s]+$")]],
        json_schema_extra=ui_field(
            label="Repositories",
            widget="lines",
            placeholder="acme/widgets",
            help="The repositories it works in, owner/name, one per line.",
            methods=("tokens",),
        ),
    )
    """The repositories it works in (owner/name, e.g. acme/widgets): its operations and its
    watcher only ever touch these."""
    api_url: Annotated[str, FileOnly()] = DEFAULT_API_URL
    """Where GitHub's API is: it may be given by the server's own key or by a person signed in
    through the browser when the account is connected, and changed later only by the server's
    own key; never over MCP or by an automation."""
    app_owner: str | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="For whom",
            placeholder="organisation name, blank for your own account",
            help="The organisation to create the app in; leave blank for your own GitHub account.",
            methods=("app",),
        ),
    )
    """For creating a GitHub App: the organisation it is created in (None: the person's own)."""
    app_name: str | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="App name",
            placeholder="udl-abcd",
            help=(
                "A name unique on all of GitHub, 34 characters at most; "
                "blank picks udl-<4 letters>."
            ),
            methods=("app",),
        ),
    )
    """For creating a GitHub App: its name (default udl-<4 letters>)."""
    app_workflows: bool = Field(
        default=True,
        json_schema_extra=ui_field(
            label="May change workflow files",
            help="Without this, a push touching .github/workflows/ is refused by GitHub.",
            methods=("app",),
        ),
    )
    """For creating a GitHub App: whether it may change workflow files."""
    app_id: int | None = Field(default=None, json_schema_extra=ui_field(filled=True))
    """The created GitHub App's numeric id."""
    app_slug: str | None = Field(default=None, json_schema_extra=ui_field(filled=True))
    """The created GitHub App's slug."""
    client_id: str | None = Field(default=None, json_schema_extra=ui_field(filled=True))
    """The created GitHub App's OAuth client id."""


class GitHubToken(BaseModel):
    """The token a github account is connected with."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    token: SecretStr = Field(
        json_schema_extra=ui_field(
            label="Token",
            placeholder="ghp_… or op://vault/item/field",
            help=(
                "A fine-grained personal access token for the account's repositories, with Pull "
                "requests: read and write (and Actions: write, to run a pull's failed checks "
                "again) — or a 1Password reference, read when it is used and never stored."
            ),
        )
    )
    """A fine-grained personal access token for the account's repositories, with Pull requests:
    read and write (and Actions: write, to run a pull's failed checks again)."""


class PullCursor(BaseModel):
    """What the watcher last saw of a pull request."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)

    head_sha: str
    """The commit at its head."""
    state: str
    """Where it was: open, closed or merged."""
    updated_at: AwareDatetime | None = None
    """When GitHub last said it changed (None: it did not say)."""
    checks: str = ""
    """A digest of its checks, so they are published when they change."""
    comments: str = ""
    """A digest of its conversation's comments, so a new one is published."""
    review: str = ""
    """A digest of the comments on its diff, so a new one is published."""
    checks_etag: str | None = None
    """The ETag of its head's checks, so asking about them again costs no rate limit."""
    comments_etag: str | None = None
    """The ETag of its conversation's comments (see checks_etag)."""
    review_etag: str | None = None
    """The ETag of the comments on its diff (see checks_etag)."""
    checks_paged: bool = False
    """Whether its checks took more than a page, so page one's ETag says nothing (read whole)."""
    comments_paged: bool = False
    """Whether its conversation took more than a page (see checks_paged)."""
    review_paged: bool = False
    """Whether its diff's comments took more than a page (see checks_paged)."""


class GitHubState(BaseModel):
    """The watcher's cursor: each repository's ETag, and each pull request it has seen."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    etags: dict[str, str] = Field(default_factory=dict[str, str])
    """The ETag of each repository's last answer, so an unchanged one is a 304."""
    pulls: dict[str, PullCursor] = Field(default_factory=dict[str, PullCursor])
    """What it last saw of each pull, by owner/name#number."""


# ---------------------------------------------------------------------------------------------
# What the operations answer
# ---------------------------------------------------------------------------------------------


class PullInfo(_Model):
    """A pull request."""

    repo: str
    """The repository (owner/name)."""
    number: int
    """Its number."""
    title: str
    """Its title."""
    state: str
    """Where it is: open, closed or merged."""
    draft: bool
    """Whether it is a draft."""
    merged: bool
    """Whether it was merged."""
    head: str
    """The branch its head is."""
    head_sha: str
    """The commit at its head."""
    base: str
    """The branch it is into."""
    author: str
    """Who opened it."""
    html_url: str
    """Its page on GitHub."""
    updated_at: AwareDatetime | None = None
    """When GitHub last said it changed."""

    @classmethod
    def of(cls, repo: str, pull: GhPull) -> PullInfo:
        """`pull`, of `repo`, as udl shows it."""
        return cls(
            repo=repo,
            number=pull.number,
            title=pull.title,
            state=_state_of(pull),
            draft=pull.draft,
            merged=pull.merged,
            head=pull.head.ref,
            head_sha=pull.head.sha,
            base=pull.base.ref,
            author=pull.user.login,
            html_url=pull.html_url,
            updated_at=pull.updated_at,
        )


class CheckInfo(_Model):
    """One of a commit's checks."""

    name: str
    """Its name."""
    status: str
    """Where it is: queued, in_progress or completed."""
    conclusion: str | None = None
    """What it concluded, once it has (success, failure, neutral, skipped...)."""
    started_at: AwareDatetime | None = None
    """When it started (None: GitHub did not say). The earliest of a head's checks is when its
    push was: what a review bot's comment without a sha is compared against (27.6)."""
    output: str = ""
    """What the check printed (its output's title and summary) and its annotations."""

    @classmethod
    def of(cls, run: GhCheckRun, *, annotations: list[str] | None = None) -> CheckInfo:
        parts = [
            run.output.title if run.output else None,
            run.output.summary if run.output else None,
            *(annotations or []),
        ]
        return cls(
            name=run.name,
            status=run.status,
            conclusion=run.conclusion,
            started_at=run.started_at,
            output=" ".join(part for part in parts if part)[:2000],
        )


async def _annotations(client: GitHubClient, repo: str, run: GhCheckRun) -> list[str]:
    """A failed check's annotations, or none when GitHub will not give them."""
    if run.id == 0 or run.status != "completed":
        return []
    if (run.conclusion or "") in ("success", "neutral", "skipped"):
        return []
    try:
        return await client.check_annotations(repo, run.id)
    except (UDLError, TimeoutError, OSError) as error:
        log.warning("%s check %s: annotations could not be read (%s)", repo, run.name, error)
        return []


async def _checks_of(client: GitHubClient, repo: str, sha: str) -> list[CheckInfo]:
    """The checks of a commit, the failed ones with what they say."""
    checks = await client.list_check_runs(repo, sha)
    annotations = await asyncio.gather(*(_annotations(client, repo, run) for run in checks))
    return [
        CheckInfo.of(run, annotations=found) for run, found in zip(checks, annotations, strict=True)
    ]


async def _commit_of(client: GitHubClient, repo: str, sha: str) -> GhCommit | None:
    """A pull's head as a commit (None: the pull names none)."""
    return await client.get_commit(repo, sha) if sha else None


class CommentInfo(_Model):
    """A comment on a pull request."""

    id: int
    """Its id (GitHub's)."""
    author: str
    """Who wrote it."""
    body: Markdown
    """What they said."""
    is_bot: bool = False
    """Whether it was a bot (a login ending in [bot])."""
    created_at: AwareDatetime | None = None
    """When it was written."""

    @classmethod
    def of(cls, comment: GhComment) -> CommentInfo:
        return cls(
            id=comment.id,
            author=comment.user.login,
            body=comment.body,
            is_bot=_is_bot(comment.user.login),
            created_at=comment.created_at,
        )


def _committed_at(commit: GhCommit | None) -> AwareDatetime | None:
    """When `commit` was committed, or None when GitHub did not say (or there is no commit)."""
    if commit is None or commit.commit.committer is None:
        return None
    return commit.commit.committer.date


_UNVERIFIED_ADDRESS: Final = (
    "The committer's address isn't a confirmed address of the GitHub account that has the key."
)


def _head_unverified(commit: GhCommit | None) -> str | None:
    """Why GitHub does not show `commit` as verified, in words a person can act on; None when
    it is verified, when GitHub said nothing, or when the reason is `unsigned`."""
    if commit is None:
        return None
    verification = commit.commit.verification
    if verification is None or verification.verified:
        return None
    reason = verification.reason
    if reason == "unsigned":
        return None
    if reason == "unknown_key":
        return (
            "GitHub doesn't know the signing key: add its public half to the account "
            "(Accounts → this account → Signing key)."
        )
    if reason in {"no_user", "unverified_email", "bad_email"}:
        return _UNVERIFIED_ADDRESS
    return f"GitHub doesn't show the commit as verified (`{reason}`)."


class ReviewCommentInfo(CommentInfo):
    """A comment on a line of a pull request's diff."""

    path: str = ""
    """The file it is on."""
    line: int | None = None
    """The line it is on."""

    @classmethod
    def on_a_line(cls, comment: GhReviewComment) -> ReviewCommentInfo:
        """`comment`, which is on a line of the diff."""
        return cls(**CommentInfo.of(comment).model_dump(), path=comment.path, line=comment.line)


class ReviewInfo(_Model):
    """A review of a pull request."""

    id: int = 0
    """Its number."""
    state: str = ""
    """Its verdict: APPROVED, CHANGES_REQUESTED, COMMENTED or PENDING."""
    author: str = ""
    """Who wrote it."""
    body: Markdown | None = None
    """What they said."""
    submitted_at: AwareDatetime | None = None
    """When they submitted it."""

    @classmethod
    def of(cls, review: GhReview) -> ReviewInfo:
        return cls(
            id=review.id,
            state=review.state,
            author=review.user.login if review.user is not None else "",
            body=review.body,
            submitted_at=review.submitted_at,
        )


class ReviewThread(_Model):
    """A thread on a line of a pull request's diff: what somebody said there, and what became of
    it. GitHub may be told not to merge a pull while one is open."""

    id: str
    """Its id."""
    path: str = ""
    """The file it is on."""
    line: int | None = None
    """The line it is on, or was opened on when that one is gone (None: the whole file)."""
    closed: bool = False
    """Whether it is closed (GitHub says resolved)."""
    outdated: bool = False
    """Whether its lines changed since it was opened."""
    author: str = ""
    """Who opened it."""
    body: Markdown = ""
    """What they said."""
    answered_by: str = ""
    """Who answered last, other than its author (empty: nobody)."""
    answer: Markdown | None = None
    """What that answer says."""
    html_url: str = ""
    """Its page on GitHub."""

    @classmethod
    def of(cls, thread: GhReviewThread) -> ReviewThread:
        opened = thread.comments[0] if thread.comments else None
        author = opened.login if opened is not None else ""
        answers = [note for note in thread.comments[1:] if note.login != author]
        return cls(
            id=thread.id,
            path=thread.path,
            line=thread.at_line,
            closed=thread.closed,
            outdated=thread.outdated,
            author=author,
            body=opened.body if opened is not None else "",
            answered_by=answers[-1].login if answers else "",
            answer=answers[-1].body if answers else None,
            html_url=opened.url if opened is not None else "",
        )

    @property
    def where(self) -> str:
        """The file and line it is on, as `path:line`."""
        return self.path if self.line is None else f"{self.path}:{self.line}"


async def _threads_of(
    client: GitHubClient, repo: str, number: int, *, notes: asyncio.Task[list[GhReviewComment]]
) -> list[ReviewThread] | None:
    """A pull's review threads, asked for only when something was said on its diff; None when
    GitHub won't give them (the pull is read all the same)."""
    if not await notes:
        return []
    try:
        return [ReviewThread.of(one) for one in await client.review_threads(repo, number)]
    except UDLError as error:
        log.info("%s#%d: its review threads could not be read: %s", repo, number, error)
        return None


class PullDetail(PullInfo):
    """A pull request, with what its page shows."""

    body: Markdown | None = None
    """What it says."""
    mergeable: bool | None = None
    """Whether GitHub says it may be merged (None: it is still working it out)."""
    mergeable_state: str = ""
    """GitHub's own word for that (clean, dirty, behind, blocked...)."""
    head_committed_at: AwareDatetime | None = None
    """When the commit at its head was committed (None: GitHub did not say). A review bot's
    first comment counts only if it was written after this (27.6)."""
    head_unverified: str | None = None
    """Why GitHub does not show the commit at its head as verified (None: verified, not said,
    or unsigned)."""
    checks: list[CheckInfo] = Field(default_factory=list[CheckInfo])
    """Its checks."""
    comments: list[CommentInfo] = Field(default_factory=list[CommentInfo])
    """The comments on its conversation."""
    review_comments: list[ReviewCommentInfo] = Field(default_factory=list[ReviewCommentInfo])
    """The comments on its diff."""
    threads: list[ReviewThread] | None = None
    """The threads those comments are in (None: GitHub would not say)."""
    reviews: list[ReviewInfo] = Field(default_factory=list[ReviewInfo])
    """Its reviews."""


class IssueInfo(_Model):
    """An issue (or a pull request as an issue), as udl shows it."""

    repo: str
    """The repository (owner/name)."""
    number: int
    """Its number."""
    title: str
    """Its title."""
    state: str
    """Whether it is open or closed."""
    body: Markdown | None = None
    """What it says (None: nothing)."""
    author: str = ""
    """Who opened it."""
    html_url: str = ""
    """Its page on GitHub."""
    updated_at: AwareDatetime | None = None
    """When GitHub last said it changed."""
    is_pull: bool = False
    """Whether it is a pull request."""

    @classmethod
    def of(cls, repo: str, issue: GhIssue) -> IssueInfo:
        return cls(
            repo=repo,
            number=issue.number,
            title=issue.title,
            state=issue.state,
            body=issue.body,
            author=issue.user.login,
            html_url=issue.html_url,
            updated_at=issue.updated_at,
            is_pull=issue.pull_request is not None,
        )


class CommitInfo(_Model):
    """A commit, as udl shows it."""

    repo: str
    """The repository (owner/name)."""
    sha: str
    """Its sha."""
    title: str
    """The first line of its message."""
    message: str = ""
    """Its whole message."""
    author: str = ""
    """Who wrote it."""
    committed_at: AwareDatetime | None = None
    """When it was committed."""
    html_url: str = ""
    """Its page on GitHub."""

    @classmethod
    def of(cls, repo: str, sha: str, commit: GhCommit) -> CommitInfo:
        message = commit.commit.message
        author = commit.commit.author
        committed = commit.commit.committer
        return cls(
            repo=repo,
            sha=commit.sha or sha,
            title=message.splitlines()[0] if message else "",
            message=message,
            author=author.name if author is not None else "",
            committed_at=committed.date if committed is not None else None,
            html_url=commit.html_url,
        )


class BranchInfo(_Model):
    """A branch, as udl shows it."""

    repo: str
    """The repository (owner/name)."""
    name: str
    """Its name."""
    sha: str
    """The commit at its head."""

    @classmethod
    def of(cls, repo: str, branch: GhBranch) -> BranchInfo:
        return cls(repo=repo, name=branch.name, sha=branch.commit.sha)


class RepoPaths(_Model):
    """A branch's files, as udl shows them."""

    repo: str
    """The repository (owner/name)."""
    ref: str
    """The branch or commit the files are of."""
    paths: list[str] = Field(default_factory=list[str])
    """The files' paths."""
    truncated: bool = False
    """Whether GitHub left files out."""

    @classmethod
    def of(cls, repo: str, ref: str, tree: GhTree) -> RepoPaths:
        return cls(
            repo=repo,
            ref=ref,
            paths=[entry.path for entry in tree.tree if entry.type == "blob"],
            truncated=tree.truncated,
        )


class Rerun(_Model):
    """What asking for a pull's failed checks to run again did."""

    runs: list[int]
    """The Actions runs asked for again."""
    checks: list[str]
    """The checks that had failed."""


class MergeResult(_Model):
    """What merging a pull request did."""

    merged: bool
    """Whether GitHub merged it."""
    sha: str = ""
    """The commit the merge made."""
    message: str = ""
    """What GitHub said."""


# ---------------------------------------------------------------------------------------------
# What the operations ask for
# ---------------------------------------------------------------------------------------------


class ListPullsRequest(_Model):
    """List a repository's pull requests."""

    repo: str
    """The repository (owner/name), one of the account's."""
    state: PullStateFilter = "open"
    """Which ones: open, closed, or all."""
    head: str | None = None
    """Only those whose head is this branch (a branch name, or owner:branch)."""
    page: str | None = None
    """The page to read, as the last answer's next_page gave it (none: the first)."""
    limit: int = Field(default=25, ge=1, le=100)
    """How many to give at most."""


class GetPullRequest(_Model):
    """Read one pull request, with its checks and comments."""

    repo: str
    """The repository (owner/name), one of the account's."""
    number: int = Field(ge=1)
    """Its number."""
    max_age: int = Field(default=0, ge=0, le=MAX_AGE)
    """How old the answer may be, in seconds: a pull read that lately is given again, unless it
    changed since (0: GitHub is asked now)."""


class GetIssueRequest(_Model):
    """Read one issue."""

    repo: str
    """The repository (owner/name), one of the account's."""
    number: int = Field(ge=1)
    """Its number."""


class GetCommitRequest(_Model):
    """Read one commit."""

    repo: str
    """The repository (owner/name), one of the account's."""
    sha: str
    """Its sha."""


class GetBranchRequest(_Model):
    """Read one branch."""

    repo: str
    """The repository (owner/name), one of the account's."""
    branch: str
    """Its name."""


class ListPathsRequest(_Model):
    """List the files of a branch or commit."""

    repo: str
    """The repository (owner/name), one of the account's."""
    ref: str = ""
    """The branch or commit (empty: the repository's default branch)."""


class OpenPullRequest(_Model):
    """Open a pull request (or update the one already open for that head)."""

    repo: str
    """The repository (owner/name), one of the account's."""
    head: str
    """The branch to merge from (a branch of the repository, or owner:branch)."""
    title: str | None = None
    """Its title (none: the head branch's name when one is opened, and left as it is when the
    pull is already open)."""
    base: str | None = None
    """The branch to merge into (none: the repository's default branch)."""
    body: Markdown | None = None
    """What it says."""
    draft: bool = False
    """Whether to open it as a draft (a pull already open for that head cannot be made one:
    GitHub's REST API has no such change)."""


class CommentRequest(_Model):
    """Comment on a pull request."""

    repo: str
    """The repository (owner/name), one of the account's."""
    number: int = Field(ge=1)
    """Its number."""
    body: Markdown
    """What to say."""


class CloseThreadRequest(_Model):
    """Close a review thread of a pull request."""

    repo: str
    """The repository (owner/name), one of the account's."""
    number: int = Field(ge=1)
    """Its number."""
    thread: str = Field(min_length=1)
    """The thread, by id (`github_get_pull` gives a pull's `threads`)."""
    reply: Markdown | None = None
    """What became of it, written in it first (needed when nobody answered it yet)."""


class RerunRequest(_Model):
    """Run a pull request's failed checks again."""

    repo: str
    """The repository (owner/name), one of the account's."""
    number: int = Field(ge=1)
    """Its number."""


class MergePullRequest(_Model):
    """Merge a pull request."""

    repo: str
    """The repository (owner/name), one of the account's."""
    number: int = Field(ge=1)
    """Its number."""
    sha: str
    """The commit at its head that was reviewed: GitHub refuses unless it is still that one."""
    method: MergeMethod = "squash"
    """How to merge it: merge, squash or rebase."""
    confirm: str
    """Say which pull this is, as owner/repo#number, so a mistyped number merges nothing."""


# ---------------------------------------------------------------------------------------------
# The integration
# ---------------------------------------------------------------------------------------------


class _MakeSigningKey(BaseModel):
    replace: bool = Field(default=False, description="Whether to replace the key the account has.")


class GitHubIntegration(Integration[GitHubSettings, GitHubOptions]):
    """GitHub: the pull requests of the repositories an account names."""

    name = "github"
    title = "GitHub"
    summary = (
        "Pull requests: list them, read one, open one, comment, close its review threads, rerun "
        "its checks, merge it."
    )
    settings_model = GitHubSettings
    account_model = GitHubOptions
    connect = (ConnectMethod.APP, ConnectMethod.TOKENS)
    fixed_options = ("app_id", "app_slug", "client_id", "app_owner", "app_name", "app_workflows")
    token_model = GitHubToken
    app_model = GitHubAppCredentials
    state_model = GitHubState

    def __init__(self, settings: GitHubSettings, *, http: HttpClientFactory, clock: Clock) -> None:
        super().__init__(settings, http=http, clock=clock)
        self.app_tokens: dict[tuple[int, str], AppTokens] = {}
        self.kept: KeptPulls[PullDetail] = KeptPulls(clock)

    def forget_app(self, credentials: Credentials = None) -> None:
        """Drop the cached keys and tokens of this app (when its account is forgotten or
        connected again), or of every app when none is named."""
        wanted = credentials.app_id if isinstance(credentials, GitHubAppCredentials) else None
        for key, tokens in list(self.app_tokens.items()):
            if wanted is None or key[0] == wanted:
                tokens.clear()
                del self.app_tokens[key]

    async def app_git_token(
        self,
        credentials: GitHubAppCredentials,
        options: GitHubOptions,
        repo: str,
        *,
        write: bool = True,
    ) -> SecretStr:
        """An installation token for udl's own git access to `repo` (contents read or write)."""
        tokens = self.app_tokens_for(credentials, options.api_url)
        return await tokens.token(None, repo, {"contents": "write" if write else "read"})

    def refresh_app_repo(self, credentials: GitHubAppCredentials, api_url: str, repo: str) -> None:
        """Ask GitHub again about a repository's installation and permissions."""
        self.app_tokens_for(credentials, api_url).refresh_repo(repo)

    def app_tokens_for(self, credentials: GitHubAppCredentials, api_url: str) -> AppTokens:
        key = (credentials.app_id, api_url)
        found = self.app_tokens.get(key)
        if found is None:
            found = AppTokens(credentials, http=self.http, clock=self.clock, api_url=api_url)
            self.app_tokens[key] = found
        return found

    @classmethod
    def event_types(cls) -> Sequence[EventType[Any]]:
        return EVENT_TYPES

    # -- accounts ------------------------------------------------------------------------------

    async def identify(self, credentials: Credentials, options: GitHubOptions) -> AccountIdentity:
        """Who the token belongs to, once each of the account's repositories is one it may write
        pull requests to. Raises ConfigError when the account names no repository, and NotAllowed
        for a repository it cannot see or may not write."""
        client = self._client_with(credentials, options)
        if isinstance(credentials, GitHubAppCredentials):
            if options.repos:
                problems = await self._problems(client, options.repos)
                if problems:
                    raise NotAllowed(
                        "The GitHub App cannot work in every one of the account's repositories",
                        hint=" ".join(problems),
                    )
            return AccountIdentity(
                id=str(credentials.app_id),
                display=f"{credentials.slug} ({', '.join(options.repos) or 'GitHub App'})",
            )
        user = await client.user()
        if not options.repos:
            raise ConfigError(
                "A github account names the repositories it works in",
                hint="Connect it with -O repos=owner/name (a comma-separated list).",
            )
        problems = await self._problems(client, options.repos)
        if problems:
            raise NotAllowed(
                "The token cannot work in every one of the account's repositories",
                hint=" ".join(problems),
            )
        return AccountIdentity(
            id=str(user.id), display=f"{user.login} ({', '.join(options.repos)})"
        )

    async def start_app(
        self,
        *,
        name: str,
        options: JsonObject,
        callback_url: str,
        setup_url: str,
    ) -> tuple[str, JsonObject]:
        """The manifest for a new GitHub App, and the page the browser posts it to."""
        raw_name = options.get("app_name")
        if raw_name is not None and len(str(raw_name)) > 34:
            raise ConfigError(
                "A GitHub App's name is 34 characters at most",
                hint="Choose a shorter name (or leave it blank for udl-<4 letters>).",
            )
        chosen = raw_name or "udl-" + "".join(
            secrets.choice(string.ascii_lowercase) for _ in range(4)
        )
        owner = options.get("app_owner")
        if owner is not None and not re.fullmatch(
            r"(?!.*--)[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", str(owner)
        ):
            raise ConfigError(
                "That is not a GitHub account or organisation name",
                hint="Use letters, digits and single hyphens, at most 39 characters.",
            )
        workflows = bool(options.get("app_workflows", True))
        permissions: dict[str, JsonValue] = {
            "contents": "write",
            "pull_requests": "write",
            "actions": "write",
            "checks": "read",
            "statuses": "read",
            "metadata": "read",
        }
        if workflows:
            permissions["workflows"] = "write"
        base = callback_url.split("/accounts/callback")[0]
        parsed = urlsplit(base)
        host = parsed.hostname or ""
        try:
            local = (
                ipaddress.ip_address(host).is_loopback or ipaddress.ip_address(host).is_unspecified
            )
        except ValueError:
            local = host == "localhost"
        public = parsed.scheme == "https" and not local
        manifest: JsonObject = {
            "name": str(chosen)[:34],
            "url": base,
            **({"hook_attributes": {"url": f"{base}/webhook", "active": False}} if public else {}),
            "redirect_url": callback_url,
            "setup_url": setup_url,
            "public": False,
            "default_permissions": permissions,
            "default_events": [],
        }
        api_url = options.get("api_url")
        base = web_base(str(api_url) if api_url is not None else None)
        if owner:
            action = f"{base}/organizations/{owner}/settings/apps/new"
        else:
            action = f"{base}/settings/apps/new"
        return action, manifest

    async def finish_app(
        self,
        *,
        code: str,
        options: JsonObject,
    ) -> tuple[BaseModel, JsonObject, AccountIdentity]:
        """Exchange GitHub's manifest code, keeping the private key in the credentials."""
        model = GitHubOptions.model_validate(options)
        credentials, changed = await convert_manifest(self.http, model.api_url, code)
        merged = {**options, **changed}
        return (
            credentials,
            merged,
            AccountIdentity(id=str(credentials.app_id), display=f"{credentials.slug} (GitHub App)"),
        )

    async def disconnect_note(
        self,
        account: Account,
        credentials: BaseModel | None,
        *,
        secret_get: Callable[[str], Awaitable[str | None]] | None = None,
    ) -> str | None:
        """Where the person deletes the app on GitHub: disconnecting only forgets it here."""
        api_url = account.options.get("api_url")
        base = web_base(str(api_url) if api_url is not None else None)
        if isinstance(credentials, GitHubAppCredentials):
            owner = account.options.get("app_owner")
            page = (
                f"{base}/organizations/{owner}/settings/apps/{credentials.slug}"
                if owner
                else f"{base}/settings/apps/{credentials.slug}"
            )
            return f"udl forgot this app's key. Delete the app itself on GitHub: {page}"
        text = "udl forgot this account's token."
        if secret_get is not None and await secret_get("signing-key") is not None:
            text += f" If you added udl's signing key on GitHub, delete it too: {base}/settings/ssh"
        return text

    @integration_operation(
        "installations",
        title="GitHub App installations and repositories",
        hints=OperationHints(read_only=True, open_world=True, resource=account_resource),
    )
    async def installations(
        self, account: AccountHandle[GitHubOptions], request: _NoRequest
    ) -> GitHubInstallations:
        """The repositories the GitHub App may use (after choosing them on GitHub)."""
        credentials = await account.credentials()
        if not isinstance(credentials, GitHubAppCredentials):
            raise ConfigError("Only a GitHub App account has installations")
        tokens = self.app_tokens_for(credentials, account.options.api_url)
        return await tokens.installations()

    @integration_operation(
        "signing_key",
        title="GitHub account's signing key",
        hints=OperationHints(read_only=True, resource=account_resource),
    )
    async def signing_key(
        self, account: AccountHandle[GitHubOptions], request: _NoRequest
    ) -> signing.SigningKey:
        """The public half of the account's signing key, if it has one."""
        return await signing.read(account)

    @integration_operation(
        "make_signing_key",
        title="Make or replace a signing key",
        hints=OperationHints(
            admin=True, browser_only=True, mcp=False, destructive=True, resource=account_resource
        ),
    )
    async def make_signing_key(
        self, account: AccountHandle[GitHubOptions], request: _MakeSigningKey
    ) -> signing.SigningKey:
        """Make a signing key for the account, or replace the one it has."""
        async with account.lock:
            return await signing.make(account, self.clock, replace=request.replace)

    @integration_operation(
        "remove_signing_key",
        title="Remove a signing key",
        hints=OperationHints(
            admin=True, browser_only=True, mcp=False, destructive=True, resource=account_resource
        ),
    )
    async def remove_signing_key(
        self, account: AccountHandle[GitHubOptions], request: _NoRequest
    ) -> signing.SigningKey:
        """Remove the account's signing key from udl."""
        async with account.lock:
            return await signing.remove(account)

    async def check(self, account: AccountHandle[GitHubOptions]) -> AccountHealth:
        """Whether the token still works in each of the account's repositories."""
        client = await self._client(account)
        problems = await self._problems(client, account.options.repos)
        return AccountHealth(ok=not problems, problems=problems)

    async def _problems(self, client: GitHubClient, repos: Sequence[str]) -> list[str]:
        """What is wrong with each repository (nothing when it is fine)."""
        problems: list[str] = []
        for repo in repos:
            owner, _, name = repo_name(repo).partition("/")
            try:
                found = await client.get_repo(owner, name)
            except UDLError as e:
                problems.append(f"{repo}: {e.message}")
                continue
            if not _may_write(found):
                problems.append(f"{repo}: the token may not write pull requests there")
        return problems

    # -- the watcher ---------------------------------------------------------------------------

    async def watch(
        self,
        account: AccountHandle[GitHubOptions],
        events: EventSink,
        state: StateStore[Any],
    ) -> None:
        """Watch each of the account's repositories until cancelled: publish what happens to
        their pull requests, each once, saving what it has seen after each look."""
        client = await self._client(account)
        cursor = await state.load()
        found = cursor if isinstance(cursor, GitHubState) else GitHubState()
        while True:
            await pause(self.clock, self.settings.poll_every)
            for repo in account.options.repos:
                found = await self._watch_repo(client, events, found, repo_name(repo), account.ref)
            await state.save(found)

    async def _watch_repo(
        self,
        client: GitHubClient,
        events: EventSink,
        state: GitHubState,
        repo: str,
        account: str,
    ) -> GitHubState:
        """One look at `repo`: a 304 ends it at once, a pull GitHub did not say changed is left
        alone, and each open pull's checks and comments are asked about again — they change
        without the pull itself changing (a check finishing, a comment, a rerun), and a 304 for
        one that did not costs no rate limit. The first look at a repository is its baseline:
        what is already there is not news."""
        # (The first look is the one with no ETag yet. A repository that had no pulls then is
        # not a baseline for the ones it gets after: `state.etags` says it was looked at, so the
        # first pull opened there is news.)
        first = repo not in state.etags
        changed = await client.pulls_if_changed(repo, etag=state.etags.get(repo))
        if changed.etag is not None:
            state.etags[repo] = changed.etag
        for pull in changed.pulls or []:
            key = f"{repo}#{pull.number}"
            before = state.pulls.get(key)
            if before is not None and before.updated_at == pull.updated_at:
                continue
            self.kept.forget(account, repo, pull.number)
            state.pulls[key] = _cursor_for(before, pull)
            if first:
                state.pulls[key] = await self._seen(client, repo, pull, state.pulls[key])
                continue
            await self._tell(events, repo, pull, before)
        for key, before in list(state.pulls.items()):
            name, _, number = key.rpartition("#")
            if name != repo or before.state != "open":
                continue
            checks, checks_etag, checks_paged = await client.checks_if_changed(
                repo, before.head_sha, etag=before.checks_etag, paged=before.checks_paged
            )
            comments, comments_etag, comments_paged = await client.comments_if_changed(
                repo, int(number), etag=before.comments_etag, paged=before.comments_paged
            )
            review, review_etag, review_paged = await client.review_comments_if_changed(
                repo, int(number), etag=before.review_etag, paged=before.review_paged
            )
            if checks is None and comments is None and review is None:
                continue  # (three 304s: nothing changed, and they cost no rate limit)
            self.kept.forget(account, repo, int(number))
            pull = await client.get_pull(repo, int(number))
            if pull.head.sha != before.head_sha:
                continue  # (its head moved: the next look at the repository says what happened)
            await self._tell(
                events, repo, pull, before, checks=checks, comments=comments, review=review
            )
            update: dict[str, Any] = {
                "state": _state_of(pull),
                "updated_at": pull.updated_at,
                "checks_etag": checks_etag,
                "comments_etag": comments_etag,
                "review_etag": review_etag,
                "checks_paged": checks_paged,
                "comments_paged": comments_paged,
                "review_paged": review_paged,
            }
            if checks is not None:
                update["checks"] = _digest_of(checks)
            if comments is not None:
                update["comments"] = _digest_of(comments)
            if review is not None:
                update["review"] = _digest_of(review)
            state.pulls[key] = before.model_copy(update=update)
        return state

    async def _seen(
        self, client: GitHubClient, repo: str, pull: GhPull, cursor: PullCursor
    ) -> PullCursor:
        """`cursor` with the checks and comments `pull` has now, and nothing published (a
        repository's first look is its baseline)."""
        checks, checks_etag, checks_paged = await client.checks_if_changed(repo, pull.head.sha)
        comments, comments_etag, comments_paged = await client.comments_if_changed(
            repo, pull.number
        )
        review, review_etag, review_paged = await client.review_comments_if_changed(
            repo, pull.number
        )
        return cursor.model_copy(
            update={
                "checks": _digest_of(checks or []),
                "checks_etag": checks_etag,
                "checks_paged": checks_paged,
                "comments": _digest_of(comments or []),
                "comments_etag": comments_etag,
                "comments_paged": comments_paged,
                "review": _digest_of(review or []),
                "review_etag": review_etag,
                "review_paged": review_paged,
            }
        )

    async def _tell(
        self,
        events: EventSink,
        repo: str,
        pull: GhPull,
        before: PullCursor | None,
        *,
        checks: Sequence[GhCheckRun] | None = None,
        comments: Sequence[GhComment] | None = None,
        review: Sequence[GhReviewComment] | None = None,
    ) -> None:
        """Publish what is new about `pull` since `before` (everything, the first time): its
        checks and comments only where they were read (None: not this time)."""
        ref = f"{repo}#{pull.number}"
        if before is None:
            await events.emit(
                "github.pr.opened",
                _event(PullOpened, repo, pull, author=pull.user.login),
                dedupe_key=f"{ref}:opened",
            )
        elif before.head_sha != pull.head.sha:
            await events.emit(
                "github.pr.updated",
                _event(PullUpdated, repo, pull, previous_sha=before.head_sha),
                dedupe_key=f"{ref}:{pull.head.sha}",
            )
        now = _state_of(pull)
        if now != "open" and (before is None or before.state != now):
            if now == "merged":
                await events.emit(
                    "github.pr.merged",
                    _event(PullMerged, repo, pull, merged_by=_merged_by(pull)),
                    dedupe_key=f"{ref}:{now}",
                )
            else:
                await events.emit(
                    "github.pr.closed", _event(PullClosed, repo, pull), dedupe_key=f"{ref}:{now}"
                )
        finished = _concluded(checks) if checks is not None else None
        if finished is not None and (before is None or before.checks != _digest_of(checks or [])):
            conclusion, failed = finished
            await events.emit(
                "github.pr.checks_finished",
                _event(
                    ChecksFinished,
                    repo,
                    pull,
                    conclusion=conclusion,
                    failed=[str(name) for name in failed],
                ),
                dedupe_key=f"{ref}:checks:{_digest_of(checks or [])}",
            )
        for kind, notes, digest in (
            ("comment", comments, before.comments if before is not None else ""),
            ("review", review, before.review if before is not None else ""),
        ):
            if notes is None or (before is not None and digest == _digest_of(notes)):
                continue
            for note in notes:
                await events.emit(
                    "github.pr.commented",
                    _event(
                        PullCommented,
                        repo,
                        pull,
                        author=note.user.login,
                        body=note.body,
                        is_bot=_is_bot(note.user.login),
                        path=note.path if isinstance(note, GhReviewComment) else None,
                        line=note.line if isinstance(note, GhReviewComment) else None,
                    ),
                    dedupe_key=f"{ref}:{kind}:{note.id}",
                )

    # -- the operations ------------------------------------------------------------------------

    @integration_operation(
        "list_pulls",
        title="List pull requests",
        hints=OperationHints(
            read_only=True, idempotent=True, open_world=True, resource=account_resource
        ),
        fan_out=True,
        ui=UISpec(group="Pulls", order=0),
    )
    async def list_pulls(
        self, account: AccountHandle[GitHubOptions], request: ListPullsRequest
    ) -> ItemsPage[PullInfo]:
        """List a repository's pull requests, a page at a time: open ones by default, most
        recently updated first."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        pulls, after = await client.pulls_page(
            repo,
            state=request.state,
            head=_head_ref(repo, request.head),
            page=_page(request.page),
            per_page=request.limit,
        )
        return ItemsPage(items=[PullInfo.of(repo, pull) for pull in pulls], next_page=after)

    @integration_operation(
        "get_pull",
        title="Read a pull request",
        hints=OperationHints(
            read_only=True,
            idempotent=True,
            open_world=True,
            resource=account_resource,
            narrow="github.pull",
        ),
        ui=UISpec(group="Pulls", order=1),
    )
    async def get_pull(
        self, account: AccountHandle[GitHubOptions], request: GetPullRequest
    ) -> PullDetail:
        """Read one pull request: where it is, whether it may be merged, its checks, and the
        comments on its conversation and on its diff."""
        repo = _wanted(account.options, request.repo)
        client = await self._client(account)
        return await self.kept.read(
            account.ref,
            repo,
            request.number,
            lambda: self._pull_detail(client, repo, request.number),
            max_age=request.max_age,
        )

    async def _pull_detail(self, client: GitHubClient, repo: str, number: int) -> PullDetail:
        """A pull as GitHub has it now: the pull first (the rest is of its head, and a pull that
        is not there is asked for once), then everything else at once. One after the other, that
        was five waits for GitHub and more."""
        pull = await client.get_pull(repo, number)
        sha = pull.head.sha
        try:
            async with asyncio.TaskGroup() as asked:
                committing = asked.create_task(_commit_of(client, repo, sha))
                checking = asked.create_task(_checks_of(client, repo, sha))
                commenting = asked.create_task(client.list_comments(repo, number))
                noting = asked.create_task(client.list_review_comments(repo, number))
                reviewing = asked.create_task(client.list_reviews(repo, number))
                threading = asked.create_task(_threads_of(client, repo, number, notes=noting))
        except ExceptionGroup as failed:
            # (The others were stopped; what went wrong is the first's, as udl's own error.)
            raise failed.exceptions[0] from None
        committed = committing.result()
        return PullDetail(
            **PullInfo.of(repo, pull).model_dump(),
            body=pull.body,
            mergeable=pull.mergeable,
            mergeable_state=pull.mergeable_state,
            head_committed_at=_committed_at(committed),
            head_unverified=_head_unverified(committed),
            checks=checking.result(),
            comments=[CommentInfo.of(note) for note in commenting.result()],
            review_comments=[ReviewCommentInfo.on_a_line(note) for note in noting.result()],
            threads=threading.result(),
            reviews=[ReviewInfo.of(one) for one in reviewing.result()],
        )

    @integration_operation(
        "get_issue",
        title="Read an issue",
        hints=OperationHints(
            read_only=True, idempotent=True, open_world=True, resource=account_resource
        ),
        ui=UISpec(group="Issues", order=0),
    )
    async def get_issue(
        self, account: AccountHandle[GitHubOptions], request: GetIssueRequest
    ) -> IssueInfo:
        """Read one issue (or a pull request as an issue)."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        return IssueInfo.of(repo, await client.get_issue(repo, request.number))

    @integration_operation(
        "get_commit",
        title="Read a commit",
        hints=OperationHints(
            read_only=True, idempotent=True, open_world=True, resource=account_resource
        ),
        ui=UISpec(group="Commits", order=0),
    )
    async def get_commit(
        self, account: AccountHandle[GitHubOptions], request: GetCommitRequest
    ) -> CommitInfo:
        """Read one commit: its message, its author and when it was committed."""
        check_sha(request.sha)
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        return CommitInfo.of(repo, request.sha, await client.get_commit(repo, request.sha))

    @integration_operation(
        "get_branch",
        title="Read a branch",
        hints=OperationHints(
            read_only=True, idempotent=True, open_world=True, resource=account_resource
        ),
        ui=UISpec(group="Branches", order=0),
    )
    async def get_branch(
        self, account: AccountHandle[GitHubOptions], request: GetBranchRequest
    ) -> BranchInfo:
        """Read one branch: the commit at its head."""
        check_reference(request.branch)
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        return BranchInfo.of(repo, await client.get_branch(repo, request.branch))

    @integration_operation(
        "list_paths",
        title="List the files of a branch or commit",
        hints=OperationHints(
            read_only=True, idempotent=True, open_world=True, resource=account_resource
        ),
        ui=UISpec(group="Branches", order=1),
    )
    async def list_paths(
        self, account: AccountHandle[GitHubOptions], request: ListPathsRequest
    ) -> RepoPaths:
        """List the files of a branch or commit (the repository's default branch when none is
        named)."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        ref = request.ref
        if ref:
            check_reference(ref, "ref")
        if not ref:
            owner, _, name = repo.partition("/")
            ref = (await client.get_repo(owner, name)).default_branch
        return RepoPaths.of(repo, ref, await client.list_paths(repo, ref))

    @integration_operation(
        "open_pull",
        title="Open a pull request",
        hints=OperationHints(open_world=True, idempotent=True, resource=account_resource),
        ui=UISpec(group="Pulls", order=2),
    )
    async def open_pull(
        self, account: AccountHandle[GitHubOptions], request: OpenPullRequest
    ) -> PullInfo:
        """Open a pull request of a branch into another (the repository's default branch unless
        one is named). When one is already open for that head, its title and body are updated."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        head = _head_ref(repo, request.head) or request.head
        opened = await client.list_pulls(repo, state="open", head=head)
        if opened:
            if request.draft and not opened[0].draft:
                raise NotAllowed(
                    f"{repo}#{opened[0].number} is open and is not a draft",
                    hint=(
                        "GitHub's REST API cannot turn a pull request into a draft; do it on "
                        "github.com, or open a new one as a draft"
                    ),
                )
            found = await client.update_pull(
                repo,
                opened[0].number,
                title=request.title,
                body=request.body,
                base=request.base,
            )
        else:
            base = request.base
            if base is None:
                owner, _, name = repo.partition("/")
                base = (await client.get_repo(owner, name)).default_branch
            found = await client.open_pull(
                repo,
                head=head,
                base=base,
                title=request.title or head,
                body=request.body,
                draft=request.draft,
            )
        self.kept.forget(account.ref, repo, found.number)
        return PullInfo.of(repo, found)

    @integration_operation(
        "comment",
        title="Comment on a pull request",
        hints=OperationHints(open_world=True, resource=account_resource),
        ui=UISpec(group="Pulls", order=3),
    )
    async def comment(
        self, account: AccountHandle[GitHubOptions], request: CommentRequest
    ) -> CommentInfo:
        """Comment on a pull request's conversation."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        try:
            return CommentInfo.of(await client.add_comment(repo, request.number, request.body))
        finally:
            self.kept.forget(account.ref, repo, request.number)

    @integration_operation(
        "close_thread",
        title="Close a review thread",
        hints=OperationHints(open_world=True, resource=account_resource),
        ui=UISpec(group="Pulls", order=4),
    )
    async def close_thread(
        self, account: AccountHandle[GitHubOptions], request: CloseThreadRequest
    ) -> ReviewThread:
        """Close a finished review thread of a pull request (GitHub: resolve it). Every closed
        thread says what became of it, so one nobody answered is closed only with a `reply`.
        Closing a closed one changes nothing."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        which = f"{repo}#{request.number}"
        # (GitHub closes whatever thread it is given an id of, in any repository the token may
        # write: that it is this pull's is checked here.)
        found = next(
            (
                one
                for one in await client.review_threads(repo, request.number)
                if one.id == request.thread
            ),
            None,
        )
        if found is None:
            raise DoesNotExist(
                f"{which} has no review thread {request.thread!r}",
                hint="`github_get_pull` gives the pull's threads with their ids.",
            )
        thread = ReviewThread.of(found)
        if thread.closed:
            return thread
        reply = (request.reply or "").strip()
        if not reply and not thread.answered_by:
            raise NotAllowed(
                f"nobody answered the review thread at {thread.where} of {which}",
                hint="Say in `reply` what became of it: it is written there, then it is closed.",
            )
        try:
            # (When it is the last thing said there, it is from a try whose closing failed.)
            if reply and reply != found.comments[-1].body.strip():
                said = await client.answer_review_comment(
                    repo, request.number, found.comments[0].id, reply
                )
                # (What its own author adds is not an answer, as in `ReviewThread.of`.)
                if said.user.login != thread.author:
                    thread = thread.model_copy(
                        update={"answered_by": said.user.login, "answer": said.body}
                    )
            await client.close_thread(repo, thread.id)
        finally:
            self.kept.forget(account.ref, repo, request.number)
        return thread.model_copy(update={"closed": True})

    @integration_operation(
        "rerun_checks",
        title="Rerun a pull's failed checks",
        hints=OperationHints(open_world=True, resource=account_resource),
        ui=UISpec(group="Checks", order=0),
    )
    async def rerun_checks(
        self, account: AccountHandle[GitHubOptions], request: RerunRequest
    ) -> Rerun:
        """Run again the failed jobs of a pull request's head: one Actions run per check that
        failed (nothing when they all passed)."""
        client = await self._client(account)
        repo = _wanted(account.options, request.repo)
        pull = await client.get_pull(repo, request.number)
        checks = await client.list_check_runs(repo, pull.head.sha)
        failed = [run for run in checks if _failed(run)]
        runs = sorted({found for run in failed if (found := _run_of(run)) is not None})
        if not runs:
            raise NotAllowed(
                f"{repo}#{request.number} has no failed check to run again",
                hint="Its checks passed, or none has finished yet.",
            )
        try:
            for run_id in runs:
                await client.rerun_failed_jobs(repo, run_id)
        finally:
            self.kept.forget(account.ref, repo, request.number)
        return Rerun(runs=runs, checks=[run.name for run in failed])

    @integration_operation(
        "merge_pull",
        title="Merge a pull request",
        hints=OperationHints(
            destructive=True, open_world=True, admin=True, mcp=False, resource=account_resource
        ),
        ui=UISpec(group="Merge", order=0),
    )
    async def merge_pull(
        self, account: AccountHandle[GitHubOptions], request: MergePullRequest
    ) -> MergeResult:
        """Merge a pull request (no MCP tool: a person merges). It refuses unless the head is
        still the commit named, so what was reviewed is what is merged."""
        repo = _wanted(account.options, request.repo)
        expected = f"{repo}#{request.number}"
        if request.confirm != expected:
            raise ConfigError(
                f"Merging {expected} is confirmed by confirm={expected}",
                hint=f"Say which pull it is: confirm={expected}.",
            )
        client = await self._client(account)
        try:
            found = await client.merge_pull(
                repo, request.number, sha=request.sha, method=request.method
            )
        finally:
            # (Also when GitHub refused: what was kept said it could be merged.)
            self.kept.forget(account.ref, repo, request.number)
        return MergeResult(merged=found.merged, sha=found.sha, message=found.message)

    # -- GitHub --------------------------------------------------------------------------------

    async def _client(self, account: AccountHandle[GitHubOptions]) -> GitHubClient:
        """A client of GitHub for `account`'s token, on the API it names."""
        return self._client_with(await account.credentials(), account.options)

    def _client_with(self, credentials: Credentials, options: GitHubOptions) -> GitHubClient:
        if isinstance(credentials, GitHubAppCredentials):
            tokens = self.app_tokens_for(credentials, options.api_url)
            return new_client(
                None,
                api_url=options.api_url,
                http=self.http,
                clock=self.clock,
                app_tokens=tokens,
            )
        if not isinstance(credentials, GitHubToken):
            raise ReauthRequired(
                "A github account is connected with a token, and this one has none",
                hint="Connect it again: `udl accounts add github <name> --reconnect`.",
            )
        return new_client(
            credentials.token, api_url=options.api_url, http=self.http, clock=self.clock
        )


# ---------------------------------------------------------------------------------------------
# What GitHub's answers mean
# ---------------------------------------------------------------------------------------------


def _wanted(options: GitHubOptions, repo: str) -> str:
    """`repo`, as the account names it, which it must (GitHub's own names are not
    case-sensitive, and neither is this)."""
    name = repo_name(repo)
    for wanted in options.repos:
        if wanted.casefold() == name.casefold():
            return wanted
    raise NotAllowed(
        f"{name} is not one of this github account's repositories",
        hint=f"Its repositories: {', '.join(options.repos) or 'none'}.",
    )


def _page(page: str | None) -> int:
    """The page a list asks for: the first, or a last answer's next_page (a number)."""
    if page is None:
        return 1
    if not page.isdigit() or int(page) < 1:
        raise ConfigError(
            f"{page!r} is not a page",
            hint="Leave it out for the first page, or give the next_page a last answer had.",
        )
    return int(page)


def _cursor_for(before: PullCursor | None, pull: GhPull) -> PullCursor:
    """What the watcher now knows of `pull`: the pull itself, and `before`'s checks and comments
    (a new head's are dropped: they are another commit's)."""
    if before is None:
        return PullCursor(head_sha=pull.head.sha, state=_state_of(pull), updated_at=pull.updated_at)
    update: dict[str, Any] = {"state": _state_of(pull), "updated_at": pull.updated_at}
    if before.head_sha != pull.head.sha:
        update |= {"head_sha": pull.head.sha, "checks": "", "checks_etag": None}
    return before.model_copy(update=update)


def _merged_by(pull: GhPull) -> str:
    """Who merged a pull, as GitHub said ("" when it did not say)."""
    return pull.merged_by.login if pull.merged_by is not None else ""


def _failed(run: GhCheckRun) -> bool:
    """Whether a check run failed: it concluded, and not by passing (a timeout and a cancelled
    run are failures too, and a rerun runs them again)."""
    return run.conclusion is not None and run.conclusion not in ("success", "neutral", "skipped")


def _event[T: PullEvent](kind: type[T], repo: str, pull: GhPull, **extra: JsonValue) -> T:
    """`kind`'s event about `pull` of `repo`: the fields every pull event carries, and `extra`."""
    fields: dict[str, JsonValue] = {
        "repo": repo,
        "number": pull.number,
        "title": pull.title,
        "head_sha": pull.head.sha,
        "html_url": pull.html_url,
    }
    return kind.model_validate(fields | extra)


def _head_ref(repo: str, head: str | None) -> str | None:
    """`head` as GitHub asks for it: owner:branch (a branch on its own gets its owner)."""
    if head is None or ":" in head:
        return head
    owner, _, _ = repo.partition("/")
    return f"{owner}:{head}"


def _may_write(repo: GhRepo) -> bool:
    """Whether a token may write a repository's pull requests (GitHub says nothing of it to a
    request without a token)."""
    return repo.permissions is not None and repo.permissions.writes_pulls


def _state_of(pull: GhPull) -> str:
    """Where a pull is: merged, closed or open."""
    if pull.merged:
        return "merged"
    return pull.state.value


def _is_bot(login: str) -> bool:
    """Whether a login is a bot's (GitHub's bots are name[bot])."""
    return login.endswith("[bot]")


def _concluded(checks: Sequence[GhCheckRun]) -> tuple[str, list[str]] | None:
    """What the checks concluded, once every one of them has (None while one is running)."""
    if not checks or any(run.status != "completed" for run in checks):
        return None
    failed = [run.name for run in checks if _failed(run)]
    return ("failure" if failed else "success"), failed


def _run_of(run: GhCheckRun) -> int | None:
    """The Actions run a check run is part of (its page says), if GitHub said."""
    found = _RUN.search(run.html_url)
    return int(found.group(1)) if found else None


def _digest_of(items: Sequence[BaseModel]) -> str:
    """A digest of what a list of GitHub's models says, so a change is one comparison."""
    return _digest([item.model_dump(mode="json") for item in items])


def _digest(values: Sequence[JsonValue]) -> str:
    """A short digest of `values`, so a change is one comparison."""
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]

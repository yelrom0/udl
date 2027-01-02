"""
-------------
- models.py -
-------------

The GitHub REST models: one per response udl reads (GhUser, GhRepo, GhPull, GhCheckRun,
GhComment, GhReviewComment, GhMerge), named as GitHub names them. A response may leave out
anything udl does not require, so those fields are optional; GitHub's extra fields are ignored,
since it adds them all the time. What udl does require, but a response lacks or sends in
another shape, Pydantic refuses (the client raises it as a PluginError).
"""

# System Imports
from enum import StrEnum

# Package Imports
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

__all__ = [
    "GhBranch",
    "GhCheckRun",
    "GhComment",
    "GhIssue",
    "GhMerge",
    "GhPull",
    "GhRepo",
    "GhReview",
    "GhReviewComment",
    "GhReviewThread",
    "GhThreadComment",
    "GhTree",
    "GhUser",
    "PullState",
]


class GhModel(BaseModel):
    """The base of the GitHub models: frozen, its fields documented, GitHub's extras ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore", use_attribute_docstrings=True)


class GhUser(GhModel):
    """A GitHub account, as a pull, a comment or /user names it."""

    login: str
    """Its handle (e.g. udl-bot)."""
    id: int
    """Its number, which never changes."""


class GhRepo(GhModel):
    """A repository."""

    full_name: str
    """It as owner/name (e.g. udl/udl)."""
    default_branch: str
    """The branch a pull is opened against by default."""
    private: bool
    """Whether it is private."""
    permissions: GhRepo.Permissions | None = None
    """What the token may do to it (None: GitHub said nothing, as for a request without a
    token)."""

    class Permissions(GhModel):
        """What the authenticated token may do to a repository."""

        admin: bool = False
        """Whether it may administer it."""
        push: bool = False
        """Whether it may push to it (and so open, update and merge pulls)."""
        pull: bool = False
        """Whether it may read it."""

        @property
        def writes_pulls(self) -> bool:
            """Whether the token may write pull requests here (push, or admin)."""
            return self.push or self.admin

    @property
    def may_write_pulls(self) -> bool:
        """Whether the token may write pull requests here (False: GitHub did not say, so udl
        does not assume it may)."""
        return self.permissions is not None and self.permissions.writes_pulls


class PullState(StrEnum):
    """Where a pull request is."""

    OPEN = "open"
    CLOSED = "closed"


class GhCommit(GhModel):
    """A commit, as GitHub sends it (only what udl reads of it)."""

    sha: str = ""
    """Its sha."""
    commit: GhCommit.Details
    """What it is: who wrote and committed it, and when."""
    html_url: str = ""
    """Its page on github.com."""

    class Verification(GhModel):
        """Whether GitHub verified a commit's signature, and why not."""

        verified: bool = False
        """Whether GitHub verified it."""
        reason: str = ""
        """GitHub's reason when it did not."""

    class Details(GhModel):
        """A commit's own details."""

        message: str = ""
        """Its message."""
        committer: GhCommit.When | None = None
        """Who committed it, and when (None: GitHub did not say)."""
        author: GhCommit.When | None = None
        """Who wrote it, and when."""
        verification: GhCommit.Verification | None = None
        """GitHub's verification of its signature (None: GitHub did not say)."""

    class When(GhModel):
        """A person and a time."""

        name: str = ""
        """Their name."""
        date: AwareDatetime | None = None
        """When (None: GitHub did not say)."""


class GhPull(GhModel):
    """A pull request."""

    number: int
    """Its number, unique in its repository."""
    title: str
    """Its title."""
    state: PullState
    """Whether it is open or closed."""
    draft: bool = False
    """Whether it is a draft (not ready to review)."""
    merged: bool = False
    """Whether it has been merged."""
    mergeable: bool | None = None
    """Whether it can be merged (None: GitHub has not worked it out yet)."""
    mergeable_state: str = ""
    """How mergeable it is (clean, dirty, blocked, unstable, unknown)."""
    head: GhPull.Ref
    """The branch the changes are on."""
    base: GhPull.Ref
    """The branch they are to be merged into."""
    html_url: str
    """Its page on github.com."""
    user: GhUser
    """Who opened it."""
    merged_by: GhUser | None = None
    """Who merged it (None: nobody has, or GitHub did not say)."""
    body: str | None = None
    """What it says (None: nothing)."""
    updated_at: AwareDatetime | None = None
    """When it was last changed."""

    class Ref(GhModel):
        """One end of a pull request."""

        ref: str
        """The branch's name."""
        sha: str = ""
        """The commit at its head (GitHub leaves it out where it has none)."""


class GhCheckOutput(GhModel):
    """What a check run printed."""

    title: str | None = None
    summary: str | None = None
    text: str | None = None


class GhCheckRun(GhModel):
    """One check run of a commit."""

    id: int = 0
    """Its number (for reading its annotations)."""
    name: str
    """Its name (e.g. the job that ran)."""
    status: str
    """queued, in_progress or completed."""
    conclusion: str | None = None
    """success, failure, neutral, cancelled, skipped, timed_out or action_required (None: it has
    not concluded)."""
    html_url: str = ""
    """Its page on github.com."""
    started_at: AwareDatetime | None = None
    """When it started (None: GitHub did not say)."""
    completed_at: AwareDatetime | None = None
    """When it concluded (None: it has not)."""
    output: GhCheckOutput | None = None
    """What it printed (the summary often says why it failed)."""


class GhComment(GhModel):
    """A comment on a pull request (on its conversation, not on a line of its diff)."""

    id: int
    """Its number."""
    user: GhUser
    """Who wrote it (its login says whether it was a bot)."""
    body: str
    """What it says."""
    created_at: AwareDatetime | None = None
    """When it was written."""
    updated_at: AwareDatetime | None = None
    """When it was last edited."""
    html_url: str = ""
    """Its page on github.com."""


class GhReview(GhModel):
    """A review of a pull request."""

    id: int = 0
    """Its number."""
    state: str = ""
    """Its verdict: APPROVED, CHANGES_REQUESTED, COMMENTED or PENDING."""
    user: GhUser | None = None
    """Who wrote it."""
    body: str | None = None
    """What they said."""
    submitted_at: AwareDatetime | None = None
    """When they submitted it."""


class GhReviewComment(GhComment):
    """A comment on a line of a pull request's diff."""

    path: str
    """The file it is on, in the repository."""
    line: int | None = None
    """The line in the file's new version (None: the comment is on a file, not a line)."""
    commit_id: str = ""
    """The commit it was made on."""
    in_reply_to_id: int | None = None
    """The comment it replies to, when it is a reply."""


class GhThreadComment(GhModel):
    """A comment of a review thread, as GitHub's GraphQL sends it."""

    class Author(GhModel):
        """Who wrote it."""

        login: str
        """Its handle; a bot's is without the "[bot]" REST gives it."""
        kind: str = Field(default="User", validation_alias="__typename")
        """User, Bot, Organization..."""

    id: int = Field(validation_alias="databaseId")
    """Its number, as REST names it."""
    author: Author | None = None
    """Who wrote it (None: the account is gone)."""
    body: str = ""
    """What it says."""
    url: str = ""
    """Its page on github.com."""

    @property
    def login(self) -> str:
        """Who wrote it, named as everywhere else in udl: a bot with its "[bot]"."""
        if self.author is None:
            return ""
        return f"{self.author.login}[bot]" if self.author.kind == "Bot" else self.author.login


class GhReviewThread(GhModel):
    """A thread on a line of a pull request's diff, as GitHub's GraphQL sends it (REST has the
    comments, and doesn't say whether their thread is closed)."""

    class Comments(GhModel):
        """A thread's comments, in the order they were written."""

        nodes: list[GhThreadComment] = Field(default_factory=list[GhThreadComment])
        """The comments."""

    id: str
    """Its id."""
    closed: bool = Field(validation_alias="isResolved")
    """Whether it is closed (GitHub says resolved)."""
    outdated: bool = Field(default=False, validation_alias="isOutdated")
    """Whether its lines changed since it was opened."""
    path: str = ""
    """The file it is on."""
    line: int | None = None
    """The line it is on now (None: that line is gone, or it is on the whole file)."""
    original_line: int | None = Field(default=None, validation_alias="originalLine")
    """The line it was opened on."""
    said: Comments = Field(default_factory=Comments, validation_alias="comments")
    """What was said in it."""

    @property
    def at_line(self) -> int | None:
        """The line it is on, or was opened on when that one is gone."""
        return self.line if self.line is not None else self.original_line

    @property
    def comments(self) -> list[GhThreadComment]:
        """What was said in it, first to last."""
        return self.said.nodes


class GhMerge(GhModel):
    """What GitHub answers a merge with."""

    merged: bool
    """Whether the pull request was merged."""
    sha: str = ""
    """The merge commit (when it was)."""
    message: str = ""
    """What GitHub says (why not, when it was not)."""


class GhIssue(GhModel):
    """An issue, as GitHub sends it."""

    number: int
    """Its number, unique in its repository."""
    title: str
    """Its title."""
    state: str
    """Whether it is open or closed."""
    html_url: str
    """Its page on github.com."""
    user: GhUser
    """Who opened it."""
    body: str | None = None
    """What it says (None: nothing)."""
    updated_at: AwareDatetime | None = None
    """When it was last changed."""
    pull_request: dict[str, object] | None = None
    """Present when this issue is a pull request."""


class GhBranch(GhModel):
    """A branch, as GitHub sends it."""

    name: str
    """Its name."""
    commit: GhBranch.Commit
    """The commit at its head."""

    class Commit(GhModel):
        """The commit at the head of a branch."""

        sha: str
        """Its sha."""


class GhTree(GhModel):
    """A git tree (a branch's files), as GitHub sends it."""

    class Entry(GhModel):
        """One entry of a tree."""

        path: str
        """Its path in the repository."""
        type: str = "blob"
        """blob, tree or commit."""

    sha: str = ""
    """Its sha."""
    tree: list[Entry] = Field(default_factory=list[Entry])
    """Its entries."""
    truncated: bool = False
    """Whether GitHub left entries out."""


GhRepo.model_rebuild()
GhPull.model_rebuild()

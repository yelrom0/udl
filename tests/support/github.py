"""
-------------
- github.py -
-------------

FakeGitHub: a small GitHub REST API (an ASGI app) for udl's GitHub client and integration to
run against. It holds state a test changes the way a person would — open a pull, push a commit
to its head, finish a check, comment as the bot, merge — and answers like GitHub: the same
paths and bodies, a Link header on a list, an ETag (so an unchanged answer is a 304), and
rate-limit headers on everything.

Its state is the client's own models (udl.plugins.integrations.github.models), so a test reads
a pull as a GhPull rather than as a dictionary. A test reaches it in-process, through `http()`
(udl's HttpClientFactory) or `client()` (a bare httpx client): nothing goes near the network.
"""

# System Imports
import asyncio
import base64
import hashlib
import json
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final, TypedDict

# Package Imports
import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import JsonValue, TypeAdapter
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

# Local Imports
from udl.db.models import JsonObject
from udl.http import HttpClientFactory
from udl.plugins.integrations.github.models import (
    GhCheckRun,
    GhComment,
    GhCommit,
    GhPull,
    GhRepo,
    GhReviewComment,
    GhUser,
    PullState,
)

BASE: Final = "https://api.github.com"
"""Where the fake GitHub's API lives (what a client is pointed at)."""
TOKEN: Final = "ghp_fake_token"  # noqa: S105 - (the fake's own)
"""The token the fake accepts (another is refused as GitHub refuses a bad one)."""
LOGIN: Final = "udl-bot"
"""Who that token belongs to."""

_JSON: Final = TypeAdapter[JsonObject](JsonObject)

_TEST_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
TEST_PEM = _TEST_KEY.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
).decode()

type Body = JsonObject | list[JsonObject]
"""An answer's body: an object, or a list of them for a page."""
_PAGE: Final = 30
"""The most items a list answers with, when a test has not said otherwise."""


def repo_body(full_name: str) -> GhRepo:
    """A repository as GitHub sends it."""
    return GhRepo(
        full_name=full_name,
        default_branch="main",
        private=True,
        permissions=GhRepo.Permissions(admin=False, push=True, pull=True),
    )


def pull_body(
    repo: str,
    number: int,
    *,
    title: str = "Add a widget",
    head: str = "feat/widgets",
    sha: str = "abc1234",
    base: str = "main",
    base_sha: str = "def5678",
    body: str | None = "It adds a widget",
    draft: bool = False,
    state: PullState = PullState.OPEN,
) -> GhPull:
    """A pull request as GitHub sends it."""
    owner, _, name = repo.partition("/")
    return GhPull(
        number=number,
        title=title,
        state=state,
        draft=draft,
        merged=False,
        mergeable=True,
        mergeable_state="clean",
        head=GhPull.Ref(ref=head, sha=sha),
        base=GhPull.Ref(ref=base, sha=base_sha),
        html_url=f"https://github.com/{owner}/{name}/pull/{number}",
        user=GhUser(login="dev", id=12),
        body=body,
        updated_at=datetime.now(UTC),
    )


def comment_body(comment_id: int, text: str, *, login: str = "human") -> GhComment:
    """A comment on a pull request, as GitHub sends it."""
    return GhComment(
        id=comment_id,
        user=GhUser(login=login, id=11 if login == "human" else 99),
        body=text,
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
        html_url=f"https://github.com/acme/widgets/pull/7#issuecomment-{comment_id}",
    )


def review_comment_body(
    comment_id: int,
    text: str,
    *,
    path: str = "src/app.py",
    line: int | None = 42,
    login: str = "human",
    reply_to: int | None = None,
) -> GhReviewComment:
    """A comment on a line of a pull request's diff."""
    return GhReviewComment(
        **comment_body(comment_id, text, login=login).model_dump(),
        path=path,
        line=line,
        commit_id="abc1234",
        in_reply_to_id=reply_to,
    )


def check_run_body(name: str, conclusion: str | None) -> GhCheckRun:
    """A check run of a commit (a conclusion of None: it has not finished)."""
    return GhCheckRun(
        id=sum(ord(char) for char in name) + 1000,
        name=name,
        status="completed" if conclusion else "in_progress",
        conclusion=conclusion,
        html_url=f"https://github.com/acme/widgets/runs/{name}",
        started_at=datetime.now(UTC),
        completed_at=datetime.now(UTC) if conclusion else None,
    )


def _branch(head: object) -> str:
    """The branch of a head GitHub is given: "owner:branch" or a branch on its own."""
    text = str(head)
    return text.partition(":")[2] or text


def _key(repo: str, number: int) -> str:
    """A pull's key in the fake's maps."""
    return f"{repo}#{number}"


class _App(TypedDict):
    id: int
    slug: str
    client_id: str
    pem: str
    name: str
    permissions: JsonObject


class _Installation(TypedDict):
    id: int
    app_id: int
    account: str
    repos: list[str]
    suspended: bool


class _Delayed:
    """An ASGI app that waits `delay()` seconds before each HTTP call (a slow GitHub)."""

    def __init__(self, app: Starlette, delay: Callable[[], float]) -> None:
        self._app = app
        self._delay = delay

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and self._delay() > 0:
            await asyncio.sleep(self._delay())
        await self._app(scope, receive, send)


@dataclass
class FakeGitHub:
    """A GitHub API with state: the repositories, their pulls, comments and checks.

    Its fields say how it answers (the token to require, a page size, a status to force); its
    methods change the state, as a person would on github.com. `refuse` makes every call fail as
    a refused connection, and `mangle` rewrites a body, so a client can be tried against
    something GitHub does not send without the fake growing a switch for each case."""

    token: str | None = TOKEN
    """The token requests must send (None: any token, or none)."""
    login: str = LOGIN
    """Who that token belongs to."""
    page_size: int = _PAGE
    """The most items a list answers with, whatever the request asks for (as GitHub caps it)."""
    exhausted: bool = False
    """Whether the token's rate limit is used up (then every call is 403)."""
    rate_limited: bool = False
    """Whether every call is 429, with a Retry-After."""
    now: Callable[[], datetime] | None = None
    """What time it is, for the rate limit's window (None: the system clock). A test that runs a
    client on a FakeClock gives it `clock.now`, so the window it reports is the one that clock
    sees."""
    retry_after: str | None = None
    """What a 429's Retry-After says (None: twelve seconds, as GitHub's secondary limit)."""
    forbidden: bool = False
    """Whether every call is 403 for want of permission (not the rate limit)."""
    refuse: bool = False
    """Whether every call fails as a connection that was refused."""
    delay: float = 0.0
    """How many seconds every answer waits before it is sent (0: at once)."""
    fail: dict[str, int] = field(default_factory=dict[str, int])
    """Statuses to force, by "METHOD /path" (e.g. "PUT /repos/a/b/pulls/7/merge": 409)."""
    link_base: str | None = None
    """Where a Link header points (None: here): another host, to try udl's check of it."""
    loop: bool = False
    """Whether every page has a next one (a Link header that loops, to try udl's page cap)."""
    mangle: Callable[[Body], Body] | None = None
    """What to do to every answer's body before it is sent (None: send it as it is)."""
    repos: dict[str, GhRepo] = field(default_factory=dict[str, GhRepo])
    """The repositories, by "owner/name"."""
    pulls: dict[str, list[GhPull]] = field(default_factory=dict[str, list[GhPull]])
    """The pulls of each repository, by "owner/name"."""
    comments: dict[str, list[GhComment]] = field(default_factory=dict[str, list[GhComment]])
    """The conversation comments of each pull, by "owner/name#number"."""
    review_comments: dict[str, list[GhReviewComment]] = field(
        default_factory=dict[str, list[GhReviewComment]]
    )
    """The diff comments of each pull, by "owner/name#number"."""
    closed_threads: set[str] = field(default_factory=set[str])
    """The review threads that are closed, by id (`thread_id()`)."""
    outdated_threads: set[str] = field(default_factory=set[str])
    """The review threads whose lines changed since, by id."""
    threads_hold: bool = False
    """Whether a pull merges only when its review threads are closed (a repository's own rule)."""
    threads_stay: bool = False
    """Whether GitHub refuses to close a review thread."""
    graphql_errors: list[JsonObject] = field(default_factory=list[JsonObject])
    """What every GraphQL answer says went wrong (GitHub says it in a 200)."""
    reviews: dict[str, list[JsonObject]] = field(default_factory=dict[str, list[JsonObject]])
    """The reviews of each pull, by "owner/name#number"."""
    checks: dict[str, list[GhCheckRun]] = field(default_factory=dict[str, list[GhCheckRun]])
    """The check runs of each commit, by "owner/name@sha"."""
    commits: dict[str, datetime] = field(default_factory=dict[str, datetime])
    """When each commit was committed, by "owner/name@sha" (empty: a minute before now)."""
    verifications: dict[str, GhCommit.Verification] = field(
        default_factory=dict[str, GhCommit.Verification]
    )
    """GitHub's verification of each commit, by "owner/name@sha" (absent: GitHub said nothing)."""
    commit_messages: dict[str, str] = field(default_factory=dict[str, str])
    """A commit's message, by "owner/name@sha" (absent: a default message)."""
    commit_authors: dict[str, str] = field(default_factory=dict[str, str])
    """A commit's author, by "owner/name@sha" (absent: the fake's login)."""
    _commit_urls: dict[str, str] = field(default_factory=dict[str, str])
    """A commit's page, by "owner/name@sha"."""
    issues: dict[str, JsonObject] = field(default_factory=dict[str, JsonObject])
    """Issues, by "owner/name#number", as GitHub sends them."""
    branch_heads: dict[str, dict[str, str]] = field(default_factory=dict[str, dict[str, str]])
    """Branch heads, by repository and branch: "owner/name" -> branch -> sha."""
    trees: dict[str, list[str]] = field(default_factory=dict[str, list[str]])
    """The files of a tree, by "owner/name@sha" (or "owner/name@branch")."""
    merged: list[str] = field(default_factory=list[str])
    """The pulls that were merged ("owner/name#number")."""
    reruns: list[str] = field(default_factory=list[str])
    """The Actions runs whose failed jobs were asked for again."""
    calls: list[str] = field(default_factory=list[str])
    """Every call made, as "METHOD /path?query"."""
    conditionals: list[int] = field(default_factory=list[int])
    """The status of every answer to a request that gave an If-None-Match (304: it changed
    nothing, which costs no rate limit)."""
    sent: list[dict[str, str]] = field(default_factory=list[dict[str, str]])
    """The headers of every call made (what udl sends: its token, its User-Agent)."""
    bodies: list[JsonObject] = field(default_factory=list[JsonObject])
    """The JSON body of every call that had one (what udl asks for)."""
    manifest_codes: dict[str, JsonObject] = field(default_factory=dict[str, JsonObject])
    """Manifest codes waiting to be exchanged for an app, by code."""
    apps: dict[int, _App] = field(default_factory=dict[int, _App])
    """The GitHub Apps created from manifests, by app id."""
    installations: dict[int, _Installation] = field(default_factory=dict[int, _Installation])
    """The installations of those apps, by installation id."""
    installation_tokens: dict[str, tuple[int, str | None, dict[str, JsonValue]]] = field(
        default_factory=dict[str, tuple[int, str | None, dict[str, JsonValue]]]
    )
    """Issued installation tokens: (installation id, repository or None, permissions)."""
    token_requests: list[JsonObject] = field(default_factory=list[JsonObject])
    """The bodies of the installation-token requests made."""
    check_annotations: dict[int, list[JsonObject]] = field(
        default_factory=dict[int, list[JsonObject]]
    )
    """Annotations of check runs, by run id."""
    annotations_status: int | None = None
    """When set, the status the annotations endpoint answers with (e.g. 403)."""

    def __post_init__(self) -> None:
        self.repos.setdefault("acme/widgets", repo_body("acme/widgets"))
        self.pulls.setdefault(
            "acme/widgets",
            [
                pull_body("acme/widgets", 7),
                pull_body(
                    "acme/widgets", 8, title="Fix the thing", head="fix/thing", sha="9999999"
                ),
            ],
        )

    def manifest(self, code: str, manifest: JsonObject) -> None:
        """Let `code` be exchanged for an app made from `manifest` (as GitHub's form does)."""
        self.manifest_codes[code] = manifest

    def install_app(
        self, app_id: int, installation_id: int, account: str, repos: list[str]
    ) -> None:
        """Install an app on `account`, allowed to use `repos`."""
        self.installations[installation_id] = {
            "id": installation_id,
            "app_id": app_id,
            "account": account,
            "repos": list(repos),
            "suspended": False,
        }

    def suspend(self, installation_id: int) -> None:
        """Suspend an installation (as a GitHub owner would)."""
        self.installations[installation_id]["suspended"] = True

    def take_repo(self, installation_id: int, repo: str) -> None:
        """Take a repository away from an installation."""
        repos = self.installations[installation_id]["repos"]
        if repo in repos:
            repos.remove(repo)

    # -- the state a test changes ------------------------------------------------------------

    def open_pull(
        self,
        *,
        repo: str = "acme/widgets",
        number: int = 9,
        title: str = "Add a widget",
        head: str = "feat/widgets",
        sha: str = "abc1234",
        body: str | None = "It adds a widget",
        draft: bool = False,
    ) -> GhPull:
        """Add a pull request to `repo`, as GitHub would have it after a push."""
        found = pull_body(repo, number, title=title, head=head, sha=sha, body=body, draft=draft)
        self.pulls.setdefault(repo, []).append(found)
        return found

    def push(self, sha: str, *, repo: str = "acme/widgets", number: int = 7) -> None:
        """Push `sha` to a pull's head (a new commit on it)."""
        pull = self.pull_of(repo, number)
        self.pulls[repo] = [
            pull.model_copy(
                update={
                    "head": pull.head.model_copy(update={"sha": sha}),
                    "updated_at": datetime.now(UTC),
                }
            )
            if item.number == number
            else item
            for item in self.pulls.get(repo, [])
        ]

    def finish_check(self, sha: str, conclusion: str, *, repo: str = "acme/widgets") -> None:
        """Finish the check runs of a commit, as GitHub would after a job ends."""
        self.checks[f"{repo}@{sha}"] = [
            run.model_copy(
                update={
                    "status": "completed",
                    "conclusion": conclusion,
                    "completed_at": datetime.now(UTC),
                }
            )
            for run in self.checks.get(f"{repo}@{sha}", [])
        ]

    def comment(self, text: str, *, repo: str = "acme/widgets", number: int = 7) -> GhComment:
        """Comment on a pull's conversation, as the token's user (the bot)."""
        return self._comment(text, login=self.login, repo=repo, number=number)

    def comment_as(
        self, text: str, *, login: str = "human", repo: str = "acme/widgets", number: int = 7
    ) -> GhComment:
        """Put a comment on a pull's conversation as someone else."""
        return self._comment(text, login=login, repo=repo, number=number)

    def review_comment(
        self,
        text: str,
        *,
        repo: str = "acme/widgets",
        number: int = 7,
        path: str = "src/app.py",
        line: int | None = 42,
        login: str = "human",
        reply_to: int | None = None,
    ) -> GhReviewComment:
        """Put a comment on a line of a pull's diff: a thread of its own, or an answer in the one
        `reply_to` opened."""
        found = review_comment_body(
            8000 + 100 * number + len(self.review_comments.get(_key(repo, number), [])),
            text,
            path=path,
            line=line,
            login=login,
            reply_to=reply_to,
        )
        self.review_comments.setdefault(_key(repo, number), []).append(found)
        return found

    @staticmethod
    def thread_id(opened: GhReviewComment) -> str:
        """The id of the review thread that `opened` opened."""
        return f"PRRT_{opened.id}"

    def set_checks(self, sha: str, *runs: GhCheckRun, repo: str = "acme/widgets") -> None:
        """Set the check runs of a commit."""
        self.checks[f"{repo}@{sha}"] = list(runs)

    def merge(self, *, repo: str = "acme/widgets", number: int = 7) -> GhPull:
        """Merge a pull, as GitHub would."""
        pull = self.pull_of(repo, number)
        self.pulls[repo] = [
            pull.model_copy(
                update={
                    "merged": True,
                    "state": PullState.CLOSED,
                    "mergeable": None,
                    "merged_by": GhUser(login=self.login, id=99),
                    "updated_at": datetime.now(UTC),
                }
            )
            if item.number == number
            else item
            for item in self.pulls.get(repo, [])
        ]
        self.merged.append(_key(repo, number))
        return pull.model_copy(
            update={
                "merged": True,
                "state": PullState.CLOSED,
                "merged_by": GhUser(login=self.login, id=99),
            }
        )

    def pull_of(self, repo: str, number: int) -> GhPull:
        """A pull of the fake (fails the test when it has none)."""
        found = next((item for item in self.pulls.get(repo, []) if item.number == number), None)
        assert found is not None, f"the fake has no pull {repo}#{number}"
        return found

    def set_branch(self, repo: str, branch: str, sha: str, paths: list[str] | None = None) -> None:
        """Let `branch` of `repo` be at `sha`, with its files `paths`."""
        self.branch_heads.setdefault(repo, {})[branch] = sha
        if paths is not None:
            self.trees[f"{repo}@{sha}"] = list(paths)

    def add_commit(
        self,
        repo: str,
        sha: str,
        *,
        message: str = "",
        author: str = "dev",
        committed_at: datetime | None = None,
        html_url: str | None = None,
    ) -> None:
        """Let `sha` be a commit of `repo`."""
        self.commits[f"{repo}@{sha}"] = committed_at or datetime.now(UTC)
        if message:
            self.commit_messages[f"{repo}@{sha}"] = message
        self.commit_authors[f"{repo}@{sha}"] = author
        owner, _, name = repo.partition("/")
        self.trees.setdefault(f"{repo}@{sha}", [])
        self._commit_urls[f"{repo}@{sha}"] = (
            html_url or f"https://github.com/{owner}/{name}/commit/{sha}"
        )

    def add_issue(
        self,
        repo: str,
        number: int,
        *,
        title: str = "An issue",
        body: str | None = "It says something.",
        state: str = "open",
        author: str = "dev",
        updated_at: datetime | None = None,
    ) -> None:
        """Add an issue to `repo`."""
        owner, _, name = repo.partition("/")
        self.issues[_key(repo, number)] = {
            "number": number,
            "title": title,
            "state": state,
            "body": body,
            "user": {"login": author, "id": 12},
            "html_url": f"https://github.com/{owner}/{name}/issues/{number}",
            "updated_at": (updated_at or datetime.now(UTC)).isoformat(),
        }

    # -- the app -------------------------------------------------------------------------------

    def app(self) -> Starlette:
        """The fake API, as an ASGI app."""
        return Starlette(
            routes=[
                Route(
                    "/app-manifests/{code}/conversions",
                    self._convert_manifest,
                    methods=["POST"],
                ),
                Route("/app/installations", self._app_installations, methods=["GET"]),
                Route(
                    "/repos/{owner}/{repo}/installation",
                    self._repo_installation,
                    methods=["GET"],
                ),
                Route(
                    "/app/installations/{installation_id:int}/access_tokens",
                    self._access_token,
                    methods=["POST"],
                ),
                Route(
                    "/installation/repositories",
                    self._installation_repositories,
                    methods=["GET"],
                ),
                Route("/user", self._user, methods=["GET"]),
                Route("/repos/{owner}/{repo}", self._get_repo, methods=["GET"]),
                Route("/repos/{owner}/{repo}/pulls", self._pulls, methods=["GET", "POST"]),
                Route(
                    "/repos/{owner}/{repo}/pulls/{number:int}",
                    self._one_pull,
                    methods=["GET", "PATCH"],
                ),
                Route(
                    "/repos/{owner}/{repo}/pulls/{number:int}/merge",
                    self._merge,
                    methods=["PUT"],
                ),
                Route(
                    "/repos/{owner}/{repo}/commits/{sha}",
                    self._commit,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/commits/{sha}/check-runs",
                    self._check_runs,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/check-runs/{run_id:int}/annotations",
                    self._annotations,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/issues/{number:int}",
                    self._issue,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/issues/{number:int}/comments",
                    self._comments,
                    methods=["GET", "POST"],
                ),
                Route(
                    "/repos/{owner}/{repo}/branches/{branch:path}",
                    self._branch,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/git/trees/{ref:path}",
                    self._tree,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/pulls/{number:int}/comments",
                    self._review_comments,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/pulls/{number:int}/comments/{comment:int}/replies",
                    self._reply_on_a_line,
                    methods=["POST"],
                ),
                Route("/graphql", self._graphql, methods=["POST"]),
                Route(
                    "/repos/{owner}/{repo}/pulls/{number:int}/reviews",
                    self._reviews,
                    methods=["GET"],
                ),
                Route(
                    "/repos/{owner}/{repo}/actions/runs/{run_id:int}/rerun-failed-jobs",
                    self._rerun,
                    methods=["POST"],
                ),
            ]
        )

    def http(self) -> HttpClientFactory:
        """udl's client factory, reaching this fake in-process (and nothing else). It has no
        address of its own, like the real one: a call that leaves GitHub's out fails here too."""

        @asynccontextmanager
        async def factory(*, tool: str) -> AsyncGenerator[httpx.AsyncClient]:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(_Delayed(self.app(), lambda: self.delay)),
                headers={"Accept": "application/vnd.github+json"},
            ) as client:
                yield client

        return factory

    def client(self) -> httpx.AsyncClient:
        """A bare httpx client of this fake (for a test that reads a response's headers)."""
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(_Delayed(self.app(), lambda: self.delay)),
            base_url=BASE,
        )

    # -- the endpoints -------------------------------------------------------------------------

    def _app_id_from_jwt(self, request: Request) -> int | None:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        parts = auth[7:].split(".")
        if len(parts) != 3:
            return None
        try:
            payload = json.loads(base64.urlsafe_b64decode(parts[1] + "==").decode())
            app_id = int(payload["iss"])
        except ValueError, KeyError, json.JSONDecodeError:
            return None
        return app_id if app_id in self.apps else None

    async def _convert_manifest(self, request: Request) -> Response:
        code = request.path_params["code"]
        manifest = self.manifest_codes.pop(code, None)
        if manifest is None:
            return JSONResponse({"message": "Not Found"}, status_code=404)
        name = str(manifest.get("name") or "udl-app")
        if any(app.get("name") == name for app in self.apps.values()):
            return JSONResponse({"message": "Name has already been taken"}, status_code=422)
        app_id = 1000 + len(self.apps)
        slug = name.lower().replace(" ", "-")
        permissions = manifest.get("default_permissions")
        app: _App = {
            "id": app_id,
            "slug": slug,
            "client_id": f"Iv1.{app_id}",
            "pem": TEST_PEM,
            "name": name,
            "permissions": permissions if isinstance(permissions, dict) else {},
        }
        self.apps[app_id] = app
        return JSONResponse(
            {
                "id": app_id,
                "slug": slug,
                "client_id": app["client_id"],
                "pem": TEST_PEM,
                "webhook_secret": "fake-webhook-secret",
                "client_secret": "fake-client-secret",
                "name": name,
            },
            status_code=201,
        )

    async def _app_installations(self, request: Request) -> Response:
        app_id = self._app_id_from_jwt(request)
        if app_id is None:
            return JSONResponse({"message": "Bad credentials"}, status_code=401)
        found = [
            {
                "id": item["id"],
                "account": {"login": item["account"]},
                "suspended_at": "2026-01-01T00:00:00Z" if item["suspended"] else None,
                "app_id": item["app_id"],
            }
            for item in self.installations.values()
            if item["app_id"] == app_id
        ]
        return JSONResponse(found, status_code=200)

    async def _repo_installation(self, request: Request) -> Response:
        app_id = self._app_id_from_jwt(request)
        if app_id is None:
            return JSONResponse({"message": "Bad credentials"}, status_code=401)
        repo = f"{request.path_params['owner']}/{request.path_params['repo']}"
        for item in self.installations.values():
            repos = item["repos"]
            assert isinstance(repos, list)
            if item["app_id"] == app_id and repo in repos:
                app = self.apps.get(app_id)
                permissions = app["permissions"] if app is not None else {}
                return JSONResponse(
                    {
                        "id": item["id"],
                        "account": {"login": item["account"]},
                        "permissions": permissions,
                    },
                    status_code=200,
                )
        return JSONResponse({"message": "Not Found"}, status_code=404)

    async def _access_token(self, request: Request) -> Response:
        app_id = self._app_id_from_jwt(request)
        if app_id is None:
            return JSONResponse({"message": "Bad credentials"}, status_code=401)
        installation_id = int(request.path_params["installation_id"])
        installation = self.installations.get(installation_id)
        if installation is None or installation["app_id"] != app_id:
            return JSONResponse({"message": "Not Found"}, status_code=404)
        if installation["suspended"]:
            return JSONResponse(
                {"message": "This installation has been suspended"}, status_code=403
            )
        body = await self._read(request)
        self.token_requests.append(body)
        repos = installation["repos"]
        chosen = body.get("repositories")
        repo: str | None = None
        if isinstance(chosen, list) and chosen:
            wanted = str(chosen[0])
            found = next((name for name in repos if name.split("/")[-1] == wanted), None)
            if found is None:
                return JSONResponse(
                    {"message": "Repository not found or not accessible"}, status_code=422
                )
            repo = str(found)
        permissions = body.get("permissions") or {}
        if not isinstance(permissions, dict):
            permissions = {}
        app = self.apps.get(installation["app_id"])
        granted = app["permissions"] if app is not None else {}
        for name, level in permissions.items():
            have = granted.get(str(name))
            if level == "write" and have != "write":
                return JSONResponse(
                    {"message": "The permissions requested are not granted to this installation."},
                    status_code=422,
                )
            if level == "read" and have not in ("read", "write"):
                return JSONResponse(
                    {"message": "The permissions requested are not granted to this installation."},
                    status_code=422,
                )
        token = f"ghs_{installation_id}_{len(self.installation_tokens) + 1}"
        self.installation_tokens[token] = (
            installation_id,
            repo,
            {str(key): value for key, value in permissions.items()},
        )
        now = (self.now or (lambda: datetime.now(UTC)))()
        return JSONResponse(
            {
                "token": token,
                "expires_at": (now + timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
                "permissions": permissions,
                "repository_selection": "selected" if repo else "all",
            },
            status_code=201,
        )

    async def _installation_repositories(self, request: Request) -> Response:
        auth = request.headers.get("Authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else ""
        info = self.installation_tokens.get(token)
        if info is None:
            return JSONResponse({"message": "Bad credentials"}, status_code=401)
        installation = self.installations.get(info[0])
        repos = installation["repos"] if installation is not None else []
        return JSONResponse(
            {
                "total_count": len(repos),
                "repositories": [{"full_name": name} for name in repos],
            },
            status_code=200,
        )

    def _app_token_ok(self, request: Request) -> bool:
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return False
        info = self.installation_tokens.get(auth[7:])
        if info is None:
            return False
        parts = request.url.path.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "repos":
            repo = f"{parts[1]}/{parts[2]}"
            if info[1] is not None and info[1] != repo:
                return False
        return True

    async def _user(self, request: Request) -> Response:
        return self._answer(request, 200, _json(GhUser(login=self.login, id=99)))

    async def _get_repo(self, request: Request) -> Response:
        repo = self.repos.get(self._name(request))
        if repo is None:
            return self._answer(request, 404, {"message": "Not Found"})
        body = _json(repo)
        if self.token is None:
            # (GitHub says nothing of permissions to a request that has no token.)
            body.pop("permissions", None)
        return self._answer(request, 200, body)

    async def _pulls(self, request: Request) -> Response:
        repo = self._name(request)
        if request.method == "POST":
            body = await self._read(request)
            number = max((pull.number for pull in self.pulls.get(repo, [])), default=0) + 1
            made = pull_body(
                repo,
                number,
                title=_text(body, "title"),
                head=_branch(body["head"]),
                base=_text(body, "base"),
                body=_optional(body, "body"),
                draft=bool(body.get("draft")),
            )
            self.pulls.setdefault(repo, []).append(made)
            return self._answer(request, 201, _json(made))
        state = request.query_params.get("state", "open")
        head = request.query_params.get("head")
        base = request.query_params.get("base")
        wanted = [
            pull
            for pull in self.pulls.get(repo, [])
            if (state == "all" or pull.state is PullState(state))
            and (head is None or pull.head.ref == _branch(head))
            and (base is None or pull.base.ref == base)
        ]
        return self._page(request, [_json(pull) for pull in wanted])

    async def _one_pull(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        pull = next((item for item in self.pulls.get(repo, []) if item.number == number), None)
        if pull is None:
            return self._answer(request, 404, {"message": "Not Found"})
        if request.method == "PATCH":
            body = await self._read(request)
            # (`draft` is not a REST field: GitHub ignores one, and so does the fake, so a
            # client that sends it is not told it worked.)
            changes = {
                name: value
                for name, value in body.items()
                if value is not None and name in ("title", "body", "base", "state")
            }
            base = changes.pop("base", None)
            update: dict[str, object] = dict(changes)
            if base is not None:  # (GitHub is given a branch's name, and answers with the ref)
                update["base"] = pull.base.model_copy(update={"ref": str(base)})
            pull = pull.model_copy(update=update)
            self.pulls[repo] = [
                pull if item.number == pull.number else item for item in self.pulls[repo]
            ]
        if self._held(repo, pull):
            pull = pull.model_copy(update={"mergeable_state": "blocked"})
        return self._answer(request, 200, _json(pull))

    def _held(self, repo: str, pull: GhPull) -> bool:
        """Whether an open review thread keeps `pull` from being merged."""
        return self.threads_hold and any(
            note.in_reply_to_id is None and self.thread_id(note) not in self.closed_threads
            for note in self.review_comments.get(_key(repo, pull.number), [])
        )

    async def _merge(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        pull = self.pull_of(repo, number)
        body = await self._read(request)
        sha = body.get("sha")
        if sha is not None and pull.head.sha != sha:
            return self._answer(
                request, 409, {"message": "Head branch was modified, and cannot be merged"}
            )
        if pull.merged:
            return self._answer(request, 405, {"message": "Pull Request is not mergeable"})
        if self._held(repo, pull):
            return self._answer(
                request, 405, {"message": "A conversation must be resolved before merging"}
            )
        self.merge(repo=repo, number=number)
        return self._answer(
            request,
            200,
            {"merged": True, "sha": "def5678", "message": "Pull Request successfully merged"},
        )

    async def _commit(self, request: Request) -> Response:
        repo = self._name(request)
        sha = request.path_params["sha"]
        known = {pull.head.sha for pull in self.pulls.get(repo, [])}
        if sha not in known and f"{repo}@{sha}" not in self.commits:
            return self._answer(request, 404, {"message": "Not Found"})
        committed = self.commits.get(f"{repo}@{sha}", datetime.now(UTC) - timedelta(minutes=1))
        message = self.commit_messages.get(f"{repo}@{sha}", f"Commit {sha}")
        author = self.commit_authors.get(f"{repo}@{sha}", self.login)
        details: JsonObject = {
            "message": message,
            "author": {"name": author, "date": committed.isoformat()},
            "committer": {"name": author, "date": committed.isoformat()},
        }
        verification = self.verifications.get(f"{repo}@{sha}")
        if verification is not None:
            details["verification"] = _json(verification)
        owner, _, name = repo.partition("/")
        return self._answer(
            request,
            200,
            {
                "sha": sha,
                "html_url": self._commit_urls.get(
                    f"{repo}@{sha}", f"https://github.com/{owner}/{name}/commit/{sha}"
                ),
                "commit": details,
            },
        )

    async def _issue(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        found: JsonObject | None = self.issues.get(_key(repo, number))
        if found is None:
            pull = next((one for one in self.pulls.get(repo, []) if one.number == number), None)
            if pull is None:
                return self._answer(request, 404, {"message": "Not Found"})
            found = {
                "number": pull.number,
                "title": pull.title,
                "state": pull.state.value,
                "body": pull.body,
                "user": _json(pull.user),
                "html_url": pull.html_url,
                "updated_at": pull.updated_at.isoformat() if pull.updated_at else None,
                "pull_request": {"url": pull.html_url},
            }
        return self._answer(request, 200, found)

    async def _branch(self, request: Request) -> Response:
        repo = self._name(request)
        branch = request.path_params["branch"]
        sha = self.branch_heads.get(repo, {}).get(branch)
        if sha is None:
            pull = next((one for one in self.pulls.get(repo, []) if one.head.ref == branch), None)
            sha = pull.head.sha if pull is not None else None
        if sha is None:
            return self._answer(request, 404, {"message": "Not Found"})
        return self._answer(request, 200, {"name": branch, "commit": {"sha": sha}})

    async def _tree(self, request: Request) -> Response:
        repo = self._name(request)
        ref = request.path_params["ref"]
        paths = self.trees.get(f"{repo}@{ref}")
        if paths is None:
            sha = self.branch_heads.get(repo, {}).get(ref)
            if sha is not None:
                paths = self.trees.get(f"{repo}@{sha}")
        if paths is None:
            return self._answer(request, 404, {"message": "Not Found"})
        tree: list[JsonValue] = []
        for path in paths:
            entry: JsonObject = {
                "path": path,
                "type": "blob",
                "mode": "100644",
                "sha": "0" * 40,
            }
            tree.append(entry)
        body: JsonObject = {"sha": ref, "tree": tree, "truncated": False}
        return self._answer(request, 200, body)

    async def _check_runs(self, request: Request) -> Response:
        repo = self._name(request)
        found = self.checks.get(f"{repo}@{request.path_params['sha']}", [])
        window, link = self._window(request, len(found))
        headers = {"Link": link} if link else None
        return self._answer(
            request,
            200,
            {
                "total_count": len(found),
                "check_runs": [_json(run) for run in found[window[0] : window[1]]],
            },
            headers,
        )

    async def _annotations(self, request: Request) -> Response:
        run_id = int(request.path_params["run_id"])
        if self.annotations_status is not None:
            return self._answer(
                request, self.annotations_status, {"message": "Resource not accessible"}
            )
        return self._answer(request, 200, list(self.check_annotations.get(run_id, [])))

    async def _comments(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        if request.method == "POST":
            body = await self._read(request)
            found = self.comment(_text(body, "body"), repo=repo, number=number)
            return self._answer(request, 201, _json(found))
        return self._page(
            request, [_json(note) for note in self.comments.get(_key(repo, number), [])]
        )

    async def _review_comments(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        found = self.review_comments.get(_key(repo, number), [])
        return self._page(request, [_json(note) for note in found])

    async def _reply_on_a_line(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        opened = next(
            (
                note
                for note in self.review_comments.get(_key(repo, number), [])
                if note.id == int(request.path_params["comment"])
            ),
            None,
        )
        body = await self._read(request)
        if opened is None:
            return self._answer(request, 404, {"message": "Not Found"})
        found = self.review_comment(
            _text(body, "body"),
            repo=repo,
            number=number,
            path=opened.path,
            line=opened.line,
            login=self.login,
            reply_to=opened.id,
        )
        return self._answer(request, 201, _json(found))

    async def _graphql(self, request: Request) -> Response:
        """The two GraphQL calls udl makes: a pull's review threads (a page at a time), and
        closing one. What goes wrong is said in a 200, as GitHub does."""
        body = await self._read(request)
        query = _text(body, "query")
        given = body.get("variables")
        assert isinstance(given, dict)
        if self.graphql_errors:
            return self._answer(request, 200, {"data": None, "errors": list(self.graphql_errors)})
        if "resolveReviewThread" in query:
            return self._close_thread(request, str(given["thread"]))
        key = _key(f"{given['owner']}/{given['name']}", int(str(given["number"])))
        notes = self.review_comments.get(key, [])
        opened = [note for note in notes if note.in_reply_to_id is None]
        start = int(str(given.get("after") or 0))
        page = opened[start : start + self.page_size]
        end = start + len(page)
        return self._answer(
            request,
            200,
            {
                "data": {
                    "repository": {
                        "pullRequest": {
                            "reviewThreads": {
                                "pageInfo": {
                                    "hasNextPage": end < len(opened),
                                    "endCursor": str(end),
                                },
                                "nodes": [self._thread(note, notes) for note in page],
                            }
                        }
                    }
                }
            },
        )

    def _thread(self, opened: GhReviewComment, notes: list[GhReviewComment]) -> JsonObject:
        """A review thread as GraphQL sends it."""
        found = self.thread_id(opened)
        outdated = found in self.outdated_threads
        said = [note for note in notes if opened.id in (note.id, note.in_reply_to_id)]
        return {
            "id": found,
            "isResolved": found in self.closed_threads,
            "isOutdated": outdated,
            "path": opened.path,
            "line": None if outdated else opened.line,
            "originalLine": opened.line,
            "comments": {
                "nodes": [
                    {
                        "databaseId": note.id,
                        "author": _graphql_author(note.user.login),
                        "body": note.body,
                        "url": note.html_url,
                    }
                    for note in said
                ]
            },
        }

    def _close_thread(self, request: Request, thread: str) -> Response:
        """Close a thread, where the token may: an app's needs to write contents as well."""
        token = self.installation_tokens.get(request.headers.get("Authorization", "")[7:])
        may = token is None or (
            token[2].get("contents") == "write" and token[2].get("pull_requests") == "write"
        )
        if self.threads_stay or not may:
            refused: JsonObject = {
                "type": "FORBIDDEN",
                "message": "Resource not accessible by integration",
            }
            return self._answer(request, 200, {"data": None, "errors": [refused]})
        self.closed_threads.add(thread)
        return self._answer(
            request,
            200,
            {"data": {"resolveReviewThread": {"thread": {"id": thread, "isResolved": True}}}},
        )

    async def _reviews(self, request: Request) -> Response:
        repo = self._name(request)
        number = int(request.path_params["number"])
        found = self.reviews.get(_key(repo, number), [])
        return self._page(request, found)

    async def _rerun(self, request: Request) -> Response:
        repo = self._name(request)
        self.reruns.append(f"{repo}@{request.path_params['run_id']}")
        return self._answer(request, 202, {})

    # -- what every answer goes through --------------------------------------------------------

    def _answer(
        self,
        request: Request,
        status: int,
        payload: Body,
        headers: dict[str, str] | None = None,
    ) -> Response:
        """Answer with `payload`, as GitHub would: the token checked, `refuse` (a refused
        connection), `fail` (a forced status), the rate limit, and an ETag a repeat GET reuses."""
        if self.refuse:
            raise httpx.ConnectError("connection refused")
        self._record(request)
        if (
            self.token is not None
            and request.headers.get("Authorization") != f"Bearer {self.token}"
            and not self._app_token_ok(request)
        ):
            return self._respond(request, 401, {"message": "Bad credentials"}, self._rate_headers())
        rate = {"Retry-After": self.retry_after} if self.retry_after else {}
        if self.rate_limited:
            return self._respond(
                request,
                429,
                {"message": "You have exceeded a secondary rate limit. Please wait."},
                self._rate_headers() | (rate or {"Retry-After": "12"}),
            )
        if self.exhausted:
            return self._respond(
                request,
                403,
                {"message": "API rate limit exceeded for this token."},
                self._rate_headers() | rate,
            )
        if self.forbidden:
            return self._respond(
                request,
                403,
                {"message": "Resource not accessible by personal access token"},
                self._rate_headers(),
            )
        forced = self.fail.get(f"{request.method} {request.url.path}")
        return self._respond(
            request, forced or status, payload, self._rate_headers() | (headers or {})
        )

    def _respond(
        self,
        request: Request,
        status: int,
        payload: Body,
        headers: dict[str, str],
    ) -> Response:
        """Answer with `payload`, unless the request's If-None-Match is its ETag."""
        body = self.mangle(payload) if self.mangle is not None else payload
        etag = '"' + hashlib.sha256(_dump(body).encode()).hexdigest()[:16] + '"'
        headers["ETag"] = etag
        if request.headers.get("If-None-Match") == etag:
            self.conditionals.append(304)
            return Response(status_code=304, headers=headers)
        return JSONResponse(body, status_code=status, headers=headers)

    def _page(self, request: Request, items: list[JsonObject]) -> Response:
        """One page of a list, with a Link header when there is another (or a previous one)."""
        window, link = self._window(request, len(items))
        headers = {"Link": link} if link else None
        return self._answer(request, 200, items[window[0] : window[1]], headers)

    def _window(self, request: Request, count: int) -> tuple[tuple[int, int], str]:
        """The slice of a list of `count` this page shows, and its Link header ("" when it is
        the only page)."""
        size = min(int(request.query_params.get("per_page", self.page_size)), self.page_size)
        page = max(int(request.query_params.get("page", 1)), 1)
        start = (page - 1) * size
        last = max((count + size - 1) // size, 1)
        path = request.url.path
        base = self.link_base or BASE
        link = ""
        if self.loop:
            page += 1
            link = (
                f'<{base}{path}?page={page}&per_page={size}>; rel="next", '
                f'<{base}{path}?page={page}&per_page={size}>; rel="last"'
            )
        elif count > start + size:
            link = (
                f'<{base}{path}?page={page + 1}&per_page={size}>; rel="next", '
                f'<{base}{path}?page={last}&per_page={size}>; rel="last"'
            )
        elif page > 1:
            link = f'<{base}{path}?page=1&per_page={size}>; rel="prev"'
        return (start, start + size), link

    def _rate_headers(self) -> dict[str, str]:
        """The rate-limit headers GitHub sends on every answer."""
        return {
            "X-RateLimit-Limit": "5000",
            "X-RateLimit-Remaining": "0" if (self.exhausted or self.rate_limited) else "4998",
            "X-RateLimit-Reset": str(
                int(((self.now or _utcnow)() + timedelta(minutes=30)).timestamp())
            ),
        }

    async def _read(self, request: Request) -> JsonObject:
        """The JSON body of a request, kept (so a test can see what udl asked for)."""
        body = _JSON.validate_json(await request.body())
        self.bodies.append(body)
        return body

    def _record(self, request: Request) -> None:
        """Keep what a call asked, and what it sent."""
        query = request.url.query
        path = request.scope["raw_path"].decode("latin-1")
        self.calls.append(f"{request.method} {path}" + (f"?{query}" if query else ""))
        self.sent.append({name.lower(): value for name, value in request.headers.items()})

    def _name(self, request: Request) -> str:
        """The repository a request is about."""
        return f"{request.path_params['owner']}/{request.path_params['repo']}"

    def _comment(self, text: str, *, login: str, repo: str, number: int) -> GhComment:
        """Put a comment on a pull's conversation (which says, as GitHub does, that it was
        updated: what a watcher's ETag and its pulls' updated_at tell it)."""
        found = comment_body(
            9000 + len(self.comments.get(_key(repo, number), [])), text, login=login
        )
        self.comments.setdefault(_key(repo, number), []).append(found)
        self._touch(repo, number)
        return found

    def _touch(self, repo: str, number: int) -> None:
        """Say a pull was updated (as GitHub does when something happens to it)."""
        self.pulls[repo] = [
            item.model_copy(update={"updated_at": datetime.now(UTC)})
            if item.number == number
            else item
            for item in self.pulls.get(repo, [])
        ]


def _json(
    model: GhPull
    | GhComment
    | GhReviewComment
    | GhCheckRun
    | GhRepo
    | GhUser
    | GhCommit.Verification,
) -> JsonObject:
    """A model as GitHub sends it (the wire format udl's models read)."""
    body: JsonObject = model.model_dump(mode="json")
    return body


def _graphql_author(login: str) -> JsonObject:
    """Who wrote something, as GraphQL says it: a bot's login without its "[bot]"."""
    name = login.removesuffix("[bot]")
    return {"__typename": "User" if name == login else "Bot", "login": name}


def _text(body: JsonObject, name: str) -> str:
    """A string field of a request's body."""
    value = body.get(name)
    assert isinstance(value, str), f"{name} is not a string"
    return value


def _optional(body: JsonObject, name: str) -> str | None:
    """A string-or-nothing field of a request's body."""
    value = body.get(name)
    return value if isinstance(value, str) else None


def _utcnow() -> datetime:
    """The time now, as GitHub's headers are measured from."""
    return datetime.now(UTC)


def _dump(body: Body) -> str:
    """An answer's body as text, for its ETag."""
    return json.dumps(body, sort_keys=True, default=str)

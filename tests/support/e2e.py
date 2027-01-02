"""
----------
- e2e.py -
----------

The server Playwright's tests run against (`web/playwright.config.ts`): the fixture site, a
real `udl serve`, and a small control API a test can post to.

The fakes the card asks for (Google, Slack, an OpenAI-compatible AI) are **not** here yet: they
arrive with the tasks that need them (14's and 15's integration tasks, 18.5's sign-in), as local
plugins in `tests/support/e2e_plugins/`. The control API is ready for them — a mail, a Slack
message or the AI's answers can be queued now, and the fakes will read the queues.

The server is isolated from the developer's own udl: a config in a temp dir, a SQLite database
and downloads under it, the memory secret store, and no `UDL_*` variables inherited.

It prints the URL it serves on, and stops everything on SIGTERM (and Ctrl-C); it also stops
itself after `SELF_STOP` seconds, so a test run that leaves it behind does not leave it forever.
It serves on the port `--port` names, else on a free one the OS picks: never a port of udl's
own (8765, `udl serve`'s default), where the developer's udl may be answering.
"""

# System Imports
import asyncio
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, ExitStack, contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import FrameType
from typing import Final

# Package Imports
from pydantic import BaseModel, TypeAdapter, ValidationError

# Local Imports
from support.e2e_tmp import reap, record
from support.fixture_site import FixtureSite
from support.git import git
from support.github import FakeGitHub
from support.ports import free_port
from udl.db.models import JsonObject

# The repo root (web/e2e runs from it, with PYTHONPATH=tests).
ROOT: Final[Path] = Path(__file__).resolve().parents[2]
# Local plugins loaded by the e2e config (the fakes, as plugins).
E2E_PLUGINS: Final[Path] = Path(__file__).resolve().parent / "e2e_plugins"
# 28.6's scripted runner, 29.12's chat, and quick stand-ins for the real harnesses (so the agent
# editor does not wait for their doctors): local plugins of the orchestrator's e2e server.
ORCH_E2E_PLUGINS: Final[Path] = Path(__file__).resolve().parent / "orch_e2e_plugins"
# The UI plugins the shell loads in the e2e run: a working one and one that throws (18.9).
E2E_UI_PLUGINS: Final[Path] = Path(__file__).resolve().parent / "e2e_ui_plugins"
# 18.10's proof: the shadcn/ui example plugin, as `make web` builds it (a folder of bundles).
SHADCN_EXAMPLE: Final[Path] = ROOT / "web" / "examples" / "shadcn" / "dist"
# 18.10's starting point: the template plugin, built the same way (a folder of bundles).
TEMPLATE: Final[Path] = ROOT / "web" / "packages" / "template" / "dist"
# 29.2's: the orchestrator's own UI, which `make web` builds beside its plugin (the folder *is*
# the bundle, so the plugin serves it with itself rather than from `ui_plugin_dirs`).
ORCH_UI: Final[Path] = ROOT / "src" / "udl" / "plugins" / "apps" / "orch" / "ui"
# The shell, as `make web` builds it: the other half of the web tree, and what says a build ran.
SHELL_DIST: Final[Path] = ROOT / "src" / "udl" / "interfaces" / "web" / "dist"
# How long a test server gets to answer before it is called broken (a loaded machine is slow).
READY_TIMEOUT: Final[float] = 30
# How long udl gets to stop on SIGTERM before it is killed: a restart gives it 10 s, so its
# leases are given back before the next one starts; the harness's own end gives it 5 s. How long
# the kill is waited for is bounded too, so a udl that ignores SIGTERM cannot keep a test past
# the time it gives it.
STOP_TIMEOUT: Final[float] = 10
HARNESS_STOP_TIMEOUT: Final[float] = 5
KILL_TIMEOUT: Final[float] = 1
# How long a server's own thread gets to end after it has been told to stop.
JOIN_TIMEOUT: Final[float] = 1
# How long the server runs on its own before it stops itself, so a test that leaves it behind
# does not leave it forever (Playwright's webServer stops it with SIGTERM, which it also takes).
# Above the browser job's timeout-minutes in .github/workflows/ci.yml (20): the job is killed first,
# never the server failing the tests still to come with "connection refused".
SELF_STOP: Final[float] = 2400
# How many ports `main()` may pick for itself when one it picked is taken.
MAX_PORT_TRIES: Final[int] = 5
# The API key the e2e server asks for, and the browser tests sign in with.
API_KEY: Final = "e2e-key"
# The GitHub the e2e tests merge against: the fake's own token and repository, so a test that
# merges a pull is merging the fake's, never github.com's.
GITHUB_TOKEN: Final = "ghp_fake_token"  # noqa: S105 - (the fake's own)
GITHUB_REPO: Final = "acme/widgets"
# A control call's answer.
JSON = "application/json"


class Stopping:
    """A stop request a signal handler can set: a plain flag, with no lock for the handler to
    wait on."""

    def __init__(self) -> None:
        self._set = False

    def set(self) -> None:
        self._set = True

    def is_set(self) -> bool:
        return self._set

    def wait(self, timeout: float) -> bool:
        time.sleep(timeout)
        return self._set


# A control call's body: an object (a mail, a Slack message) or a list of strings (the AI's).
_MAIL: Final = TypeAdapter(dict[str, object])


class Push(BaseModel):
    """A test's push: the commit that is now at a pull's head (29.10: its own pull, if it says)."""

    sha: str
    """The commit the pull's head moves to."""
    repo: str = GITHUB_REPO
    """The repository its pull is in (the fake's own, unless the test says)."""
    number: int = 7
    """The pull's number (the fake's first, unless the test says)."""


class OnALine(BaseModel):
    """What opens a review thread on the fake GitHub: words on a line of a pull's diff. From then
    on the repository wants every thread closed before a pull merges."""

    repo: str = GITHUB_REPO
    number: int = 7
    path: str
    line: int
    text: str
    login: str


class Said(BaseModel):
    """A review bot's comment on a pull (29.10's story: what the bot says, and where)."""

    repo: str
    """The repository the pull is in."""
    number: int
    """The pull's number."""
    text: str
    """What the bot says."""
    login: str = "claude"
    """Who says it (a bot's login)."""


class ProjectAsked(BaseModel):
    """What a hub test asks the control to seed: a project and a person's role in it."""

    workspace: str = "default"
    name: str = "alpha"
    title: str = "Alpha"
    user: str = "guest"
    role: str = "viewer"


_AI: Final = TypeAdapter(list[str])
# A scripted runner's turns: a list of objects (29.12's chat, and 28.6's orchestration).
_TURNS: Final = TypeAdapter(list[dict[str, object]])

CONFIG: Final[str] = """\
download_dir = "{downloads}"
plugin_dirs = ["{plugins}", "{orch_plugins}"]
probe_order = ["http"]

[[db.connections]]
name = "local"
plugin = "sqlite"
url = "sqlite+aiosqlite:///{database}"
primary = true

[secrets]
# (A file in the harness's own temp home, not memory: 29.10's story starts udl again once its
# agents exist — the dispatcher reads them at start (27.7) — and an account connected before the
# restart is still connected after it, as a person's is.)
store = "file"
file = "{root}/secrets.json"

[api]
host = "127.0.0.1"
port = {port}
api_key = "{key}"

[web]
enabled = true
ui_plugin_dirs = {ui}

[automations]
# (On: the integrations' watchers run, so a pull's link is kept current as it is in a real one.)
enabled = true

[apps.orch.health]
# (29.10: a turn needs a healthy host, and the harness's disks are its temp folder's — a few
# gigabytes, where a real host's are not.)
# (The machine's load can't stop the browser tests: these limits are ones no machine reaches.)
disk_min = "1GiB"
io_pressure_max = 100
memory_min = 1
swap_max_ratio = 1.0
btrfs_unallocated_min = 1
btrfs_metadata_max_ratio = 1.0

[integrations.scripted]
dir = "{root}"

[integrations.github]
# (Often enough that a test sees a pull's event in a few seconds, not the 60 s default.)
poll_every = "2s"
"""

HUB_CONFIG: Final[str] = """\

[hub]
enabled = true
public_url = "http://localhost:{port}"
workspace_db = "sqlite:///{root}/workspaces/{{workspace}}.db"

[[hub.db]]
name = "hub"
plugin = "sqlite"
url = "sqlite:///{root}/hub.db"
primary = true

[hub.oauth]
enabled = true
registration = "open"

# (The one workspace whose chats may run their harness on this machine, 45.57.)
[hub.workspaces.workshop]
local = true
"""


def half_built() -> str | None:
    """What is wrong with the web tree, if it is half built: the shell is there and a plugin the
    e2e tests expect is not. (Neither built is a fresh checkout, and the harness serves the
    hand-written bundles alone; `make e2e` builds both, so a half-built one is a mistake worth
    saying out loud rather than a page quietly missing a plugin.)"""
    if not SHELL_DIST.is_dir():
        return None
    # (Named, not by their folders: two of them end in `dist`.)
    plugins = {
        "the shadcn example": SHADCN_EXAMPLE,
        "the template": TEMPLATE,
        "the orchestrator's UI": ORCH_UI,
    }
    missing = [name for name, path in plugins.items() if not path.is_dir()]
    if not missing:
        return None
    said = " and ".join(missing)
    verb = "is" if len(missing) == 1 else "are"
    return f"the shell is built and {said} {verb} not built: run `make web`"


def write_config(root: Path, port: int, *, hub: bool = False) -> Path:
    """The config `udl serve` reads: a SQLite database and downloads under `root`, the e2e
    plugins as local ones, the memory secret store, and udl on `port`. The web UI is served (a
    browser is what most of the e2e tests are), from the build `make e2e` makes first. The API
    has `API_KEY`, so the tests sign in as a user does (18.4's session) rather than run against
    an open server. With `hub`, the same server is a hub too (32.4's people pages)."""
    # (18.10's two plugins are built by `make e2e`; a run that has not built them serves the
    # hand-written bundles alone.)
    ui_dirs = [E2E_UI_PLUGINS] + [one for one in (SHADCN_EXAMPLE, TEMPLATE) if one.is_dir()]
    path = root / "config.toml"
    text = CONFIG.format(
        downloads=root / "downloads",
        database=root / "udl.db",
        plugins=E2E_PLUGINS,
        orch_plugins=ORCH_E2E_PLUGINS,
        root=root,
        ui=json.dumps([str(one) for one in ui_dirs]),
        port=port,
        key=API_KEY,
    )
    if hub:
        text += HUB_CONFIG.format(root=root, port=port)
    path.write_text(text)
    return path


def create_project(
    root: Path,
    *,
    workspace: str = "default",
    name: str = "alpha",
    title: str = "Alpha",
    user: str = "guest",
    role: str = "viewer",
) -> dict[str, str]:
    """Seed an orch project in a workspace and one person's project role (32.7's web tests)."""
    from udl.config import DBConnectionConfig, DBSettings
    from udl.db.manager import DBManager, DBRole
    from udl.db.records import RecordQuery
    from udl.people.records import ProjectRole
    from udl.plugins.apps.orch.records import Project, ProjectMember
    from udl.plugins.registry import PluginRegistry

    (root / "workspaces").mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{root / 'workspaces' / f'{workspace}.db'}"
    hub_db = root / "hub.db"
    if hub_db.exists():
        # (The workspace's database is the node's own [db] when the hub init made it that way,
        # as `default` is, or the workspace's own connections when it has them.)
        hub = sqlite3.connect(hub_db)
        try:
            row = hub.execute(
                "select data from record_workspace where name = ?", (workspace,)
            ).fetchone()
        except sqlite3.OperationalError:
            row = None
        finally:
            hub.close()
        if row is not None:
            data = json.loads(row[0])
            if data.get("node_db"):
                url = f"sqlite:///{root / 'udl.db'}"
            elif data.get("db"):
                url = str(data["db"][0]["url"])
    connection = DBConnectionConfig(
        name="workspace",
        plugin="sqlite",
        url=url,
        primary=True,
    )
    manager = DBManager(
        DBSettings(connections=[connection]),
        PluginRegistry.discover(builtin_only=True),
        role=DBRole.WORKSPACE,
    )

    async def seed() -> None:
        async with manager:
            found = await manager.list_records(Project, RecordQuery(where={"name": name}, limit=1))
            project = (
                found[0].model_copy(update={"title": title})
                if found
                else Project(name=name, title=title)
            )
            await manager.upsert_record(project)
            member = await manager.list_records(
                ProjectMember, RecordQuery(where={"project": name, "user": user}, limit=1)
            )
            wanted = ProjectRole(role)
            membership = (
                member[0].model_copy(update={"role": wanted})
                if member
                else ProjectMember(project=name, user=user, role=wanted)
            )
            await manager.upsert_record(membership)

    asyncio.run(seed())
    return {"workspace": workspace, "project": name, "user": user, "role": role}


# ---------------------------------------------------------------------------------------------
# The control API: a test tells it what a fake should answer with next
# ---------------------------------------------------------------------------------------------


class Control:
    """What e2e tests can ask the fakes to do while udl runs."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = root
        self.hub_root: Path | None = None
        """The temp folder of the hub's database, when the harness serves a hub (32.4)."""
        self.lock = threading.Lock()
        self.mails: list[dict[str, object]] = []
        self.messages: list[dict[str, object]] = []
        self.ai: list[str] = []
        self.fake_github: FakeGitHub | None = None
        """The fake GitHub, once it is running (what a test's push is made on)."""
        self.restart: Callable[[], None] | None = None
        """Start udl again, while the block runs (29.10: the dispatcher reads its agents when it
        starts, so a story makes them first and starts udl after)."""
        self.repo: tuple[Path, Path] | None = None
        """The story's own repository: its checkout and its bare origin, once they are made
        (29.10: an agent works in the checkout and pushes to the origin, as it does for real)."""

    def deliver(self, mail: dict[str, object]) -> None:
        with self.lock:
            self.mails.append(json.loads(json.dumps(mail)))

    def post(self, message: dict[str, object]) -> None:
        with self.lock:
            self.messages.append(json.loads(json.dumps(message)))

    def script(self, *answers: str) -> None:
        with self.lock:
            self.ai.extend(answers)

    def script_turns(self, turns: list[dict[str, object]]) -> None:
        """Write the scripted runner's turns: what its next turn does (29.12's chat reads it)."""
        if self.root is None:
            raise ValueError("this control has no folder to script a turn in")
        with self.lock:
            (self.root / "turns.json").write_text(json.dumps(turns))

    def calls(self) -> list[str]:
        """Every call the fake GitHub has had (what the watcher looked at).

        The fake appends from uvicorn's thread, without this lock: `list()` of a list is one
        bytecode under the GIL, which is enough for a test that only looks for a call it made."""
        return list(self.fake_github.calls) if self.fake_github is not None else []

    def push(self, sha: str, *, repo: str = GITHUB_REPO, number: int = 7) -> None:
        """What the fake GitHub is asked to do: a new commit on the pull's head (a test's stand-in
        for a person pushing, which is what makes the watcher look again)."""
        with self.lock:
            if self.fake_github is not None:
                self.fake_github.push(sha, repo=repo, number=number)

    def comment(self, *, repo: str, number: int, text: str, login: str) -> None:
        """Put a comment on a pull as `login` — the review bot's own words, as GitHub has them."""
        with self.lock:
            if self.fake_github is not None:
                self.fake_github.comment_as(text, login=login, repo=repo, number=number)

    def review(self, said: OnALine) -> None:
        """Open a review thread, in a repository that wants them closed."""
        with self.lock:
            if self.fake_github is not None:
                self.fake_github.threads_hold = True
                self.fake_github.review_comment(
                    said.text,
                    repo=said.repo,
                    number=said.number,
                    path=said.path,
                    line=said.line,
                    login=said.login,
                )

    def pulls(self, repo: str) -> list[dict[str, object]]:
        """A repository's pulls: its number, its head's branch and commit, and its state."""
        with self.lock:
            found = list(self.fake_github.pulls.get(repo, [])) if self.fake_github else []
        return [
            {"number": one.number, "head": one.head.sha, "branch": one.head.ref, "state": one.state}
            for one in found
        ]

    def unconfirm_sessions(self) -> None:
        """Clear every session's `confirmed_at`, as the clock would after ten minutes (32.27)."""
        if self.hub_root is None:
            raise ValueError("this control has no hub")
        connection = sqlite3.connect(self.hub_root / "hub.db")
        try:
            rows = connection.execute("select id, data from record_person_session").fetchall()
            for row_id, data in rows:
                record = json.loads(data)
                record["confirmed_at"] = None
                connection.execute(
                    "update record_person_session set data = ? where id = ?",
                    (json.dumps(record), row_id),
                )
            connection.commit()
        finally:
            connection.close()

    def restart_udl(self) -> None:
        """Start udl again (a test's stand-in for a person restarting the service)."""
        if self.restart is None:
            raise ValueError("this control has no udl to start")
        self.restart()

    def next_ai(self) -> str:
        """The next answer the fake AI gives (a default one when nothing is scripted)."""
        with self.lock:
            return self.ai.pop(0) if self.ai else "I am a fake AI."


def handler_for(control: Control) -> type[BaseHTTPRequestHandler]:
    """A handler class that answers to `control`: a class of its own, so no instance state is
    kept on the class the server was built with."""

    class Handler(BaseHTTPRequestHandler):
        """POST /mail, /slack, /ai and /turns: each adds what a fake should answer with next."""

        def do_GET(self) -> None:
            asked = urllib.parse.urlsplit(self.path)
            path = asked.path.rstrip("/")
            if path == "/github-pulls":
                # (29.10: the pulls a story's agent opened, and the head each has now.)
                repo = urllib.parse.parse_qs(asked.query).get("repo", [""])[0]
                body = json.dumps({"pulls": control.pulls(repo)}).encode()
            elif path == "/repo/head":
                # (29.10: a branch's commit in the story's origin — "" until it is pushed.)
                branch = urllib.parse.parse_qs(asked.query).get("branch", [""])[0]
                body = json.dumps({"sha": head_of(control, branch)}).encode()
            elif path == "/repo":
                # (29.10: where the story's checkout and its origin are.)
                made = control.repo or (Path(), Path())
                body = json.dumps({"checkout": str(made[0]), "origin": str(made[1])}).encode()
            elif path == "/github-calls":
                # (A test's look at the fake GitHub: what it has been asked, to tell a watcher that
                # never looked from one that did.)
                body = json.dumps({"calls": control.calls()}).encode()
            else:
                self.fail(404, "no such control")
                return
            self.send_response(200)
            self.send_header("Content-Type", JSON)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            try:
                body: object = json.loads(self.rfile.read(length) or b"null")
            except json.JSONDecodeError:
                self.fail(400, "the body is not JSON")
                return
            path = self.path.rstrip("/")
            try:
                if path == "/mail":
                    control.deliver(dict(_MAIL.validate_python(body)))
                elif path == "/slack":
                    control.post(dict(_MAIL.validate_python(body)))
                elif path == "/ai":
                    control.script(*_AI.validate_python(body))
                elif path == "/turns":
                    control.script_turns(list(_TURNS.validate_python(body)))
                elif path == "/project":
                    if control.hub_root is None:
                        raise ValueError("this control has no hub")
                    asked = ProjectAsked.model_validate(body if body is not None else {})
                    made = create_project(
                        control.hub_root,
                        workspace=asked.workspace,
                        name=asked.name,
                        title=asked.title,
                        user=asked.user,
                        role=asked.role,
                    )
                    self.answer(200, made)
                    return
                elif path == "/restart":
                    control.restart_udl()
                elif path == "/unconfirm":
                    control.unconfirm_sessions()
                elif path == "/github":
                    pushed = Push.model_validate(body)
                    control.push(pushed.sha, repo=pushed.repo, number=pushed.number)
                elif path == "/github/comment":
                    said = Said.model_validate(body)
                    control.comment(
                        repo=said.repo, number=said.number, text=said.text, login=said.login
                    )
                elif path == "/github/thread":
                    control.review(OnALine.model_validate(body))
                elif path == "/github/install":
                    if control.fake_github is None:
                        raise ValueError("this control has no fake GitHub")
                    asked_install: JsonObject = (
                        TypeAdapter(JsonObject).validate_python(body)
                        if isinstance(body, dict)
                        else {}
                    )
                    if not control.fake_github.apps:
                        raise ValueError("no app was created from a manifest yet")
                    app_id = max(control.fake_github.apps)
                    account_name = str(asked_install.get("account") or "acme")
                    repos = asked_install.get("repos")
                    control.fake_github.install_app(
                        app_id,
                        42,
                        account_name,
                        [str(one) for one in repos]
                        if isinstance(repos, list)
                        else ["acme/widgets"],
                    )
                    self.answer(200, {"app_id": app_id, "installation_id": 42})
                    return
                elif path == "/github/manifest":
                    if control.fake_github is None:
                        raise ValueError("this control has no fake GitHub")
                    if not isinstance(body, dict):
                        raise ValueError("the body must hold a manifest object")
                    raw_manifest = TypeAdapter(JsonObject).validate_python(body).get("manifest")
                    if not isinstance(raw_manifest, dict):
                        raise ValueError("the body must hold a manifest object")
                    asked_manifest = TypeAdapter(JsonObject).validate_python(raw_manifest)
                    code = f"code-{time.time_ns()}"
                    control.fake_github.manifest(code, asked_manifest)
                    self.answer(200, {"code": code})
                    return
                else:
                    self.fail(404, "no such control")
                    return
            except ValidationError as e:
                self.fail(400, "; ".join(error["msg"] for error in e.errors()))
                return
            except TimeoutError as e:
                # (udl did not come back: the test hears it, rather than a reset connection.)
                self.fail(503, str(e))
                return
            except RuntimeError as e:
                # (A restart that udl did not survive, or one asked for while stopping: said, not
                # a dropped connection.)
                self.fail(503, str(e))
                return
            except ValueError as e:
                self.fail(400, str(e))
                return
            self.send_response(204)
            self.end_headers()

        def fail(self, status: int, message: str) -> None:
            """Answer a call that was not understood with `status` and `message` as JSON."""
            self.answer(status, {"error": message})

        def answer(self, status: int, payload: object) -> None:
            """Answer a call with `status` and `payload` as JSON."""
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", JSON)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - the base's name
            pass  # (the server is quiet)

    return Handler


@contextmanager
def github() -> Generator[tuple[FakeGitHub, int]]:
    """The fake GitHub, answering on a free port while the block runs (uvicorn, in a thread).

    It is a real HTTP server, because udl runs as its own process and reaches it as it would
    github.com: the account's `api_url` option points here."""
    import uvicorn

    fake = FakeGitHub()
    # (Port 0: the OS picks, as it does for the harness's own port, and a test that monkeypatches
    # `free_port` cannot make this one collide.)
    server = uvicorn.Server(uvicorn.Config(fake.app(), host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + READY_TIMEOUT
    while not server.started:
        if thread.is_alive() is False or time.monotonic() > deadline:
            raise RuntimeError("the fake GitHub did not start")
        time.sleep(0.05)
    port = int(server.servers[0].sockets[0].getsockname()[1])
    try:
        yield fake, port
    finally:
        server.should_exit = True
        thread.join(timeout=JOIN_TIMEOUT)


def head_of(control: Control, branch: str) -> str:
    """The commit at `branch` in the story's origin, or "" when it has no such branch."""
    if control.repo is None or branch == "":
        return ""
    origin = control.repo[1]
    try:
        return git("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", cwd=origin)
    except AssertionError:
        return ""  # (git answers 1 for a branch it does not have)


@contextmanager
def repo(root: Path) -> Generator[tuple[Path, Path]]:
    """The story's repository, while the block runs (29.10): a bare origin and a checkout of it,
    with a `main` that has one commit and a gate that passes, so an agent's worktree, gate and
    push are real git in a temp folder (never the user's).

    Every call goes through `support.git.git`, which strips the variables a git hook exports —
    with them, `git init --bare` re-initialises the repository the hook runs in."""
    bare = root / "origin.git"
    bare.mkdir()
    git("init", "--bare", "-b", "main", cwd=bare)
    checkout = root / "checkout"
    checkout.mkdir()
    git("init", "-b", "main", cwd=checkout)
    git("config", "user.name", "udl", cwd=checkout)
    git("config", "user.email", "udl@example.com", cwd=checkout)
    git("config", "commit.gpgsign", "false", cwd=checkout)
    (checkout / "Makefile").write_text("check:\n\t@true\n")
    (checkout / "README.md").write_text("a small repo\n")
    git("add", "-A", cwd=checkout)
    git("commit", "-m", "the first commit", cwd=checkout)
    git("remote", "add", "origin", str(bare), cwd=checkout)
    git("push", "-u", "origin", "main", cwd=checkout)
    yield checkout, bare


def _run_within(what: str, action: Callable[[], object], within: float) -> bool:
    """Run `action` in a daemon thread and wait at most `within` seconds for it. True when it
    ended; otherwise says so and goes on, so a stuck server cannot keep the harness from
    ending."""
    done = threading.Event()

    def run() -> None:
        try:
            action()
        finally:
            done.set()

    threading.Thread(target=run, daemon=True).start()
    if done.wait(within):
        return True
    print(f"e2e: {what} did not end in {within:g}s", file=sys.stderr, flush=True)  # noqa: T201
    return False


@contextmanager
def serving(control: Control, port: int = 0) -> Generator[int]:
    """The control API, answering on `port` (a free one when it is 0) while the block runs."""
    server = ThreadingHTTPServer(("127.0.0.1", port), handler_for(control))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1])
    finally:
        _run_within("the control server", server.shutdown, JOIN_TIMEOUT)
        _run_within("the control server's socket", server.server_close, JOIN_TIMEOUT)
        thread.join(timeout=JOIN_TIMEOUT)


# ---------------------------------------------------------------------------------------------
# udl serve
# ---------------------------------------------------------------------------------------------


def stop(process: subprocess.Popen[bytes], *, within: float = STOP_TIMEOUT) -> None:
    """Ask a server to stop (SIGTERM, as Playwright's webServer does), and wait for it."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=within)
    except subprocess.TimeoutExpired:  # pragma: no cover - a server that ignores SIGTERM
        process.kill()
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=KILL_TIMEOUT)


def _listening_inodes(port: int) -> set[str] | None:
    """The socket inodes listening on `port`, from /proc; None when /proc is not readable."""
    found: set[str] = set()
    readable = False
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            lines = Path(name).read_text().splitlines()[1:]
        except OSError:
            continue
        readable = True
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[3] != "0A":
                continue
            _, _, port_hex = parts[1].rpartition(":")
            try:
                if int(port_hex, 16) != port:
                    continue
            except ValueError:
                continue
            found.add(parts[9])
    return found if readable else None


def _process_tree(pid: int) -> set[int]:
    """`pid` and its descendants, from /proc."""
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_text()
            rest = stat.rsplit(")", 1)[1].split()
            ppid = int(rest[1])
        except OSError, IndexError, ValueError:
            continue
        children.setdefault(ppid, []).append(int(entry.name))
    found = {pid}
    stack = [pid]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def _owns_port(url: str, process: subprocess.Popen[bytes]) -> bool:
    """Whether `process` (or a worker it started) owns the listening socket `url` names.
    On systems without /proc, falls back to the process being alive."""
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    inodes = _listening_inodes(port)
    if inodes is None:
        return True
    if not inodes:
        return False
    for pid in _process_tree(process.pid):
        fd_dir = Path(f"/proc/{pid}/fd")
        try:
            for fd in fd_dir.iterdir():
                try:
                    target = str(fd.readlink())
                except OSError:
                    continue
                if target.startswith("socket:[") and target[8:-1] in inodes:
                    return True
        except OSError:
            continue
    return False


def answering(url: str, process: subprocess.Popen[bytes]) -> bool:
    """Whether udl answers `url` yet (and has not died trying), from our own process."""
    if process.poll() is not None:
        raise RuntimeError(f"udl serve stopped with {process.returncode}")
    try:
        with urllib.request.urlopen(url, timeout=1):  # noqa: S310 - a URL we just made
            return _owns_port(url, process)
    except urllib.error.URLError, OSError:
        return False


def wait_until(
    url: str,
    process: subprocess.Popen[bytes],
    *,
    timeout: float = READY_TIMEOUT,
    stopping: threading.Event | Stopping | None = None,
) -> None:
    """Wait until udl answers `url`, or fail saying it did not in time. When `stopping` is set
    while waiting (the harness was told to stop), stop waiting at once."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if stopping is not None and stopping.is_set():
            return
        if answering(url, process):
            return
        time.sleep(0.2)
    raise TimeoutError(f"udl serve did not answer {url} in {timeout:g}s")


def wait_for_stop(stopping: threading.Event | Stopping, timeout: float) -> bool:
    """Wait until `stopping` is set or `timeout` seconds pass; True when it was set.

    The wait is done in short pieces: a signal handler can set the flag between a check and a
    wait, and a notification is lost. A bounded wait re-checks the flag soon after, so a
    SIGTERM is never slept through."""
    deadline = time.monotonic() + timeout
    while not stopping.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        stopping.wait(min(remaining, 0.1))
    return True


def environment(config: Path, home: Path) -> dict[str, str]:
    """The environment `udl serve` runs in: the config, the XDG dirs under `home` (so every
    other default of udl's — the browser profile, fetched pages, scripts — is the temp dir's
    too), its own checkout on the path, and nothing of the caller's `UDL_*` (which would
    override the config)."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("UDL_")}
    env.update(
        {
            "UDL_CONFIG": str(config),
            "PYTHONPATH": str(ROOT),
            "PYTHONDONTWRITEBYTECODE": "1",
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_STATE_HOME": str(home / ".local/state"),
            "XDG_CACHE_HOME": str(home / ".cache"),
        }
    )
    return env


def port_for(argv: list[str] | None, flag: str, default: int | None) -> int | None:
    """The port the command line asks for (`--port N`, `--controls N`), else `default` (`None`
    when the caller has none, and `main()` then picks a free one)."""
    given = list(argv or ())
    for index, arg in enumerate(given):
        if arg == flag and index + 1 < len(given):
            return int(given[index + 1])
        if arg.startswith(f"{flag}="):
            return int(arg.split("=", 1)[1])
    return default


def port_from(argv: list[str] | None, default: int | None) -> int | None:
    """The port the command line asks for (`--port N`), else `default`."""
    return port_for(argv, "--port", default)


def port_taken(port: int) -> bool:
    """Whether something is already listening on `port`."""
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main(
    *,
    port: int | None = None,
    controls: int | None = None,
    self_stop: float = SELF_STOP,
    make_site: Callable[[], AbstractContextManager[object]] | None = None,
    argv: list[str] | None = None,
    hub: bool = False,
) -> int:
    requested = port_from(argv, port)
    controls = port_for(argv, "--controls", controls)
    hub = hub or "--hub" in (argv or [])
    if (wrong := half_built()) is not None:
        print(f"e2e: {wrong}", file=sys.stderr, flush=True)  # noqa: T201
        return 1
    stopping = Stopping()

    def by_signal(signum: int, frame: FrameType | None) -> None:
        # (A plain flag: an Event's lock could be held by this thread when the signal arrives.)
        stopping.set()

    # (Installed before `serving()` starts its thread, so a SIGTERM that arrives while the
    # servers are still being started is not lost.)
    signal.signal(signal.SIGTERM, by_signal)
    signal.signal(signal.SIGINT, by_signal)

    # (A server that is killed leaves its home behind: reap the runs that are gone as this
    # one starts, so /tmp's inodes do not fill up (30 Nov: 771 of them did).)
    reap(Path(tempfile.gettempdir()))

    with (
        tempfile.TemporaryDirectory(prefix="udl-e2e-") as work,
        github() as (gh, gh_port),
        (make_site or FixtureSite.serve)(),
    ):
        home = Path(work)
        record(home)
        control = Control(home)
        control.hub_root = home if hub else None
        with serving(control, controls or 0) as controls_port, repo(home) as made:
            gh_url = f"http://127.0.0.1:{gh_port}"
            # (A test's push: what the fake's watcher sees as a new head, so a link is refreshed.)
            control.fake_github = gh
            # (29.10's story: the checkout an agent works in, and the origin it pushes to.)
            control.repo = made
            # (Where the tests read the fake's address and token: the browser's environment is
            # not this process's, and a token never goes in a command line.)
            written = Path(
                os.environ.get("UDL_E2E_GITHUB")
                or str(ROOT / "web" / "playwright" / ".e2e-github.json")
            )
            written.parent.mkdir(parents=True, exist_ok=True)
            written.write_text(
                json.dumps(
                    {
                        "url": gh_url,
                        "token": GITHUB_TOKEN,
                        "repo": GITHUB_REPO,
                        "controls": f"http://127.0.0.1:{controls_port}",
                    }
                )
            )
            # (The config and URL are filled in by the first start below; the `launch()` and
            # `again()` closures read them, so they are bound here first.)
            config = home / "config.toml"
            url = ""
            # (Every process this harness starts, so the one that is running when the harness
            # stops is stopped — including a restart's, which the control server asks for from
            # its own thread.)
            running: list[subprocess.Popen[bytes]] = []
            restarting = threading.Lock()
            done = threading.Event()
            """Set while the harness is stopping: a restart that was waiting for the lock when
            the harness stopped refuses, rather than starting a udl nothing will stop."""
            # (A test that has to see why udl did what it did asks for its log by naming a file.)
            named = os.environ.get("UDL_E2E_LOG")
            with ExitStack() as opened:
                logged = (
                    opened.enter_context(Path(named).open("ab")) if named else subprocess.DEVNULL
                )

                def launch() -> None:
                    """Start udl, and wait for it to answer."""
                    started = subprocess.Popen(  # noqa: S603 - (a test's own argv)
                        # (--verbose when a test asked for the log: udl's own lines are why it did.)
                        [sys.executable, "-m", "udl", "--verbose", "serve"]
                        if named
                        else [sys.executable, "-m", "udl", "serve"],
                        cwd=ROOT,
                        env=environment(config, home),
                        stdout=logged,
                        stderr=subprocess.STDOUT,
                    )
                    running.append(started)
                    wait_until(url, started, stopping=stopping)

                def again() -> None:
                    """Stop udl and start it again (29.10: the dispatcher reads its agents at
                    start). The harness's own stop waits for this lock, so a stop mid-restart
                    stops the process the restart started, not the one before it."""
                    with restarting:
                        if done.is_set():
                            raise RuntimeError("the harness is stopping: no restart")
                        stop(running[-1])
                        launch()

                control.restart = again
                tries = MAX_PORT_TRIES if requested is None else 1

                def give_up(candidate: int, attempt: int) -> int | None:
                    """Print why this port could not be used, or None to try the next one."""
                    if requested is not None:
                        print(  # noqa: T201
                            f"e2e: {candidate} is taken",
                            file=sys.stderr,
                            flush=True,
                        )
                        return 1
                    if attempt == tries - 1:
                        print(  # noqa: T201
                            f"e2e: no free port after {tries} tries",
                            file=sys.stderr,
                            flush=True,
                        )
                        return 1
                    return None

                try:
                    for attempt in range(tries):
                        candidate = requested if requested is not None else free_port()
                        if port_taken(candidate):
                            failed = give_up(candidate, attempt)
                            if failed is not None:
                                return failed
                            continue
                        config = write_config(home, candidate, hub=hub)
                        if hub:
                            # (A hub's serve refuses a database `udl hub init` has not made; the
                            # harness makes it in its own home, as a person would before serving.)
                            subprocess.run(
                                [sys.executable, "-m", "udl", "hub", "init"],
                                cwd=ROOT,
                                env=environment(config, home),
                                check=True,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        # (udl answers /docs whether or not the UI is built, so it is what says
                        # it is up; the shell's own /ui/ comes with 18.3, and until then a test
                        # asks for it and gets a 404.)
                        url = f"http://127.0.0.1:{candidate}/docs"
                        try:
                            launch()
                        except TimeoutError as e:
                            print(f"e2e: {e}", file=sys.stderr, flush=True)  # noqa: T201
                            return 1
                        except RuntimeError:
                            # (udl could not bind it: somebody took the port between the check
                            # and the start. A port asked for is still an error; a picked one
                            # is tried again.)
                            if not port_taken(candidate):
                                raise
                            stop(running[-1])
                            failed = give_up(candidate, attempt)
                            if failed is not None:
                                return failed
                            continue
                        if stopping.is_set():
                            break
                        # (Said once it is up, on the port it settled on: the port is only
                        # settled after `launch()`, so the lines are printed here, and a test
                        # reads the first one to find the URL. A first start that times out
                        # prints none of them; its URL is in the TimeoutError's message.)
                        print(  # noqa: T201
                            f"e2e: udl serve on {url}", file=sys.stdout, flush=True
                        )
                        print(f"e2e: github on {gh_url}", flush=True)  # noqa: T201
                        print(f"e2e: controls on :{controls_port}", flush=True)  # noqa: T201
                        break
                    # (It ends when Playwright's webServer kills it after a few minutes, or on
                    # its own after `self_stop` — and a udl that never answered is the failure
                    # this try is for; what it started is stopped below either way.)
                    if not wait_for_stop(stopping, self_stop):
                        print(  # noqa: T201 - (the log says why the tests got no answer)
                            f"e2e: stopped itself after {self_stop:g}s",
                            file=sys.stderr,
                            flush=True,
                        )
                finally:
                    done.set()
                    if restarting.acquire(timeout=STOP_TIMEOUT + KILL_TIMEOUT + JOIN_TIMEOUT):
                        try:
                            for one in running:
                                stop(one, within=HARNESS_STOP_TIMEOUT)
                        finally:
                            restarting.release()
                    else:
                        print(  # noqa: T201
                            "e2e: a restart held the lock too long; stopping what is running",
                            file=sys.stderr,
                            flush=True,
                        )
                        for one in list(running):
                            stop(one, within=HARNESS_STOP_TIMEOUT)
    return 0


if __name__ == "__main__":
    sys.exit(main(argv=sys.argv[1:]))

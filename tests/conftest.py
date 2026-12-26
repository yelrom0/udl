"""
---------------
- conftest.py -
---------------

Fixtures shared by every test
"""

# System Imports
import asyncio
import contextlib
import functools
import gc
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import traceback
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

# Package Imports
import keyring
import psycopg
import pymongo
import pytest
from _pytest.capture import CaptureManager
from hypothesis import HealthCheck, settings
from keyring.backends import fail
from psycopg import sql
from pymongo.errors import PyMongoError
from sqlalchemy.engine import make_url

# Local Imports
from support import shards
from support.antibot import AntiBotSite
from support.fixture_site import FixtureSite
from support.servers import MONGODB, POSTGRES, RUN, Run, serve
from udl.hosts.shell import REPO_VARIABLES

TESTS_DIR = Path(__file__).parent

# A git hook exports GIT_DIR, GIT_INDEX_FILE and the rest for the repo it runs in, and `make check`
# runs under the pre-commit hook. A test that runs git with the environment it inherits would act on
# that repo: on 23 Nov one ran `git init --bare` and `git add` with the plain `subprocess`, turned
# the repo bare and wiped a worktree's index. So none of them reaches a test, however it runs git.
for _name in REPO_VARIABLES:
    os.environ.pop(_name, None)

# Hypothesis times each draw and each example by the clock, and the build agents' machine runs
# three suites at once and swaps: on 29 Nov a property test failed a docs-only commit's gate because
# one draw took 1.1 s. How fast a test runs is not what any of them checks, so none is timed (four
# of them had asked for it one by one, and now ask only for their number of examples).
settings.register_profile("udl", deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.load_profile("udl")

# Tests in these directories get these markers; `network` is deselected by default.
_LAYER_MARKERS = {"integration": "integration", "smoke": "network"}

# Playwright looks for its browsers under XDG_CACHE_HOME, which the tests point elsewhere,
# so pin the real location before isolating.
_PLAYWRIGHT_BROWSERS_PATH = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(
    Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright"
)


NEEDS_A_SLOT = (
    "A whole suite runs here only in one of the full-suite slots (rule 9 of "
    "planning/agent-queues/_rules.md: at most three at once). Commit with "
    "`~/.local/share/udl-agents/wait-slot git commit …` and push with "
    "`~/.local/share/udl-agents/wait-slot agent-push`, which run it for you; to check a few "
    "files first, run them without coverage: `uv run pytest <paths> -q --no-cov`."
)


SLOW_TEST_AFTER = 170.0
"""Seconds a test may run before the watchdog writes its name and asyncio tasks to stderr."""
SLOW_TEST_EVERY = 180.0
"""Seconds between those writes while the test is still running."""


def _slow_test_timing() -> tuple[float, float]:
    """The watchdog's limits (the environment overrides them for its own tests)."""

    def number(name: str, default: float) -> float:
        try:
            return float(os.environ.get(name, default))
        except ValueError:
            return default

    return (
        number("PYTEST_SLOW_TEST_AFTER", SLOW_TEST_AFTER),
        number("PYTEST_SLOW_TEST_EVERY", SLOW_TEST_EVERY),
    )


def _running_loops(thread_id: int) -> list[asyncio.AbstractEventLoop]:
    """The event loops running on the test's thread, found without needing that thread."""
    loops: list[asyncio.AbstractEventLoop] = []
    for obj in gc.get_objects():
        # (type(obj), not isinstance: isinstance also asks the object for its __class__, and a
        # worker can hold werkzeug proxies that answer oddly.)
        if (
            issubclass(type(obj), asyncio.AbstractEventLoop)
            and getattr(obj, "_thread_id", None) == thread_id
            and obj.is_running()
        ):
            loops.append(obj)
    return loops


def _slow_test_report(item: pytest.Item, elapsed: float, thread_id: int) -> str:
    """A slow test's node id, its elapsed time, and each asyncio task with its stack."""
    lines = [f"\n=== slow test ({elapsed:.1f}s): {item.nodeid} ===\n"]
    try:
        tasks: list[asyncio.Task[Any]] = []
        for loop in _running_loops(thread_id):
            try:
                tasks.extend(asyncio.all_tasks(loop))
            except RuntimeError:
                continue
        if not tasks:
            lines.append("asyncio tasks: none\n")
            return "".join(lines)
        lines.append(f"asyncio tasks: {len(tasks)}\n")
        for task in tasks:
            name, stack = task.get_name(), task.get_stack()
            lines.append(f"  task {name}:\n")
            if not stack:
                lines.append("    (no frames)\n")
            for frame in stack:
                lines.extend(traceback.format_stack(frame))
    except Exception as error:  # noqa: BLE001 - (the watchdog must never fail a test)
        lines.append(f"asyncio tasks could not be collected: {type(error).__name__}: {error}\n")
    return "".join(lines)


def _write_real_stderr(config: pytest.Config, text: str) -> None:
    """Write to the process's stderr, not the pytest capture xdist workers see the other way."""
    capman = config.pluginmanager.getplugin("capturemanager")
    if isinstance(capman, CaptureManager):
        with capman.global_and_fixture_disabled():
            sys.stderr.write(text)
            sys.stderr.flush()
    else:
        sys.stderr.write(text)
        sys.stderr.flush()


def _watch_slow_test(
    item: pytest.Item,
    stop: threading.Event,
    started: float,
    after: float,
    every: float,
    thread_id: int,
) -> None:
    """Name a test that runs past `after`, then every `every` seconds until it ends."""
    delay = after
    while not stop.wait(delay):
        elapsed = time.monotonic() - started
        with contextlib.suppress(Exception):
            _write_real_stderr(item.config, _slow_test_report(item, elapsed, thread_id))
        delay = max(0.001, every)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None) -> Iterator[None]:
    """Start one watchdog thread per test and stop it as the test ends (23.17)."""
    del nextitem
    after, every = _slow_test_timing()
    started = time.monotonic()
    thread_id = threading.get_ident()
    stop = threading.Event()
    thread = threading.Thread(
        target=_watch_slow_test,
        args=(item, stop, started, after, every, thread_id),
        name=f"udl-slow-test-watch:{item.nodeid}",
        daemon=True,
    )
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1.0)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--shard",
        action="store",
        default=None,
        help="run only one part of the test files, N/M (for example --shard 2/4)",
    )


def pytest_configure(config: pytest.Config) -> None:
    """Begin the run (or join it, in a pytest-xdist worker), and refuse a whole suite run outside a
    slot where the machine asks for one.

    The run is begun here, before xdist starts its workers, so they inherit it and share its
    database servers (tests/support/servers.py).

    The build agents' service sets UDL_REQUIRE_SLOT on jeff-wiggle, and `wait-slot` sets
    WAIT_SLOT_HELD for what it runs. A run with coverage is a whole suite (`make check`, and so a
    commit's hook and `agent-push`): one started by hand beside the others' made a fourth on 28 Nov,
    so it stops here, before any test. CI, and a person's own runs, never set UDL_REQUIRE_SLOT.
    It asks for a slot only when that is `1`; WAIT_SLOT_HELD names the slot held (`slot0`…), so any
    value of it counts.
    """
    config.stash[RUN] = Run.joined() if hasattr(config, "workerinput") else Run.begin()
    shard = config.getoption("shard", default=None)
    if shard is not None:
        try:
            shards.parse_shard(str(shard))
        except ValueError as error:
            raise pytest.UsageError(str(error)) from error
    if os.environ.get("UDL_REQUIRE_SLOT") != "1" or os.environ.get("WAIT_SLOT_HELD"):
        return
    if config.getoption("cov_source", default=None) and not config.getoption(
        "no_cov", default=False
    ):
        pytest.exit(NEEDS_A_SLOT, returncode=pytest.ExitCode.USAGE_ERROR)


def pytest_unconfigure(config: pytest.Config) -> None:
    """End the run this process owns: stop the servers its workers shared."""
    if (run := config.stash.get(RUN, None)) is not None and run.owner == os.getpid():
        run.end()


_FAILED: set[str] = set()


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    """Remember whether a test failed, for the fixture that removes its own folder on a pass."""
    if report.failed:
        _FAILED.add(report.nodeid)


@pytest.fixture(autouse=True)
def isolated_user_dirs(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[Path]:
    """Point `$HOME` and the XDG user dirs (and so platformdirs) at a temporary home, and clear
    UDL_* env vars.

    Tests can never read or write the real user's config, data or downloads, and a path a host
    shell builds from `$HOME` (`$HOME/.config/opencode/…`) is the temporary home's too. A smoke
    test (`network`) keeps the real `$HOME`: the harnesses it runs read their sign-ins there.
    And `tempfile`'s folder, and `TMPDIR` for the processes a test starts, are inside the test's
    own folder, so a passed test leaves neither behind and a failure's stay with its own folder
    (63.9).
    """
    own = tmp_path_factory.mktemp("isolated")
    home = own / "home"
    home.mkdir()
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", _PLAYWRIGHT_BROWSERS_PATH)
    # (A test's temporary folders, and its child processes' through `TMPDIR`, are in the test's
    # own folder: removed when a passed test ends, kept with a failed test's folder. On 30 Nov
    # test_hosts.py's folder strategy had left 146,049 `mkdtemp` folders in the shared /tmp.)
    temp = own / "tmp"
    temp.mkdir()
    monkeypatch.setenv("TMPDIR", str(temp))
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    # (The marker itself, not any keyword called `network`: a node name or a parametrize id is a
    # keyword too, and must not keep the real home. A marker written on a test is a `Mark` there;
    # one `add_marker` adds, as tests/smoke's is added below, is the `MarkDecorator` it was given.)
    if not isinstance(request.keywords.get("network"), (pytest.Mark, pytest.MarkDecorator)):
        monkeypatch.setenv("HOME", str(home))
    for var, sub in {
        "XDG_CONFIG_HOME": ".config",
        "XDG_DATA_HOME": ".local/share",
        "XDG_STATE_HOME": ".local/state",
        "XDG_CACHE_HOME": ".cache",
    }.items():
        monkeypatch.setenv(var, str(home / sub))
    config_home = home / ".config"
    config_home.mkdir(parents=True)
    (config_home / "user-dirs.dirs").write_text(f'XDG_DOWNLOAD_DIR="{home / "Downloads"}"\n')
    for name in os.environ:
        if name.startswith("UDL_"):
            monkeypatch.delenv(name)
    yield home
    node = getattr(request, "node", None)
    nodeid = getattr(node, "nodeid", "")
    if nodeid not in _FAILED:
        shutil.rmtree(own, ignore_errors=True)


@pytest.fixture(autouse=True)
def _no_shared_browser_lanes() -> Iterator[None]:
    """Every test closes the browser lanes it opened (the process-wide table is empty again)."""
    from udl.fetch import kit

    yield
    assert not kit._SHARED_LANES, "a test left a shared browser lane behind"  # pyright: ignore[reportPrivateUsage]


@pytest.fixture(autouse=True)
def no_keyring() -> None:
    """Give udl a keyring that has nothing in it and keeps nothing: tests never read or write the
    user's real one (those of the keyring store set one of their own, support.secrets)."""
    keyring.set_keyring(fail.Keyring())


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Put the logging setup back: `udl` (and the servers) configure logging as they start."""
    root, udl = logging.getLogger(), logging.getLogger("udl")
    handlers, levels = list(root.handlers), (root.level, udl.level)
    yield
    for handler in list(root.handlers):
        if handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(levels[0])
    udl.setLevel(levels[1])


@pytest.fixture(autouse=True, scope="module")
def _collected() -> Iterator[None]:
    """Collect the garbage as each module ends, so a leak fails in the module that made it.

    An unclosed socket or pipe left in a reference cycle warns only when it is collected, and on a
    busy worker that was often inside a later, unrelated test, where nothing said whose it was
    (Q-22, 27 Nov 2026). Collected here, it fails the module's last test at teardown instead.
    """
    yield
    gc.collect()


@functools.cache
def _shard_plan(shard: str) -> tuple[frozenset[str], frozenset[str]]:
    """The files of `shard`, and every test file, dealt once per run."""
    root = TESTS_DIR.parent
    files = sorted(str(path.relative_to(root)) for path in TESTS_DIR.rglob("test_*.py"))
    part, total = shards.parse_shard(shard)
    chosen = shards.for_part(files, shards.load_weights(), part, total)
    return frozenset(chosen), frozenset(files)


def _shard_files(config: pytest.Config) -> tuple[frozenset[str], frozenset[str], Path]:
    """The shard's chosen files, every test file, and the repository root."""
    shard = config.getoption("shard", default=None)
    chosen, known = _shard_plan(str(shard))
    return chosen, known, TESTS_DIR.parent


def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Do not import a test file that another part has."""
    shard = config.getoption("shard", default=None)
    if shard is None:
        return None
    if collection_path.suffix != ".py" or not collection_path.name.startswith("test_"):
        return None
    chosen, known, root = _shard_files(config)
    try:
        relative = str(collection_path.resolve().relative_to(root.resolve()))
    except ValueError:
        # (Not ours: let collection report it, as any file outside the repository.)
        return None
    if relative not in known:
        # (Left for collection: modifyitems names it as a file no part deals.)
        return None
    return True if relative not in chosen else None


@pytest.hookimpl(tryfirst=True)  # before -m deselects anything
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark tests by layer: tests/integration -> integration, tests/smoke -> network."""
    for item in items:
        try:
            layer = item.path.relative_to(TESTS_DIR).parts[0]
        except ValueError:
            continue
        if marker := _LAYER_MARKERS.get(layer):
            item.add_marker(marker)
    shard = config.getoption("shard", default=None)
    if shard is None:
        return
    chosen, known, root = _shard_files(config)
    keep: list[pytest.Item] = []
    dropped: list[pytest.Item] = []
    for item in items:
        try:
            relative = str(item.path.relative_to(root))
        except ValueError:
            raise pytest.UsageError(
                f"{item.path} is not inside the repository and no shard part deals it"
            ) from None
        if relative not in known:
            raise pytest.UsageError(f"{relative} is not a test file the shard deals (test_*.py)")
        if relative in chosen:
            keep.append(item)
        else:
            dropped.append(item)
    if dropped:
        config.hook.pytest_deselected(items=dropped)
        items[:] = keep


@pytest.fixture(scope="session")
def fixture_site() -> Iterator[FixtureSite]:
    """The local fixture site (tests/support/fixture_site.py), served for the whole run."""
    with FixtureSite.serve() as site:
        yield site


@pytest.fixture(scope="session")
def _antibot_server() -> Iterator[AntiBotSite]:
    with AntiBotSite.serve() as site:
        yield site


@pytest.fixture
def antibot(_antibot_server: AntiBotSite) -> AntiBotSite:
    """The anti-bot fixture site (tests/support/antibot.py), served for the whole run, as new
    for each test."""
    _antibot_server.reset()
    return _antibot_server


# ---------------------------------------------------------------------------------------------
# Database servers (tests/support/servers.py): started the first time a test of the run needs one,
# and shared by its workers
# ---------------------------------------------------------------------------------------------


def _mongo(url: str, **options: Any) -> pymongo.MongoClient[dict[str, Any]]:
    return pymongo.MongoClient(url, **options)


def _postgres_answers(url: str) -> bool:
    try:
        psycopg.connect(url, connect_timeout=2).close()
    except psycopg.OperationalError:
        return False
    return True


def _mongodb_answers(url: str) -> bool:
    with _mongo(url, serverSelectionTimeoutMS=1000) as client:
        try:
            client.admin.command("ping")
        except PyMongoError:
            return False
    return True


@pytest.fixture(scope="session")
def postgres_server(pytestconfig: pytest.Config) -> str:
    """A PostgreSQL server's URL (UDL_TEST_POSTGRES_URL's, else the run's Docker container's)."""
    return serve(POSTGRES, "UDL_TEST_POSTGRES_URL", _postgres_answers, pytestconfig.stash[RUN])


@pytest.fixture
def postgres_url(postgres_server: str) -> Iterator[str]:
    """The URL of a new, empty PostgreSQL database, dropped after the test."""
    name = f"udl_test_{uuid4().hex}"
    with psycopg.connect(postgres_server, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        yield make_url(postgres_server).set(database=name).render_as_string(hide_password=False)
        admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


@pytest.fixture(scope="session")
def mongodb_server(pytestconfig: pytest.Config) -> str:
    """A MongoDB server's URL (UDL_TEST_MONGODB_URL's, else the run's Docker container's)."""
    return serve(MONGODB, "UDL_TEST_MONGODB_URL", _mongodb_answers, pytestconfig.stash[RUN])


@pytest.fixture
def mongodb_url(mongodb_server: str) -> Iterator[str]:
    """The URL of a new, empty MongoDB database, dropped after the test."""
    name = f"udl_test_{uuid4().hex}"
    yield urlunsplit(urlsplit(mongodb_server)._replace(path=f"/{name}"))
    with _mongo(mongodb_server) as client:
        client.drop_database(name)


@dataclass
class _MongoKept:
    """One MongoDB database a worker uses for its tests, and the shape it last had."""

    url: str
    name: str
    shape: dict[str, frozenset[str]] | None = None


@pytest.fixture(scope="session")
def _mongodb_kept(mongodb_server: str) -> Iterator[_MongoKept]:
    """The worker's MongoDB database, dropped when the worker ends."""
    name = f"udl_test_{uuid4().hex}"
    url = urlunsplit(urlsplit(mongodb_server)._replace(path=f"/{name}"))
    yield _MongoKept(url=url, name=name)
    with _mongo(mongodb_server) as client:
        client.drop_database(name)


def _mongo_shape(
    client: pymongo.MongoClient[dict[str, object]], name: str
) -> dict[str, frozenset[str]]:
    """The collections in the database `name` and their index names."""
    database = client[name]
    return {
        collection: frozenset(database[collection].index_information())
        for collection in database.list_collection_names()
    }


@pytest.fixture
def mongodb_emptied_url(_mongodb_kept: _MongoKept, mongodb_server: str) -> Iterator[str]:
    """The worker's MongoDB database, emptied after each test; a test that changes its shape
    (adds a collection or drops an index) gets a fresh database for the next test."""
    yield _mongodb_kept.url
    with _mongo(mongodb_server) as client:
        database = client[_mongodb_kept.name]
        shape = _mongo_shape(client, _mongodb_kept.name)
        if _mongodb_kept.shape is None:
            _mongodb_kept.shape = shape
        elif shape != _mongodb_kept.shape:
            client.drop_database(_mongodb_kept.name)
            _mongodb_kept.shape = None
            return
        for collection in shape:
            database[collection].delete_many({})

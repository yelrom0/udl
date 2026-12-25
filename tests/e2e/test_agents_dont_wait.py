"""63.6: the agents don't wait — end to end through a real `udl serve`.

The harness is 28.6's (imported from `tests/integration/plugins/apps/orch/test_end_to_end.py`):
the real server, the CLI, the scripted runner over MCP, a `FakeGitHub` over HTTP and a temp git
repository. 63.1's done-when is tried word for word, then the card's other cases: a failed check
fixed before the next task starts, a restart while a gate runs and one waits, `max_open_tasks` 1,
four agents with one gate slot, a held host, and a local gate failing on the second task while
the others go on.
"""

# System Imports
import asyncio
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, TypeGuard

# Package Imports
import httpx
import pytest
import uvicorn

# Local Imports
from integration.plugins.apps.orch.test_end_to_end import (
    API_KEY,
    BOT,
    CLEAN_REVIEW,
    CONFIG,
    PLUGINS,
    READY_TIMEOUT,
    Served,
    a_repo,
    a_turn,
)
from support.git import git
from support.github import TOKEN, FakeGitHub, check_run_body, comment_body, repo_body
from support.ports import free_port
from udl.config import Settings
from udl.core.service import UDLService
from udl.db.records import RecordQuery
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.records import HostIssue
from udl.plugins.integrations.github.models import GhPull, GhRepo
from udl.plugins.registry import PluginRegistry

PLAN_FOUR: Final[str] = """\
# A plan

## Progress tracker

- [ ] **Phase 1: A small feature**
  - [ ] 1.1 Do the thing
  - [ ] 1.2 Do the second thing
  - [ ] 1.3 Do the third thing
  - [ ] 1.4 Do the fourth thing
"""


@pytest.fixture
def github() -> Iterator[tuple[FakeGitHub, str]]:
    """`FakeGitHub` over HTTP (the server is another process)."""
    fake = FakeGitHub()
    fake.repos["yelrom0/udl"] = GhRepo.model_validate(repo_body("yelrom0/udl"))
    port = free_port()
    serving = uvicorn.Server(
        uvicorn.Config(fake.app(), host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=serving.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + READY_TIMEOUT
    while not serving.started:
        if time.monotonic() > deadline:
            raise AssertionError("the fake GitHub did not start")
        time.sleep(0.05)
    yield fake, url
    serving.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def served(tmp_path: Path) -> Iterator[Served]:
    """udl's config, for a person's setup and then the server itself."""
    port = free_port()
    config = tmp_path / "config.toml"
    config.write_text(CONFIG.format(root=tmp_path, plugins=PLUGINS, port=port, key=API_KEY))
    one = Served(root=tmp_path, config=config, url=f"http://127.0.0.1:{port}")
    yield one
    one.stop()


def _plan(tmp_path: Path, text: str) -> Path:
    plan = tmp_path / "plan.md"
    plan.write_text(text)
    return plan


def _is_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _dict(value: object) -> dict[str, object]:
    assert _is_dict(value), value
    return value


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _list(value: object) -> list[object]:
    assert _is_list(value), value
    return value


def _wait_gate(tmp_path: Path, name: str = "go") -> Path:
    """A gate script that waits for a file the test makes (at most 60 s), so no test sleeps."""
    script = tmp_path / "wait-gate.sh"
    marker = tmp_path / name
    script.write_text(
        f"i=0; while [ ! -f '{marker}' ] && [ $i -lt 600 ]; do sleep 0.1; i=$((i+1)); done; "
        f"[ -f '{marker}' ]\n"
    )
    return script


def _release(tmp_path: Path, name: str = "go") -> None:
    """Let the waiting gate scripts go."""
    (tmp_path / name).write_text("go")


def _push_turn(key: str) -> dict[str, object]:
    return a_turn(
        {"shell": ["sh", "-c", f"echo '{key}' > README.md"]},
        {"shell": ["git", "add", "-A"]},
        {"shell": ["git", "commit", "-m", f"feat: {key}"]},
        {"mcp": {"tool": "orch_push", "arguments": {"key": key, "title": f"It {key}"}}},
        when=f"Your task is {key}",
    )


def _http(served: Served, method: str, path: str, body: object) -> object:
    """One request to the running server, with the owner's API key."""
    answer = httpx.request(
        method,
        f"{served.url}{path}",
        json=body,
        headers={"X-API-Key": API_KEY},
        timeout=30,
    )
    assert answer.status_code < 300, f"{method} {path}: {answer.status_code} {answer.text}"
    return answer.json() if answer.content else None


def _setup(
    served: Served,
    checkout: Path,
    plan: Path,
    github_url: str,
    *,
    gate: list[str] | None = None,
    max_open_tasks: int | None = None,
    extra_agents: Sequence[str] = (),
    queue: Sequence[tuple[str, str]] = (),
    script: Sequence[dict[str, object]] = (),
) -> None:
    """A person's setup over HTTP, after the server has started; the agents are enabled last."""
    served.start()
    _http(
        served,
        "POST",
        "/accounts",
        {
            "integration": "github",
            "name": "yelrom0",
            "method": "tokens",
            "access": [],
            "options": {"api_url": github_url, "repos": ["yelrom0/udl"]},
            "tokens": {"token": TOKEN},
        },
    )
    _http(
        served,
        "PUT",
        "/hosts",
        {
            "host": {
                "name": "local",
                "transport": "local",
                "work_dir": str(served.root / "work"),
            },
            "update": {"work_dir": str(served.root / "work")},
        },
    )
    served.call("set_project", {"name": "udl", "title": "udl", "review_bot": BOT})
    served.call(
        "set_repo",
        {
            "project": "udl",
            "name": "udl",
            "github": "yelrom0/udl",
            "account": "github:yelrom0",
            "checkouts": {"local": str(checkout)},
            "gate": gate or ["make", "check"],
        },
    )
    worker: dict[str, object] = {
        "name": "worker",
        "title": "worker",
        "runner": "scripted",
        "host": "local",
        "max_nudges": 50,
        "enabled": False,
    }
    if max_open_tasks is not None:
        worker["max_open_tasks"] = max_open_tasks
    served.call("set_agent", worker)
    for name in extra_agents:
        served.call(
            "set_agent",
            {
                "name": name,
                "title": name,
                "runner": "scripted",
                "host": "local",
                "max_nudges": 50,
                "enabled": False,
            },
        )
    _http(
        served,
        "PUT",
        "/actions/watch-pulls",
        {"plugin": "notify", "options": {"title": "A pull changed"}},
    )
    _http(
        served,
        "PUT",
        "/subscriptions/watch-pulls",
        {"events": ["github.pr.*"], "actions": ["watch-pulls"]},
    )
    served.call("import_plan", {"files": [str(plan)]})
    served.call("assign", {"key": "1.1", "agent": "worker"})
    for key, name in queue:
        served.call("assign", {"key": key, "agent": name})
    if script:
        served.script(script)
    for name in ("worker", *extra_agents):
        served.call("set_agent", {"name": name, "enabled": True})


def _tasks(served: Served) -> dict[str, dict[str, object]]:
    listed = _dict(served.call("list_tasks", {"project": "udl"}))
    return {str(one["key"]): _dict(one) for one in _list(listed["tasks"]) if _is_dict(one)}


def _agent(served: Served, name: str = "worker") -> dict[str, object]:
    return _dict(served.call("get_agent", {"name": name}))


def _gates(served: Served) -> list[dict[str, object]]:
    listed = _dict(served.call("gates", {"project": "udl"}))
    return [_dict(one) for one in _list(listed["items"]) if _is_dict(one)]


def _head(origin: Path, key: str, tasks: dict[str, dict[str, object]]) -> str:
    branch = str(tasks[key].get("branch") or "")
    if not branch:
        return ""
    try:
        return git("rev-parse", f"refs/heads/{branch}", cwd=origin)
    except AssertionError:
        return ""


def _set_host_issue(served: Served, *, closed: bool) -> None:
    """Open (or close) a host issue on `local`, as a health check would (27.13)."""
    settings = Settings.load(served.config)
    registry = PluginRegistry.discover(settings.plugin_dirs)

    async def write() -> None:
        async with UDLService(settings, registry=registry) as service:
            records = AppRecords(service.db)
            found = await records.list(HostIssue, RecordQuery(where={"host": "local"}))
            if found:
                for one in found:
                    await records.save(
                        one.model_copy(update={"closed_at": datetime.now(UTC) if closed else None})
                    )
            else:
                await records.save(
                    HostIssue(
                        host="local",
                        issue="memory",
                        detail="memory low",
                        closed_at=datetime.now(UTC) if closed else None,
                    )
                )

    asyncio.run(write())


def test_an_agent_s_three_tasks_start_together_and_show_what_each_waits_for(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """63.1's done-when: three tasks in progress at once, each showing its wait; the fourth
    queued behind the agent's limit; no agent sits idle while a task could run."""
    _fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = _wait_gate(tmp_path)
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        queue=[(key, "worker") for key in ("1.2", "1.3", "1.4")],
        script=[_push_turn(key) for key in ("1.1", "1.2", "1.3")],
    )

    def three_open() -> bool:
        tasks = _tasks(served)
        if not (
            all(tasks[key]["state"] == "in_progress" for key in ("1.1", "1.2", "1.3"))
            and len(_gates(served)) >= 3
        ):
            return False
        info = _agent(served)
        open_tasks = [_dict(one) for one in _list(info["open"]) if _is_dict(one)]
        return [one["key"] for one in open_tasks] == ["1.1", "1.2", "1.3"] and all(
            one["waits_for"] == "tests" for one in open_tasks
        )

    served.wait_for("three tasks in progress at once, each waiting for its tests", three_open)
    tasks = _tasks(served)
    assert tasks["1.4"]["state"] == "queued"
    info = _agent(served)
    open_tasks = [_dict(one) for one in _list(info["open"]) if _is_dict(one)]
    assert [one["key"] for one in open_tasks] == ["1.1", "1.2", "1.3"]
    assert all(one["waits_for"] == "tests" for one in open_tasks)
    assert info["limit"] == 3
    _release(tmp_path)


def test_a_failed_gate_on_the_first_task_is_fixed_before_the_next_starts(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """The first task's gate fails, the agent is told and fixes it, and only then does the
    queued second task start (max_open_tasks 1)."""
    fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = tmp_path / "flaky-gate.sh"
    script.write_text(
        "if [ -f README.md ] && grep -q 1.1 README.md; then\n"
        "  echo 'check failed on purpose' >&2; exit 1\n"
        "fi\nexit 0\n"
    )
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        max_open_tasks=1,
        queue=[("1.2", "worker")],
        script=[
            a_turn(
                {"shell": ["sh", "-c", "echo 1.1 > README.md"]},
                {"shell": ["git", "add", "-A"]},
                {"shell": ["git", "commit", "-m", "feat: 1.1"]},
                {"mcp": {"tool": "orch_push", "arguments": {"key": "1.1", "title": "It 1.1"}}},
                when="Your task is 1.1",
            ),
            a_turn(
                {"shell": ["sh", "-c", "echo fixed > README.md"]},
                {"shell": ["git", "add", "-A"]},
                {"shell": ["git", "commit", "-m", "fix: the gate"]},
                {"mcp": {"tool": "orch_push", "arguments": {"key": "1.1", "title": "It 1.1"}}},
                when="check failed on purpose",
            ),
            a_turn(
                {"mcp": {"tool": "orch_ready", "arguments": {"key": "1.1", "note": "fixed"}}},
                when="its pull is ready to merge",
            ),
            _push_turn("1.2"),
        ],
    )

    def failed_once() -> bool:
        return any(job["state"] == "failed" for job in _gates(served))

    served.wait_for("the first gate to fail", failed_once)
    assert _tasks(served)["1.2"]["state"] == "queued"
    fake.comments["yelrom0/udl#1"] = [comment_body(1, CLEAN_REVIEW, login=BOT)]

    def fixed_and_second_started() -> bool:
        jobs = _gates(served)
        return (
            any(job["state"] == "passed" for job in jobs)
            and _tasks(served)["1.2"]["state"] == "in_progress"
        )

    served.wait_for("the fix and the second task", fixed_and_second_started)


def test_a_restart_while_one_gate_runs_and_one_waits_forgets_neither(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """63.1's restart case: one gate running and one waiting, the server restarts, both finish."""
    _fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = _wait_gate(tmp_path)
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        queue=[("1.2", "worker")],
        script=[_push_turn("1.1"), _push_turn("1.2")],
    )

    def one_running_one_waiting() -> bool:
        jobs = _gates(served)
        states = sorted(str(job["state"]) for job in jobs)
        return len(jobs) == 2 and states == ["running", "waiting"]

    served.wait_for("one running and one waiting gate", one_running_one_waiting)
    served.stop()
    served.start()
    _release(tmp_path)

    def both_passed() -> bool:
        jobs = _gates(served)
        return len(jobs) == 2 and all(job["state"] == "passed" for job in jobs)

    served.wait_for("both gate jobs to finish after the restart", both_passed)


def test_max_open_tasks_one_keeps_the_second_task_queued(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """`max_open_tasks` 1: the second task waits on the agent's queue until the first is done."""
    _fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = _wait_gate(tmp_path)
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        max_open_tasks=1,
        queue=[("1.2", "worker")],
        script=[_push_turn("1.1"), _push_turn("1.2")],
    )
    served.wait_for("the first task's gate", lambda: bool(_gates(served)))
    assert _tasks(served)["1.1"]["state"] == "in_progress"
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        assert _tasks(served)["1.2"]["state"] == "queued"
        time.sleep(0.1)
    info = _agent(served)
    open_tasks = [_dict(one) for one in _list(info["open"]) if _is_dict(one)]
    assert [one["key"] for one in open_tasks] == ["1.1"]
    _release(tmp_path)


def test_four_agents_on_one_slot_wait_in_order_and_the_cli_hints_gates_per_host(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """Load: four agents, one gate slot; jobs wait in order, none is forgotten, and
    `udl orch agents` points at `gates_per_host` when more than two wait on a host."""
    _fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = _wait_gate(tmp_path)
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        extra_agents=("worker2", "worker3", "worker4"),
        queue=[("1.2", "worker2"), ("1.3", "worker3"), ("1.4", "worker4")],
        script=[_push_turn(key) for key in ("1.1", "1.2", "1.3", "1.4")],
    )

    def four_queued() -> bool:
        jobs = _gates(served)
        return len(jobs) == 4 and any(job["state"] == "running" for job in jobs)

    served.wait_for("four gate jobs with one running", four_queued)
    jobs = _gates(served)
    ordered = list(reversed(jobs))
    assert ordered[0]["state"] == "running"
    assert all(job["state"] == "waiting" for job in ordered[1:])
    waiting = [str(job["id"]) for job in ordered[1:]]
    assert len(set(waiting)) == 3
    listed = served.cli("orch", "agents")
    assert "gates_per_host" in listed
    assert "local has 3 gate jobs waiting" in listed
    _release(tmp_path)

    def all_passed() -> bool:
        return len(_gates(served)) == 4 and all(job["state"] == "passed" for job in _gates(served))

    served.wait_for("all four gates to finish", all_passed)


def test_a_held_host_lets_the_running_gate_finish_and_starts_nothing_new(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """27.13's held host: the gate already running finishes, the waiting one starts only after
    the issue is cleared, and a held host gets no gates_per_host hint."""
    _fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = _wait_gate(tmp_path)
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        queue=[("1.2", "worker")],
        script=[_push_turn("1.1"), _push_turn("1.2")],
    )

    def one_running_one_waiting() -> bool:
        jobs = _gates(served)
        states = sorted(str(job["state"]) for job in jobs)
        return len(jobs) == 2 and states == ["running", "waiting"]

    served.wait_for("one running and one waiting gate", one_running_one_waiting)
    _set_host_issue(served, closed=False)
    _release(tmp_path)

    def first_passed() -> bool:
        jobs = _gates(served)
        return any(job["state"] == "passed" for job in jobs)

    served.wait_for("the running gate to finish", first_passed)
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        assert any(job["state"] == "waiting" for job in _gates(served))
        time.sleep(0.1)
    assert "gates_per_host" not in served.cli("orch", "agents")
    _set_host_issue(served, closed=True)

    def both_passed() -> bool:
        jobs = _gates(served)
        return len(jobs) == 2 and all(job["state"] == "passed" for job in jobs)

    served.wait_for("the waiting gate to run once the host is clear", both_passed)


def test_three_pulls_wait_on_checks_then_a_failed_check_is_fixed_before_the_fourth_starts(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """63.6's done-when: three independent tasks all have pulls open with checks still running;
    a check fails on the first, it is fixed, and only then does the fourth task start."""
    fake, github_url = github
    checkout, origin = a_repo(tmp_path)
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["true"],
        max_open_tasks=3,
        queue=[(key, "worker") for key in ("1.2", "1.3", "1.4")],
        script=[
            _push_turn("1.1"),
            _push_turn("1.2"),
            _push_turn("1.3"),
            a_turn(
                {"shell": ["sh", "-c", "echo fixed > README.md"]},
                {"shell": ["git", "add", "-A"]},
                {"shell": ["git", "commit", "-m", "fix: the check"]},
                {"mcp": {"tool": "orch_push", "arguments": {"key": "1.1", "title": "It 1.1"}}},
                when="its checks failed",
            ),
            a_turn(
                {"mcp": {"tool": "orch_ready", "arguments": {"key": "1.1", "note": "fixed"}}},
                when="its pull is ready to merge",
            ),
            _push_turn("1.4"),
        ],
    )

    def heads() -> dict[str, str]:
        tasks = _tasks(served)
        return {key: _head(origin, key, tasks) for key in ("1.1", "1.2", "1.3")}

    def pull_of(key: str) -> GhPull:
        branch = str(_tasks(served)[key].get("branch") or "")
        return next(pull for pull in fake.pulls.get("yelrom0/udl") or [] if pull.head.ref == branch)

    def three_pulls() -> bool:
        return len(fake.pulls.get("yelrom0/udl") or []) >= 3 and all(heads().values())

    served.wait_for("three pulls open", three_pulls)
    found = heads()
    for key, head in found.items():
        fake.set_checks(head, check_run_body("ci", None), repo="yelrom0/udl")
        fake.push(head, repo="yelrom0/udl", number=pull_of(key).number)

    def three_wait_on_checks() -> bool:
        info = _agent(served)
        open_tasks = [_dict(one) for one in _list(info["open"]) if _is_dict(one)]
        return [one["key"] for one in open_tasks] == ["1.1", "1.2", "1.3"] and all(
            one["waits_for"] == "ci" for one in open_tasks
        )

    served.wait_for("three pulls waiting on checks", three_wait_on_checks)
    first_head = heads()["1.1"]
    first_pull = next(pull for pull in fake.pulls["yelrom0/udl"] if pull.head.sha == first_head)
    fake.finish_check(first_head, "failure", repo="yelrom0/udl")

    def failed_check_seen() -> bool:
        return (
            any(
                one["waits_for"] == "ci" and one["state"] == "waiting"
                for one in (_dict(one) for one in _list(_agent(served)["open"]) if _is_dict(one))
            )
            and _tasks(served)["1.1"]["state"] == "in_progress"
        )

    served.wait_for("the failed check on the first task", failed_check_seen)
    assert _tasks(served)["1.4"]["state"] == "queued"

    def fixed_head() -> bool:
        return bool(heads()["1.1"]) and heads()["1.1"] != first_head

    served.wait_for("the fix pushed", fixed_head)
    new_head = heads()["1.1"]
    fake.push(new_head, repo="yelrom0/udl", number=first_pull.number)
    # (The checks start before the bot answers: an answer written first is older than the push,
    # and the wait rightly ignores it.)
    fake.set_checks(new_head, check_run_body("ci", "success"), repo="yelrom0/udl")
    fake.comments[f"yelrom0/udl#{first_pull.number}"] = [comment_body(1, CLEAN_REVIEW, login=BOT)]

    served.wait_for("the first task ready", lambda: _tasks(served)["1.1"]["state"] == "ready")
    served.wait_for(
        "the fourth task started", lambda: _tasks(served)["1.4"]["state"] == "in_progress"
    )


def test_a_local_gate_failing_on_the_second_task_lets_the_others_go_on(
    served: Served, github: tuple[FakeGitHub, str], tmp_path: Path
) -> None:
    """The card: the local gate fails on the second task while the first and third go on."""
    _fake, github_url = github
    checkout, _origin = a_repo(tmp_path)
    script = tmp_path / "second-fails.sh"
    script.write_text(
        "if pwd | grep -q 1.2 && [ -f README.md ] && grep -q 1.2 README.md; then\n"
        "  echo 'check failed on purpose' >&2; exit 1\n"
        "fi\nexit 0\n"
    )
    _setup(
        served,
        checkout,
        _plan(tmp_path, PLAN_FOUR),
        github_url,
        gate=["sh", str(script)],
        max_open_tasks=3,
        queue=[(key, "worker") for key in ("1.2", "1.3", "1.4")],
        script=[
            _push_turn("1.1"),
            _push_turn("1.2"),
            _push_turn("1.3"),
            a_turn(
                {"shell": ["sh", "-c", "echo fixed > README.md"]},
                {"shell": ["git", "add", "-A"]},
                {"shell": ["git", "commit", "-m", "fix: the gate"]},
                {"mcp": {"tool": "orch_push", "arguments": {"key": "1.2", "title": "It 1.2"}}},
                when="check failed on purpose",
            ),
            _push_turn("1.4"),
        ],
    )

    def second_failed() -> bool:
        return any(job["state"] == "failed" for job in _gates(served))

    served.wait_for("the second task's gate to fail", second_failed)

    def others_passed() -> bool:
        passed = {str(job["task"]) for job in _gates(served) if job["state"] == "passed"}
        return {"1.1", "1.3"} <= passed

    served.wait_for("the other tasks' gates to pass", others_passed)

    def second_fixed() -> bool:
        return any(job["task"] == "1.2" and job["state"] == "passed" for job in _gates(served))

    served.wait_for("the second task's gate to pass after the fix", second_fixed)

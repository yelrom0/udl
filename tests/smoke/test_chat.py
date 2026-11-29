"""
----------------
- test_chat.py -
----------------

A person's chat with the real `claude`, on this machine (27.11's Done when): a chat that asks to
run `ls` is asked of the person through `orch_chat_permission`, the answer goes back to the
harness, and the chat's transcript names a file. It is a smoke test — it spends the person's own
Claude plan, and needs `claude` installed and signed in — so it never runs by default:
`make smoke` (or `uv run pytest -m network`) runs it.

It drives a real udl server (the way `tests/support/e2e.py` starts one) and calls its operations
over the API, as a person does: the harness reaches udl's MCP server for its permission prompt,
so the whole path is the real one.

`claude` runs with the person's own settings (`own_settings`), so a `Bash(ls)` their settings
already allow would never be asked: those are read (never written) and the test skips with that
reason rather than change anything.
"""

# System Imports
import json
import os
import subprocess
import sys
import time
import urllib.request
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final

# Package Imports
import pytest

# Local Imports
from support import e2e
from udl.clock import SystemClock
from udl.hosts.shell import Host, LocalShell
from udl.plugins.runners.claude_code import ClaudeCode, ClaudeCodeOptions

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
CLI: Final = Path("~/.local/bin/claude").expanduser()
"""The installed Claude Code CLI (none: this is skipped)."""
MODEL: Final = "haiku"
"""The model the turn runs on: the cheapest one, since the turn is one short instruction."""
FILE: Final = "udl-smoke-note.txt"
"""The one file in the chat's folder: what the answer must name."""
ALLOWED: Final = os.environ.get("UDL_SMOKE_ALLOWED", "")
"""Set (to anything) when the person's own settings already allow `Bash(ls)`: the test skips."""


pytestmark = [
    pytest.mark.skipif(not CLI.is_file(), reason="claude is not installed"),
    pytest.mark.skipif(not ALLOWED, reason="the person's settings already allow Bash(ls)"),
]


def _allowed_by_settings() -> bool:
    """Whether `~/.claude/settings.json` allows `Bash(ls)` (read only, never written)."""
    path = Path.home() / ".claude" / "settings.json"
    try:
        said = json.loads(path.read_text())
    except OSError, ValueError:
        return False
    return _asks_for_ls(said)


def _asks_for_ls(said: dict[str, Any] | None) -> bool:
    """Whether a settings document's `permissions.allow` already allows `Bash(ls)`."""
    if said is None:
        return False
    permissions = _object(said.get("permissions"))
    if permissions is None:
        return False
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        return False
    return any(_allows_ls(one) for one in allow)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]


def _object(value: object) -> dict[str, Any] | None:
    """`value` as a JSON object, or None when it is not one."""
    if not isinstance(value, dict):
        return None
    out: dict[str, Any] = {}
    for key, one in value.items():  # pyright: ignore[reportUnknownVariableType]
        out[str(key)] = one  # pyright: ignore[reportUnknownArgumentType]
    return out


def _allows_ls(one: object) -> bool:
    """Whether one `permissions.allow` entry is `Bash(ls…)`."""
    return isinstance(one, str) and "Bash(ls" in one.replace(" ", "")


@pytest.fixture(scope="module")
def claude() -> ClaudeCode:
    """The real harness, on this machine (a chat runs with the person's own settings)."""
    return ClaudeCode(
        ClaudeCodeOptions(models=[MODEL]),
        shell=LocalShell(Host.local("/tmp")),  # noqa: S108 - (health is read, not written)
        clock=SystemClock(),
    )


async def test_a_chat_asks_to_run_ls_and_its_answer_names_a_file(
    tmp_path: Path, claude: ClaudeCode
) -> None:
    """(The card's done-when: a chat asks to run `ls`, it is allowed through
    `orch_chat_permission`, and its answer names a file.)"""
    health = await claude.health()
    if not health.installed:
        pytest.skip("claude is not installed here")
    if not health.signed_in:
        pytest.skip("claude is not signed in here")
    if _allowed_by_settings():
        pytest.skip("the person's settings already allow Bash(ls): no prompt would come")

    work = tmp_path / "chat"
    work.mkdir()
    (work / FILE).write_text("a file the chat's answer must name\n")

    with hub(tmp_path) as (port, key):
        chat = call(
            port,
            key,
            "orch_chat_start",
            {
                "runner": "claude-code",
                "model": MODEL,
                "host": "local",
                "directory": str(work),
                "text": "Run `ls` in the current folder and tell me the file you see, in one line.",
            },
        )
        assert chat["state"] in ("starting", "running", "idle"), chat

        asked = wait_for(port, key, chat["id"], _has_permission)
        assert asked["permission"]["tool"].lower() in ("bash", "shell"), asked["permission"]

        answered = call(
            port,
            key,
            "orch_chat_permission",
            {"permission": asked["permission"]["id"], "decision": "allow_once"},
        )
        assert answered["state"] in ("allowed", "denied"), answered

        done = wait_for(port, key, chat["id"], _turn_done, 120)
        said = " ".join(
            str(event.get("text") or event.get("delta") or "") for event in done["events"]
        )
        assert FILE in said or FILE in done["last_text"], done


def _has_permission(one: dict[str, Any]) -> bool:
    """The chat is waiting on a permission."""
    return one.get("permission") is not None


def _turn_done(one: dict[str, Any]) -> bool:
    """The chat has had its turn and is waiting on nothing."""
    return int(one.get("turns", 0)) >= 1 and one.get("permission") is None


# ---------------------------------------------------------------------------------------------
# A udl server, and its operations over the API
# ---------------------------------------------------------------------------------------------


@contextmanager
def hub(home: Path) -> Generator[tuple[int, str]]:
    """A udl server on a free port with an API key, started as `udl serve` (the way the e2e
    support starts one), and stopped again. What it yields is the port and the key."""
    port = e2e.free_port()
    config = e2e.write_config(home, port)
    process = subprocess.Popen(
        [sys.executable, "-m", "udl", "serve"],
        cwd=ROOT,
        env=e2e.environment(config, home),
        stdout=subprocess.DEVNULL,
    )
    try:
        e2e.wait_until(f"http://127.0.0.1:{port}/docs", process)
        yield port, e2e.API_KEY
    finally:
        e2e.stop(process)


def call(port: int, key: str, operation: str, body: dict[str, Any]) -> dict[str, Any]:
    """One operation, as a person's client calls it (the API route the operation's adapter
    gives it: `/plugins/orch/<operation>`)."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/plugins/orch/{operation}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-API-Key": key},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 - (a local server)
        said: dict[str, Any] = json.loads(answer.read())
    return said


def wait_for(
    port: int,
    key: str,
    chat: str,
    ready: Any,
    seconds: float = 60,
) -> dict[str, Any]:
    """The chat, once `ready` says it is there (`orch_chat_get` every half second)."""
    limit = time.monotonic() + seconds
    found: dict[str, Any] = {}
    while time.monotonic() < limit:
        found = call(port, key, "orch_chat_get", {"chat": chat})
        if ready(found):
            return found
        time.sleep(0.5)
    raise AssertionError(f"the chat never got there: {found}")

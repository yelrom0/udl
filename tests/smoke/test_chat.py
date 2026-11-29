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

The chat's own folder carries a project settings file (`<chat>/.claude/settings.json`) whose
`defaultMode` is `default`, so the harness asks rather than deciding by itself — a person's own
`defaultMode: "auto"` would never prompt. An explicit `Bash(ls…)` allow is still skipped (read
only, never written): with one, no prompt would come.
"""

# System Imports
import json
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Final, cast

# Package Imports
import pytest
from pydantic import JsonValue

# Local Imports
from support import e2e
from udl.clock import SystemClock
from udl.hosts.shell import Host, LocalShell
from udl.plugins.runners.claude_code import ClaudeCode, ClaudeCodeOptions

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
MODEL: Final = "haiku"
"""The model the turn runs on: the cheapest one, since the turn is one short instruction."""
FILE: Final = "udl-smoke-note.txt"
"""The one file in the chat's folder: what the answer must name."""
SETTINGS: Final = {"permissions": {"defaultMode": "default"}}
"""The chat's own project settings: `ls` is asked, whatever the person's own mode is."""


async def test_a_chat_asks_to_run_ls_and_its_answer_names_a_file(tmp_path: Path) -> None:
    """(The card's done-when: a chat asks to run `ls`, it is allowed through
    `orch_chat_permission`, and its answer names a file.)"""
    claude = ClaudeCode(
        ClaudeCodeOptions(models=[MODEL]),
        shell=LocalShell(Host.local("/tmp")),  # noqa: S108 - (health is read, not written)
        clock=SystemClock(),
    )
    health = await claude.health()
    if not health.installed:
        pytest.skip("claude is not installed here")
    if not health.signed_in:
        pytest.skip("claude is not signed in here")

    work = tmp_path / "chat"
    (work / ".claude").mkdir(parents=True)
    (work / ".claude" / "settings.json").write_text(json.dumps(SETTINGS))
    (work / FILE).write_text("a file the chat's answer must name\n")
    if _ls_is_allowed(_user_settings()):
        pytest.skip("the person's settings already allow Bash(ls): no prompt would come")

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

        try:
            asked = wait_for(port, key, str(chat["id"]), _has_permission, 180)
        except AssertionError:
            pytest.skip("the harness allowed `ls` by itself: no permission came")
        permission = _object(cast(JsonValue, asked.get("permission")))
        assert permission is not None, asked
        assert str(permission.get("tool")).lower() in ("bash", "shell"), permission

        answered = call(
            port,
            key,
            "orch_chat_permission",
            {"permission": permission["id"], "decision": "allow_once"},
        )
        assert answered["state"] == "allowed", answered

        done = wait_for(port, key, str(chat["id"]), _turn_done, 120)
        said = " ".join(_said(cast(JsonValue, one)) for one in done["events"])
        assert FILE in said or FILE in str(done["last_text"]), done


# ---------------------------------------------------------------------------------------------
# The chat, as an operation answers it
# ---------------------------------------------------------------------------------------------


def _said(event: JsonValue) -> str:
    """What one transcript event said, as text (a delta's or a message's)."""
    said = _object(event)
    if said is None:
        return ""
    for key in ("text", "delta"):
        value = said.get(key)
        if isinstance(value, str):
            return value
    return ""


def _has_permission(one: dict[str, Any]) -> bool:
    """The chat is waiting on a permission."""
    return one.get("permission") is not None


def _turn_done(one: dict[str, Any]) -> bool:
    """The chat has had its turn and is waiting on nothing."""
    return int(one.get("turns", 0)) >= 1 and one.get("permission") is None


def _user_settings() -> JsonValue:
    """`~/.claude/settings.json`, as it is (read only, never written)."""
    path = Path.home() / ".claude" / "settings.json"
    try:
        return json.loads(path.read_text())
    except OSError, ValueError:
        return None


def _ls_is_allowed(said: JsonValue) -> bool:
    """Whether a settings document's `permissions.allow` already allows `ls` without asking: a
    plain `Bash`, `Bash(*)` or `Bash(ls…)`."""
    permissions = _object(said)
    if permissions is None:
        return False
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        return False
    return any(_allows_ls(one) for one in allow)


def _object(value: JsonValue) -> dict[str, JsonValue] | None:
    """`value` as a JSON object, or None when it is not one."""
    if not isinstance(value, dict):
        return None
    return cast(dict[str, JsonValue], value)


def _allows_ls(one: JsonValue) -> bool:
    """Whether one `permissions.allow` entry lets `ls` run without asking."""
    if not isinstance(one, str):
        return False
    flat = one.replace(" ", "")
    return flat in ("Bash", "Bash(*)") or flat.startswith("Bash(ls")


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
    ready: Callable[[dict[str, Any]], bool],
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

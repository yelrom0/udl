"""
----------------
- test_chat.py -
----------------

A person's chat with the real `claude`, on this machine (27.11's Done when): a chat that asks to
run a command is asked of the person through `orch_chat_permission`, the answer goes back to the
harness, the command runs, and the chat's transcript names a file. The card says `ls`, but the
real `claude` lists a folder with its own read-only tools, which never ask: the chat is asked to
run `touch`, which changes the folder, so it is asked of the person, and then to list the folder.
It is a smoke test — it spends the person's own Claude plan, and needs `claude` installed and
signed in — so it never runs by default: `make smoke` (or `uv run pytest -m network`) runs it.

It drives a real udl server (the way `tests/support/e2e.py` starts one) and calls its operations
over the API, as a person does: the harness reaches udl's MCP server for its permission prompt,
so the whole path is the real one.

The chat's own folder carries a project settings file (`<chat>/.claude/settings.json`) whose
`defaultMode` is `default`, so the harness asks rather than deciding by itself — a person's own
`defaultMode: "auto"` would never prompt. An explicit allow of `touch` (`Bash(touch…)`) is still
skipped (read only, never written): with one, no prompt would come.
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
from typing import Final

# Package Imports
import pytest
from pydantic import JsonValue, TypeAdapter

# Local Imports
from support import e2e
from support.claude_settings import runs_without_asking, user_settings
from support.ports import free_port
from udl.clock import SystemClock
from udl.hosts.shell import Host, LocalShell
from udl.plugins.runners.claude_code import ClaudeCode, ClaudeCodeOptions

ROOT: Final[Path] = Path(__file__).resolve().parents[2]
ANSWER: Final = TypeAdapter(dict[str, JsonValue])
"""One operation's answer, validated (never `Any`)."""
MODEL: Final = "haiku"
"""The model the turn runs on: the cheapest one, since the turn is one short instruction."""
FILE: Final = "udl-smoke-note.txt"
"""The file the chat's folder starts with: what the answer must name."""
MADE: Final = "udl-smoke-made.txt"
"""The file the chat's command makes: what the allowed command leaves behind."""
COMMAND: Final = "touch"
"""The command the chat is asked to run: one that changes the folder, so the harness asks."""
SETTINGS: Final = {"permissions": {"defaultMode": "default"}}
"""The chat's own project settings: the command is asked, whatever the person's own mode is."""


async def test_a_chat_asks_to_run_a_command_and_its_answer_names_a_file(tmp_path: Path) -> None:
    """(The card's done-when: a chat asks to run a command, it is allowed through
    `orch_chat_permission`, and its answer names a file.)"""
    claude = ClaudeCode(
        ClaudeCodeOptions(models=[MODEL]),
        shell=LocalShell(Host.local(str(tmp_path))),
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
    if runs_without_asking(user_settings(), COMMAND):
        pytest.skip(f"the person's settings already allow Bash({COMMAND}): no prompt would come")

    with hub(tmp_path) as (port, key):
        chat = call(
            port,
            key,
            "chat_start",
            {
                "runner": "claude-code",
                "model": MODEL,
                "host": "local",
                "directory": str(work),
                "text": (
                    f"Run the shell command `{COMMAND} {MADE}` in the current folder, then list "
                    "the folder's files and tell me their names, in one line."
                ),
            },
        )
        assert chat["state"] in ("starting", "running", "idle"), chat

        # (Each prompt is allowed once, as a person would: the command, and perhaps the listing.)
        allowed = 0
        while True:
            found = wait_for(port, key, str(chat["id"]), _asking_or_done, 180)
            permission = _object(found.get("permission"))
            if permission is None:
                break
            assert str(permission.get("tool")).lower() in ("bash", "shell"), permission
            assert allowed < 3, f"a fourth prompt, which is not allowed: {found}"
            answered = call(
                port,
                key,
                "chat_permission",
                {"chat": chat["id"], "request": permission["id"], "decision": "allow_once"},
            )
            assert answered.get("permission") is None, answered
            allowed += 1

        assert allowed >= 1, f"the turn ended without asking: {found}"
        assert (work / MADE).is_file(), f"the allowed command did not run: {found}"
        said = " ".join(_said(one) for one in _list(found.get("events")))
        assert FILE in said or FILE in str(found["last_text"]), found


# ---------------------------------------------------------------------------------------------
# The chat, as an operation answers it
# ---------------------------------------------------------------------------------------------


def _object(value: JsonValue) -> dict[str, JsonValue] | None:
    """`value` as a JSON object, or None when it is not one."""
    if not isinstance(value, dict):
        return None
    out: dict[str, JsonValue] = {}
    for key, one in value.items():  # (a JSON object's keys are strings)
        out[str(key)] = one
    return out


def _list(value: JsonValue) -> list[JsonValue]:
    """`value` as a JSON array (an empty one when it is not)."""
    if not isinstance(value, list):
        return []
    return list(value)


def _said(event: JsonValue) -> str:
    """What one transcript event said, as text: a message delta's own `text` (the prompt the
    person typed is not the harness's answer)."""
    said = _object(event)
    if said is None or said.get("kind") != "text_delta":
        return ""
    value = said.get("text")
    return value if isinstance(value, str) else ""


def _has_permission(one: dict[str, JsonValue]) -> bool:
    """The chat is waiting on a permission."""
    return one.get("permission") is not None


def _turn_done(one: dict[str, JsonValue]) -> bool:
    """The chat has had its turn and is waiting on nothing."""
    turns = one.get("turns")
    return isinstance(turns, int) and turns >= 1 and one.get("permission") is None


def _asking_or_done(one: dict[str, JsonValue]) -> bool:
    """The chat is waiting on a permission, or its turn is over (it asked nothing more)."""
    return _has_permission(one) or _turn_done(one)


# ---------------------------------------------------------------------------------------------
# A udl server, and its operations over the API
# ---------------------------------------------------------------------------------------------


@contextmanager
def hub(home: Path) -> Generator[tuple[int, str]]:
    """A udl server on a free port with an API key, started as `udl serve` (the way the e2e
    support starts one), and stopped again. What it yields is the port and the key."""
    port = free_port()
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


def call(port: int, key: str, operation: str, body: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """One operation, as a person's client calls it (the API route the operation's adapter
    gives it: `/plugins/orch/<operation>`)."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/plugins/orch/{operation}",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "X-API-Key": key},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310 - (a local server)
        return ANSWER.validate_json(answer.read())


def wait_for(
    port: int,
    key: str,
    chat: str,
    ready: Callable[[dict[str, JsonValue]], bool],
    seconds: float = 60,
) -> dict[str, JsonValue]:
    """The chat, once `ready` says it is there (`chat_get` every half second)."""
    limit = time.monotonic() + seconds
    found: dict[str, JsonValue] = {}
    while time.monotonic() < limit:
        found = call(port, key, "chat_get", {"chat": chat})
        if found.get("state") in ("failed", "ended"):
            raise AssertionError(f"the chat {found.get('state')}: {found.get('last_error')}")
        if ready(found):
            return found
        time.sleep(0.5)
    raise AssertionError(f"the chat never got there: {found}")

"""
-------------------
- test_codex_chat.py -
-------------------

A person's Codex chat (27.11's Codex half): `codex app-server` driven over stdio, its approvals
relayed to the person, and a Codex that cannot relay them refused.

The harness is a fake of the real protocol (`tests/support/codex_app_server.py`), a program of its
own, so what is tested is a process, its lines and the decisions it is given — not a monkeypatch.
"""

# System Imports
import sys
from datetime import timedelta
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from udl.db.models import JsonObject
from udl.errors import PluginFailed
from udl.hosts.shell import Host, LocalShell
from udl.plugins.apps.orch.codex_chat import Ask, CodexChat, CodexQuestion
from udl.plugins.runners.base import (
    AgentEvent,
    RunnerFailed,
    SessionRef,
    SessionSpec,
    TextDelta,
    TurnEnded,
    TurnReason,
)

# (The repo root: this file is tests/unit/plugins/apps/orch/test_codex_chat.py.)
ROOT = Path(__file__).resolve().parents[5]
FAKE = ROOT / "tests" / "support" / "codex_app_server.py"


def tmp() -> Path:
    """A folder of the test's own (a shell needs a folder that is there)."""
    import tempfile

    return Path(tempfile.mkdtemp(prefix="udl-codex-chat-"))


"""The fake app-server, run as a program (the way a test points the runner's `cli` at it)."""


def driver(ask: Ask | None = None, *, mode: str = "turn") -> CodexChat:
    """A driver whose harness is the fake, on this machine, in a folder of its own (the fake is
    told where to keep what udl answers, so nothing is written into the checkout)."""
    return CodexChat(
        cli=[sys.executable, str(FAKE), mode, str(tmp() / "answers.jsonl")],
        shell=LocalShell(Host.local(str(tmp()))),
        ask=ask or (lambda tool, given, call: _allowed()),
        within=timedelta(minutes=5),
    )


async def _allowed() -> CodexQuestion:
    return CodexQuestion(allowed=True)


async def said(driver_: CodexChat, text: str = "go") -> list[AgentEvent]:
    """One turn, and everything it said (and the harness is ended, so no process is left)."""
    ref = await driver_.start(SessionSpec(cwd=str(ROOT)))
    try:
        return [event async for event in driver_.send(ref, text)]
    finally:
        await driver_.stop(ref)


async def test_a_turn_says_what_the_harness_said() -> None:
    events = await said(driver())

    spoken = [one for one in events if isinstance(one, TextDelta)]
    assert [one.text for one in spoken] == ["hello from codex"]
    ended = events[-1]
    assert isinstance(ended, TurnEnded)
    assert ended.reason is TurnReason.DONE


async def test_an_approval_is_asked_and_the_answer_reaches_the_harness() -> None:
    asked: list[tuple[str, JsonObject, str]] = []

    async def ask(tool: str, given: JsonObject, call: str) -> CodexQuestion:
        asked.append((tool, given, call))
        return CodexQuestion(allowed=True)

    events = await said(driver(ask, mode="command"))

    assert asked
    assert asked[0][0] == "Bash"
    assert asked[0][1].get("command") == "git status"
    assert any(isinstance(one, TextDelta) and "accept" in one.text for one in events)


async def test_a_denied_approval_says_so_to_the_harness() -> None:
    async def ask(tool: str, given: JsonObject, call: str) -> CodexQuestion:
        return CodexQuestion(allowed=False, message="not this one")

    events = await said(driver(ask, mode="command"))

    assert any(isinstance(one, TextDelta) and "decline" in one.text for one in events)


async def test_allow_for_the_chat_is_the_harness_s_own_word_for_it() -> None:
    async def ask(tool: str, given: JsonObject, call: str) -> CodexQuestion:
        return CodexQuestion(allowed=True, for_chat=True)

    events = await said(driver(ask, mode="command"))

    assert any(isinstance(one, TextDelta) and "acceptForSession" in one.text for one in events)


async def test_a_codex_without_app_server_cannot_be_a_chat() -> None:
    plain = CodexChat(
        cli=[sys.executable, str(FAKE), "no-server", str(tmp() / "answers.jsonl")],
        shell=LocalShell(Host.local(str(tmp()))),
        ask=lambda tool, given, call: _allowed(),
        within=timedelta(minutes=5),
    )

    assert await plain.available() is False


async def test_a_v2_file_approval_shows_the_path_its_item_named() -> None:
    """(The item's `changes` come before the request, and the approval names only the item.)"""
    asked: list[tuple[str, JsonObject, str]] = []

    async def ask(tool: str, given: JsonObject, call: str) -> CodexQuestion:
        asked.append((tool, given, call))
        return CodexQuestion(allowed=True)

    events = await said(driver(ask, mode="file"))

    assert asked[0][0] == "Edit"
    assert asked[0][1].get("file_path") == "a.txt"
    assert any(isinstance(one, TextDelta) and "accept" in one.text for one in events)


async def test_the_older_approvals_are_answered_in_their_own_words() -> None:
    for mode, word in (("legacy-exec", "approved"), ("legacy-patch", "approved")):

        async def ask(tool: str, given: JsonObject, call: str) -> CodexQuestion:
            return CodexQuestion(allowed=True)

        events = await said(driver(ask, mode=mode))
        assert any(isinstance(one, TextDelta) and word in one.text for one in events), mode

    async def deny(tool: str, given: JsonObject, call: str) -> CodexQuestion:
        return CodexQuestion(allowed=False, message="no")

    events = await said(driver(deny, mode="legacy-exec"))
    assert any(isinstance(one, TextDelta) and "denied" in one.text for one in events)


async def test_a_retryable_error_does_not_fail_the_chat() -> None:
    """(Codex carries on after `willRetry`, and the turn ends cleanly: a `RunnerFailed` here
    would leave the chat FAILED, since `_ended` gives a failure priority.)"""
    driver_ = driver(mode="retry")
    ref = await driver_.start(SessionSpec(cwd=str(ROOT)))
    try:
        events = [event async for event in driver_.send(ref, "go")]
    finally:
        await driver_.stop(ref)

    assert not any(isinstance(one, RunnerFailed) for one in events)
    ended = events[-1]
    assert isinstance(ended, TurnEnded)
    assert ended.reason is TurnReason.DONE


async def test_a_failed_turn_says_what_the_error_said() -> None:
    driver_ = driver(mode="failed")
    ref = await driver_.start(SessionSpec(cwd=str(ROOT)))
    try:
        events = [event async for event in driver_.send(ref, "go")]
    finally:
        await driver_.stop(ref)

    ended = events[-1]
    assert isinstance(ended, TurnEnded)
    assert ended.reason is TurnReason.ERROR
    assert ended.text == "it broke"


async def test_an_interrupted_turn_is_a_turn_that_ended_not_a_harness_that_is_gone() -> None:
    """(An interrupted turn leaves the server running, so it must not read as STOPPED: `_ended`
    fails a chat whose turn ended that way.)"""
    driver_ = driver(mode="interrupted")
    ref = await driver_.start(SessionSpec(cwd=str(ROOT)))
    try:
        events = [event async for event in driver_.send(ref, "go")]
    finally:
        await driver_.stop(ref)

    ended = events[-1]
    assert isinstance(ended, TurnEnded)
    assert ended.reason is TurnReason.DONE


async def test_two_pathless_file_approvals_are_both_asked() -> None:
    """(30.1: an `Edit` with no path carries its reason, and a person's Allow for this chat on one
    must not answer the next — which is any file at all.)"""
    from udl.plugins.apps.orch.chat import rememberable

    asked: list[tuple[str, JsonObject, str]] = []

    async def ask(tool: str, given: JsonObject, call: str) -> CodexQuestion:
        asked.append((tool, given, call))
        return CodexQuestion(allowed=True, for_chat=True)

    await said(driver(ask, mode="file-twice"), "go")

    assert asked
    assert asked[0][0] == "Edit"
    assert asked[0][1].get("file_path") == "a.txt"
    # (The second has no item kept: its reason is said, not a file, and is not rememberable.)
    assert "file_path" not in asked[1][1]
    assert asked[1][1].get("reason")
    assert not rememberable(asked[1][0], asked[1][1])


async def test_an_error_answer_is_raised_and_the_session_is_gone() -> None:
    """(A JSON-RPC `error` is a failure, never an empty answer: the caller must not read it as a
    started thread.)"""
    driver_ = driver(mode="error")

    with pytest.raises(PluginFailed, match="the thread was refused"):
        await driver_.start(SessionSpec(cwd=str(ROOT)))

    assert vars(driver_)["_sessions"] == {}


async def test_a_server_that_dies_mid_call_is_a_failure_not_a_wait() -> None:
    driver_ = driver(mode="dies")

    with pytest.raises(PluginFailed):
        await driver_.start(SessionSpec(cwd=str(ROOT)))


async def test_a_ref_that_is_gone_says_so_rather_than_hanging() -> None:
    driver_ = driver()
    gone = SessionRef(runner="codex", id="nothing", cwd=str(ROOT), host="local")

    events = [event async for event in driver_.send(gone, "go")]

    assert isinstance(events[-1], TurnEnded)
    assert events[-1].reason is TurnReason.ERROR


async def test_it_lists_the_models_the_account_may_choose() -> None:
    """(45.66) Every page of them, without the hidden ones, and no server is left running."""
    codex = driver(mode="models")

    found = await codex.models()

    assert [(one.id, one.name) for one in found] == [
        ("gpt-6", "GPT-6"),
        ("gpt-6-mini", "gpt-6-mini"),
    ]


async def test_a_refused_list_of_models_is_a_failure() -> None:
    with pytest.raises(PluginFailed, match="model/list"):
        await driver(mode="no-models").models()

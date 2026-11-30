"""
------------------------------------------
- test_chat_permission_answer.py -
------------------------------------------

A chat's permission prompt, at the MCP level (27.11): Claude Code's `--permission-prompt-tool`
reads the tool's answer as **one text block** holding the JSON — "Expected a single text block
param with type="text" and a string text value" is what it says when it is not — so
`orch_chat_ask_permission` alone answers that way, with no output schema. Each test fails before
the fix: the tool answers structured content, and an allow carries `"message": ""`.
"""

# System Imports
import json
from pathlib import Path
from uuid import UUID

# Package Imports
import pytest
from mcp_types import TextContent

# Local Imports
from support.clock import FakeClock
from support.interfaces import Harness
from support.mcp import client_for
from support.orch import orch_registry
from support.tasks import held
from udl.config import APISettings
from udl.interfaces.security import Principal, PrincipalKind, current_principal
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import SessionState
from udl.plugins.apps.orch.records import Chat

ASK = "orch_chat_ask_permission"
"""The harness's prompt tool, as the MCP client names it."""


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    made = Harness(tmp_path, api=APISettings(allowed_output_roots=[tmp_path]), clock=FakeClock())
    made.registry = orch_registry()
    return made


@pytest.fixture
def no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """A prompt nobody answers says so at once: the test is about the answer's *shape*, not the
    ten-minute wait (the wait itself is tested in the chat's own suite)."""
    from udl.plugins.apps.orch.chat import Chats

    async def no_wait(self: Chats, permission: object) -> object:
        return None

    async def yes(self: Chats, chat: object, tool: str, given: object) -> bool:
        return False  # (nothing is remembered: the answer is the wait's)

    monkeypatch.setattr(Chats, "_wait_for", no_wait)
    monkeypatch.setattr(Chats, "allowed", yes)


async def a_chat(harness: Harness) -> str:
    """A chat of the owner's, as a record (its harness asks with its own token)."""
    async with harness.service() as service:
        chat = await AppRecords(service.db).save(
            Chat(
                owner="human:owner",
                runner="fake",
                host="local",
                directory=str(harness.tmp_path),
                state=SessionState.IDLE,
                title="t",
            )
        )
    return str(chat.id)


def as_the_chat(chat: str) -> None:
    """The principal a chat's harness calls with (its own token)."""
    current_principal.set(Principal(kind=PrincipalKind.CHAT, name="human:owner", chat=UUID(chat)))


async def test_an_allow_is_one_text_block_with_the_input(
    harness: Harness, no_wait: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """(An allow is `{"behavior": "allow", "updatedInput": {…}}` — one text block, no `message`
    and no structured content.)"""
    from udl.plugins.apps.orch.chat import Chats

    async def yes(self: Chats, chat: object, tool: str, given: object) -> bool:
        return True

    monkeypatch.setattr(Chats, "allowed", yes)
    chat = await a_chat(harness)
    async with held(client_for(harness)) as client:
        as_the_chat(chat)
        answer = await client.call_tool(
            ASK, {"tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "t1"}
        )

    [block] = answer.content
    assert isinstance(block, TextContent)
    assert block.type == "text"
    # (The SDK wraps the answer's text: what Claude Code reads is that one block.)
    assert json.loads(block.text)["text"] == json.dumps(
        {"behavior": "allow", "updatedInput": {"command": "ls"}}
    )


async def test_a_deny_is_one_text_block_with_the_reason(harness: Harness, no_wait: None) -> None:
    """(A deny is `{"behavior": "deny", "message": "…"}` — no `updatedInput`.)"""
    chat = await a_chat(harness)
    async with held(client_for(harness)) as client:
        as_the_chat(chat)
        answer = await client.call_tool(
            ASK, {"tool_name": "Bash", "input": {"command": "ls"}, "tool_use_id": "t2"}
        )

    [block] = answer.content
    assert isinstance(block, TextContent)
    said = json.loads(json.loads(block.text)["text"])
    assert said["behavior"] == "deny"
    assert isinstance(said["message"], str)
    assert said["message"]
    assert "updatedInput" not in said


async def test_the_prompt_tool_has_no_output_schema(harness: Harness) -> None:
    """(The protocol wants the text block, not a schema: every other tool keeps its own.)"""
    async with held(client_for(harness)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    assert tools[ASK].output_schema is None
    assert tools["orch_chat_start"].output_schema is not None  # (every other tool is unchanged)

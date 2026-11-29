"""
--------------------------
- test_ai_providers.py -
--------------------------

The AI providers' MCP tools (17.9a): named after their operations, and never answering with a
key.
"""

# System Imports
import json

# Package Imports
from mcp import Client
from mcp_types import TextContent

# Local Imports
from support.ai import DEFAULT_URL, FakeAI
from support.interfaces import Harness
from udl.plugins.registry import AI


async def test_the_providers_tools_are_named_and_never_answer_with_a_key(
    harness: Harness, client: Client
) -> None:
    harness.registry.register(AI, FakeAI)

    tools = {tool.name for tool in (await client.list_tools()).tools}
    assert {"list_ai_providers", "set_ai_provider", "delete_ai_provider", "list_ai_models"} <= tools

    added = await client.call_tool(
        "set_ai_provider",
        {
            "name": "local",
            "plugin": "fake",
            "options": {"url": DEFAULT_URL, "api_key": "sk-secret"},
        },
    )
    assert not added.is_error
    [found] = added.content
    assert isinstance(found, TextContent)
    assert json.loads(found.text)["options"]["api_key"] == {"secret": "ai/providers/local/api_key"}
    assert "sk-secret" not in found.text

    listed = await client.call_tool("list_ai_providers", {})
    assert not listed.is_error
    [shown] = listed.content
    assert isinstance(shown, TextContent)
    assert [one["name"] for one in json.loads(shown.text)["providers"]] == ["local"]
    assert "sk-secret" not in shown.text

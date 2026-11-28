"""
--------------------------
- test_ai_providers.py -
--------------------------

/ai/providers and /ai/models (17.9a): a provider is added with its key, listed with its health,
asked for its models and deleted — and the key is never in an answer.
"""

# Package Imports
import httpx
import pytest

# Local Imports
from support.ai import DEFAULT_URL, FakeAI
from support.interfaces import Harness
from udl.plugins.registry import AI


@pytest.fixture
def with_a_provider(harness: Harness) -> Harness:
    """A udl on fakes, with the fake AI provider registered."""
    harness.registry.register(AI, FakeAI)
    return harness


async def test_a_provider_is_added_listed_asked_and_deleted(
    with_a_provider: Harness, client: httpx.AsyncClient
) -> None:
    added = await client.put(
        "/ai/providers",
        json={
            "name": "local",
            "plugin": "fake",
            "options": {"url": DEFAULT_URL, "api_key": "sk-secret"},
            "default_model": "fake-1",
        },
    )
    assert added.status_code == 200, added.text
    assert added.json()["options"]["api_key"] == {"secret": "ai/providers/local/api_key"}
    assert "sk-secret" not in added.text

    listed = await client.get("/ai/providers")
    assert listed.status_code == 200
    assert [one["name"] for one in listed.json()["providers"]] == ["local"]
    assert listed.json()["providers"][0]["health"]["ok"] is True
    assert "sk-secret" not in listed.text

    models = await client.get("/ai/models", params={"provider": "local"})
    assert models.status_code == 200
    assert [one["name"] for one in models.json()["models"]] == ["fake-1", "fake-2"]

    deleted = await client.delete("/ai/providers/local")
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True

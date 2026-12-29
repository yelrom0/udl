"""
--------------------------------
- test_ai_provider_operations.py -
--------------------------------

AI providers on every interface (17.9a): a connection's key is kept and never shown, a provider
is checked before it is saved, the list carries each provider's health, deleting one forgets its
key, and its models are asked of it (one, or all of them).
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.ai import DEFAULT_URL, FAKE_MODELS, FakeAI, FakeProviderOptions
from support.interfaces import Harness
from udl.errors import ConfigError, DoesNotExist, SecretStoreError
from udl.plugins.ai.base import (
    AIProvider,
    AIProviderConnection,
    ChatRequest,
    ChatResponse,
    ModelInfo,
    ProviderHealth,
)
from udl.plugins.ai.models import (
    AIProviderRequest,
    ListAIModelsRequest,
    ListAIProvidersRequest,
    SetAIProviderRequest,
)
from udl.plugins.registry import AI
from udl.plugins.secrets.base import SecretRef


class Refuses(AIProvider[FakeProviderOptions]):
    """A provider whose options udl will not take (its `check()` refuses them)."""

    name = "refuses"
    title = "Refuses"
    summary = "A provider that refuses its options (for tests)."
    options_model = FakeProviderOptions

    def check(self) -> None:
        raise ConfigError("this provider's options are never right")

    async def health(self) -> ProviderHealth:  # pragma: no cover - (it is never saved)
        raise AssertionError("it was asked of a provider that should not have been saved")

    async def models(self) -> list[ModelInfo]:  # pragma: no cover - (as health)
        raise AssertionError("it was asked of a provider that should not have been saved")

    async def chat(self, request: ChatRequest) -> ChatResponse:  # pragma: no cover - (as health)
        raise AssertionError("it was asked of a provider that should not have been saved")


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    """A udl on fakes, with the fake AI provider (and the one that refuses its options)."""
    made = Harness(tmp_path)
    made.registry.register(AI, FakeAI)
    made.registry.register(AI, Refuses)
    return made


async def test_a_provider_is_saved_with_its_key_kept_as_a_reference(harness: Harness) -> None:
    async with harness.service() as service:
        info = await service.set_ai_provider(
            SetAIProviderRequest(
                name="local",
                plugin="fake",
                options={"url": DEFAULT_URL},
                api_key=SecretStr("sk-secret"),
                default_model="fake-1",
            )
        )

    assert info.name == "local"
    assert info.plugin == "fake"
    assert info.default_model == "fake-1"
    # (The record holds where the key is, never the key, and the answer says the same.)
    assert info.options["api_key"] == {"secret": "ai/providers/local/api_key"}
    assert "sk-secret" not in info.model_dump_json()
    kept = await harness.secrets.get(SecretRef.of("ai", "providers", "local", "api_key"))
    assert kept is not None
    assert kept.get_secret_value() == "sk-secret"


async def test_a_key_given_as_a_reference_is_kept_as_one_and_read_when_used(
    harness: Harness,
) -> None:
    async with harness.service() as service:
        info = await service.set_ai_provider(
            SetAIProviderRequest(
                name="remote",
                plugin="fake",
                options={"url": DEFAULT_URL},
                api_key=SecretStr("op://vault/OpenRouter/api_key"),
            )
        )

    # (Its record says where the key is — udl's store, which holds the reference — and the text
    # is nowhere in what udl answered.)
    assert info.options["api_key"] == {"secret": "ai/providers/remote/api_key"}
    assert "op://vault" not in info.model_dump_json()
    kept = await harness.secrets.get(SecretRef.of("ai", "providers", "remote", "api_key"))
    assert kept is not None
    assert kept.get_secret_value() == "op://vault/OpenRouter/api_key"


async def test_a_provider_is_checked_before_it_is_saved(harness: Harness) -> None:
    async with harness.service() as service:
        with pytest.raises(ConfigError, match="never right"):
            await service.set_ai_provider(
                SetAIProviderRequest(name="bad", plugin="refuses", options={"url": DEFAULT_URL})
            )
        # (Nothing was kept, and nothing was listed.)
        listed = await service.list_ai_providers(ListAIProvidersRequest())

    assert listed.providers == []


async def test_a_provider_udl_does_not_have_is_refused(harness: Harness) -> None:
    async with harness.service() as service:
        with pytest.raises(ConfigError, match="not a plugin"):
            await service.set_ai_provider(
                SetAIProviderRequest(name="local", plugin="nowhere", options={})
            )


async def test_a_provider_is_listed_with_its_health_and_never_its_key(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="local",
                plugin="fake",
                options={"url": DEFAULT_URL},
                api_key=SecretStr("sk-secret"),
            )
        )
        listed = await service.list_ai_providers(ListAIProvidersRequest())

    assert [one.name for one in listed.providers] == ["local"]
    found = listed.providers[0]
    assert found.health is not None
    assert found.health.ok
    assert found.health.detail == "the fake is up"
    assert "sk-secret" not in listed.model_dump_json()


async def test_a_provider_that_is_down_is_listed_with_its_problem(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="local", plugin="fake", options={"url": DEFAULT_URL, "down": True}
            )
        )
        listed = await service.list_ai_providers(ListAIProvidersRequest())

    health = listed.providers[0].health
    assert health is not None
    assert not health.ok
    assert health.problems == [f"nothing answers at {DEFAULT_URL}"]


async def test_a_provider_is_changed_by_setting_it_again(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(name="local", plugin="fake", options={"url": DEFAULT_URL})
        )
        changed = await service.set_ai_provider(
            SetAIProviderRequest(
                name="local", plugin="fake", options={"url": DEFAULT_URL}, enabled=False
            )
        )
        listed = await service.list_ai_providers(ListAIProvidersRequest())

    assert changed.enabled is False
    assert [one.name for one in listed.providers] == ["local"]


async def test_the_models_are_asked_with_the_key_it_was_set_up_with(harness: Harness) -> None:
    # (A real provider reads its key: `_headers()` refuses a reference that was not read from the
    # store, so a list of models must be asked with the key itself.)
    FakeAI.asked_with.clear()
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="local", plugin="fake", options={"url": DEFAULT_URL}, api_key=SecretStr("sk-1")
            )
        )
        listed = await service.list_ai_models(ListAIModelsRequest(provider="local"))

    assert not listed.problems
    assert [one.name for one in listed.models] == [one.name for one in FAKE_MODELS]
    [asked] = FakeAI.asked_with
    assert isinstance(asked, SecretStr)
    assert asked.get_secret_value() == "sk-1"


async def test_models_are_remembered_and_fresh_reads_them_again(harness: Harness) -> None:
    """45.38: a provider's models are remembered; `fresh` asks it again."""
    FakeAI.asked_with.clear()
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(name="local", plugin="fake", options={"url": DEFAULT_URL})
        )
        first = await service.list_ai_models(ListAIModelsRequest(provider="local"))
        second = await service.list_ai_models(ListAIModelsRequest(provider="local"))
        third = await service.list_ai_models(ListAIModelsRequest(provider="local", fresh=True))

    assert len(FakeAI.asked_with) == 2
    assert [one.name for one in first.models] == [one.name for one in second.models]
    assert [one.name for one in first.models] == [one.name for one in third.models]


async def test_changing_or_removing_a_provider_forgets_only_its_models(
    harness: Harness,
) -> None:
    """45.38: saving or deleting a provider forgets its models, and leaves the others."""
    async with harness.service() as service:
        for name in ("one", "two"):
            await service.set_ai_provider(
                SetAIProviderRequest(name=name, plugin="fake", options={"url": DEFAULT_URL})
            )
            await service.list_ai_models(ListAIModelsRequest(provider=name))
        keys = set(service.memory.ai._entries)  # pyright: ignore[reportPrivateUsage]
        assert ("ai", "one") in keys
        assert ("ai", "two") in keys

        await service.set_ai_provider(
            SetAIProviderRequest(name="one", plugin="fake", options={"url": DEFAULT_URL})
        )
        keys = set(service.memory.ai._entries)  # pyright: ignore[reportPrivateUsage]
        assert ("ai", "one") not in keys
        assert ("ai", "two") in keys

        await service.delete_ai_provider(AIProviderRequest(provider="two"))
        keys = set(service.memory.ai._entries)  # pyright: ignore[reportPrivateUsage]
        assert ("ai", "two") not in keys


async def test_a_key_the_store_cannot_read_is_a_problem_in_the_models(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="local", plugin="fake", options={"url": DEFAULT_URL}, api_key=SecretStr("sk-1")
            )
        )

        async def refuse(model: object, store: object) -> object:
            raise SecretStoreError("the store is locked")

        monkeypatch.setattr("udl.plugins.ai.providers.load_secrets", refuse)
        listed = await service.list_ai_models(ListAIModelsRequest(provider="local"))

    assert listed.models == []
    assert listed.problems
    assert "locked" in listed.problems[0]


async def test_a_provider_set_again_without_a_key_keeps_no_key(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="local", plugin="fake", options={"url": DEFAULT_URL}, api_key=SecretStr("sk-1")
            )
        )
        info = await service.set_ai_provider(
            SetAIProviderRequest(name="local", plugin="fake", options={"url": DEFAULT_URL})
        )
        kept = await service.secrets.get(SecretRef.of("ai", "providers", "local", "api_key"))

    # (A set replaces the provider, its key included: nothing is left in the store for it.)
    assert info.options.get("api_key") is None
    assert kept is None


async def test_a_provider_whose_plugin_is_gone_is_listed_with_what_udl_found(
    harness: Harness,
) -> None:
    # (A record that is there, its plugin since uninstalled: the list says so, and never fails.)
    async with harness.service() as service:
        await service.db.upsert_record(AIProviderConnection(name="gone", plugin="nowhere"))
        listed = await service.list_ai_providers(ListAIProvidersRequest())

    health = listed.providers[0].health
    assert health is not None
    assert not health.ok
    assert health.problems is not None
    assert "not a plugin" in health.problems[0]


async def test_a_provider_whose_options_are_not_its_plugin_s_is_listed_with_why(
    harness: Harness,
) -> None:
    # (Its options were written by hand, or by another plugin: udl says why it cannot ask it.)
    async with harness.service() as service:
        await service.db.upsert_record(
            AIProviderConnection(name="odd", plugin="fake", options={"nope": 1})
        )
        listed = await service.list_ai_providers(ListAIProvidersRequest())

    health = listed.providers[0].health
    assert health is not None
    assert not health.ok
    assert health.problems is not None
    assert "nope" in health.problems[0]


async def test_deleting_a_provider_forgets_its_key(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="local",
                plugin="fake",
                options={"url": DEFAULT_URL},
                api_key=SecretStr("sk-secret"),
            )
        )
        deleted = await service.delete_ai_provider(AIProviderRequest(provider="local"))
        with pytest.raises(DoesNotExist):
            await service.delete_ai_provider(AIProviderRequest(provider="local"))

    assert deleted.deleted is True
    assert await harness.secrets.get(SecretRef.of("ai", "providers", "local", "api_key")) is None


async def test_a_provider_s_models_are_asked_of_it(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(name="local", plugin="fake", options={"url": DEFAULT_URL})
        )
        listed = await service.list_ai_models(ListAIModelsRequest(provider="local"))

    assert [one.name for one in listed.models] == [one.name for one in FAKE_MODELS]
    assert listed.models[0].provider == "local"
    assert listed.models[0].context_length == 8192
    assert listed.models[0].tools is True


async def test_every_provider_s_models_are_listed_when_none_is_named(harness: Harness) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(name="one", plugin="fake", options={"url": DEFAULT_URL})
        )
        await service.set_ai_provider(
            SetAIProviderRequest(name="two", plugin="fake", options={"url": DEFAULT_URL})
        )
        listed = await service.list_ai_models(ListAIModelsRequest())

    assert [one.provider for one in listed.models] == ["one", "one", "two", "two"]
    assert listed.problems == []


async def test_a_provider_that_does_not_answer_is_a_problem_in_the_list(
    harness: Harness,
) -> None:
    async with harness.service() as service:
        await service.set_ai_provider(
            SetAIProviderRequest(
                name="down", plugin="fake", options={"url": DEFAULT_URL, "down": True}
            )
        )
        await service.set_ai_provider(
            SetAIProviderRequest(name="up", plugin="fake", options={"url": DEFAULT_URL})
        )
        listed = await service.list_ai_models(ListAIModelsRequest())

    assert [one.provider for one in listed.models] == ["up", "up"]
    assert len(listed.problems) == 1
    assert listed.problems[0].startswith("down: ")

"""
----------------
- providers.py -
----------------

The AI providers udl is set up with (17.9a): adding or changing one (its key kept in the secret
store, and never in the record), listing them with their health, deleting one (and forgetting its
key), and asking one for its models.

A connection is udl.plugins.ai.base's AIProviderConnection; this module is the one place that
makes a provider out of one.
"""

# System Imports
import asyncio
import logging
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import TYPE_CHECKING

# Package Imports
from pydantic import ValidationError

# Local Imports
from udl.core.remembered import ReadFailed
from udl.db.records import RecordQuery
from udl.errors import ConfigError, DoesNotExist, PluginError, SecretStoreError, UDLError
from udl.plugins.ai.base import (
    AIProviderConnection,
    AnAI,
    ChatChunk,
    ChatRequest,
    ChatResponse,
    ModelInfo,
    ProviderHealth,
)
from udl.plugins.ai.models import (
    AIModel,
    AIModelList,
    AIProviderInfo,
    AIProviderList,
    ListAIModelsRequest,
    SetAIProviderRequest,
)
from udl.plugins.registry import AI
from udl.plugins.secrets.base import SecretRef, load_secrets, store_secrets

if TYPE_CHECKING:
    from udl.core.service import UDLService

__all__ = ["AIProviders"]

log = logging.getLogger(__name__)

MODELS_TTL = timedelta(minutes=10)
"""How long a provider's models are remembered (45.38)."""


def _ref(name: str) -> SecretRef:
    """Where a provider's secrets are kept (`ai/providers/<name>/…`)."""
    return SecretRef.of("ai", "providers", name)


class AIProviders:
    """The AI providers udl is set up with, and what they say of themselves."""

    def __init__(self, service: UDLService) -> None:
        self._service = service

    async def listed(self) -> AIProviderList:
        """Every provider, by name, each with its health (a provider that cannot be asked is
        listed with what it said, never left out)."""
        found = await self._service.db.list_records(AIProviderConnection, RecordQuery())
        # (One at a time they would wait for the sum of their timeouts: a provider that is down
        # would hold up every row after it. `_health` never raises, so they can be asked together.)
        healths = await asyncio.gather(*(self._health(one) for one in found))
        return AIProviderList(
            providers=[
                AIProviderInfo.of(one, health=health)
                for one, health in zip(found, healths, strict=True)
            ]
        )

    async def set(self, request: SetAIProviderRequest) -> AIProviderInfo:
        """Add the provider `request.name` names, or change the one that is there: its options
        are its plugin's, its key is kept in the secret store (a reference in its place), and its
        plugin is asked whether the options are ones it can use, before anything is saved."""
        provider = self._plugin(request.plugin)
        given = dict(request.options)
        if request.api_key is not None:
            # (The key's own field: the CLI asks for it hidden, so it is never in a command line.)
            given["api_key"] = request.api_key.get_secret_value()
        options = provider.options_of(given)
        made = self._make(provider, options)
        made.check()
        kept = await store_secrets(options, self._service.secrets, _ref(request.name))
        connection = AIProviderConnection(
            name=request.name,
            description=request.description,
            plugin=request.plugin,
            options=kept.model_dump(mode="json", exclude_none=True),
            default_model=request.default_model,
            max_concurrent=request.max_concurrent,
            enabled=request.enabled,
        )
        found = await self._service.db.list_records(
            AIProviderConnection, RecordQuery(where={"name": request.name}, limit=1)
        )
        if found:
            connection = connection.model_copy(update={"id": found[0].id})
        saved = await self._service.db.upsert_record(connection)
        self._service.memory.forget("ai", saved.name)
        if "api_key" not in kept.model_dump(mode="json", exclude_none=True):
            # (A set replaces the provider, its key included: a key it had is not left behind in
            # the store with nothing pointing at it.)
            await self._service.secrets.delete_prefix(_ref(request.name))
        log.info("Saved the AI provider %s (%s)", saved.name, saved.plugin)
        return AIProviderInfo.of(saved)

    async def delete(self, name: str) -> bool:
        """Delete the provider `name` and forget its secrets. Raises DoesNotExist for one there
        is not."""
        found = await self._service.db.list_records(
            AIProviderConnection, RecordQuery(where={"name": name}, limit=1)
        )
        if not found:
            raise DoesNotExist(
                f"There is no AI provider called {name!r}",
                hint="`udl ai providers list` has the ones there are.",
            )
        deleted = await self._service.db.delete_record(AIProviderConnection, found[0].id)
        await self._service.secrets.delete_prefix(_ref(name))
        self._service.memory.forget("ai", name)
        return deleted

    async def models(self, request: ListAIModelsRequest) -> AIModelList:
        """The models `request.provider` has, or every provider's when none is named. A provider
        that cannot be asked is a problem in the answer, not the answer's failure."""
        found = await self._connections(request.provider)
        answers = await asyncio.gather(
            *(
                self._service.memory.ai.read(
                    ("ai", connection.name),
                    lambda one=connection: self._ask_models(one),
                    ttl=MODELS_TTL,
                    fresh=request.fresh,
                )
                for connection in found
            )
        )
        listed: list[AIModel] = []
        problems: list[str] = []
        renewing = False
        for connection, answer in zip(found, answers, strict=True):
            renewing = renewing or answer.renewing
            if answer.problem is not None:
                problems.append(f"{connection.name}: {answer.problem}")
            if answer.value is not None:
                listed.extend(
                    AIModel(
                        provider=connection.name,
                        name=one.name,
                        size=one.size,
                        context_length=one.context_length,
                        tools=one.tools,
                    )
                    for one in answer.value
                )
        return AIModelList(models=listed, problems=problems, renewing=renewing)

    async def _ask_models(self, connection: AIProviderConnection) -> list[ModelInfo]:
        """Ask `connection` for its models; a failure is the problem memory keeps."""
        try:
            return await (await self._ready(connection)).models()
        except (UDLError, PluginError, ValidationError, SecretStoreError) as error:
            log.warning("The AI provider %s could not be asked: %s", connection.name, error)
            raise ReadFailed(str(error) or "it failed without saying why") from error

    # -- what makes a provider out of a connection ---------------------------------------------

    def _plugin(self, name: str) -> type[AnAI]:
        """The provider plugin called `name`. Raises ConfigError for one udl does not have."""
        try:
            return self._service.registry.get(AI, name)
        except PluginError as error:
            raise ConfigError(
                f"{name!r} is not a plugin udl has",
                hint="`udl plugins list` has the AI providers udl is set up with.",
            ) from error

    def _make(self, provider: type[AnAI], options: object) -> AnAI:
        """`provider` made with `options` (its own options model's), and udl's HTTP client and
        clock."""
        return provider(options, http=self._service.http, clock=self._service.clock)

    async def _ready(self, connection: AIProviderConnection) -> AnAI:
        """The provider `connection` names, made with its options as it is used: its key read
        from the store (or resolved), never the reference. Raises ConfigError when its options
        are not its plugin's."""
        provider = self._plugin(connection.plugin)
        options = await load_secrets(provider.options_of(connection.options), self._service.secrets)
        self._service.require_local_for(provider, options)
        return self._make(provider, options)

    async def chat(self, provider: str, request: ChatRequest) -> ChatResponse:
        """Ask the AI provider called `provider` one chat request (66.2)."""
        found = await self._connections(provider)
        return await (await self._ready(found[0])).chat(request)

    async def stream(self, provider: str, request: ChatRequest) -> AsyncIterator[ChatChunk]:
        """Ask the AI provider called `provider` one chat request, streamed (66.3)."""
        found = await self._connections(provider)
        async for chunk in (await self._ready(found[0])).stream(request):
            yield chunk

    async def local_for(self, name: str) -> bool | None:
        """Whether the provider called `name` starts a program on this machine (True), runs
        elsewhere (False), or udl cannot tell (None)."""
        try:
            found = await self._connections(name)
            connection = found[0]
            provider = self._plugin(connection.plugin)
            options = await load_secrets(
                provider.options_of(connection.options), self._service.secrets
            )
        except UDLError, PluginError, ValidationError, SecretStoreError:
            return None
        return provider.local_for(options)

    async def _health(self, connection: AIProviderConnection) -> ProviderHealth | None:
        """Whether `connection` answers, or None when udl cannot even make it (its plugin is
        gone, or its options are not its plugin's: the list says so, and never fails)."""
        try:
            return await (await self._ready(connection)).health()
        except (UDLError, PluginError, ValidationError, SecretStoreError) as error:
            log.warning("The AI provider %s could not be asked: %s", connection.name, error)
            return ProviderHealth(ok=False, problems=[str(error)])

    async def _connections(self, name: str | None) -> list[AIProviderConnection]:
        """The connections `name` names (every enabled one when it is None). Raises DoesNotExist
        for one there is not."""
        if name is None:
            found = await self._service.db.list_records(AIProviderConnection, RecordQuery())
            return sorted((one for one in found if one.enabled), key=lambda one: one.name)
        found = await self._service.db.list_records(
            AIProviderConnection, RecordQuery(where={"name": name}, limit=1)
        )
        if not found:
            raise DoesNotExist(
                f"There is no AI provider called {name!r}",
                hint="`udl ai providers list` has the ones there are.",
            )
        return found

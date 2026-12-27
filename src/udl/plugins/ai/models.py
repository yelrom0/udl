"""
-------------
- models.py -
-------------

The AI provider operations' requests and responses (17.9a): which providers udl is set up with,
adding or changing one, deleting one, and the models a provider has.

A connection's key is never in them: `options` holds where udl keeps it (a reference), and the
record itself is udl.plugins.ai.base's AIProviderConnection.
"""

# System Imports
from typing import Annotated, Self

# Package Imports
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, SecretStr, StringConstraints

# Local Imports
from udl.core.markdown import Markdown
from udl.core.operations import ui_field
from udl.db.models import JsonObject
from udl.plugins.ai.base import AIProviderConnection, ProviderHealth

type ProviderName = Annotated[str, StringConstraints(min_length=1, max_length=100)]
"""An AI provider, by its name in udl (local, openrouter-main)."""


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)


class ListAIProvidersRequest(_Model):
    """List the AI providers udl is set up with."""


class SetAIProviderRequest(_Model):
    """Add an AI provider, or change the one there with the same name."""

    name: ProviderName = Field(
        json_schema_extra=ui_field(
            label="Name",
            help="What udl calls it (local, openrouter-main): the name a chat's model prefix "
            "and the providers that ask udl for a key use.",
        )
    )
    """Its name in udl."""
    plugin: Annotated[str, StringConstraints(min_length=1)] = Field(
        json_schema_extra=ui_field(
            label="Provider",
            help="Which provider plugin answers for it (openrouter, openai, ollama).",
        )
    )
    """Which provider plugin answers for it (its name, e.g. openrouter)."""
    description: Markdown = ""
    """What it is for."""
    options: JsonObject = Field(
        default_factory=dict,
        json_schema_extra=ui_field(
            label="Options",
            widget="json",
            help="Its plugin's options: its url, and its API key (given as a secret, or as an "
            "`op://` reference: the reference is kept in udl's secret store, and the key itself is "
            "read from 1Password when it is used).",
        ),
    )
    """Its plugin's options, with a secret given as a secret (udl keeps a reference to it)."""
    api_key: SecretStr | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="API key",
            widget="password",
            help="Its key, for a provider that has one: given here it is never in a command line "
            "(the CLI asks for it hidden), and kept in udl's secret store — or, given as an "
            "`op://` reference, kept as the reference and read from 1Password when it is used.",
        ),
    )
    """Its key, when its plugin has one: kept in udl's secret store (a reference in its place).
    Given here rather than in `options`, it is never in a command line."""
    default_model: str | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="Default model",
            help="The model to answer with when a chat names none.",
        ),
    )
    """The model to answer with when one is not named."""
    max_concurrent: PositiveInt = Field(
        default=1,
        json_schema_extra=ui_field(
            label="Chats at once",
            help="How many chats it may answer at once (one GPU runs one model at a time).",
        ),
    )
    """How many chats it may answer at once."""
    enabled: bool = Field(
        default=True,
        json_schema_extra=ui_field(label="Enabled", help="Whether udl may use it."),
    )
    """Whether udl may use it."""


class AIProviderRequest(_Model):
    """An AI provider, by name."""

    provider: ProviderName = Field(
        json_schema_extra=ui_field(
            label="Provider", help="The provider: its name, as list_ai_providers gives it."
        )
    )
    """The provider, by its name in udl."""


class AIProviderInfo(_Model):
    """An AI provider, as it is kept: its options hold where its key is, never the key."""

    name: str
    """Its name in udl."""
    description: Markdown = ""
    """What it is for."""
    plugin: str
    """Which provider plugin answers for it."""
    options: JsonObject = Field(default_factory=dict)
    """Its plugin's options, with a secret as a reference into udl's secret store."""
    default_model: str | None = None
    """The model to answer with when one is not named."""
    max_concurrent: int = 1
    """How many chats it may answer at once."""
    enabled: bool = True
    """Whether udl may use it."""
    health: ProviderHealth | None = None
    """Whether it answers, as asking it found (None when udl did not ask: a set does not)."""

    @classmethod
    def of(cls, connection: AIProviderConnection, *, health: ProviderHealth | None = None) -> Self:
        """`connection`, as an answer: the key's reference is kept, as the record has it."""
        return cls(
            name=connection.name,
            description=connection.description,
            plugin=connection.plugin,
            options=connection.options,
            default_model=connection.default_model,
            max_concurrent=connection.max_concurrent,
            enabled=connection.enabled,
            health=health,
        )


class AIProviderList(_Model):
    """The AI providers udl is set up with, each with its health."""

    providers: list[AIProviderInfo] = Field(default_factory=list[AIProviderInfo])
    """The providers, by name."""


class ListAIModelsRequest(_Model):
    """The models a provider has (every provider's when none is named)."""

    provider: ProviderName | None = Field(
        default=None,
        json_schema_extra=ui_field(
            label="Provider",
            help="The provider to ask (none: every one udl is set up with).",
        ),
    )
    """The provider to ask, by name (None: every one udl is set up with)."""
    fresh: bool = Field(
        default=False,
        json_schema_extra=ui_field(
            label="Read anew",
            help="Ask the providers again instead of answering from what udl remembers.",
        ),
    )
    """Read anew, not from memory (off by default)."""


class AIModel(_Model):
    """A model a provider has, and which provider has it."""

    provider: str
    """The provider it is on, by name."""
    name: str
    """Its name (what a chat's `model` is set to)."""
    size: int | None = None
    """Its size on disk, in bytes, when the provider says."""
    context_length: int | None = None
    """How much text it takes at once, in tokens, when the provider says."""
    tools: bool = False
    """Whether it can be given tools (a chat may call them)."""


class AIModelList(_Model):
    """The models the providers have, and the providers that could not be asked."""

    models: list[AIModel] = Field(default_factory=list[AIModel])
    """Every model, the providers' in name order, each provider's in its own order."""
    problems: list[str] = Field(default_factory=list[str])
    """The providers that could not be asked, and what they said (`down: …`)."""
    renewing: bool = False
    """Whether a newer read is being made behind this answer (the answer is remembered)."""

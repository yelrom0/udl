"""
-------------
- fallback.py -
-------------

44.1: which model an agent runs next when its own is out of quota or gone. The choice is pure:
what is stored (agents, outages and allowances) comes in, and the model to use — or when to wait
— comes out. The dispatcher writes the outages and acts on the choice.
"""

# System Imports
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

# Local Imports
from udl.plugins.runners.base import says_model_gone

__all__ = ["Allowance", "Use", "Wait", "choose", "is_free", "model_gone", "provider_of"]


def model_gone(message: str) -> bool:
    """Whether a harness's failure message says the model itself is gone (44.1)."""
    return says_model_gone(message)


def provider_of(model: str) -> str:
    """The provider prefix of a model id (`openrouter/deepseek/free` gives `openrouter`); empty
    when the id has no prefix (the runner's own default)."""
    return model.split("/", 1)[0] if "/" in model else ""


def is_free(model: str) -> bool:
    """Whether `model` is a free one (its id ends `:free` or `/free`); an empty model is the
    runner's default, which is paid."""
    return bool(model) and model.rsplit(":", 1)[-1].rsplit("/", 1)[-1] == "free"


@dataclass(frozen=True, slots=True)
class Allowance:
    """What is left of a model's allowance today, and when it resets (27.14's allowances)."""

    left: int | None = None
    """Requests left; None: not spent (or not a free allowance)."""
    resets_at: datetime | None = None
    """When the allowance is back, when known."""


@dataclass(frozen=True, slots=True)
class Use:
    """Run this model next."""

    model: str


@dataclass(frozen=True, slots=True)
class Wait:
    """No model is usable until `until`."""

    until: datetime


class _Agent(Protocol):
    """The agent fields the choice reads (a stored or shape Agent)."""

    @property
    def model(self) -> str: ...

    @property
    def fallbacks(self) -> list[str]: ...

    @property
    def fallback_retry(self) -> timedelta: ...


class _Outage(Protocol):
    """A stored outage's fields the choice reads."""

    @property
    def model(self) -> str: ...

    @property
    def until(self) -> datetime: ...


def _allowance(value: Allowance | int | None) -> Allowance:
    """`value` as an `Allowance` (an int is requests left; None is not spent)."""
    if isinstance(value, Allowance):
        return value
    return Allowance(left=value)


def _spent_providers(
    allowances: Mapping[str, Allowance | int | None], candidates: Sequence[str]
) -> tuple[set[str], dict[str, datetime | None], set[str], dict[str, datetime | None]]:
    """Which free providers and paid models are spent, and when each comes back.

    A free allowance is shared by every free model on its provider (27.14): one spent free
    model spends all of that provider's free models. A key may be a model id (the common case)
    or a provider name."""
    free_providers = {provider_of(model) for model in candidates if is_free(model)}
    providers: set[str] = set()
    provider_resets: dict[str, datetime | None] = {}
    models: set[str] = set()
    model_resets: dict[str, datetime | None] = {}
    for key, raw in allowances.items():
        allowance = _allowance(raw)
        if allowance.left is None or allowance.left > 0:
            continue
        if is_free(key):
            provider = provider_of(key)
            providers.add(provider)
            provider_resets[provider] = _earlier(provider_resets.get(provider), allowance.resets_at)
        elif key in free_providers:
            providers.add(key)
            provider_resets[key] = _earlier(provider_resets.get(key), allowance.resets_at)
        else:
            models.add(key)
            model_resets[key] = _earlier(model_resets.get(key), allowance.resets_at)
    return providers, provider_resets, models, model_resets


def _earlier(one: datetime | None, other: datetime | None) -> datetime | None:
    """The earlier of two optional times (the one that is there when the other is not)."""
    if one is None:
        return other
    if other is None:
        return one
    return min(one, other)


def choose(
    agent: _Agent,
    outages: Iterable[_Outage],
    allowances: Mapping[str, Allowance | int | None],
    now: datetime,
) -> Use | Wait:
    """The first of `[agent.model, *agent.fallbacks]` with no live outage and an allowance that
    is not spent; with none left, `Wait` until the earliest time one of them comes back (or the
    agent's `fallback_retry` when no time is known)."""
    candidates = [agent.model, *agent.fallbacks]
    live = {one.model: one.until for one in outages if one.until > now}
    spent_providers, provider_resets, spent_models, model_resets = _spent_providers(
        allowances, candidates
    )
    waits: list[datetime] = []
    for model in candidates:
        if model in live:
            waits.append(live[model])
            continue
        if model in spent_models:
            waits.append(model_resets[model] or now + agent.fallback_retry)
            continue
        if is_free(model) and provider_of(model) in spent_providers:
            provider = provider_of(model)
            waits.append(provider_resets.get(provider) or now + agent.fallback_retry)
            continue
        return Use(model=model)
    return Wait(until=min(waits) if waits else now + agent.fallback_retry)

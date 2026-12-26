"""
--------------------
- model_activity.py -
--------------------

20.12: one place that decides what a model is. A model is its provider and its name: an agent's
`openrouter/deepseek/x` and the provider openrouter's own `deepseek/x` are the same model.
"""

# System Imports
from dataclasses import dataclass


@dataclass(frozen=True)
class ModelRef:
    """A model as its provider and name, the form every comparison uses."""

    provider: str
    name: str


def chat_ref(model: str, provider: str = "") -> ModelRef:
    """The model a chat uses: a provider's own model name with its provider, or a harness's
    model id without one."""
    return model_ref(model, provider or None)


def model_ref(model: str, provider: str | None = None) -> ModelRef:
    """The provider and name of `model`: with `provider` given the model is that provider's own
    name (a leading `provider/` is dropped); without it a model id's first part is its provider,
    and a bare name has no provider."""
    if provider is not None and provider != "":
        prefix = f"{provider}/"
        return ModelRef(provider, model[len(prefix) :] if model.startswith(prefix) else model)
    if "/" in model:
        first, rest = model.split("/", 1)
        return ModelRef(first, rest)
    return ModelRef("", model)

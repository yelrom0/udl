"""
---------
- ai.py -
---------

udl ai: the AI providers udl is set up with, and the models they have. The group's commands
(providers list, providers set, providers rm, models) are made from their operations
(udl.interfaces.adapters.add_commands), shown by these renderers.
"""

# System Imports
from collections.abc import Callable
from typing import Final

# Local Imports
from udl.interfaces.cli import render

RENDERERS: Final[dict[str, Callable[..., None]]] = {
    "list_ai_providers": render.ai_providers,
    "set_ai_provider": render.ai_provider,
    "delete_ai_provider": render.deleted,
    "list_ai_models": render.ai_models,
}
"""How each of the AI providers' commands shows its response, by operation."""

HELPS: Final[dict[str, str]] = {
    "ai": "AI: the providers udl is set up with, and their models.",
    "ai providers": "The AI providers udl is set up with.",
}
"""The ai group's help, and its providers group's."""

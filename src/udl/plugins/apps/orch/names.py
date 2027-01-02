"""
----------------
- names.py -
----------------

People in the orchestrator are written `user:<handle>` (32.8). One module makes that name,
says whether a text is one, and gives its handle. The old `human:<name>` spelling is still
read as the same person, but new names are always written the new way.
"""

# System Imports
from typing import Final

__all__ = [
    "LEGACY_PREFIX",
    "PREFIX",
    "agent_name",
    "handle",
    "is_person",
    "legacy_handle",
    "make",
    "normalize",
]

PREFIX: Final = "user:"
LEGACY_PREFIX: Final = "human:"


def make(handle: str) -> str:
    """A person's name for `handle`."""
    return f"{PREFIX}{handle}"


def is_person(name: str | None) -> bool:
    """Whether `name` is a person's name, in either spelling."""
    if not name:
        return False
    return name.startswith(PREFIX) or name.startswith(LEGACY_PREFIX)


def handle(name: str) -> str | None:
    """The handle of a person's name, or None when `name` is not one."""
    if name.startswith(PREFIX):
        return name[len(PREFIX) :]
    if name.startswith(LEGACY_PREFIX):
        return name[len(LEGACY_PREFIX) :]
    return None


def agent_name(name: str) -> str:
    """`name` unchanged when it can name an agent; refuses a person's spelling, and what says
    who a question is for (45.55)."""
    if is_person(name):
        raise ValueError(
            f"An agent cannot be called {name!r}: names starting with {PREFIX!r} or "
            f"{LEGACY_PREFIX!r} are people's"
        )
    if name == "humans" or name.startswith(("agent:", "role:", "group:")):
        raise ValueError(
            f"An agent cannot be called {name!r}: a question or a to-do is addressed that way"
        )
    return name


def normalize(name: str) -> str:
    """`name` with the old spelling rewritten to the new one; anything else unchanged."""
    if name.startswith(LEGACY_PREFIX):
        return make(name[len(LEGACY_PREFIX) :])
    return name


def legacy_handle(name: str) -> str | None:
    """The handle of an old-spelling name, or None when `name` is not in that spelling."""
    if name.startswith(LEGACY_PREFIX):
        return name[len(LEGACY_PREFIX) :]
    return None

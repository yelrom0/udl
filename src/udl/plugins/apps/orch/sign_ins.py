"""Sign-in choices for agents and sessions (62.12): one place for the list and the next one."""

# System Imports
from datetime import datetime
from typing import TYPE_CHECKING

# Local Imports
from udl.plugins.apps.orch import records as stored

if TYPE_CHECKING:
    from udl.clock import Clock
    from udl.plugins.runners.manage import Harnesses


def sign_ins_of(agent: stored.Agent) -> list[str]:
    """The sign-ins an agent may use, in order (`Default` when none is named)."""
    return list(agent.sign_ins) or ["Default"]


async def _existing(harnesses: Harnesses, agent: stored.Agent) -> list[str]:
    """The sign-ins an agent names that still exist now."""
    names: list[str] = []
    for name in sign_ins_of(agent):
        if await harnesses.has_sign_in(agent.host, agent.runner, name):
            names.append(name)
    return names


async def sign_in_for_new(
    harnesses: Harnesses, clock: Clock, agent: stored.Agent
) -> tuple[str | None, datetime | None]:
    """The first sign-in for a new session that is not out of quota, or None and the
    earliest time one is back (62.12)."""
    now = clock.now()
    waits: list[datetime] = []
    for name in await _existing(harnesses, agent):
        until = harnesses.limited_until(agent.host, agent.runner, name)
        if until is None or until <= now:
            return name, None
        waits.append(until)
    return None, min(waits) if waits else None


async def next_sign_in(
    harnesses: Harnesses, clock: Clock, agent: stored.Agent, current: str
) -> tuple[str | None, datetime | None]:
    """The sign-in a session should use now: `current` while it exists and is not out of
    quota, the next usable one when it is, or None and the earliest time one is back
    (62.12)."""
    now = clock.now()
    names = await _existing(harnesses, agent)
    waits: list[datetime] = []
    if current in names:
        current_until = harnesses.limited_until(agent.host, agent.runner, current)
        if current_until is None or current_until <= now:
            return current, None
        waits.append(current_until)
    for name in names:
        if name == current:
            continue
        until = harnesses.limited_until(agent.host, agent.runner, name)
        if until is None or until <= now:
            return name, None
        waits.append(until)
    return None, min(waits) if waits else None

"""
------------
- serve.py -
------------

udl serve: the API (with the MCP server at /mcp) on Granian. It runs one worker, since the
downloads' state lives in the process; the worker process makes the app from the settings udl
serve started with.
"""

# System Imports
import asyncio
import contextlib
import functools
import importlib
import logging
import signal
from collections.abc import Callable
from typing import Final, Protocol
from urllib.parse import urlsplit

# Package Imports
from fastapi import FastAPI
from granian import Granian
from granian.constants import Interfaces
from granian.log import LogLevels

# Local Imports
from udl.config import Settings
from udl.errors import ConfigError
from udl.interfaces.api.app import create_app, is_local
from udl.interfaces.security import credentialless_is_owner
from udl.log import configure_logging

log = logging.getLogger(__name__)

_GRANIAN_LEVELS: Final[dict[int, LogLevels]] = {-1: LogLevels.warning, 0: LogLevels.info}
stopping_event: asyncio.Event | None = None


class _SignalEvent(Protocol):
    def set(self) -> None: ...


def hook_granian_signals(stopping: asyncio.Event) -> None:
    """Set `stopping` when Granian's worker gets SIGTERM or SIGINT, before Granian waits for
    its open connections to end (42.12).

    Granian has no public worker hook that runs before it drains open connections: `on_shutdown`
    runs in the parent after the workers stop. Its worker installs the loop's SIGINT/SIGTERM
    handlers through the private `granian._signals.set_loop_signals`, which is imported after
    `worker_app` makes the app. So wrap that function here, replacing the loop's handlers with
    one that sets `stopping` and then does what Granian's own handler did (sets its signal
    event). If a future Granian renames it, log a warning rather than refusing to start; the
    test suite fails on the rename."""
    global stopping_event
    try:
        signals = importlib.import_module("granian._signals")
    except ImportError as error:
        log.warning("granian._signals is unavailable; live streams may hold up stopping: %s", error)
        return
    if signals.__dict__.get("_udl_stopping_hooked", False):
        return
    stopping_event = stopping
    name = "set_loop_signals"
    raw = getattr(signals, name, None)
    if raw is None:
        log.warning("granian._signals.%s is missing; live streams may hold up stopping", name)
        return
    original: Callable[[asyncio.AbstractEventLoop], _SignalEvent] = raw

    def set_loop_signals(loop: asyncio.AbstractEventLoop) -> _SignalEvent:
        signal_event = original(loop)

        def tell() -> None:
            if stopping_event is not None:
                stopping_event.set()
            signal_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, tell)
        return signal_event

    signals.__dict__["set_loop_signals"] = set_loop_signals
    signals.__dict__["_udl_stopping_hooked"] = True


def serve(settings: Settings, *, verbosity: int = 0) -> None:
    """Serve the API on api.host and api.port until stopped (Ctrl-C, or SIGTERM)."""
    registry = None
    if settings.hub.enabled:
        from udl.hub.init import require_hub_ready
        from udl.plugins.registry import PluginRegistry

        registry = PluginRegistry.discover(settings.plugin_dirs)
        asyncio.run(require_hub_ready(settings, registry))
    api = settings.api
    public = settings.public_url
    if public is not None:
        host = urlsplit(public).hostname or ""
        if not is_local(host) and api.api_key is None:
            from udl.hub.init import has_active_hub_admin

            hub_admin = registry is not None and asyncio.run(
                has_active_hub_admin(settings, registry)
            )
            if not hub_admin:
                raise ConfigError(
                    f"udl serve will not answer the public_url {public} without api.api_key",
                    hint="Set api.api_key in the config, or create an active hub admin: behind "
                    "a proxy, anyone who finds the public URL would otherwise be the owner.",
                )
    if not is_local(api.host) and credentialless_is_owner(settings):
        log.warning(
            "udl serve answers other machines on %s, and api.api_key is not set: anyone who "
            "can reach it can download with it",
            api.host,
        )
    server = Granian(
        "udl.interfaces.api.app:create_app",  # (its process's name: the loader makes the app)
        address=api.host,
        port=api.port,
        interface=Interfaces.ASGI,
        workers=1,
        log_level=_GRANIAN_LEVELS.get(max(verbosity, -1), LogLevels.debug),
        log_access=verbosity >= 1,
    )
    server.serve(
        target_loader=functools.partial(worker_app, settings, verbosity), wrap_loader=False
    )


def worker_app(settings: Settings, verbosity: int) -> FastAPI:
    """The app, made in Granian's worker process."""
    configure_logging(verbosity)
    stopping = asyncio.Event()
    hook_granian_signals(stopping)
    return create_app(settings, stopping=stopping)

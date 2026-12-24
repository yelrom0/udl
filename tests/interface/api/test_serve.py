"""
-----------------
- test_serve.py -
-----------------

udl serve: the API on Granian, with one worker, whose process makes the app from udl serve's
settings (Granian is stood in for here; tests/integration/test_servers.py runs the real one)
"""

# System Imports
import asyncio
import logging
import os
import signal
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

# Package Imports
import pytest
from fastapi import FastAPI
from granian import _signals
from granian.constants import Interfaces
from pydantic import SecretStr

# Local Imports
from support.cli import CLI
from support.granian import FakeGranian
from support.interfaces import Harness
from udl.config import APISettings, Settings
from udl.interfaces.api import serve


@pytest.fixture(autouse=True)
def granian(monkeypatch: pytest.MonkeyPatch) -> type[FakeGranian]:
    FakeGranian.made = []
    monkeypatch.setattr(serve, "Granian", FakeGranian)
    # (The fixture is autouse, so every test in this module gets this restored even when it
    # does not ask for `granian`; `hook_granian_signals` sets the module global.)
    monkeypatch.setattr(serve, "stopping_event", None)
    monkeypatch.setitem(vars(_signals), "set_loop_signals", vars(_signals)["set_loop_signals"])
    monkeypatch.setitem(vars(_signals), "_udl_stopping_hooked", False)
    return FakeGranian


def test_serving_runs_one_granian_worker_on_api_host_and_port(granian: type[FakeGranian]) -> None:
    serve.serve(Settings(api=APISettings(host="127.0.0.2", port=9000)))

    [server] = granian.made
    assert server.options["address"] == "127.0.0.2"
    assert server.options["port"] == 9000
    assert server.options["interface"] is Interfaces.ASGI
    assert server.options["workers"] == 1
    assert server.wrap_loader is False


def test_the_worker_makes_the_app_from_the_settings(granian: type[FakeGranian]) -> None:
    settings = Settings(api=APISettings(api_key=SecretStr("s3cret")))
    serve.serve(settings, verbosity=1)

    [server] = granian.made
    assert server.loader is not None
    app = server.loader()
    assert isinstance(app, FastAPI)
    assert app.state.settings == settings
    assert logging.getLogger("udl").level == logging.INFO  # (-v)
    assert server.options["log_access"] is True


def test_granian_still_has_the_signal_hook_udl_wraps() -> None:
    assert callable(getattr(_signals, "set_loop_signals", None))


def test_a_missing_granian_signal_hook_is_a_warning_not_a_start_failure(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setitem(sys.modules, "granian._signals", ModuleType("granian._signals"))

    app = serve.worker_app(Settings(), 0)

    assert isinstance(app, FastAPI)
    assert any("set_loop_signals" in record.message for record in caplog.records)
    assert isinstance(app.state.stopping, asyncio.Event)


def test_a_missing_granian_signals_module_is_a_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setitem(sys.modules, "granian._signals", None)

    stopping = asyncio.Event()
    serve.hook_granian_signals(stopping)

    assert any("granian._signals is unavailable" in record.message for record in caplog.records)
    assert stopping.is_set() is False


class _SignalEvent:
    def __init__(self) -> None:
        self.was_set = False

    def set(self) -> None:
        self.was_set = True


class _FakeSignals(ModuleType):
    set_loop_signals: Callable[[asyncio.AbstractEventLoop], _SignalEvent]

    def __init__(
        self, set_loop_signals: Callable[[asyncio.AbstractEventLoop], _SignalEvent]
    ) -> None:
        super().__init__("granian._signals")
        self.set_loop_signals = set_loop_signals


async def test_the_signal_hook_sets_stopping_and_granians_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signal_event = _SignalEvent()
    called: list[asyncio.AbstractEventLoop] = []

    def original(loop: asyncio.AbstractEventLoop) -> _SignalEvent:
        called.append(loop)
        return signal_event

    fake = _FakeSignals(original)
    monkeypatch.setitem(sys.modules, "granian._signals", fake)
    stopping = asyncio.Event()
    serve.hook_granian_signals(stopping)
    loop = asyncio.get_running_loop()
    result = fake.set_loop_signals(loop)
    assert result is signal_event
    assert called == [loop]
    old_term = signal.getsignal(signal.SIGTERM)
    old_int = signal.getsignal(signal.SIGINT)
    try:
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.05)
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
        loop.remove_signal_handler(signal.SIGINT)
        signal.signal(signal.SIGTERM, old_term)
        signal.signal(signal.SIGINT, old_int)
    assert stopping.is_set()
    assert signal_event.was_set


async def test_a_second_signal_hook_call_is_a_no_op(monkeypatch: pytest.MonkeyPatch) -> None:
    signal_event = _SignalEvent()
    fake = _FakeSignals(lambda loop: signal_event)
    monkeypatch.setitem(sys.modules, "granian._signals", fake)
    first = asyncio.Event()
    serve.hook_granian_signals(first)
    wrapped = fake.set_loop_signals
    second = asyncio.Event()
    serve.hook_granian_signals(second)
    assert fake.set_loop_signals is wrapped
    assert serve.stopping_event is first
    assert second.is_set() is False


def test_serving_beyond_localhost_without_an_api_key_warns(
    granian: type[FakeGranian], caplog: pytest.LogCaptureFixture
) -> None:
    serve.serve(Settings(api=APISettings(host="0.0.0.0")))  # noqa: S104
    serve.serve(Settings(api=APISettings(host="0.0.0.0", api_key=SecretStr("k"))))  # noqa: S104
    serve.serve(Settings())

    assert [r.message for r in caplog.records if r.levelno == logging.WARNING] == [
        "udl serve answers other machines on 0.0.0.0, and api.api_key is not set: anyone who "
        "can reach it can download with it"
    ]


def test_udl_serve_serves_with_the_settings_it_was_given(
    granian: type[FakeGranian], tmp_path: Path
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("max_per_site = 7\n[api]\nport = 9001\n")
    cli = CLI(Harness(tmp_path))

    default = cli("--config", config, "serve")
    chosen = cli("--config", config, "serve", "--host", "::1", "--port", "9002")

    assert (default.exit_code, chosen.exit_code) == (0, 0)
    first, second = granian.made
    assert (first.options["address"], first.options["port"]) == ("127.0.0.1", 9001)
    assert (second.options["address"], second.options["port"]) == ("::1", 9002)
    assert second.loader is not None
    assert second.loader().state.settings.max_per_site == 7


def test_udl_serve_with_a_bad_port_is_a_usage_error(tmp_path: Path) -> None:
    assert CLI(Harness(tmp_path))("serve", "--port", "0").exit_code == 2


def test_udl_serve_with_a_public_url_and_no_api_key_is_a_usage_error(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    config.write_text('[web]\npublic_url = "https://hub.example.com"\n')
    result = CLI(Harness(tmp_path))("--config", config, "serve")
    assert result.exit_code == 2
    assert "api.api_key" in result.output

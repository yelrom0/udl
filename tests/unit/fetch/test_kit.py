"""
---------------
- test_kit.py -
---------------

`LazyBrowser`: the browser is made when first wanted, and a close for good (udl stopping) leaves
nothing that can make a fresh one.
"""

# System Imports
import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

# Package Imports
import pytest

# Local Imports
from udl.clock import SystemClock
from udl.config import FetchSettings
from udl.errors import ToolUnavailable
from udl.fetch.kit import LazyBrowser
from udl.plugins.downloaders.base import CancelToken


def _browser(tmp_path: Path) -> LazyBrowser:
    """A browser on a profile of the test's own (no Chromium is opened by making it)."""
    return LazyBrowser(tmp_path / "profile", FetchSettings(), SystemClock())


async def test_a_close_does_not_refuse_a_later_tab(tmp_path: Path) -> None:
    """(The challenge window's close: the lane closes, but a tab may still come.)"""
    browser = _browser(tmp_path)

    await browser.close()

    await browser.lane()
    await browser.close()


async def test_a_close_for_good_refuses_a_later_tab(tmp_path: Path) -> None:
    """(udl stopping: nothing opens a fresh lane — and Chromium — after the close.)"""
    browser = _browser(tmp_path)

    await browser.close(closing=True)

    with pytest.raises(ToolUnavailable):
        await browser.lane()


async def test_a_lane_asked_for_while_the_shared_one_closes_waits_for_the_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.fetch import kit

    close_started = asyncio.Event()
    release = asyncio.Event()
    lanes: list[Any] = []
    events: list[str] = []

    class FakeLane:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            lanes.append(self)

        async def close(self, *, closing: bool = False) -> None:
            events.append("close-start")
            close_started.set()
            await release.wait()
            events.append("close-end")

        @asynccontextmanager
        async def tab(self, *, headers: Any, cancel: Any) -> AsyncGenerator[object]:
            events.append("tab")
            yield object()

    class FakeBrowser:
        BrowserLane = FakeLane

    monkeypatch.setattr(kit, "_browser_module", lambda: FakeBrowser)
    first = LazyBrowser(tmp_path / "profile", FetchSettings(), SystemClock())
    second = LazyBrowser(tmp_path / "profile", FetchSettings(), SystemClock())
    try:
        lane = await first.lane()
        closing = asyncio.create_task(first.close(closing=True))
        await close_started.wait()

        async def join_second() -> object:
            return await second.lane()

        joining = asyncio.create_task(join_second())
        await asyncio.sleep(0)
        assert not joining.done()
        release.set()
        await closing
        fresh = await joining
        assert fresh is not lane
        assert len(lanes) == 2

        async def use_second() -> None:
            async with second.tab(headers={}, cancel=CancelToken()):
                events.append("tab-body")

        using = asyncio.create_task(use_second())
        await using
        assert events == ["close-start", "close-end", "tab", "tab-body"]
    finally:
        release.set()
        await first.close()
        await second.close()


async def test_two_tabs_of_one_browser_joining_during_a_close_share_one_fresh_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.fetch import kit

    close_started = asyncio.Event()
    release = asyncio.Event()
    lanes: list[Any] = []
    events: list[str] = []

    class FakeLane:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            lanes.append(self)

        async def close(self, *, closing: bool = False) -> None:
            close_started.set()
            await release.wait()

        @asynccontextmanager
        async def tab(self, *, headers: Any, cancel: Any) -> AsyncGenerator[object]:
            events.append("tab")
            yield object()

    class FakeBrowser:
        BrowserLane = FakeLane

    monkeypatch.setattr(kit, "_browser_module", lambda: FakeBrowser)
    first = LazyBrowser(tmp_path / "profile", FetchSettings(), SystemClock())
    second = LazyBrowser(tmp_path / "profile", FetchSettings(), SystemClock())
    try:
        await first.lane()
        closing = asyncio.create_task(first.close(closing=True))
        await close_started.wait()

        async def use_tab() -> None:
            async with second.tab(headers={}, cancel=CancelToken()):
                events.append("tab-body")

        tabs = [asyncio.create_task(use_tab()), asyncio.create_task(use_tab())]
        await asyncio.sleep(0)
        assert len(lanes) == 1
        release.set()
        await closing
        await asyncio.gather(*tabs)
        assert len(lanes) == 2
        assert events == ["tab", "tab-body", "tab", "tab-body"]
        await second.close()
        assert not kit._SHARED_LANES  # pyright: ignore[reportPrivateUsage]
    finally:
        release.set()
        await first.close()
        await second.close()

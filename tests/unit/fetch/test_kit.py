"""
---------------
- test_kit.py -
---------------

`LazyBrowser`: the browser is made when first wanted, and a close for good (udl stopping) leaves
nothing that can make a fresh one.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from udl.clock import SystemClock
from udl.config import FetchSettings
from udl.errors import ToolUnavailable
from udl.fetch.kit import LazyBrowser


def _browser(tmp_path: Path) -> LazyBrowser:
    """A browser on a profile of the test's own (no Chromium is opened by making it)."""
    return LazyBrowser(tmp_path / "profile", FetchSettings(), SystemClock())


async def test_a_close_does_not_refuse_a_later_tab(tmp_path: Path) -> None:
    """(The challenge window's close: the lane closes, but a tab may still come.)"""
    browser = _browser(tmp_path)

    await browser.close()

    browser.lane()
    await browser.close()


async def test_a_close_for_good_refuses_a_later_tab(tmp_path: Path) -> None:
    """(udl stopping: nothing opens a fresh lane — and Chromium — after the close.)"""
    browser = _browser(tmp_path)

    await browser.close(closing=True)

    with pytest.raises(ToolUnavailable):
        browser.lane()

"""
------------------------
- test_placeholders.py -
------------------------

A placeholder page shows what works today (24.10): the generated page's section for its area —
its operations, drawn in place — with one line saying what the dedicated page will add and a link
to the task that replaces it, named as the task (`19.2`), never as "Phase 19".
"""

# System Imports
from pathlib import Path
from typing import Final

# Package Imports
import pytest

ROOT: Final = Path(__file__).resolve().parents[3]
"""The checkout's root."""

AREAS: Final = {
    "downloads": ("Downloads", "19.2"),
    "sites": ("Sites", "19.3"),
    "chains": ("Chains", "19.4"),
    "databases": ("Databases", "19.5"),
    "events": ("Events", "20.1"),
    "subscriptions": ("Subscriptions", "20.2"),
    "actions": ("Actions", "20.3"),
    "runs": ("Runs", "20.3"),
    "schedules": ("Schedules", "20.4"),
    "ai": ("AI", "20.5"),
    "accounts": ("Accounts", "20.6"),
    "settings": ("Settings", "19.5"),
}
"""Each placeholder route: its title and the task that replaces it (19.x, 20.x, in udl)."""


def source(route: str) -> str:
    """A route's source, whether it is a folder's index or a file of its own."""
    folder = ROOT / "web" / "packages" / "shell" / "src" / "routes" / route
    if folder.is_dir():
        return (folder / "index.tsx").read_text()
    return (ROOT / "web" / "packages" / "shell" / "src" / "routes" / f"{route}.tsx").read_text()


@pytest.mark.parametrize(("route", "task"), [(name, one[1]) for name, one in AREAS.items()])
def test_a_placeholder_names_the_task_that_replaces_it(route: str, task: str) -> None:
    """(No stale phase words: the page names the task, so it stays right as the plan moves.)"""
    said = source(route)
    assert f'task="{task}"' in said
    assert "Phase 19" not in said
    assert "Phase 20" not in said
    assert f'title="{AREAS[route][0]}"' in said


def test_every_placeholder_shows_its_areas_operations() -> None:
    """(Each placeholder draws the generated section for its area, in place: its own operations.)"""
    for route in AREAS:
        said = source(route)
        assert "AreaSection" in said, route
        assert "operations={" in said, route


def test_each_area_names_its_own_operations() -> None:
    """(24.10's review: Downloads shows the download ones, not the whole of udl's.)"""
    downloads = source("downloads")
    assert '"list_downloads"' in downloads
    assert '"list_schedules"' not in downloads
    schedules = source("schedules")
    assert '"list_schedules"' in schedules
    assert '"list_downloads"' not in schedules

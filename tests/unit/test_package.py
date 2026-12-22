"""
-------------------
- test_package.py -
-------------------

Package-wide checks: every module in udl can be imported
"""

# System Imports
import importlib
import pkgutil
import tomllib
from pathlib import Path

# Package Imports
import pytest

# Local Imports
import udl

ROOT = Path(__file__).resolve().parents[2]


def _module_names() -> list[str]:
    found = [module.name for module in pkgutil.walk_packages(udl.__path__, prefix="udl.")]
    return ["udl", *sorted(found)]


@pytest.mark.parametrize("name", _module_names())
def test_module_imports(name: str) -> None:
    importlib.import_module(name)


def test_greenlet_is_a_main_dependency() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert any(requirement.startswith("greenlet") for requirement in project["dependencies"])

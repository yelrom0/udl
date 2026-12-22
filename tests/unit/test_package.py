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
from packaging.requirements import Requirement
from packaging.version import Version

# Local Imports
import udl


def _module_names() -> list[str]:
    found = [module.name for module in pkgutil.walk_packages(udl.__path__, prefix="udl.")]
    return ["udl", *sorted(found)]


@pytest.mark.parametrize("name", _module_names())
def test_module_imports(name: str) -> None:
    importlib.import_module(name)


ROOT = Path(__file__).resolve().parents[2]


def _dependencies() -> dict[str, Requirement]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    return {
        requirement.name: requirement
        for requirement in (Requirement(text) for text in data["project"]["dependencies"])
    }


def _locked_version(name: str) -> Version:
    data = tomllib.loads((ROOT / "uv.lock").read_text())
    found = [package["version"] for package in data["package"] if package["name"] == name]
    assert len(found) == 1
    return Version(found[0])


def test_dependency_bounds_refuse_the_fastapi_opentelemetry_break() -> None:
    dependencies = _dependencies()

    assert "opentelemetry-api" in dependencies
    assert "fastapi" in dependencies
    opentelemetry = dependencies["opentelemetry-api"].specifier
    fastapi = dependencies["fastapi"].specifier

    # The locked versions are inside both ranges.
    assert opentelemetry.contains(_locked_version("opentelemetry-api"))
    assert fastapi.contains(_locked_version("fastapi"))

    # FastAPI 0.165.2 is the first release that works with opentelemetry-api 1.46.0; earlier
    # versions call get_logger positionally and fail on every request.
    assert fastapi.contains(Version("0.165.2"))
    assert not fastapi.contains(Version("0.165.1"))
    assert opentelemetry.contains(Version("1.46.0"))

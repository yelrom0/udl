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
import yaml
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


def _locked_web_versions(name: str) -> list[Version]:
    # (pnpm's lock file is two YAML documents: its own tools', then the workspace's.)
    documents = yaml.safe_load_all((ROOT / "web" / "pnpm-lock.yaml").read_text())
    keys = [key for document in documents for key in document.get("packages", {})]
    return [Version(key.rpartition("@")[2]) for key in keys if key.rpartition("@")[0] == name]


def test_fastapi_floor_refuses_the_opentelemetry_break() -> None:
    dependencies = _dependencies()

    assert "fastapi" in dependencies
    assert "opentelemetry-api" not in dependencies
    fastapi = dependencies["fastapi"].specifier

    # The locked version is inside the range.
    assert fastapi.contains(_locked_version("fastapi"))

    # FastAPI 0.165.2 is the first release that works with opentelemetry-api 1.46.0; earlier
    # versions call get_logger positionally and fail on every request.
    assert fastapi.contains(Version("0.165.2"))
    assert not fastapi.contains(Version("0.165.1"))


# The first release without the known vulnerabilities each had (61.1). Most are brought in by
# another package, so only the lock files hold them back from an older one.
@pytest.mark.parametrize(
    ("name", "fixed"),
    [
        ("certifi", "2026.10.19"),  # CVE-2026-144304 (2026.10.18 fixed it, .19 is its correction)
        ("dnspython", "2.9.2"),  # CVE-2026-128089
        ("filelock", "4.3.0"),  # CVE-2026-112940, CVE-2026-144405 and some forty more
        ("lxml-html-clean", "0.4.7"),  # CVE-2026-141555, CVE-2026-141556
        ("opentelemetry-api", "1.45.2"),  # CVE-2026-126360
        ("soupsieve", "4.0.0"),  # CVE-2026-126190
    ],
)
def test_the_lock_holds_the_fixed_version(name: str, fixed: str) -> None:
    assert _locked_version(name) >= Version(fixed)


@pytest.mark.parametrize(("name", "fixed"), [("dompurify", "3.5.0")])  # CVE-2026-144292
def test_the_web_lock_holds_the_fixed_version(name: str, fixed: str) -> None:
    versions = _locked_web_versions(name)

    assert versions
    assert min(versions) >= Version(fixed)

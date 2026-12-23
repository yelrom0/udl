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
        ("opentelemetry-api", "1.45.2"),  # CVE-2026-126360
        # (61.2: published by the packages' own repositories, days or weeks before the global
        # databases listed them. Each is locked at the first version with every fix.)
        ("asyncssh", "2.25.0"),  # GHSA-fc6g-2vwf-pcv6 and some thirty more (the tests only)
        ("dateparser", "1.5.1"),  # GHSA-5g92-f88x-gwj5 and eight more
        ("granian", "2.8.6"),  # GHSA-58xq-375p-x9cm, GHSA-vxg4-47v8-5phf
        ("httpx2", "2.18.0"),  # CVE-2026-132651, CVE-2026-140868, CVE-2026-142020
        # GHSA-59qx-3jjv-x996 (whose fix in 6.2.0 was incomplete), GHSA-27mw-m39x-fm32 and two more.
        ("lxml", "6.2.1"),
        ("lxml-html-clean", "0.4.8"),  # GHSA-2vjc-hhrc-5c47 and five more
        ("platformdirs", "4.14.8"),  # GHSA-pcvr-9h68-jv86, GHSA-ggmg-qh8f-3rmp and more
        # CVE-2026-133424, CVE-2026-133429 (fixed in 2.14.2, whose jiter had memory issues until
        # 2.14.4).
        ("pydantic", "2.14.4"),
        ("pymongo", "4.20.3"),  # CVE-2026-135146, CVE-2026-135898, CVE-2026-149921
        ("python-multipart", "0.0.36"),  # CVE-2026-149228, CVE-2026-154331, CVE-2026-154999
        ("soupsieve", "4.1.6"),  # GHSA-5c98-gc4v-vm2w
        ("sqlalchemy", "2.1.10"),  # GHSA-r8f3-r58r-x62g
        ("starlette", "1.11.2"),  # CVE-2026-155725, CVE-2026-155940, CVE-2026-156195
        ("truststore", "0.10.5"),  # GHSA-pmqj-r2x2-vx88, GHSA-8v28-6h89-pmvr
        ("urllib3", "2.8.1"),  # CVE-2026-141412, CVE-2026-141413, CVE-2026-141414
    ],
)
def test_the_lock_holds_the_fixed_version(name: str, fixed: str) -> None:
    assert _locked_version(name) >= Version(fixed)


@pytest.mark.parametrize(("name", "fixed"), [("dompurify", "3.5.0")])  # CVE-2026-144292
def test_the_web_lock_holds_the_fixed_version(name: str, fixed: str) -> None:
    versions = _locked_web_versions(name)

    assert versions
    assert min(versions) >= Version(fixed)

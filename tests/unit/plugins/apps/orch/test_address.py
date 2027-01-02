"""
---------------------
- test_address.py -
---------------------

Where a harness calls udl (45.57): this machine's loopback or the address udl is told, and the
workspace its session is in. A chat in another workspace than the default one could not call udl.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.engine import registry, settings
from udl.config import APISettings
from udl.core.service import UDLService
from udl.plugins.apps.orch.address import mcp_url


@pytest.mark.parametrize(
    ("host", "workspace", "told", "url"),
    [
        ("127.0.0.1", None, None, "http://127.0.0.1:8765/mcp"),
        ("127.0.0.1", "default", None, "http://127.0.0.1:8765/mcp"),
        ("127.0.0.1", "acme", None, "http://127.0.0.1:8765/w/acme/mcp"),
        ("0.0.0.0", "acme", None, "http://127.0.0.1:8765/w/acme/mcp"),  # noqa: S104
        ("::", None, None, "http://127.0.0.1:8765/mcp"),
        ("::1", "acme", None, "http://[::1]:8765/w/acme/mcp"),
        ("127.0.0.1", None, "https://udl.example/mcp", "https://udl.example/mcp"),
        ("127.0.0.1", "default", "https://udl.example/", "https://udl.example/mcp"),
        ("127.0.0.1", "acme", "https://udl.example/mcp", "https://udl.example/w/acme/mcp"),
        ("127.0.0.1", "acme", "https://udl.example", "https://udl.example/w/acme/mcp"),
        # (An address that names its workspace says what it means.)
        ("127.0.0.1", "acme", "https://udl.example/w/beta/mcp", "https://udl.example/w/beta/mcp"),
    ],
)
def test_a_harness_calls_udl_in_its_own_workspace(
    tmp_path: Path, host: str, workspace: str | None, told: str | None, url: str
) -> None:
    config = settings(tmp_path).model_copy(update={"api": APISettings(host=host, port=8765)})
    service = UDLService(config, registry=registry(), workspace=workspace)
    assert mcp_url(service, told) == url

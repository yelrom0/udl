"""
-------------
- address.py -
-------------

Where a harness calls udl: one address for a chat, an agent's session and a mention's, so each
reaches the workspace it was started in.
"""

# System Imports
import re
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from udl.core.service import UDLService

__all__ = ["mcp_url"]

_NAMED: Final = re.compile(r"/w/[^/]+/mcp$")


def mcp_url(service: UDLService, told: str | None = None) -> str:
    """udl's MCP server as a harness reaches it: at `told` (`[apps.orch] hub_url`) when udl is
    told where that is, else at this machine's loopback (a wildcard bind is no address to call).
    Every workspace but the default one has its own, `/w/<workspace>/mcp`."""
    if told is not None:
        base = told.rstrip("/")
        if _NAMED.search(base):
            return base
        base = base.removesuffix("/mcp")
    else:
        api = service.settings.api
        host = "127.0.0.1" if api.host in ("0.0.0.0", "::") else api.host  # noqa: S104
        base = f"http://{f'[{host}]' if ':' in host and not host.startswith('[') else host}"
        base = f"{base}:{api.port}"
    workspace = service.workspace
    return f"{base}/mcp" if workspace in (None, "default") else f"{base}/w/{workspace}/mcp"

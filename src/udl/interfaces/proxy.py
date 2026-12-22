"""
------------
- proxy.py -
------------

Behind a reverse proxy (39.2): X-Forwarded-For and X-Forwarded-Proto are believed only from
the addresses and CIDRs in [hub] trusted_proxies (none by default, loopback included). The
client's address is the right-most X-Forwarded-For entry that is not itself a trusted proxy;
entries to its left are the client's own claim and are never believed. X-Forwarded-Host is
never believed: the Host check reads Host.
"""

# System Imports
import ipaddress
from collections.abc import Sequence
from typing import Final

# Package Imports
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

type Network = ipaddress.IPv4Network | ipaddress.IPv6Network
type Address = ipaddress.IPv4Address | ipaddress.IPv6Address

_SCHEMES: Final = frozenset({"http", "https", "ws", "wss"})


def parse_networks(entries: Sequence[str]) -> tuple[Network, ...]:
    """The CIDRs of `trusted_proxies`, as networks (an invalid one is a config error already
    checked by HubSettings)."""
    return tuple(ipaddress.ip_network(entry, strict=False) for entry in entries)


def is_trusted(address: Address, networks: Sequence[Network]) -> bool:
    """Whether `address` is one of the trusted proxies (an IPv4-mapped IPv6 address as IPv4)."""
    address = _unmapped(address)
    return any(address.version == network.version and address in network for network in networks)


def _parse_address(text: str) -> Address | None:
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _unmapped(address: Address) -> Address:
    """`address`, or its IPv4 form when it is an IPv4-mapped IPv6 address (`::ffff:...`)."""
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is not None:
            return mapped
    return address


def client_from_forwarded(peer: str, forwarded: str, networks: Sequence[Network]) -> str:
    """The client's address from an X-Forwarded-For value sent by the trusted proxy `peer`.

    Walk the entries from the right, skipping trusted proxies. The first untrusted address is
    the client; entries to its left are never believed. A malformed entry ends the walk at the
    last good address (the peer itself when the first entry is malformed)."""
    parsed_peer = _parse_address(peer)
    last_good = str(_unmapped(parsed_peer)) if parsed_peer is not None else peer
    for raw in reversed(forwarded.split(",")):
        entry = raw.strip()
        address = _parse_address(entry)
        if address is None:
            break
        address = _unmapped(address)
        last_good = str(address)
        if not is_trusted(address, networks):
            return str(address)
    return last_good


class ForwardedHeaders:
    """An ASGI middleware that applies X-Forwarded-For and X-Forwarded-Proto only when the
    connection's peer is in trusted_proxies."""

    def __init__(self, app: ASGIApp, trusted_proxies: Sequence[str] = ()) -> None:
        self.app = app
        self.networks = parse_networks(trusted_proxies)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or not self.networks:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        peer = client[0] if client else None
        address = _parse_address(peer) if peer else None
        if address is None or not is_trusted(address, self.networks):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        forwarded = ", ".join(headers.getlist("x-forwarded-for"))
        if forwarded.strip():
            resolved = client_from_forwarded(str(address), forwarded, self.networks)
            if client is not None:
                scope["client"] = (resolved, client[1])
            else:
                scope["client"] = (resolved, 0)
        proto = ", ".join(headers.getlist("x-forwarded-proto"))
        if proto.strip():
            scheme = proto.split(",")[-1].strip().lower()
            if scheme in _SCHEMES:
                if scope["type"] == "websocket":
                    scheme = "wss" if scheme in ("https", "wss") else "ws"
                scope["scheme"] = scheme
        await self.app(scope, receive, send)

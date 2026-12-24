"""Client addresses as rate limits count them."""

# System Imports
import ipaddress


def address_key(address: str) -> str:
    """The address a rate limit counts: an IPv6 address by its /64, an IPv4-mapped IPv6
    address as its IPv4 one, and everything else itself."""
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address):
        if parsed.ipv4_mapped is not None:
            return str(parsed.ipv4_mapped)
        return str(ipaddress.ip_network((parsed, 64), strict=False))
    return str(parsed)


def locked_address(text: str) -> str:
    """The address a sign-in lock is listed and reset by, from text a person typed: an IP
    address, an IPv6 /64 as the list shows it, or `unknown`. Anything else is refused."""
    cleaned = text.strip()
    if cleaned == "unknown":
        return cleaned
    try:
        parsed = ipaddress.ip_address(cleaned)
    except ValueError:
        try:
            network = ipaddress.ip_network(cleaned, strict=False)
        except ValueError as error:
            raise ValueError("Name an IP address, an IPv6 /64 or unknown.") from error
        if not isinstance(network, ipaddress.IPv6Network) or network.prefixlen != 64:
            raise ValueError("Name an IP address, an IPv6 /64 or unknown.") from None
        return str(network)
    return address_key(str(parsed))

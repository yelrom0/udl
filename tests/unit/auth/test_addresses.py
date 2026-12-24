"""Client address keys (32.21): IPv6 by /64 and mapped IPv4 as IPv4."""

# Local Imports
from udl.auth.addresses import address_key


def test_ipv4_and_mapped_ipv4_share_a_key() -> None:
    assert address_key("192.0.2.10") == "192.0.2.10"
    assert address_key("::ffff:192.0.2.10") == "192.0.2.10"


def test_ipv6_addresses_share_a_key_within_a_64() -> None:
    assert address_key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert address_key("2001:db8:1:2::ffff") == "2001:db8:1:2::/64"
    assert address_key("2001:db8:1:2::1") != address_key("2001:db8:1:3::1")


def test_an_unparseable_address_is_its_own_key() -> None:
    assert address_key("unknown") == "unknown"

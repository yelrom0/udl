"""Client address keys (32.21): IPv6 by /64 and mapped IPv4 as IPv4."""

# Third Party
import pytest

# Local Imports
from udl.auth.addresses import address_key, locked_address


def test_ipv4_and_mapped_ipv4_share_a_key() -> None:
    assert address_key("192.0.2.10") == "192.0.2.10"
    assert address_key("::ffff:192.0.2.10") == "192.0.2.10"


def test_ipv6_addresses_share_a_key_within_a_64() -> None:
    assert address_key("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert address_key("2001:db8:1:2::ffff") == "2001:db8:1:2::/64"
    assert address_key("2001:db8:1:2::1") != address_key("2001:db8:1:3::1")


def test_an_unparseable_address_is_its_own_key() -> None:
    assert address_key("unknown") == "unknown"


def test_locked_address_normalizes_and_refuses_bad_text() -> None:
    import pytest

    assert locked_address(" 203.0.113.1 ") == "203.0.113.1"
    assert locked_address("2001:db8:1:2::1") == "2001:db8:1:2::/64"
    assert locked_address("unknown") == "unknown"
    for bad in ("", "203.0.113", "2001:db8::/48", "example.com"):
        with pytest.raises(ValueError, match="IP address"):
            locked_address(bad)


def test_locked_address_accepts_mapped_ipv4_and_ipv6_64_and_refuses_an_ipv4_network() -> None:
    assert locked_address("::ffff:192.0.2.7") == "192.0.2.7"
    assert locked_address("2001:db8:1:2::/64") == "2001:db8:1:2::/64"
    with pytest.raises(ValueError, match="IP address"):
        locked_address("192.0.2.0/24")

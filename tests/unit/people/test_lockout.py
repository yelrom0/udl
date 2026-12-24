"""
-------------------
- test_lockout.py -
-------------------

Lockout: ten failures in fifteen minutes lock the account for fifteen minutes, counted per user
and per client address, with the durations from [hub.auth] (32.2).
"""

# System Imports
from datetime import timedelta

# Local Imports
from support.clock import FakeClock
from udl.hub.config import HubSettings
from udl.people.lockout import Lockout


def test_hub_auth_defaults_and_parsing() -> None:
    defaults = HubSettings().auth
    assert defaults.max_failures == 10
    assert defaults.lockout == timedelta(minutes=15)

    custom = HubSettings.model_validate({"auth": {"max_failures": 3, "lockout": "5m"}}).auth
    assert custom.max_failures == 3
    assert custom.lockout == timedelta(minutes=5)


async def test_ten_failures_in_fifteen_minutes_lock_the_account_for_fifteen_minutes() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(9):
        assert lockout.fail("alice", "203.0.113.1") is None
    assert not lockout.is_locked("alice", "203.0.113.1")

    until = lockout.fail("alice", "203.0.113.1")
    assert until == clock.now() + timedelta(minutes=15)
    assert lockout.locked_until("alice", "203.0.113.1") == until
    assert lockout.is_locked("alice", "203.0.113.1")

    await clock.advance(timedelta(minutes=14, seconds=59))
    assert lockout.is_locked("alice", "203.0.113.1")

    await clock.advance(timedelta(seconds=1))
    assert not lockout.is_locked("alice", "203.0.113.1")
    assert lockout.locked_until("alice", "203.0.113.1") is None


async def test_failures_are_counted_per_user_and_per_client_address() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for index in range(10):
        lockout.fail("alice", f"203.0.113.{index}")

    assert lockout.is_locked("alice", "198.51.100.1")
    assert not lockout.is_locked("bob", "198.51.100.1")

    for index in range(10):
        lockout.fail(f"user{index}", "192.0.2.1")

    assert lockout.is_locked("new-user", "192.0.2.1")
    assert not lockout.is_locked("new-user", "192.0.2.2")


async def test_failures_older_than_the_lockout_window_fall_off() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(9):
        lockout.fail("alice", "203.0.113.1")

    await clock.advance(timedelta(minutes=15))
    assert lockout.fail("alice", "203.0.113.1") is None
    assert not lockout.is_locked("alice", "203.0.113.1")


def test_a_successful_sign_in_clears_only_the_users_failures() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(9):
        lockout.fail("alice", "203.0.113.1")
    for _ in range(9):
        lockout.fail("bob", "203.0.113.1")
    lockout.succeeded("alice", "203.0.113.1")

    # Alice's own failures are gone: nine more from another address do not lock her.
    for _ in range(9):
        lockout.fail("alice", "203.0.113.2")
    assert not lockout.is_locked("alice", "203.0.113.2")

    # The address's failures stay: Bob's tenth failure from it locks the address.
    assert lockout.fail("bob", "203.0.113.1") is not None
    assert lockout.is_locked("carol", "203.0.113.1")
    assert not lockout.is_locked("alice", "203.0.113.2")


async def test_a_successful_sign_in_does_not_clear_an_active_lock() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)
    for index in range(10):
        lockout.fail("alice", f"203.0.113.{index}")
    assert lockout.is_locked("alice", "198.51.100.1")

    lockout.succeeded("alice", "203.0.113.1")

    assert lockout.is_locked("alice", "198.51.100.1")


def test_an_unknown_name_is_counted_for_the_address_only() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(10):
        lockout.fail("ghost", "203.0.113.1", known=False)

    state = vars(lockout)
    assert ("user", "ghost") not in state["_failures"]
    assert ("user", "ghost") not in state["_locked"]
    assert lockout.is_locked("ghost", "203.0.113.1")
    assert lockout.is_locked("alice", "203.0.113.1")
    assert not lockout.is_locked("ghost", "203.0.113.2")
    assert not lockout.is_locked("alice", "203.0.113.2")


async def test_expired_failures_for_untouched_names_and_addresses_are_dropped() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    lockout.fail("alice", "203.0.113.1")
    lockout.fail("bob", "203.0.113.2")
    await clock.advance(timedelta(minutes=16))
    lockout.fail("carol", "203.0.113.3")

    state = vars(lockout)
    assert ("user", "alice") not in state["_failures"]
    assert ("client", "203.0.113.1") not in state["_failures"]
    assert ("user", "bob") not in state["_failures"]
    assert ("client", "203.0.113.2") not in state["_failures"]


def test_ipv6_addresses_are_counted_by_their_64() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for index in range(10):
        lockout.fail(f"user{index}", f"2001:db8:1:2::{index + 1}")

    assert lockout.is_locked("new-user", "2001:db8:1:2:ffff::1")
    assert not lockout.is_locked("new-user", "2001:db8:1:3::1")


def test_the_settings_choose_the_limit_and_duration() -> None:
    clock = FakeClock()
    lockout = Lockout(
        HubSettings.model_validate({"auth": {"max_failures": 2, "lockout": "30s"}}).auth,
        clock,
    )

    assert lockout.fail("alice", "203.0.113.1") is None
    until = lockout.fail("alice", "203.0.113.1")

    assert until == clock.now() + timedelta(seconds=30)
    assert lockout.is_locked("alice", "203.0.113.1")


def test_ipv4_and_its_mapped_form_share_a_count() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)
    for _ in range(9):
        assert lockout.fail("alice", "192.0.2.10") is None
    assert lockout.fail("alice", "::ffff:192.0.2.10") is not None
    assert lockout.is_locked("alice", "192.0.2.10")

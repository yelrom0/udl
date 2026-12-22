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


def test_a_successful_sign_in_clears_the_failures() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(9):
        lockout.fail("alice", "203.0.113.1")
    lockout.succeeded("alice", "203.0.113.1")

    for _ in range(9):
        lockout.fail("alice", "203.0.113.1")
    assert not lockout.is_locked("alice", "203.0.113.1")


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

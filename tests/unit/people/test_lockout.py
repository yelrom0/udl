"""
-------------------
- test_lockout.py -
-------------------

Lockout: ten failures in fifteen minutes lock the account for fifteen minutes, counted per user
and per client address, with the durations from [hub.auth] (32.2). An attempt holds a place
from the moment it starts.
"""

# System Imports
import asyncio
from datetime import datetime, timedelta

# Package Imports
import pytest

# Local Imports
from support.clock import FakeClock
from udl.config import AuthSettings
from udl.errors import RateLimited, Unauthorized
from udl.hub.config import HubSettings
from udl.people import lockout as lockout_module
from udl.people.lockout import Lockout


def auth(
    *,
    max_failures: int = 10,
    max_address_failures: int = 100,
    lockout: str | None = None,
) -> AuthSettings:
    values: dict[str, object] = {
        "max_failures": max_failures,
        "max_address_failures": max_address_failures,
    }
    if lockout is not None:
        values["lockout"] = lockout
    return HubSettings.model_validate({"auth": values}).auth


async def failed(
    lockout: Lockout, user: str, client: str, *, known: bool = True
) -> datetime | None:
    async with lockout.attempt(user, client, known=known) as attempt:
        return attempt.failed()


async def succeeded(lockout: Lockout, user: str, client: str, *, known: bool = True) -> None:
    async with lockout.attempt(user, client, known=known) as attempt:
        attempt.succeeded()


def test_hub_auth_defaults_and_parsing() -> None:
    defaults = HubSettings().auth
    assert defaults.max_failures == 10
    assert defaults.max_address_failures == 100
    assert defaults.lockout == timedelta(minutes=15)

    custom = HubSettings.model_validate(
        {"auth": {"max_failures": 3, "max_address_failures": 40, "lockout": "5m"}}
    ).auth
    assert custom.max_failures == 3
    assert custom.max_address_failures == 40
    assert custom.lockout == timedelta(minutes=5)


async def test_ten_failures_in_fifteen_minutes_lock_the_account_for_fifteen_minutes() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(9):
        assert await failed(lockout, "alice", "203.0.113.1") is None
    assert not lockout.is_locked("alice", "203.0.113.1")

    until = await failed(lockout, "alice", "203.0.113.1")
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
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=10),
        clock,
    )

    for index in range(10):
        await failed(lockout, "alice", f"203.0.113.{index}")

    assert lockout.is_locked("alice", "198.51.100.1")
    assert not lockout.is_locked("bob", "198.51.100.1")

    for index in range(10):
        await failed(lockout, f"user{index}", "192.0.2.1")

    assert lockout.is_locked("new-user", "192.0.2.1")
    assert not lockout.is_locked("new-user", "192.0.2.2")


async def test_failures_older_than_the_lockout_window_fall_off() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for _ in range(9):
        await failed(lockout, "alice", "203.0.113.1")

    await clock.advance(timedelta(minutes=15))
    assert await failed(lockout, "alice", "203.0.113.1") is None
    assert not lockout.is_locked("alice", "203.0.113.1")


async def test_a_successful_sign_in_clears_only_the_users_failures() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=10),
        clock,
    )

    for _ in range(9):
        await failed(lockout, "alice", "203.0.113.1")
    for _ in range(9):
        await failed(lockout, "bob", "203.0.113.2")
    await succeeded(lockout, "alice", "203.0.113.1")

    # Alice's own failures are gone: nine more from another address do not lock her.
    for _ in range(9):
        await failed(lockout, "alice", "203.0.113.3")
    assert not lockout.is_locked("alice", "203.0.113.3")

    # The address's failures stay: Bob's tenth failure from it locks the address.
    assert await failed(lockout, "bob", "203.0.113.2") is not None
    assert lockout.is_locked("carol", "203.0.113.2")
    assert not lockout.is_locked("alice", "203.0.113.3")


async def test_a_successful_sign_in_does_not_clear_an_active_lock() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)
    for index in range(10):
        await failed(lockout, "alice", f"203.0.113.{index}")
    assert lockout.is_locked("alice", "198.51.100.1")

    lockout.clear_user("alice")

    assert lockout.is_locked("alice", "198.51.100.1")


async def test_an_unknown_name_is_counted_like_a_known_one() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=10),
        clock,
    )

    for _ in range(10):
        await failed(lockout, "ghost", "203.0.113.1", known=False)

    state = vars(lockout)
    assert ("user", "ghost") in state["_locked"]
    assert lockout.is_locked("ghost", "203.0.113.2")
    assert not lockout.is_locked("alice", "203.0.113.2")
    assert lockout.is_locked("alice", "203.0.113.1")


async def test_expired_failures_for_untouched_names_and_addresses_are_dropped() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    await failed(lockout, "alice", "203.0.113.1")
    await failed(lockout, "bob", "203.0.113.2")
    await clock.advance(timedelta(minutes=16))
    await failed(lockout, "carol", "203.0.113.3")

    state = vars(lockout)
    assert ("user", "alice") not in state["_failures"]
    assert ("client", "203.0.113.1") not in state["_failures"]
    assert ("user", "bob") not in state["_failures"]
    assert ("client", "203.0.113.2") not in state["_failures"]


async def test_ipv6_addresses_are_counted_by_their_64() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=10),
        clock,
    )

    for index in range(10):
        await failed(lockout, f"user{index}", f"2001:db8:1:2::{index + 1}")

    assert lockout.is_locked("new-user", "2001:db8:1:2:ffff::1")
    assert not lockout.is_locked("new-user", "2001:db8:1:3::1")


async def test_the_settings_choose_the_limit_and_duration() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=2, lockout="30s"),
        clock,
    )

    assert await failed(lockout, "alice", "203.0.113.1") is None
    until = await failed(lockout, "alice", "203.0.113.1")

    assert until == clock.now() + timedelta(seconds=30)
    assert lockout.is_locked("alice", "203.0.113.1")


async def test_attempts_in_progress_never_pass_the_limit_and_refusal_starts_no_lock() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=2), clock)

    first = lockout.attempt("alice", "203.0.113.1")
    second = lockout.attempt("alice", "203.0.113.1")
    await first.__aenter__()
    await second.__aenter__()
    with pytest.raises(RateLimited) as refused:
        async with lockout.attempt("alice", "203.0.113.1"):
            pass
    assert refused.value.retry_after == 1
    assert "Try again in a moment." in refused.value.message
    assert "lock" not in refused.value.message.lower()
    assert not lockout.is_locked("alice", "203.0.113.1")

    first.failed()
    second.failed()
    assert lockout.is_locked("alice", "203.0.113.1")


async def test_a_successful_attempt_clears_the_users_failures_and_gives_its_place_back() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=2), clock)

    async with lockout.attempt("alice", "203.0.113.1") as attempt:
        attempt.failed()
    assert ("user", "alice") in vars(lockout)["_failures"]
    async with lockout.attempt("alice", "203.0.113.1") as attempt:
        attempt.succeeded()
    assert ("user", "alice") not in vars(lockout)["_failures"]
    async with lockout.attempt("alice", "203.0.113.1") as again:
        again.succeeded()


async def test_a_caller_that_hangs_up_counts_as_a_failure() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=1), clock)

    with pytest.raises(asyncio.CancelledError):
        async with lockout.attempt("alice", "203.0.113.1"):
            raise asyncio.CancelledError

    assert lockout.is_locked("alice", "203.0.113.1")


async def test_an_error_of_udls_own_gives_the_place_back_without_a_failure() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=1), clock)

    with pytest.raises(Unauthorized):
        async with lockout.attempt("alice", "203.0.113.1"):
            raise Unauthorized("not allowed")

    assert not lockout.is_locked("alice", "203.0.113.1")
    async with lockout.attempt("alice", "203.0.113.1") as attempt:
        attempt.succeeded()


async def test_a_success_clears_failures_but_not_another_attempts_place() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=3), clock)
    async with lockout.attempt("alice", "203.0.113.9") as earlier:
        earlier.failed()

    first = lockout.attempt("alice", "203.0.113.1")
    second = lockout.attempt("alice", "203.0.113.1")
    await first.__aenter__()
    await second.__aenter__()
    first.succeeded()
    assert ("user", "alice") not in vars(lockout)["_failures"]

    third = lockout.attempt("alice", "203.0.113.1")
    fourth = lockout.attempt("alice", "203.0.113.1")
    await third.__aenter__()
    await fourth.__aenter__()
    with pytest.raises(RateLimited) as refused:
        async with lockout.attempt("alice", "203.0.113.1"):
            pass
    assert refused.value.retry_after == 1
    second.failed()
    third.succeeded()
    fourth.succeeded()


async def test_unknown_names_are_counted_like_known_ones_with_a_cap_on_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)
    monkeypatch.setattr(lockout_module, "MAX_NAMES", 2)

    for name in ("ghost0", "ghost1", "ghost2"):
        await failed(lockout, name, f"203.0.113.{len(name)}", known=False)

    state = vars(lockout)
    assert ("user", "ghost0") not in state["_failures"]
    assert ("user", "ghost1") in state["_failures"]
    assert ("user", "ghost2") in state["_failures"]


async def test_the_cap_never_drops_an_accounts_failures_or_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=2), clock)
    monkeypatch.setattr(lockout_module, "MAX_NAMES", 2)

    await failed(lockout, "alice", "203.0.113.1")
    await failed(lockout, "alice", "203.0.113.2")
    await failed(lockout, "bob", "203.0.113.3")
    for index in range(5):
        await failed(lockout, f"ghost{index}", f"203.0.113.{index + 10}", known=False)

    state = vars(lockout)
    assert lockout.is_locked("alice", "198.51.100.1")
    assert ("user", "alice") in state["_locked"]
    assert ("user", "bob") in state["_failures"]
    assert "alice" not in state["_names"]
    assert "bob" not in state["_names"]


async def test_a_name_first_seen_unknown_is_removed_from_the_cap_when_it_has_an_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=2), clock)
    monkeypatch.setattr(lockout_module, "MAX_NAMES", 2)

    await failed(lockout, "carol", "203.0.113.1", known=False)
    await failed(lockout, "carol", "203.0.113.2", known=True)
    assert lockout.is_locked("carol", "203.0.113.3")
    for index in range(3):
        await failed(lockout, f"ghost{index}", f"203.0.113.{index + 10}", known=False)

    state = vars(lockout)
    assert "carol" not in state["_names"]
    assert lockout.is_locked("carol", "203.0.113.3")
    assert ("user", "carol") in state["_locked"]


async def test_an_expired_name_pushed_out_of_the_cap_takes_nothing_else_with_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=2), clock)
    monkeypatch.setattr(lockout_module, "MAX_NAMES", 2)

    await failed(lockout, "old", "203.0.113.1", known=False)
    await clock.advance(timedelta(minutes=16))
    await failed(lockout, "alice", "203.0.113.2")
    await failed(lockout, "alice", "203.0.113.3")
    assert lockout.is_locked("alice", "203.0.113.4")

    await failed(lockout, "middle", "203.0.113.5", known=False)
    await failed(lockout, "new", "203.0.113.6", known=False)

    state = vars(lockout)
    assert "old" not in state["_names"]
    assert ("user", "old") not in state["_failures"]
    assert lockout.is_locked("alice", "203.0.113.4")
    assert ("user", "alice") in state["_locked"]


async def test_ipv4_and_its_mapped_form_share_a_count() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=10),
        clock,
    )
    for _ in range(9):
        assert await failed(lockout, "alice", "192.0.2.10") is None
    assert await failed(lockout, "alice", "::ffff:192.0.2.10") is not None
    assert lockout.is_locked("alice", "192.0.2.10")


async def test_an_account_locks_at_its_own_limit_from_different_addresses() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for index in range(9):
        assert await failed(lockout, "alice", f"203.0.113.{index + 1}") is None
    until = await failed(lockout, "alice", "203.0.113.200")
    assert until is not None
    assert lockout.is_locked("alice", "203.0.113.201")
    assert not lockout.is_locked("bob", "203.0.113.1")


async def test_an_address_locks_at_its_own_limit_and_accounts_stay_open() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)

    for index in range(99):
        assert await failed(lockout, f"user{index}", "192.0.2.1") is None
    until = await failed(lockout, "one-more", "192.0.2.1")
    assert until is not None
    assert lockout.is_locked("someone-else", "192.0.2.1")
    assert not lockout.is_locked("alice", "198.51.100.1")


async def test_an_account_and_an_address_lock_at_their_own_limits() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)
    for index in range(10):
        await failed(lockout, "alice", f"203.0.113.{index + 1}")
    assert lockout.is_locked("alice", "198.51.100.1")
    assert not lockout.is_locked("bob", "198.51.100.1")

    for index in range(99):
        await failed(lockout, f"other{index}", "192.0.2.5")
    assert not lockout.is_locked("someone-else", "192.0.2.5")
    assert await failed(lockout, "other-99", "192.0.2.5") is not None
    assert lockout.is_locked("someone-else", "192.0.2.5")


async def test_the_address_limit_comes_from_the_settings() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=2),
        clock,
    )
    await failed(lockout, "alice", "203.0.113.1")
    assert await failed(lockout, "bob", "203.0.113.1") is not None
    assert lockout.is_locked("carol", "203.0.113.1")
    assert not lockout.is_locked("alice", "203.0.113.2")


async def test_locks_lists_only_locked_known_accounts_and_addresses_with_their_ends() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=2, max_address_failures=2),
        clock,
    )
    for index in range(2):
        await failed(lockout, "alice", f"203.0.113.{index + 1}")
    await failed(lockout, "ghost", "203.0.113.9", known=False)
    await failed(lockout, "ghost", "203.0.113.10", known=False)
    for index in range(2):
        await failed(lockout, f"other{index}", "192.0.2.1")

    locks = lockout.locks()
    assert [(one.user, one.until) for one in locks.accounts] == [
        ("alice", clock.now() + timedelta(minutes=15))
    ]
    assert [(one.address, one.until) for one in locks.addresses] == [
        ("192.0.2.1", clock.now() + timedelta(minutes=15))
    ]

    await clock.advance(timedelta(minutes=15))
    assert lockout.locks().accounts == []
    assert lockout.locks().addresses == []


async def test_reset_of_an_account_clears_its_failures_and_lock_and_leaves_the_address() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=2, max_address_failures=2),
        clock,
    )
    for index in range(2):
        await failed(lockout, "alice", f"203.0.113.{index + 1}")
    # the second address is now locked (two failures) while alice's account is locked too
    for index in range(2):
        await failed(lockout, f"other{index}", "192.0.2.1")
    assert lockout.is_locked("alice", "203.0.113.1")

    lockout.reset_user("alice")
    assert not lockout.is_locked("alice", "203.0.113.1")
    # the address is still locked for someone else
    assert lockout.is_locked("someone-else", "192.0.2.1")
    assert [one.user for one in lockout.locks().accounts] == []


async def test_reset_of_an_address_clears_its_failures_and_lock_and_leaves_the_account() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=2, max_address_failures=2),
        clock,
    )
    for index in range(2):
        await failed(lockout, "alice", f"203.0.113.{index + 1}")
    await failed(lockout, "bob", "192.0.2.1")
    await failed(lockout, "carol", "192.0.2.1")
    assert lockout.is_locked("alice", "203.0.113.1")
    assert lockout.is_locked("bob", "192.0.2.1")

    lockout.reset_address("192.0.2.1")
    assert not lockout.is_locked("bob", "192.0.2.1")
    assert lockout.is_locked("alice", "198.51.100.1")
    assert [one.address for one in lockout.locks().addresses] == []


async def test_reset_of_an_account_clears_its_failures_below_the_lock() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=3, max_address_failures=10),
        clock,
    )
    await failed(lockout, "alice", "203.0.113.1")
    await failed(lockout, "alice", "203.0.113.2")
    lockout.reset_user("alice")
    await failed(lockout, "alice", "203.0.113.3")
    assert await failed(lockout, "alice", "203.0.113.4") is None
    assert await failed(lockout, "alice", "203.0.113.5") is not None


async def test_reset_holds_for_attempts_in_progress_and_never_goes_below_zero() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=2, max_address_failures=10),
        clock,
    )
    first = lockout.attempt("alice", "203.0.113.1")
    second = lockout.attempt("alice", "203.0.113.1")
    await first.__aenter__()
    await second.__aenter__()

    lockout.reset_user("alice")
    # the reset gives the account its full number of places again
    third = lockout.attempt("alice", "203.0.113.1")
    fourth = lockout.attempt("alice", "203.0.113.1")
    await third.__aenter__()
    await fourth.__aenter__()
    with pytest.raises(RateLimited):
        async with lockout.attempt("alice", "203.0.113.1"):
            pass
    # the old attempts ending do not free one more place or go below zero
    first.succeeded()
    second.succeeded()
    with pytest.raises(RateLimited):
        async with lockout.attempt("alice", "203.0.113.1"):
            pass
    third.succeeded()
    fourth.failed()
    assert not lockout.is_locked("alice", "203.0.113.1")
    async with lockout.attempt("alice", "203.0.113.1") as again:
        again.succeeded()


async def test_reset_of_an_address_holds_for_attempts_in_progress() -> None:
    clock = FakeClock()
    lockout = Lockout(
        auth(max_failures=10, max_address_failures=2),
        clock,
    )
    first = lockout.attempt("alice", "203.0.113.1")
    await first.__aenter__()
    lockout.reset_address("203.0.113.1")
    # the reset gives the address its full number of places again
    second = lockout.attempt("bob", "203.0.113.1")
    third = lockout.attempt("carol", "203.0.113.1")
    await second.__aenter__()
    await third.__aenter__()
    with pytest.raises(RateLimited):
        async with lockout.attempt("dave", "203.0.113.1"):
            pass
    # the old attempt ending does not free one more place
    first.succeeded()
    with pytest.raises(RateLimited):
        async with lockout.attempt("dave", "203.0.113.1"):
            pass
    second.succeeded()
    third.succeeded()
    async with lockout.attempt("dave", "203.0.113.1") as again:
        again.succeeded()


async def test_a_failure_from_before_a_reset_does_not_count() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=1), clock)
    attempt = lockout.attempt("alice", "203.0.113.1")
    await attempt.__aenter__()
    lockout.reset_user("alice")
    attempt.failed()
    assert not lockout.is_locked("alice", "203.0.113.1")
    async with lockout.attempt("alice", "203.0.113.1") as again:
        assert again.failed() is not None


async def test_a_cancelled_attempt_from_before_a_reset_does_not_count() -> None:
    clock = FakeClock()
    lockout = Lockout(auth(max_failures=1), clock)
    attempt = lockout.attempt("alice", "203.0.113.1")
    await attempt.__aenter__()
    lockout.reset_user("alice")
    await attempt.__aexit__(asyncio.CancelledError, asyncio.CancelledError(), None)
    assert not lockout.is_locked("alice", "203.0.113.1")


def test_many_resets_of_unknown_names_leave_nothing() -> None:
    clock = FakeClock()
    lockout = Lockout(HubSettings().auth, clock)
    for index in range(1000):
        lockout.reset_user(f"nobody{index}")
    state = vars(lockout)
    for name in ("_failures", "_locked", "_in_progress", "_generation"):
        assert state[name] == {}


async def test_a_reset_leaves_nothing_behind_when_old_attempts_end() -> None:
    for how in ("failed", "succeeded", "cancelled"):
        lockout = Lockout(auth(max_failures=1), FakeClock())
        attempt = lockout.attempt("alice", "203.0.113.1")
        await attempt.__aenter__()
        lockout.reset_user("alice")
        if how == "failed":
            attempt.failed()
        elif how == "succeeded":
            attempt.succeeded()
        else:
            await attempt.__aexit__(asyncio.CancelledError, asyncio.CancelledError(), None)
        state = vars(lockout)
        for name in ("_generation", "_in_progress", "_failures"):
            assert ("user", "alice") not in state[name], (how, name)

    lockout = Lockout(auth(max_failures=2), FakeClock())
    old = lockout.attempt("alice", "203.0.113.1")
    await old.__aenter__()
    lockout.reset_user("alice")
    fresh = lockout.attempt("alice", "203.0.113.1")
    await fresh.__aenter__()
    assert vars(lockout)["_in_progress"][("user", "alice")] == 1
    fresh.succeeded()
    assert ("user", "alice") not in vars(lockout)["_in_progress"]
    old.failed()
    assert ("user", "alice") not in vars(lockout)["_failures"]

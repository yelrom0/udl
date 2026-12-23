"""
--------------------------------
- test_fallback.py -
--------------------------------

44.1: the pure choice of model (`orch.fallback.choose`): the first candidate without a live
outage and whose allowance is not spent, or when to wait when none is left.
"""

# System Imports
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

# Package Imports
import pytest
from hypothesis import given
from hypothesis import strategies as st

# Local Imports
from udl.plugins.apps.orch.fallback import Allowance, Use, Wait, choose, model_gone

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)


@dataclass(frozen=True)
class _Agent:
    model: str
    fallbacks: list[str]
    fallback_retry: timedelta = timedelta(hours=1)


@dataclass(frozen=True)
class _Outage:
    model: str
    until: datetime


def test_with_no_outage_it_takes_the_first_model() -> None:
    agent = _Agent("one", ["two"])

    assert choose(agent, [], {}, NOW) == Use("one")


def test_a_model_with_a_live_outage_is_skipped() -> None:
    agent = _Agent("one", ["two"])
    outages = [_Outage("one", NOW + timedelta(minutes=30))]

    assert choose(agent, outages, {}, NOW) == Use("two")


def test_an_expired_outage_is_not_a_live_one() -> None:
    agent = _Agent("one", ["two"])
    outages = [_Outage("one", NOW - timedelta(seconds=1))]

    assert choose(agent, outages, {}, NOW) == Use("one")


def test_a_spent_shared_free_allowance_skips_every_free_model_on_it() -> None:
    agent = _Agent("openrouter/a/free", ["openrouter/b/free", "paid/model"])
    resets = NOW + timedelta(hours=2)
    allowances = {"openrouter/a/free": Allowance(left=0, resets_at=resets)}

    assert choose(agent, [], allowances, NOW) == Use("paid/model")


def test_when_every_candidate_is_out_it_waits_for_the_earliest() -> None:
    agent = _Agent("one", ["two"])
    later = NOW + timedelta(hours=2)
    earlier = NOW + timedelta(minutes=20)
    outages = [_Outage("one", later), _Outage("two", earlier)]

    assert choose(agent, outages, {}, NOW) == Wait(earlier)


def test_when_every_free_model_is_spent_it_waits_for_the_reset() -> None:
    agent = _Agent("openrouter/a/free", ["openrouter/b/free"])
    resets = NOW + timedelta(hours=3)
    allowances = {"openrouter/a/free": Allowance(left=0, resets_at=resets)}

    assert choose(agent, [], allowances, NOW) == Wait(resets)


def test_when_all_are_out_with_no_time_it_waits_the_retry() -> None:
    agent = _Agent("one", ["two"], fallback_retry=timedelta(minutes=45))
    allowances = {"one": Allowance(left=0), "two": Allowance(left=0)}

    assert choose(agent, [], allowances, NOW) == Wait(NOW + timedelta(minutes=45))


@given(
    models=st.lists(st.sampled_from(["a", "b", "c", "d"]), min_size=1, max_size=4, unique=True),
    out=st.sets(st.sampled_from(["a", "b", "c", "d"]), max_size=4),
    offsets=st.lists(st.integers(min_value=-60, max_value=120), min_size=1, max_size=4),
)
def test_it_never_returns_a_model_with_a_live_outage(
    models: list[str], out: set[str], offsets: list[int]
) -> None:
    agent = _Agent(models[0], models[1:])
    outages = [
        _Outage(model, NOW + timedelta(minutes=offset))
        for model, offset in zip(sorted(out), offsets, strict=False)
    ]
    live = {one.model for one in outages if one.until > NOW}
    picked = choose(agent, outages, {}, NOW)

    if isinstance(picked, Use):
        assert picked.model not in live


def test_model_gone_matches_the_wording_harnesses_use() -> None:
    assert model_gone("The model is not available")
    assert model_gone("selected model is not supported")
    assert not model_gone("rate limit reached")


def test_an_agent_refuses_bad_fallback_lists() -> None:
    from pydantic import ValidationError

    from udl.plugins.apps.orch.agents import Agent, SetAgentRequest

    for fallbacks in ([""], ["one", "one"], ["one"]):
        with pytest.raises(ValidationError):
            Agent(name="a", title="A", runner="fake", model="one", fallbacks=fallbacks)
    for fallbacks in ([""], ["one", "one"]):
        with pytest.raises(ValidationError):
            SetAgentRequest(name="a", fallbacks=fallbacks)


def test_an_agent_refuses_zero_fallback_durations() -> None:
    from pydantic import ValidationError

    from udl.plugins.apps.orch.agents import Agent, SetAgentRequest
    from udl.plugins.apps.orch.records import Agent as StoredAgent

    for value in (timedelta(0), timedelta(seconds=-1)):
        with pytest.raises(ValidationError):
            Agent(name="a", title="A", runner="fake", fallback_after=value)
        with pytest.raises(ValidationError):
            Agent(name="a", title="A", runner="fake", fallback_retry=value)
        with pytest.raises(ValidationError):
            StoredAgent(name="a", title="A", runner="fake", fallback_after=value)
        with pytest.raises(ValidationError):
            StoredAgent(name="a", title="A", runner="fake", fallback_retry=value)
        with pytest.raises(ValidationError):
            SetAgentRequest(name="a", fallback_after=value)
        with pytest.raises(ValidationError):
            SetAgentRequest(name="a", fallback_retry=value)

"""62.12: a person or agent may use a named sign-in only with its right; Default stays as
before unless a rule denies it."""

# Package Imports
import pytest

# Local Imports
from udl.people.grants import ResourceFilter
from udl.people.policy import Statement
from udl.people.principals import Principal, PrincipalKind
from udl.plugins.apps.orch import reading

GUEST = Principal(kind=PrincipalKind.USER, name="guest", role="guest", workspace="default")


def _filter(*statements: Statement) -> ResourceFilter:
    return ResourceFilter(statements, "orch.read")


async def _uses(monkeypatch: pytest.MonkeyPatch, name: str, *statements: Statement) -> bool:
    async def fake_readable(*_args: object, **_kwargs: object) -> ResourceFilter:
        return _filter(*statements)

    monkeypatch.setattr("udl.people.grants.readable", fake_readable)
    return await reading.may_use_sign_in(object(), GUEST, "local", "claude-code", name)


async def test_default_is_allowed_without_a_named_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _uses(monkeypatch, "Default") is True


async def test_a_named_sign_in_needs_an_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await _uses(monkeypatch, "Work") is False


async def test_a_named_sign_in_with_its_allow_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    allow = Statement(
        effect="allow",
        permissions=("orch.read",),
        resources=("sign_in:local/claude-code/Work",),
    )
    assert await _uses(monkeypatch, "Work", allow) is True


async def test_a_deny_stops_default(monkeypatch: pytest.MonkeyPatch) -> None:
    deny = Statement(
        effect="deny",
        permissions=("orch.read",),
        resources=("sign_in:local/claude-code/Default",),
    )
    assert await _uses(monkeypatch, "Default", deny) is False


async def test_a_deny_on_a_glob_stops_a_named_sign_in(monkeypatch: pytest.MonkeyPatch) -> None:
    deny = Statement(
        effect="deny",
        permissions=("orch.read",),
        resources=("sign_in:local/claude-code/*",),
    )
    assert await _uses(monkeypatch, "Work", deny) is False


async def test_a_deny_beats_an_allow(monkeypatch: pytest.MonkeyPatch) -> None:
    allow = Statement(
        effect="allow",
        permissions=("orch.read",),
        resources=("sign_in:local/claude-code/Work",),
    )
    deny = Statement(
        effect="deny",
        permissions=("orch.read",),
        resources=("sign_in:local/claude-code/Work",),
    )
    assert await _uses(monkeypatch, "Work", allow, deny) is False

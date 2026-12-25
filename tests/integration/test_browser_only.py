"""Whoever is marked `browser_only` refuses a token, an agent and a chat, whichever plugin it is of."""  # noqa: E501

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.interfaces import Harness
from udl.errors import NotAllowed
from udl.people.principals import Principal, PrincipalKind, current_principal
from udl.plugins.integrations.github.plugin import GitHubIntegration
from udl.plugins.registry import INTEGRATIONS

NOT_IN_A_BROWSER = {
    "a hub admin's token": Principal(
        kind=PrincipalKind.USER,
        name="alice",
        hub_admin=True,
        scopes=frozenset({"read", "write", "admin"}),
    ),
    "an agent": Principal(kind=PrincipalKind.AGENT, name="worker", role="reviewer"),
    "a chat": Principal(kind=PrincipalKind.CHAT, name="user:alice"),
}


@pytest.mark.parametrize("who", list(NOT_IN_A_BROWSER))
async def test_every_browser_only_operation_of_a_service_is_refused_outside_a_browser(
    tmp_path: Path, who: str
) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(INTEGRATIONS, GitHubIntegration)
    async with harness.service() as service:
        marked = [op.name for op in service.operations if op.hints.browser_only]
        assert "github_make_signing_key" in marked  # (the loop is never empty)
        token = current_principal.set(NOT_IN_A_BROWSER[who])
        try:
            for name in marked:
                # (Before its request is even read: an empty one is refused the same way.)
                with pytest.raises(NotAllowed, match="is done in a browser"):
                    await service.call(name, {})
        finally:
            current_principal.reset(token)

"""The rules every agent session is given (63.2)."""

from udl.plugins.apps.orch.dispatcher import RULES


def test_the_rules_say_never_to_wait_for_tests() -> None:
    assert "Never sit and wait for tests." in RULES

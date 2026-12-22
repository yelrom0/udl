"""
------------------
- test_policy.py -
------------------

The policy engine (32.7-engine): statements, evaluation, and the resources they cover.
"""

# Package Imports
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

# Local Imports
from udl.people.policy import Decision, Statement, evaluate

PERMISSIONS = (
    "orch.read",
    "orch.write",
    "orch.admin",
    "downloads.read",
    "sessions.read",
    "hub.admin",
    "*",
    "orch.*",
    "*.read",
)
RESOURCES = ("workspace", "project:alpha", "project:beta", "project:*", "hub", "*")


def statement_strategy() -> st.SearchStrategy[Statement]:
    return st.builds(
        Statement,
        effect=st.sampled_from(["allow", "deny"]),
        permissions=st.tuples(st.sampled_from(PERMISSIONS)).map(lambda one: (one[0],)),
        resources=st.tuples(st.sampled_from(RESOURCES)).map(lambda one: (one[0],)),
    )


statements = st.lists(statement_strategy(), max_size=8)
permission = st.sampled_from(PERMISSIONS)
resource = st.sampled_from(RESOURCES)


@given(statements, permission, resource)
def test_adding_a_deny_never_allows_more(
    base: list[Statement], permission: str, resource: str
) -> None:
    before = evaluate(base, permission, resource)
    after = evaluate(
        [*base, Statement(effect="deny", permissions=(permission,), resources=(resource,))],
        permission,
        resource,
    )
    assert not (after.allowed and not before.allowed)


@given(statements, permission, resource)
def test_adding_an_allow_never_lifts_a_deny(
    base: list[Statement], permission: str, resource: str
) -> None:
    before = evaluate(base, permission, resource)
    after = evaluate(
        [*base, Statement(effect="allow", permissions=(permission,), resources=(resource,))],
        permission,
        resource,
    )
    if not before.allowed and before.by is not None and before.by.effect == "deny":
        assert not after.allowed
        assert after.by is not None
        assert after.by.effect == "deny"


@given(statements, permission, resource)
def test_order_never_matters(base: list[Statement], permission: str, resource: str) -> None:
    forward = evaluate(base, permission, resource)
    backward = evaluate(list(reversed(base)), permission, resource)
    assert forward == backward


@given(
    permission,
    resource,
    st.sampled_from(PERMISSIONS),
)
def test_a_deny_never_matches_less_than_the_allow_with_the_same_patterns(
    permission: str, resource: str, pattern: str
) -> None:
    allow = Statement(effect="allow", permissions=(pattern,), resources=(resource,))
    deny = Statement(effect="deny", permissions=(pattern,), resources=(resource,))
    if evaluate([allow], permission, resource).allowed:
        decision = evaluate([deny], permission, resource)
        assert decision.by is not None
        assert decision.by.effect == "deny"


@given(statements, permission, resource)
def test_by_really_is_a_statement_that_matches(
    base: list[Statement], permission: str, resource: str
) -> None:
    decision = evaluate(base, permission, resource)
    if decision.by is not None:
        assert decision.by in base
        alone = evaluate([decision.by], permission, resource)
        assert alone.by == decision.by
        assert alone.allowed == (decision.by.effect == "allow")


def test_nothing_is_allowed_without_an_allow() -> None:
    assert evaluate([], "orch.read", "workspace") == Decision(allowed=False, by=None)
    assert evaluate([], "orch.read", "workspace").by is None


def test_a_deny_always_wins_over_an_allow_in_any_order() -> None:
    allow = Statement(effect="allow", permissions=("orch.*",), resources=("workspace",))
    deny = Statement(effect="deny", permissions=("orch.write",), resources=("project:alpha",))

    for statements in ([allow, deny], [deny, allow]):
        decision = evaluate(statements, "orch.write", "project:alpha")
        assert not decision.allowed
        assert decision.by == deny


def test_a_glob_matches_whole_names_only() -> None:
    allow = Statement(effect="allow", permissions=("orch.*",))

    assert evaluate([allow], "orch.read", "workspace").allowed
    assert not evaluate([allow], "orchestra.read", "workspace").allowed


def test_a_wildcard_area_glob_matches_area_permissions_only() -> None:
    allow = Statement(effect="allow", permissions=("*.read", "*.write", "*.admin", "?.read"))

    assert evaluate([allow], "orch.read", "workspace").allowed
    assert evaluate([allow], "downloads.write", "workspace").allowed
    for named in (
        "audit.read",
        "analytics.read",
        "sessions.read",
        "decide.answer",
        "pages.publish",
        "workspace.delete",
        "workspace.owners",
        "hub.admin",
    ):
        assert not evaluate([allow], named, "hub").allowed, named


def test_a_deny_with_a_wildcard_area_glob_reaches_named_permissions_too() -> None:
    allow = Statement(effect="allow", permissions=("*",), resources=("workspace",))
    deny = Statement(effect="deny", permissions=("*.read",), resources=("workspace",))

    for named in ("audit.read", "analytics.read", "sessions.read"):
        decision = evaluate([allow, deny], named, "workspace")
        assert not decision.allowed, named
        assert decision.by == deny, named


def test_admin_with_a_deny_of_all_reads_may_read_no_transcript() -> None:
    from udl.people.permissions import BUILT_IN_ROLES

    deny = Statement(effect="deny", permissions=("*.read",), resources=("workspace",))
    admin = [*BUILT_IN_ROLES["admin"], deny]

    assert not evaluate(admin, "sessions.read", "workspace").allowed
    assert not evaluate(admin, "audit.read", "workspace").allowed
    assert not evaluate(admin, "orch.read", "workspace").allowed


def test_a_named_prefix_glob_matches_that_named_area() -> None:
    allow = Statement(effect="allow", permissions=("decide.*",))

    assert evaluate([allow], "decide.answer", "project:alpha").allowed
    assert not evaluate([allow], "decidex.answer", "project:alpha").allowed
    assert not evaluate([allow], "orch.read", "project:alpha").allowed


def test_a_name_with_glob_characters_cannot_widen_what_is_asked() -> None:
    allow = Statement(effect="allow", permissions=("orch.read",))

    assert not evaluate([allow], "orch.*", "workspace").allowed
    assert not evaluate([allow], "*", "workspace").allowed


def test_a_workspace_statement_covers_every_project() -> None:
    allow = Statement(effect="allow", permissions=("orch.read",), resources=("workspace",))

    assert evaluate([allow], "orch.read", "workspace").allowed
    assert evaluate([allow], "orch.read", "project:alpha").allowed


def test_a_project_statement_covers_only_that_project() -> None:
    allow = Statement(effect="allow", permissions=("orch.read",), resources=("project:alpha",))

    assert evaluate([allow], "orch.read", "project:alpha").allowed
    assert not evaluate([allow], "orch.read", "project:beta").allowed
    assert not evaluate([allow], "orch.read", "workspace").allowed


def test_a_wildcard_statement_covers_workspace_and_projects() -> None:
    allow = Statement(effect="allow", permissions=("orch.read",), resources=("*",))

    assert evaluate([allow], "orch.read", "workspace").allowed
    assert evaluate([allow], "orch.read", "project:alpha").allowed
    assert not evaluate([allow], "orch.read", "hub").allowed


def test_hub_admin_is_never_granted_on_a_workspace() -> None:
    allow = Statement(effect="allow", permissions=("*",), resources=("workspace",))

    assert not evaluate([allow], "hub.admin", "workspace").allowed
    assert not evaluate([allow], "hub.admin", "project:alpha").allowed
    assert not evaluate(
        [Statement(effect="allow", permissions=("*",), resources=("*",))], "hub.admin", "hub"
    ).allowed
    assert evaluate(
        [Statement(effect="allow", permissions=("*",), resources=("hub",))], "hub.admin", "hub"
    ).allowed


def test_hub_permissions_count_only_on_the_hub_resource() -> None:
    allow = Statement(effect="allow", permissions=("hub.*",), resources=("hub",))

    assert evaluate([allow], "hub.admin", "hub").allowed
    assert evaluate([allow], "hub.read", "hub").allowed
    assert not evaluate([allow], "hub.admin", "workspace").allowed
    assert not evaluate([allow], "hub.read", "project:alpha").allowed
    wildcard = Statement(effect="allow", permissions=("hub.*",), resources=("*",))
    assert not evaluate([wildcard], "hub.admin", "hub").allowed


@given(st.sampled_from(("hub.admin", "hub.read", "hub.write")))
def test_a_wildcard_resource_never_covers_the_hub(permission: str) -> None:
    allow = Statement(effect="allow", permissions=("*",), resources=("*",))

    assert not evaluate([allow], permission, "hub").allowed
    named = Statement(effect="allow", permissions=("*",), resources=("hub",))
    assert evaluate([named], permission, "hub").allowed


def test_a_statement_is_frozen_and_extra_fields_are_refused() -> None:
    allow = Statement(effect="allow", permissions=("orch.read",))
    with pytest.raises(ValidationError):
        allow.__setattr__("effect", "deny")
    with pytest.raises(ValidationError):
        Statement.model_validate({"effect": "allow", "permissions": ["orch.read"], "unknown": True})

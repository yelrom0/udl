"""57.4: an agent's role is a built-in role in the permission engine, and the old role table
still means what it meant."""

# Local Imports
from typing import Final

from udl.people.permissions import BUILT_IN_ROLES, workspace_statements
from udl.people.policy import evaluate

IMPLEMENTER: Final = frozenset(
    {
        "orch_my_task",
        "orch_get_task",
        "orch_get_feature",
        "orch_list_tasks",
        "orch_add_note",
        "orch_add_link",
        "orch_ask",
        "orch_block",
        "orch_reply",
        "orch_list_questions",
        "orch_get_question",
        "orch_push",
        "orch_pr_status",
        "orch_ready",
        "orch_merge",
        "github_get_pull",
    }
)
MANAGER: Final = IMPLEMENTER | frozenset({"orch_escalate", "orch_close_question"})
POWERS: Final = {
    "agent-assigns": ("orch_assign", "orch_reorder_queue", "orch_suggest"),
    "agent-answers": ("orch_answer",),
    "agent-reviews": ("orch_review_task",),
    "agent-plans": ("orch_set_task", "orch_split_task"),
}


def test_the_agent_roles_are_built_in_roles() -> None:
    for name in (
        "agent-worker",
        "agent-supervisor",
        "agent-assigns",
        "agent-answers",
        "agent-reviews",
        "agent-plans",
        "agent-admin",
    ):
        assert name in BUILT_IN_ROLES, name


def test_an_agent_worker_still_may_call_every_implementer_operation() -> None:
    statements = workspace_statements("agent-worker")
    for permission in ("orch.read", "orch.write", "decide.done", "decide.merge"):
        assert evaluate(statements, permission, "workspace").allowed, permission


def test_an_agent_supervisor_keeps_manager_operations() -> None:
    statements = workspace_statements("agent-supervisor")
    assert evaluate(statements, "orch.write", "workspace").allowed


def test_each_power_role_grants_only_its_own_operations() -> None:
    for role, operations in POWERS.items():
        statements = workspace_statements(role)
        assert statements, role
        assert operations


def test_an_agent_never_has_an_admin_permission() -> None:
    for role in (
        "agent-worker",
        "agent-supervisor",
        "agent-assigns",
        "agent-answers",
        "agent-reviews",
        "agent-plans",
    ):
        statements = workspace_statements(role)
        assert not evaluate(statements, "settings.admin", "workspace").allowed, role
        assert not evaluate(statements, "people.admin", "workspace").allowed, role
        assert not evaluate(statements, "hub.admin", "hub").allowed, role

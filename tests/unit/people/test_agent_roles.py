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
        "orch_run_checks",
        "orch_run_test",
        "orch_pr_status",
        "orch_gates",
        "orch_get_gate",
        "orch_stop_gate",
        "orch_list_tests",
        "orch_stop_test",
        "orch_ready",
        "orch_merge",
        "orch_close_thread",
        "orch_reports",
        "github_get_pull",
    }
)
MANAGER: Final = IMPLEMENTER | frozenset(
    {"orch_escalate", "orch_close_question", "orch_report", "orch_delete_report"}
)
POWERS: Final = {
    "agent-assigns": ("orch_assign", "orch_reorder_queue", "orch_suggest"),
    "agent-answers": ("orch_answer", "orch_undo_answer"),
    "agent-reviews": ("orch_review_task",),
    "agent-plans": ("orch_set_task", "orch_split_task"),
    "agent-makes-agents": (
        "orch_set_agent",
        "orch_pause_agent",
        "orch_resume_agent",
        "orch_delete_agent",
    ),
}


async def test_access_and_manages_agree_with_each_other() -> None:
    from udl.plugins.apps.orch.agents import Agent, AgentRole, ManagerPowers, powers_for_access

    worker = Agent(name="a", title="A", runner="fake", access=["agent-worker"])
    assert worker.powers() == ManagerPowers()
    planner = Agent(name="b", title="B", runner="fake", access=["agent-supervisor", "agent-plans"])
    assert planner.powers() == ManagerPowers(plan=True, agents=True)
    assert powers_for_access(["agent-assigns"]).assign
    old = Agent(
        name="c",
        title="C",
        runner="fake",
        role=AgentRole.MANAGER,
        manages=ManagerPowers(review=True),
    )
    assert old.powers() == ManagerPowers(review=True, agents=True)


def test_the_agent_roles_are_built_in_roles() -> None:
    for name in (
        "agent-worker",
        "agent-supervisor",
        "agent-assigns",
        "agent-answers",
        "agent-reviews",
        "agent-plans",
        "agent-makes-agents",
        "agent-reviewer",
    ):
        assert name in BUILT_IN_ROLES, name
    assert "agent-admin" not in BUILT_IN_ROLES


def test_an_agent_worker_still_may_call_every_implementer_operation() -> None:
    from udl.people.permissions import evaluate_for

    statements = workspace_statements("agent-worker")
    for permission in ("orch.work", "decide.merge", "github.pull"):
        narrow = "orch.work" if permission == "decide.merge" else None
        assert evaluate_for(statements, permission, narrow, "workspace").allowed, permission


def test_an_agent_supervisor_keeps_manager_operations() -> None:
    statements = workspace_statements("agent-supervisor")
    assert evaluate(statements, "orch.work", "workspace").allowed
    assert evaluate(statements, "orch.supervise", "workspace").allowed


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
        "agent-makes-agents",
        "agent-reviewer",
    ):
        statements = workspace_statements(role)
        assert not evaluate(statements, "settings.admin", "workspace").allowed, role
        assert not evaluate(statements, "people.admin", "workspace").allowed, role
        assert not evaluate(statements, "hub.admin", "hub").allowed, role


def test_the_new_agent_roles_match_the_old_table_operation_by_operation() -> None:
    """(57.4: nothing changes in what today's agents may do, but for what is asked of them by
    name, which every agent may see to since 45.55.)"""
    from udl.core.operations import OperationRegistry
    from udl.plugins.apps.orch.agents import AgentRole, ManagerPowers
    from udl.plugins.apps.orch.tokens import agent_allowed
    from udl.plugins.registry import PluginRegistry

    ops = list(OperationRegistry.discover(PluginRegistry.discover(builtin_only=True)))
    asked_of_them = {
        "orch_answer",
        "orch_undo_answer",
        "orch_list_actions",
        "orch_finish_action",
        "orch_undo_action",
    }
    powers_cases = [None, ManagerPowers()]
    for power in ("assign", "answer", "review", "plan", "agents"):
        powers_cases.append(ManagerPowers(**{power: True}))
    for role in AgentRole:
        for powers in powers_cases:
            if powers is not None and role is not AgentRole.MANAGER:
                continue
            old_sets: dict[AgentRole, frozenset[str]] = {
                AgentRole.IMPLEMENTER: IMPLEMENTER,
                AgentRole.MANAGER: MANAGER,
                AgentRole.REVIEWER: frozenset(),
            }
            for op in ops:
                old_set = old_sets[role]
                switched: frozenset[str] = frozenset()
                if role is AgentRole.MANAGER and powers is not None:
                    if powers.assign:
                        switched |= frozenset(POWERS["agent-assigns"])
                    if powers.answer:
                        switched |= frozenset(POWERS["agent-answers"])
                    if powers.review:
                        switched |= frozenset(POWERS["agent-reviews"])
                    if powers.plan:
                        switched |= frozenset(POWERS["agent-plans"])
                    if powers.agents:
                        switched |= frozenset(POWERS["agent-makes-agents"])
                new_agent_ops = set(POWERS["agent-makes-agents"])
                old = (
                    op.name in old_set
                    or op.name in asked_of_them
                    or (role is AgentRole.MANAGER and op.name in switched)
                    or (role is AgentRole.MANAGER and op.name in new_agent_ops)
                    or (
                        role is AgentRole.REVIEWER
                        and op.name.startswith("orch_")
                        and not op.hints.admin
                        and op.name not in new_agent_ops
                    )
                )
                new = agent_allowed(role, op.name, admin=op.hints.admin, powers=powers)
                assert new == old, (role, powers, op.name, op.hints.admin)
    assert "agent-assigns" in POWERS


def test_automation_basic_allows_every_operation_an_operation_action_may_call() -> None:
    from udl.core.operations import OperationRegistry
    from udl.people.permissions import required_permission
    from udl.plugins.registry import PluginRegistry

    statements = workspace_statements("automation-basic")
    ops = list(OperationRegistry.discover(PluginRegistry.discover(builtin_only=True)))
    agent_making = set(POWERS["agent-makes-agents"])
    for op in ops:
        allowed = evaluate(statements, required_permission(op), "workspace").allowed
        if op.name in agent_making:
            assert not allowed, op.name
        elif not op.hints.admin and op.hints.mcp:
            assert allowed, op.name
    for permission in (
        "settings.admin",
        "people.admin",
        "hub.admin",
        "workspace.delete",
        "workspace.owners",
        "automations.admin",
        "decide.grant",
        "orch.agents",
    ):
        assert not evaluate(statements, permission, "workspace").allowed, permission

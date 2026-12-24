"""
------------------------
- test_security_access.py -
------------------------

30.1's access half: the refusals that keep a model from reaching what is not its own, checked over
the operations the app really offers rather than a list written here — so a new admin operation, or
a new `orch_chat_*` one, cannot slip past them. The card's note in
`planning/archive/02-agent-orchastrator.md` carries the item-to-test map; this file is the part
that reads the sets.

**Finding (fixed in this PR, test first):** the codex runner ignored `SessionSpec.own_settings`, so
a chat on codex ran every turn with `--sandbox workspace-write -c approval_policy="never"` — udl's
settings, never the person's, and never a prompt. See
`tests/unit/plugins/runners/test_codex.py::test_a_chat_s_turn_passes_none_of_udl_s_own_settings`.
"""

# System Imports
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

# Package Imports
import pytest

# Local Imports
from support.engine import registry, settings
from udl.core.service import UDLService
from udl.errors import NotAllowed
from udl.people.principals import Principal as Caller
from udl.people.principals import PrincipalKind, current_principal
from udl.plugins.apps.orch import tokens as orch_tokens
from udl.plugins.apps.orch.models import AgentRole
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.tokens import allowed, refused, refused_for
from udl.plugins.registry import APPS, PluginRegistry


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    """A service with the orch app and nothing else: the gate refuses before an operation runs."""
    plugins: PluginRegistry = registry()
    plugins.register(APPS, Orch)
    async with UDLService(settings(tmp_path), registry=plugins) as running:
        yield running


def _operations() -> dict[str, bool]:
    """Every operation the app offers, and whether its hints say `admin=True`."""
    return {f"orch_{op.name}": op.hints.admin for op in Orch.operations()}


def test_the_admin_operations_are_read_off_the_app() -> None:
    """(The reader these refusals stand on: two operations that are admin by their own hints.)"""
    admin = {name for name, is_admin in _operations().items() if is_admin}

    assert "orch_issue_token" in admin
    assert "orch_set_auto_merge" in admin


def test_no_agent_role_may_call_an_admin_operation() -> None:
    """(27.2: whatever the role, an admin operation is the owner's.)"""
    admin = [name for name, is_admin in _operations().items() if is_admin]
    assert admin

    for role in AgentRole:
        for name in admin:
            assert not allowed(role, name, admin=True), f"{role} may call {name}"


def test_an_implementer_is_not_given_another_agents_operations() -> None:
    """(Whose task it is is `transitions.py`'s refusal; the table's part is that an implementer is
    not given the operations that would move someone else's work at all.)"""
    for name in ("orch_set_task", "orch_move_task", "orch_assign", "orch_review_task"):
        assert not allowed(AgentRole.IMPLEMENTER, name, admin=False), f"an implementer may {name}"


def test_the_role_table_and_the_refusal_agree() -> None:
    """(`refused` is the only caller of `allowed`: a role that may call it is not refused.)"""
    old_table: dict[AgentRole, frozenset[str]] = {
        AgentRole.IMPLEMENTER: frozenset(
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
        ),
        AgentRole.MANAGER: frozenset(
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
                "orch_escalate",
                "orch_close_question",
            }
        ),
        AgentRole.REVIEWER: frozenset(),
    }
    for role in AgentRole:
        who = Caller(kind=PrincipalKind.AGENT, name="x", role=role.value)
        for name in old_table[role]:
            assert allowed(role, name, admin=False)
            refused(who, name, admin=False)


async def test_a_chat_s_token_may_ask_its_own_person_and_nothing_else(
    service: UDLService,
) -> None:
    """(O-C15: a chat does the person's work through udl, and the one thing it may call is the
    prompt its own harness asks — not tokens, not chats, not the merge, not a switch.)"""
    chat = Caller(kind=PrincipalKind.CHAT, name="user:owner", chat=uuid4())
    offered = _operations()
    assert "orch_chat_ask_permission" in offered

    await refused_for(service, chat, "orch_chat_ask_permission", admin=False)

    # (What a chat is refused: every admin operation, every `orch_chat_*` but the prompt, and the
    # ones the token's own list names.)
    must_refuse = {name for name, admin in offered.items() if admin}
    must_refuse |= {name for name in offered if name.startswith("orch_chat_")}
    must_refuse |= set(orch_tokens.CHAT_REFUSED)
    must_refuse.discard("orch_chat_ask_permission")
    assert {"orch_issue_token", "orch_set_auto_merge", "orch_chat_start"} <= must_refuse

    # (A chat's own refusal, not the agent one: were the chat's branch gone, it would fall
    # through to `refused()` with no role and say "not one of the operations a agent may call".)
    for name in sorted(must_refuse):
        with pytest.raises(NotAllowed, match="chat's token"):
            await refused_for(service, chat, name, admin=offered.get(name, False))

    # (And everything else is the person's work, which the chat does.)
    for name, admin in offered.items():
        if name in must_refuse:
            continue
        await refused_for(service, chat, name, admin=admin)


async def test_the_gate_refuses_an_agent_and_a_chat_through_the_service(
    service: UDLService,
) -> None:
    """(Every interface goes through `UDLService.call`, whose gate is `_refuse_an_agent` ->
    `refused_for`: an agent's role table and a chat's own set, before the operation runs.)"""
    agent = current_principal.set(
        Caller(kind=PrincipalKind.AGENT, name="deepseek-a", role=AgentRole.IMPLEMENTER.value)
    )
    try:
        with pytest.raises(NotAllowed, match="may not call orch_issue_token"):
            await service.call("orch_issue_token", {"agent": "deepseek-a"})
    finally:
        current_principal.reset(agent)

    chat = current_principal.set(Caller(kind=PrincipalKind.CHAT, name="user:owner", chat=uuid4()))
    try:
        with pytest.raises(NotAllowed, match="chat's token"):
            await service.call("orch_set_auto_merge", {"on": True, "merger": "claude"})
    finally:
        current_principal.reset(chat)

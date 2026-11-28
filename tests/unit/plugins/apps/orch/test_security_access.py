"""
------------------------
- test_security_access.py -
------------------------

30.1, the access half: the refusals that keep a model from reaching what is not its own. Each
item of the card names the test that proves it; what this file adds is the check that the sets
those tests stand on are read off the app, so a new admin operation or a new `orch_chat_*` one
cannot be added without a test naming it.

The card's items, and where each is proved:

- an agent's token cannot reach an admin operation —
  `test_no_agent_role_may_call_an_admin_operation` here, over the admin set read from `plugin.py`'s
  own hints (27.2's table is `tokens.py`'s `ROLE_OPERATIONS`), and
  `test_tokens.py::test_a_reviewer_may_not_call_an_admin_one` and
  `::test_no_role_may_call_an_operation_that_is_not_orchs` for the table itself;
- ...nor another agent's work —
  `test_transitions.py::test_an_implementer_cannot_move_another_agents_task`,
  `::test_a_role_does_not_make_another_agents_task_yours` and
  `::test_an_implementer_saying_assign_is_still_refused_another_agents_task` (a caller says what it
  is doing, not what it may touch), and
  `test_tasks_operations.py::test_an_agent_does_not_move_a_task_itself` for the operation the table
  does not give an implementer at all;
- an agent merges only under `merge = agent`, its own ready PR, on the bot's clean verdict, and
  never another project's —
  `test_merge_operations.py::test_an_agent_merges_its_own_task_where_the_project_says_agent`,
  `::test_an_agent_may_not_merge_its_task_when_a_person_merges`,
  `::test_a_task_that_is_not_ready_is_not_merged`,
  `::test_a_pull_that_moved_since_it_was_listed_is_refused`, and
  `test_auto_merge.py::test_the_merger_s_own_task_needs_a_review_bot` and
  `::test_the_merger_does_not_merge_another_project_s_task`;
- no model turns auto merge on or names itself the merger through any write (Q-8, O-C13) —
  `test_auto_merge.py::test_set_auto_merge_is_the_owner_s_alone`,
  `::test_an_agent_cannot_turn_it_on`, `::test_set_project_cannot_turn_auto_merge_on` and
  `::test_set_project_cannot_change_the_merger` (`set_auto_merge` is the only writer of both
  fields; `set_project` refuses them);
- a chat never gets a skip-permissions flag, its token cannot make tokens, open chats or change auto
  merge, and is gone when the chat ends (O-C15) —
  `test_chat.py::test_the_owner_starts_a_chat_and_sends_it_a_turn` (`own_settings` set, no
  permission mode), `tests/unit/plugins/runners/test_codex.py::
  test_a_chat_s_turn_passes_none_of_udl_s_own_settings` (codex's `approval_policy="never"` and its
  sandbox were passed to a chat too, until this card: the finding below), `test_tokens.py`'s
  `_CHAT_ALWAYS` tests, `test_auto_merge.py::test_a_chat_s_token_cannot_turn_it_on` and
  `test_tokens.py::test_a_chat_s_token_goes_when_its_chat_does`;
- udl never opens `~/.codex/auth.json` (25.12) —
  `tests/unit/plugins/runners/test_codex.py::test_udl_never_opens_codexs_own_credentials`.

**Finding (fixed here, test first):** the codex runner ignored `SessionSpec.own_settings`, so a chat
on codex ran every turn with `--sandbox workspace-write -c approval_policy="never"` — udl's own
settings, never the person's, and never a prompt. `codex.py` now passes none of them when
`own_settings` is set, as the Claude Code runner already did with `--permission-mode`.
"""

# System Imports
import re
from pathlib import Path

# Package Imports
from udl.errors import NotAllowed

# Local Imports
from udl.interfaces.security import Principal, PrincipalKind
from udl.plugins.apps.orch import tokens as orch_tokens
from udl.plugins.apps.orch.models import AgentRole
from udl.plugins.apps.orch.tokens import ROLE_OPERATIONS, allowed, refused

# (The repo root: this file is tests/unit/plugins/apps/orch/test_security_access.py.)
ROOT = Path(__file__).resolve().parents[5]


def _admin_operations() -> set[str]:
    """The names of the operations whose hints say `admin=True`."""
    source = (ROOT / "src" / "udl" / "plugins" / "apps" / "orch" / "plugin.py").read_text()
    names: set[str] = set()
    for chunk in source.split("cls.operation(")[1:]:
        head = chunk.split("),")[0]
        if "admin=True" not in head:
            continue
        named = re.search(r'"(\w+)"', head)
        if named:
            names.add(f"orch_{named.group(1)}")
    return names


def test_the_admin_operations_are_read_off_the_app() -> None:
    """(The reader this file's refusals stand on: two operations that are admin by their hints.)"""
    found = _admin_operations()

    assert "orch_issue_token" in found
    assert "orch_set_auto_merge" in found
    assert all(name.startswith("orch_") for name in found)


def test_no_agent_role_may_call_an_admin_operation() -> None:
    """(27.2: whatever the role, an admin operation is the owner's.)"""
    admin = _admin_operations()
    assert admin

    for role in AgentRole:
        for name in admin:
            assert not allowed(role, name, admin=True), f"{role} may call {name}"


def test_an_implementer_is_not_given_another_agents_operations() -> None:
    """(Whose task it is is `transitions.py`'s refusal, cited above: the table's part is that an
    implementer is not given the operations that would move someone else's work at all.)"""
    for name in ("orch_set_task", "orch_move_task", "orch_assign", "orch_review_task"):
        assert not allowed(AgentRole.IMPLEMENTER, name, admin=False), f"an implementer may {name}"


def test_the_role_table_and_the_refusal_agree() -> None:
    """(`refused` is the only caller of `allowed`: a role that may call it is not refused.)"""
    for role in AgentRole:
        who = Principal(kind=PrincipalKind.AGENT, name="x", role=role.value)
        for name in ROLE_OPERATIONS[role]:
            assert allowed(role, name, admin=False)
            refused(who, name, admin=False)


def test_a_chat_s_token_reaches_only_its_own_prompt() -> None:
    """(O-C15: a chat cannot make tokens, open or close chats, or change auto merge.)"""
    always: frozenset[str] = vars(orch_tokens)["_CHAT_ALWAYS"]
    assert always == {"orch_chat_ask_permission"}

    who = Principal(kind=PrincipalKind.CHAT, name="human:owner")
    for name in (
        "orch_issue_token",
        "orch_chat_start",
        "orch_chat_stop",
        "orch_set_auto_merge",
        "orch_merge",
    ):
        with_refusal = False
        try:
            refused(who, name, admin=True)
        except NotAllowed:
            with_refusal = True
        assert with_refusal, f"a chat's token reached {name}"


def test_the_operations_a_chat_may_call_are_tested() -> None:
    """(The one name in `_CHAT_ALWAYS` has a test that says so, so none slips in unnoticed.)"""
    chat = (
        ROOT / "tests" / "integration" / "plugins" / "apps" / "orch" / "test_chat.py"
    ).read_text()

    assert "orch_chat_ask_permission" in chat
    assert "for its own chat only" in chat


def test_the_gate_is_the_one_operation_call() -> None:
    """(Every interface goes through `Operation.call`, whose one gate is `refused()`: a new
    interface that skipped it would be the only way round the table.)"""
    source = (ROOT / "src" / "udl" / "core" / "operations.py").read_text()

    assert "refused(who, name, admin=hints.admin)" in source

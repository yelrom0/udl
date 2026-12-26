"""
----------------------
- test_access_guard.py -
----------------------

The generated guard check for 57.2: every operation that can write a membership, group member,
role, binding, access rule or invitation goes through ensure_may_change.
"""

# System Imports
import ast
import inspect
import textwrap
from pathlib import Path

# Local Imports
from support.orch import orch_registry
from udl.core.operations import OperationMethod, OperationRegistry
from udl.hub.operations import hub_operations

_RECORDS = {"Membership", "GroupMember", "CustomRole", "RoleBinding", "AccessRule", "Invite"}
_WRITES = {"upsert_record", "delete_record", "swap_record"}
_SRC = Path(__file__).resolve().parents[3] / "src" / "udl"


def _call_names(node: ast.AST) -> set[str]:
    found: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Attribute):
                found.add(child.func.attr)
            elif isinstance(child.func, ast.Name):
                found.add(child.func.id)
    return found


def _calls_access_writer(node: ast.AST) -> bool:
    names = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
    calls = _call_names(node)
    if names & _RECORDS and calls & _WRITES:
        return True
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        if isinstance(child.func, ast.Name) and child.func.id == "forget_workspace":
            return True
        if not isinstance(child.func, ast.Attribute):
            continue
        attr = child.func.attr
        if attr in {
            "save_role",
            "delete_role",
            "bind_role",
            "unbind_role",
            "delete_binding",
            "set_access_rule",
            "delete_access_rule",
        }:
            return True
        receiver = ast.unparse(child.func.value)
        if any(token in receiver for token in ("groups", "Groups(")) and attr in {
            "add",
            "remove",
            "delete",
            "remove_member_everywhere",
        }:
            return True
        if any(token in receiver for token in ("memberships", "Memberships(")) and attr in {
            "set",
            "remove",
        }:
            return True
    return False


def _operations() -> list[tuple[str, OperationMethod]]:
    found: list[tuple[str, OperationMethod]] = []
    for op in OperationRegistry.discover(orch_registry()):
        found.append((op.name, op.method))
    for name, op in hub_operations().items():
        found.append((name, op.method))
    return found


def test_every_operation_that_can_write_access_records_calls_ensure_may_change() -> None:
    missing: list[str] = []
    for name, method in _operations():
        try:
            source = inspect.getsource(method)
        except OSError, TypeError:
            continue
        tree = ast.parse(textwrap.dedent(source))
        names = _call_names(tree)
        if _calls_access_writer(tree) and "ensure_may_change" not in names:
            missing.append(name)
    assert not missing, (
        "Operations that can write access records without calling ensure_may_change: "
        f"{sorted(missing)}"
    )

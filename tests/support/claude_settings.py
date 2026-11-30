"""
--------------------------------
- claude_settings.py -
--------------------------------

What `~/.claude/settings.json` (and its project half) already allows, read only: a chat's smoke
test skips when its command would run without asking, because then no permission prompt comes to
answer.

It is here rather than in `tests/smoke/` so `tests/unit` can test it: the rules are the
`permissions.allow` entries that let a command run — a plain `Bash`, `Bash(*)`, `Bash(<command>…)`
and a prefix form such as `Bash(l*)`.
"""

# System Imports
import json
from pathlib import Path

# Package Imports
from pydantic import JsonValue

# Local Imports
from udl.db.models import JsonObject


def runs_without_asking(said: JsonValue, command: str) -> bool:
    """Whether a settings document's `permissions.allow` already lets `command` run without
    asking."""
    settings = as_object(said)
    if settings is None:
        return False
    permissions = as_object(settings.get("permissions"))
    if permissions is None:
        return False
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        return False
    return any(allows(one, command) for one in allow)


def allows(entry: JsonValue, command: str) -> bool:
    """Whether one `permissions.allow` entry lets `command` run without asking: `Bash`, `Bash(*)`,
    `Bash(<command>…)` (with or without a `:…` suffix) and a prefix form such as `Bash(l*)`."""
    if not isinstance(entry, str):
        return False
    flat = entry.replace(" ", "")
    if flat in ("Bash", "Bash(*)"):
        return True
    if not flat.startswith("Bash(") or not flat.endswith(")"):
        return False
    pattern = flat[len("Bash(") : -1].split(":", 1)[0]
    return pattern == command or (pattern.endswith("*") and command.startswith(pattern[:-1]))


def as_object(value: JsonValue) -> JsonObject | None:
    """`value` as a JSON object, or None when it is not one."""
    if not isinstance(value, dict):
        return None
    return {str(key): one for key, one in value.items()}


def read_settings(path: Path) -> JsonValue:
    """A settings file as it is (null when it is not there or is not JSON)."""
    try:
        return json.loads(path.read_text())
    except OSError, ValueError:
        return None


def user_settings(home: Path | None = None) -> JsonValue:
    """The person's own settings, as Claude Code reads them: `settings.json` and
    `settings.local.json` are **merged**, the local file's rules added to the main one's (a local
    file without an allow does not hide one the main file has)."""
    folder = home or Path.home() / ".claude"
    main = read_settings(folder / "settings.json")
    local = read_settings(folder / "settings.local.json")
    if main is None:
        return local
    if local is None:
        return main
    return _merged(main, local)


def _merged(main: JsonValue, local: JsonValue) -> JsonValue:
    """Two settings documents merged: each `permissions.allow` list is the other's, added."""
    one, two = as_object(main), as_object(local)
    if one is None or two is None:
        return main
    permissions = as_object(one.get("permissions"))
    other = as_object(two.get("permissions"))
    allow: list[JsonValue] = _list(permissions.get("allow")) if permissions is not None else []
    if other is not None:
        allow += _list(other.get("allow"))
    return {**one, "permissions": {**(permissions or {}), "allow": allow}}


def _list(value: JsonValue) -> list[JsonValue]:
    """`value` as a JSON array (an empty one when it is not)."""
    return list(value) if isinstance(value, list) else []

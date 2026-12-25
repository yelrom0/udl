"""The default guards that ship with udl (62.4): the data, and which of them fit a checkout.

Only generic tool and script names are here: no address, no path from a root or home folder,
and no value in an environment. What fits is read through the host's shell.
"""

# System Imports
import json
import re
import tomllib
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Literal, TypeGuard

# Local Imports
from udl.hosts.shell import HostShell
from udl.plugins.apps.orch.models import Guard


@dataclass(frozen=True)
class DefaultGuard:
    """One default guard rule, before it is made into a Guard for a checkout."""

    name: str
    ecosystem: Literal["python", "node", "make"]
    step: int
    within: int
    tool: str | None = None
    command: tuple[str, ...] = ()
    scripts: tuple[str, ...] = ()


PYTHON_DEFAULTS: Final[tuple[DefaultGuard, ...]] = (
    DefaultGuard(
        name="format",
        ecosystem="python",
        step=1,
        within=10,
        tool="ruff",
        command=("uv", "run", "ruff", "format", "--check", "."),
    ),
    DefaultGuard(
        name="lint",
        ecosystem="python",
        step=2,
        within=20,
        tool="ruff",
        command=("uv", "run", "ruff", "check", "."),
    ),
    DefaultGuard(
        name="types",
        ecosystem="python",
        step=2,
        within=20,
        tool="pyright",
        command=("uv", "run", "pyright"),
    ),
    DefaultGuard(
        name="types",
        ecosystem="python",
        step=2,
        within=20,
        tool="mypy",
        command=("uv", "run", "mypy", "."),
    ),
    DefaultGuard(
        name="test",
        ecosystem="python",
        step=3,
        within=45,
        tool="pytest",
        command=("uv", "run", "pytest"),
    ),
)

NODE_DEFAULTS: Final[tuple[DefaultGuard, ...]] = (
    DefaultGuard(
        name="format",
        ecosystem="node",
        step=1,
        within=10,
        scripts=("format:check", "check"),
    ),
    DefaultGuard(name="lint", ecosystem="node", step=2, within=20, scripts=("lint",)),
    DefaultGuard(name="types", ecosystem="node", step=2, within=20, scripts=("typecheck",)),
    DefaultGuard(name="test", ecosystem="node", step=3, within=45, scripts=("test",)),
    DefaultGuard(name="build", ecosystem="node", step=4, within=20, scripts=("build",)),
    DefaultGuard(name="e2e", ecosystem="node", step=5, within=45, scripts=("test:e2e", "e2e")),
)

MAKE_DEFAULT: Final[DefaultGuard] = DefaultGuard(
    name="check", ecosystem="make", step=1, within=45, command=("make", "check")
)

DEFAULT_GUARDS: Final[tuple[DefaultGuard, ...]] = (
    *PYTHON_DEFAULTS,
    *NODE_DEFAULTS,
    MAKE_DEFAULT,
)

_READ_TIMEOUT: Final = timedelta(seconds=10)


async def _read(shell: HostShell, checkout: str, name: str) -> str | None:
    """The text of `name` in `checkout`, read through the host's shell; None when absent."""
    result = await shell.run(
        ["sh", "-c", 'cat "$1" 2>/dev/null', "sh", name],
        cwd=checkout,
        check=False,
        within=_READ_TIMEOUT,
    )
    return result.stdout if result.returncode == 0 else None


async def _exists(shell: HostShell, checkout: str, name: str) -> bool:
    """Whether `name` is in `checkout`, asked through the host's shell."""
    result = await shell.run(
        ["sh", "-c", 'test -f "$1"', "sh", name],
        cwd=checkout,
        check=False,
        within=_READ_TIMEOUT,
    )
    return result.returncode == 0


def _is_dict(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _as_dict(value: object) -> dict[str, object]:
    return value if _is_dict(value) else {}


def _strings(value: object) -> list[str]:
    if not _is_list(value):
        return []
    return [one for one in value if isinstance(one, str)]


def _dependencies(text: str) -> set[str]:
    """The package names a pyproject.toml depends on (its own, optional and dev groups)."""
    try:
        loaded: object = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return set()
    data = _as_dict(loaded)
    found: list[str] = []
    project = _as_dict(data.get("project"))
    found.extend(_strings(project.get("dependencies")))
    optional = project.get("optional-dependencies")
    if _is_dict(optional):
        for group in optional.values():
            found.extend(_strings(group))
    groups = data.get("dependency-groups")
    if _is_dict(groups):
        for group in groups.values():
            found.extend(_strings(group))
    uv = _as_dict(_as_dict(data.get("tool")).get("uv"))
    found.extend(_strings(uv.get("dev-dependencies")))
    names: set[str] = set()
    for requirement in found:
        name = re.split(r"[\s<>=!~;\[]", requirement, maxsplit=1)[0].strip().lower()
        if name:
            names.add(name)
    return names


def _has_uv_settings(text: str) -> bool:
    """Whether a pyproject.toml has a [tool.uv] table."""
    try:
        loaded: object = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return False
    tool = _as_dict(_as_dict(loaded).get("tool"))
    return "uv" in tool


def _scripts(text: str) -> set[str]:
    """The script names a package.json has."""
    try:
        loaded: object = json.loads(text)
    except json.JSONDecodeError:
        return set()
    data = _as_dict(loaded)
    scripts = data.get("scripts")
    if not _is_dict(scripts):
        return set()
    return {
        str(name)
        for name, command in scripts.items()
        if not (isinstance(command, str) and "no test specified" in command)
    }


def _has_check_target(makefile: str) -> bool:
    """Whether a Makefile has a target named exactly `check` (not `check :=`, not `check-links`)."""
    for line in makefile.splitlines():
        if not line or line[0] in " \t#":
            continue
        match = re.match(r"^([^:=]+?)\s*::?(?!=)", line)
        if match is not None and "check" in match.group(1).split():
            return True
    return False


def _guard(rule: DefaultGuard, command: list[str]) -> Guard:
    return Guard(
        command=command,
        title=rule.name,
        on="push",
        step=rule.step,
        within=rule.within,
        required=True,
    )


async def guards_for(shell: HostShell, checkout: str) -> dict[str, Guard]:
    """The default guards that fit `checkout`: a Makefile check target on its own, else the
    Python tools pyproject.toml depends on and the package.json scripts of its package manager."""
    makefile = await _read(shell, checkout, "Makefile")
    if makefile is None:
        makefile = await _read(shell, checkout, "makefile")
    if makefile is not None and _has_check_target(makefile):
        return {"check": _guard(MAKE_DEFAULT, ["make", "check"])}

    guards: dict[str, Guard] = {}
    pyproject = await _read(shell, checkout, "pyproject.toml")
    if pyproject is not None and (
        await _exists(shell, checkout, "uv.lock") or _has_uv_settings(pyproject)
    ):
        dependencies = _dependencies(pyproject)
        for rule in PYTHON_DEFAULTS:
            if rule.tool in dependencies and rule.name not in guards:
                guards[rule.name] = _guard(rule, list(rule.command))

    package = await _read(shell, checkout, "package.json")
    if package is not None:
        scripts = _scripts(package)
        if await _exists(shell, checkout, "pnpm-lock.yaml"):
            manager = "pnpm"
        elif await _exists(shell, checkout, "yarn.lock"):
            manager = "yarn"
        elif await _exists(shell, checkout, "bun.lock") or await _exists(
            shell, checkout, "bun.lockb"
        ):
            manager = "bun"
        else:
            manager = "npm"
        for rule in NODE_DEFAULTS:
            script = next((one for one in rule.scripts if one in scripts), None)
            if script is None:
                continue
            name = rule.name if rule.name not in guards else f"node-{rule.name}"
            guards[name] = _guard(rule, [manager, "run", script])
    return guards

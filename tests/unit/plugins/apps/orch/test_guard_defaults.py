"""The default guards that ship with udl (62.4): what fits a checkout, and the data's safety."""

# System Imports
import json
import re
from pathlib import Path
from typing import TypeGuard

# Package Imports
import pytest

# Local Imports
from udl.hosts.shell import Host, LocalShell
from udl.plugins.apps.orch import guard_defaults
from udl.plugins.apps.orch.guard_defaults import DEFAULT_GUARDS, guards_for
from udl.plugins.apps.orch.models import Guard
from udl.plugins.apps.orch.records import Repo as RepoRecord


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def pyproject(*deps: str) -> str:
    listed = ", ".join(f'"{one}"' for one in deps)
    return f'[project]\nname = "x"\ndependencies = [{listed}]\n'


def package(scripts: list[str]) -> str:
    return json.dumps({"name": "x", "scripts": dict.fromkeys(scripts, "true")})


async def fitted(root: Path) -> dict[str, Guard]:
    return await guards_for(LocalShell(Host.local(str(root))), str(root))


async def test_a_uv_python_checkout_gets_its_tools(tmp_path: Path) -> None:
    write(
        tmp_path,
        "pyproject.toml",
        pyproject("ruff", "pyright", "pytest"),
    )
    write(tmp_path, "uv.lock", "")
    guards = await fitted(tmp_path)
    assert set(guards) == {"format", "lint", "types", "test"}
    assert guards["format"].command == ["uv", "run", "ruff", "format", "--check", "."]
    assert guards["lint"].command == ["uv", "run", "ruff", "check", "."]
    assert guards["types"].command == ["uv", "run", "pyright"]
    assert guards["test"].command == ["uv", "run", "pytest"]
    assert (guards["format"].step, guards["format"].within) == (1, 10)
    assert (guards["lint"].step, guards["lint"].within) == (2, 20)
    assert (guards["test"].step, guards["test"].within) == (3, 45)


async def test_mypy_is_used_when_pyright_is_not_a_dependency(tmp_path: Path) -> None:
    write(tmp_path, "pyproject.toml", pyproject("mypy"))
    write(tmp_path, "uv.lock", "")
    guards = await fitted(tmp_path)
    assert guards["types"].command == ["uv", "run", "mypy", "."]


@pytest.mark.parametrize(
    ("lock", "manager"),
    [("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"), ("package-lock.json", "npm")],
)
async def test_a_node_checkout_gets_its_scripts(tmp_path: Path, lock: str, manager: str) -> None:
    write(
        tmp_path,
        "package.json",
        package(["format:check", "lint", "typecheck", "test", "build", "test:e2e"]),
    )
    write(tmp_path, lock, "")
    guards = await fitted(tmp_path)
    assert set(guards) == {"format", "lint", "types", "test", "build", "e2e"}
    assert guards["format"].command == [manager, "run", "format:check"]
    assert guards["lint"].command == [manager, "run", "lint"]
    assert guards["types"].command == [manager, "run", "typecheck"]
    assert guards["test"].command == [manager, "run", "test"]
    assert guards["build"].command == [manager, "run", "build"]
    assert guards["e2e"].command == [manager, "run", "test:e2e"]
    assert (guards["build"].step, guards["build"].within) == (4, 20)
    assert (guards["e2e"].step, guards["e2e"].within) == (5, 45)


async def test_the_other_node_script_names_are_used_when_the_first_is_absent(
    tmp_path: Path,
) -> None:
    write(tmp_path, "package.json", package(["check", "e2e"]))
    write(tmp_path, "package-lock.json", "")
    guards = await fitted(tmp_path)
    assert set(guards) == {"format", "e2e"}
    assert guards["format"].command == ["npm", "run", "check"]
    assert guards["e2e"].command == ["npm", "run", "e2e"]


async def test_a_makefile_with_a_check_target_gets_only_make_check(tmp_path: Path) -> None:
    write(tmp_path, "Makefile", "check:\n\t@echo ok\n")
    write(tmp_path, "pyproject.toml", pyproject("ruff", "pytest"))
    write(tmp_path, "package.json", package(["test"]))
    guards = await fitted(tmp_path)
    assert set(guards) == {"check"}
    assert guards["check"].command == ["make", "check"]
    assert (guards["check"].step, guards["check"].within) == (1, 45)


async def test_uv_and_pnpm_side_by_side_keep_both_sets(tmp_path: Path) -> None:
    write(tmp_path, "pyproject.toml", pyproject("ruff", "pytest"))
    write(tmp_path, "uv.lock", "")
    write(tmp_path, "package.json", package(["lint", "test"]))
    write(tmp_path, "pnpm-lock.yaml", "")
    guards = await fitted(tmp_path)
    assert guards["format"].command == ["uv", "run", "ruff", "format", "--check", "."]
    assert guards["lint"].command == ["uv", "run", "ruff", "check", "."]
    assert guards["test"].command == ["uv", "run", "pytest"]
    node = {name: one for name, one in guards.items() if name.startswith("node-")}
    assert set(node) == {"node-lint", "node-test"}
    assert node["node-lint"].command == ["pnpm", "run", "lint"]


async def test_an_empty_checkout_gets_none(tmp_path: Path) -> None:
    assert await fitted(tmp_path) == {}


async def test_a_tool_or_script_that_is_not_there_gives_no_guard(tmp_path: Path) -> None:
    write(tmp_path, "pyproject.toml", pyproject("pytest"))
    write(tmp_path, "package.json", package(["test"]))
    write(tmp_path, "package-lock.json", "")
    guards = await fitted(tmp_path)
    assert set(guards) == {"test"}
    assert guards["test"].command == ["npm", "run", "test"]


def test_changed_removed_and_switched_off_defaults_survive_a_restart_and_a_new_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = RepoRecord.model_validate(
        {
            "project": "p",
            "name": "r",
            "github": "acme/x",
            "account": "github:work",
            "guards": {
                "format": Guard(command=["custom", "format"], step=3),
                "lint": Guard(command=["ruff", "check", "."], enabled=False),
            },
        }
    )
    saved = repo.model_dump_json()
    monkeypatch.setattr(guard_defaults, "DEFAULT_GUARDS", ())
    again = RepoRecord.model_validate_json(saved)
    assert set(again.guards) == {"format", "lint"}
    fmt = again.guards["format"]
    assert isinstance(fmt, Guard)
    assert fmt.command == ["custom", "format"]
    assert fmt.step == 3
    lint = again.guards["lint"]
    assert isinstance(lint, Guard)
    assert lint.enabled is False
    assert "test" not in again.guards


def test_the_shipped_data_has_no_address_path_or_env_value() -> None:
    def is_dict(value: object) -> TypeGuard[dict[str, object]]:
        return isinstance(value, dict)

    def is_list(value: object) -> TypeGuard[list[object] | tuple[object, ...]]:
        return isinstance(value, (list, tuple))

    def strings(value: object) -> list[str]:
        if isinstance(value, str):
            return [value]
        if is_dict(value):
            return [text for item in value.values() for text in strings(item)]
        if is_list(value):
            return [text for item in value for text in strings(item)]
        if hasattr(value, "__dataclass_fields__"):
            return [text for item in vars(value).values() for text in strings(item)]
        return []

    texts = strings(DEFAULT_GUARDS)
    assert texts
    for text in texts:
        assert not re.search(r"https?://|\b\d{1,3}(?:\.\d{1,3}){3}\b", text)
        assert not text.startswith(("/", "~"))
        assert "/home/" not in text
        assert "~/" not in text
    for one in DEFAULT_GUARDS:
        env = getattr(one, "env", {})
        assert env == {}


UV = '[project]\nname = "x"\ndependencies = ["pytest"]\n'
UV_SETTINGS = UV + "\n[tool.uv]\npackage = false\n"
NO_TEST = json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})
TEST = json.dumps({"scripts": {"test": "x"}})


@pytest.mark.parametrize(
    ("files", "commands"),
    [
        ({"Makefile": "check := yes\nall:\n\ttrue\n"}, {}),
        ({"Makefile": "check-links:\n\ttrue\n"}, {}),
        ({"Makefile": "lint check: deps\n\ttrue\n"}, {"check": ["make", "check"]}),
        ({"Makefile": "check:: deps\n\ttrue\n"}, {"check": ["make", "check"]}),
        ({"pyproject.toml": UV}, {}),
        ({"pyproject.toml": UV, "uv.lock": ""}, {"test": ["uv", "run", "pytest"]}),
        ({"pyproject.toml": UV_SETTINGS}, {"test": ["uv", "run", "pytest"]}),
        ({"pyproject.toml": "not = [toml", "uv.lock": ""}, {}),
        ({"package.json": NO_TEST, "package-lock.json": "{}"}, {}),
        ({"package.json": TEST, "bun.lock": ""}, {"test": ["bun", "run", "test"]}),
        ({"package.json": TEST, "bun.lockb": ""}, {"test": ["bun", "run", "test"]}),
        ({"package.json": "[1]"}, {}),
        ({"package.json": "{"}, {}),
    ],
    ids=[
        "a variable called check",
        "another target that starts with it",
        "one of two targets",
        "a double-colon target",
        "Python without uv",
        "uv's lock file",
        "uv's settings",
        "a broken pyproject.toml",
        "the test script npm init writes",
        "bun",
        "bun's older lock file",
        "a package.json that is a list",
        "a broken package.json",
    ],
)
async def test_what_fits_an_odd_checkout(
    tmp_path: Path, files: dict[str, str], commands: dict[str, list[str]]
) -> None:
    for name, text in files.items():
        (tmp_path / name).write_text(text)

    guards = await guards_for(LocalShell(Host.local(str(tmp_path))), str(tmp_path))

    assert {name: guard.command for name, guard in guards.items()} == commands

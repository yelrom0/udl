"""
------------------
- test_docs.py -
------------------

The docs are udl's own: every TOML block in README.md and docs/*.md loads into the settings it is
an example of, and every `udl` command a page shows is one the CLI has.

A block that is a package's pyproject.toml (a plugin's entry points) is read as one, and its entry
point groups must be udl's plugin kinds. A block's `[apps.<name>]`, `[integrations.<name>]` and
`[tools.<name>]` tables are checked by that plugin's own model, so a typo in an example is caught
here rather than by whoever copies it. A table for a plugin udl does not have (an example of a
plugin someone writes) is left to its page's prose.
"""

# System Imports
import re
import shlex
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any, Final

# Package Imports
from pydantic import BaseModel, ConfigDict, Field
from typer.core import TyperGroup

# Local Imports
from udl.config import Settings
from udl.core.service import UDLService
from udl.plugins.registry import (
    APPS,
    DOWNLOADERS,
    INTEGRATIONS,
    PLUGIN_KINDS,
    PluginRegistry,
)
from udl.plugins.settings import settings_model_of

ROOT: Final = Path(__file__).resolve().parents[2]
"""The repository's root, from tests/unit/test_docs.py."""

README: Final = ROOT / "README.md"
ORCHESTRATOR: Final = ROOT / "docs" / "orchestrator.md"

PAGES: Final[tuple[Path, ...]] = (README, *sorted((ROOT / "docs").glob("*.md")))
"""Every page whose config examples are checked: the README and the docs."""

COMMAND_PAGES: Final[tuple[Path, ...]] = (README, ORCHESTRATOR)
"""The pages whose commands are checked: the README's, and the orchestrator's (which is written
for this task, and says what every part of it runs)."""

BLOCK: Final = re.compile(r"^```(?P<lang>[\w-]*)\n(?P<body>.*?)^```$", re.M | re.S)
"""A fenced code block: its language, and its body."""

PROSE: Final = frozenset({"", "text", "console", "sh", "bash", "shell", "zsh"})
"""The languages a page writes commands in (a table or a JSON block holds none)."""

COMMAND: Final = re.compile(r"^\s*\$?\s*udl\b(?P<rest>.*)$", re.M)
"""A line that runs udl: `$ udl …`, or `udl …`."""

COMMENT: Final = re.compile(r"\s+#.*$")
"""A command's trailing comment (`udl orch inbox   # what it shows`)."""


def _blocks(page: Path, *, lang: str | None = None) -> Iterator[tuple[int, str]]:
    """Every fenced block of `page`, with the line it starts on — of one language, or of any (and
    with `lang=None`, only the ones commands are written in)."""
    text = page.read_text(encoding="utf-8")
    for found in BLOCK.finditer(text):
        found_lang = found["lang"]
        if lang is not None and found_lang != lang:
            continue
        if lang is None and found_lang not in PROSE:
            continue
        yield text.count("\n", 0, found.start()) + 1, found["body"]


class _Project(BaseModel):
    """Its `[project]` table: the entry points udl finds a plugin by."""

    model_config = ConfigDict(extra="forbid")

    entry_points: dict[str, dict[str, str]] = Field(alias="entry-points")


class _Package(BaseModel):
    """A package's pyproject.toml, as docs/plugins.md shows a plugin publishing itself."""

    model_config = ConfigDict(extra="forbid")

    project: _Project


def _registry() -> PluginRegistry:
    """udl's own plugins (a checkout's local ones are not what a doc example is about)."""
    return PluginRegistry.discover(builtin_only=True)


def _models(registry: PluginRegistry) -> dict[tuple[str, str], type[BaseModel]]:
    """Every plugin's settings model, by its kind's group and its name (a downloader's options
    model is its settings): what a doc's table for it is checked by."""
    found: dict[tuple[str, str], type[BaseModel]] = {}
    for info, plugin in registry.entries():
        model = settings_model_of(plugin)
        if model is not None:
            found[(info.kind, info.name)] = model
    return found


TABLES: Final = (
    ("apps", APPS.group),
    ("integrations", INTEGRATIONS.group),
    ("tools", DOWNLOADERS.group),
)
"""The config's tables of plugin settings, and the kind of plugin each is for."""


def _problems(where: str, body: str, registry: PluginRegistry) -> list[str]:
    """What is wrong with one TOML block, as the page would have to fix it: nothing when it is
    udl's config, a package's entry points, or a plugin's table its own model accepts."""
    try:
        data = tomllib.loads(body)
    except tomllib.TOMLDecodeError as error:
        return [f"{where}: not TOML: {error}"]
    if "project" in data:
        try:
            package = _Package.model_validate(data)
        except Exception as error:  # noqa: BLE001  (any pydantic refusal is the page's)
            return [f"{where}: not a package's entry points: {error}"]
        groups = {kind.group for kind in PLUGIN_KINDS}
        return [
            f"{where}: {group!r} is not an entry point group udl loads"
            for group in package.project.entry_points
            if group not in groups
        ]
    try:
        settings = Settings.model_validate(data)
    except Exception as error:  # noqa: BLE001  (any pydantic refusal is the page's)
        return [f"{where}: not udl's config: {error}"]
    models = _models(registry)
    found: list[str] = []
    for section, group in TABLES:
        for name, table in getattr(settings, section).items():
            model = models.get((group, name))
            if model is None:
                continue  # (an example of a plugin udl does not have, which its page explains)
            try:
                model.model_validate(table)
            except Exception as error:  # noqa: BLE001  (the plugin's own model is the judge)
                found.append(f"{where}: [{section}.{name}] is not what {name} takes: {error}")
    return found


def test_every_config_example_loads() -> None:
    registry = _registry()
    problems = [
        problem
        for page in PAGES
        for line, body in _blocks(page, lang="toml")
        for problem in _problems(f"{page.relative_to(ROOT)}:{line}", body, registry)
    ]

    assert not problems, "\n".join(problems)


# ---------------------------------------------------------------------------------------------
# The commands a page shows
# ---------------------------------------------------------------------------------------------


def _tree(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every command under `command` (as tests/interface/test_parity.py walks them), and every
    group above one, with the command itself."""
    yield path, command
    if isinstance(command, TyperGroup):
        for name, sub in command.commands.items():
            yield from _tree(sub, (*path, name))


def _commands() -> dict[tuple[str, ...], Any]:
    """Every command the CLI has — udl's own, and the ones its plugins' operations add — by its
    path, with the groups above them (`udl orch` is a group; `udl orch inbox` is a command)."""
    import typer.main

    from udl.interfaces.adapters import cli_groups
    from udl.interfaces.cli.app import PLUGIN_COMMANDS, app

    service = UDLService(Settings(), registry=_registry())
    found = dict(_tree(typer.main.get_command(app)))
    for name, group in cli_groups(service.operations, written=PLUGIN_COMMANDS).items():
        found |= {(name, *path): sub for path, sub in _tree(group)}
        found[(name,)] = group
    return found


def _takes_arguments(command: Any) -> bool:
    """Whether `command` takes arguments of its own: a command does (its options and its words),
    and a group does not — its own words are the ones `_a_value` allows it (`udl fetch <url>`)."""
    return not isinstance(command, TyperGroup)


def _a_value(token: str) -> bool:
    """Whether `token` is a value rather than a command's name: a flag, a URL, a path, a host, or
    a placeholder (`<url>`) — none of which is a word a command is called by."""
    return token.startswith(("-", "<", ".", "/", "~")) or any(
        one in token for one in ("/", ":", ".")
    )


def _named(tokens: list[str], commands: Mapping[tuple[str, ...], Any]) -> tuple[str, ...]:
    """The command `tokens` runs: as many of its first words as lead to one (a word that does not
    is an argument, like a task's key or a URL)."""
    path: tuple[str, ...] = ()
    for token in tokens:
        if (*path, token) in commands:
            path = (*path, token)
        else:
            break
    return path


def test_every_command_shown_is_one_udl_has() -> None:
    assert ORCHESTRATOR.exists(), "docs/orchestrator.md is the page this task writes"
    commands = _commands()
    problems: list[str] = []
    for page in COMMAND_PAGES:
        where = page.relative_to(ROOT)
        for line, body in _blocks(page):
            # (A line that goes on ends with a backslash: it is one command.)
            joined = body.replace("\\\n", " ")
            for found in COMMAND.finditer(joined):
                try:
                    tokens = shlex.split(COMMENT.sub("", found["rest"]))
                except ValueError as error:
                    problems.append(f"{where}:{line}: cannot read the line: {error}")
                    continue
                path = _named(tokens, commands)
                if path and _takes_arguments(commands[path]):
                    continue  # (a command, and then its arguments)
                if path and all(_a_value(token) for token in tokens[len(path) :]):
                    # (`udl orch runners`, or `udl fetch <url>`: a group's own arguments.)
                    continue
                first = tokens[0] if tokens else ""
                # (`udl <url>…` is udl get, which has no words of its own.)
                if first.startswith("<") or "://" in first or first.endswith(".md") or "/" in first:
                    continue
                problems.append(
                    f"{where}:{line}: `udl {' '.join(tokens)}` is not a command udl has"
                )
    assert not problems, "\n".join(problems)

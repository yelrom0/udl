"""
------------------
- test_docs.py -
------------------

The docs are udl's own: every TOML block in README.md and docs/*.md loads into the settings it is
an example of, and every `udl` command a page shows is one the CLI has — and takes the options,
values and arguments the page gives it.

A block that is a package's pyproject.toml (a plugin's entry points) is read as one, and its entry
point groups must be udl's plugin kinds. A block's `[apps.<name>]`, `[integrations.<name>]` and
`[tools.<name>]` tables are checked by that plugin's own model, so a typo in an example is caught
here rather than by whoever copies it. A table for a plugin udl does not have (an example of a
plugin someone writes) is left to its page's prose.
"""

# System Imports
import asyncio
import re
import shlex
import tomllib
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Final
from uuid import UUID

# Package Imports
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from typer.core import TyperArgument, TyperCommand, TyperGroup, TyperOption

# Local Imports
from udl.config import Settings
from udl.core.service import UDLService
from udl.people.permissions import BUILT_IN_ROLES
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
PEOPLE: Final = ROOT / "docs" / "people.md"

PAGES: Final[tuple[Path, ...]] = (README, *sorted((ROOT / "docs").glob("*.md")))
"""Every page whose config examples are checked: the README and the docs."""

COMMAND_PAGES: Final[tuple[Path, ...]] = (README, ORCHESTRATOR, PEOPLE)
"""The pages whose commands are checked: the README's, the orchestrator's (which is written
for this task, and says what every part of it runs), and the people guide."""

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
        except ValidationError as error:
            return [f"{where}: not a package's entry points: {error}"]
        groups = {kind.group for kind in PLUGIN_KINDS}
        return [
            f"{where}: {group!r} is not an entry point group udl loads"
            for group in package.project.entry_points
            if group not in groups
        ]
    try:
        settings = Settings.model_validate(data)
    except ValidationError as error:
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
            except ValidationError as error:  # (the plugin's own model is the judge)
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


def _tree(
    command: TyperCommand | TyperGroup, path: tuple[str, ...] = ()
) -> Iterator[tuple[tuple[str, ...], TyperCommand | TyperGroup]]:
    """Every command under `command` (as tests/interface/test_parity.py walks them), and every
    group above one, with the command itself."""
    yield path, command
    if isinstance(command, TyperGroup):
        for name, sub in command.commands.items():
            assert isinstance(sub, TyperCommand | TyperGroup)  # (what a group holds)
            yield from _tree(sub, (*path, name))


def _commands() -> dict[tuple[str, ...], TyperCommand | TyperGroup]:
    """Every command the CLI has — udl's own, and the ones its plugins' operations add — by its
    path, with the groups above them (`udl orch` is a group; `udl orch inbox` is a command)."""
    import typer.main

    from udl.interfaces.adapters import cli_groups
    from udl.interfaces.cli.app import PLUGIN_COMMANDS, app

    service = UDLService(Settings(), registry=_registry())
    root = typer.main.get_command(app)
    assert isinstance(root, TyperGroup)  # (udl's own app is a group; typer makes it one)
    found = dict(_tree(root))
    for name, group in cli_groups(service.operations, written=PLUGIN_COMMANDS).items():
        found |= {(name, *path): sub for path, sub in _tree(group)}
        found[(name,)] = group
    return found


def _refused(command: TyperCommand, args: list[str]) -> str | None:
    """What `command` makes of `args`, when it would refuse them: an option it has not got, a word
    where it takes none, or a value it will not take (a choice outside its list). None when the
    line is one it would run.

    (It reads the command's options and arguments rather than parsing the line, so that a file
    option's default is not opened, and nothing runs.)"""
    options: dict[str, TyperOption] = {}
    arguments: list[TyperArgument] = []
    for parameter in command.params:
        name = parameter.name
        assert name is not None  # (every option and argument of a command is named)
        if isinstance(parameter, TyperOption):
            for one in (*parameter.opts, *parameter.secondary_opts):
                options[one] = parameter
        elif isinstance(parameter, TyperArgument):
            arguments.append(parameter)
    given: dict[TyperOption | TyperArgument, str] = {}
    words: list[str] = []
    waiting: TyperOption | None = None
    for token in args:
        if waiting is not None:
            given[waiting] = token
            waiting = None
            continue
        name = token.split("=", 1)[0]
        if name in options:
            parameter = options[name]
            if parameter.is_flag or parameter.count:
                given[parameter] = "1"
            elif "=" in token:
                given[parameter] = token.split("=", 1)[1]
            else:
                waiting = parameter
            continue
        if token.startswith("-"):
            return f"no such option: {name}"
        words.append(token)
    if waiting is not None:
        return f"option {waiting.opts[0]} needs a value"
    # (An argument of `nargs=-1` takes as many words as a line gives it.)
    if not any(one.nargs == -1 for one in arguments) and len(words) > len(arguments):
        return f"it takes {len(arguments)} argument(s), not {len(words)}"
    for argument, word in zip(arguments, words, strict=False):
        given[argument] = word
    for argument in arguments:
        if argument.required and argument not in given:
            return f"{argument.name or 'an argument'} is needed"
    for parameter in options.values():
        if parameter.required and parameter not in given:
            return f"option {parameter.opts[0]} is needed"
        choices = getattr(parameter.type, "choices", None)
        value = given.get(parameter)
        if choices and value is not None and value not in choices:
            return f"{value!r} is not one of {', '.join(choices)}"
    return None


SHELL: Final = (">", ">>", "2>", "|", "||", "&&", ";")
"""What ends a command in a shell: a redirect's file, or the next command of a pipe."""


def _before_redirection(tokens: list[str]) -> list[str]:
    """The words of one command: `udl chain export example.com > example.yaml` runs udl with three
    words, and the file it writes is the shell's."""
    for found, token in enumerate(tokens):
        if token in SHELL or token.startswith((">", "2>")):
            return tokens[:found]
    return tokens


def _a_value(token: str) -> bool:
    """Whether `token` is a value rather than a command's name: a flag, a URL, a path, a host, or
    a placeholder (`<url>`) — none of which is a word a command is called by."""
    return token.startswith(("-", "<", ".", "/", "~")) or any(
        one in token for one in ("/", ":", ".")
    )


def _named(
    tokens: list[str], commands: Mapping[tuple[str, ...], TyperCommand | TyperGroup]
) -> tuple[str, ...]:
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
    assert PEOPLE.exists(), "docs/people.md is the people guide"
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
                tokens = _before_redirection(tokens)
                path = _named(tokens, commands)
                command = commands[path] if path else None
                if isinstance(command, TyperCommand):
                    # (A command, and then its arguments: they must be ones it takes.)
                    problem = _refused(command, tokens[len(path) :])
                    if problem is not None:
                        problems.append(f"{where}:{line}: `udl {' '.join(tokens)}`: {problem}")
                    continue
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


ROLE_ROW: Final = re.compile(
    r"^\|\s*`(?P<role>owner|admin|member|guest|agent-[a-z-]+|automation-basic)`\s*\|"
    r"\s*(?P<what>[^|]*?)\s*\|$",
    re.M,
)
"""One row of the people guide's built-in role table: the role, and what it may do."""


def _role_table(page: Path) -> dict[str, list[str]]:
    """The role table in `page`, by role: the backticked permissions it says each role has."""
    return {
        match["role"]: re.findall(r"`([^`]+)`", match["what"])
        for match in ROLE_ROW.finditer(page.read_text(encoding="utf-8"))
    }


def test_the_people_guide_role_table_equals_built_in_roles() -> None:
    expected = {
        role: [permission for statement in statements for permission in statement.permissions]
        for role, statements in BUILT_IN_ROLES.items()
    }
    assert _role_table(PEOPLE) == expected


LINK: Final = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
HEADING: Final = re.compile(r"^#{1,6}\s+(.+?)\s*$", re.M)


def _anchor(text: str) -> str:
    return re.sub(r"[^a-z0-9 -]", "", text.lower()).strip().replace(" ", "-")


def test_every_link_in_the_people_guide_leads_somewhere() -> None:
    text = PEOPLE.read_text(encoding="utf-8")
    problems: list[str] = []
    for target in LINK.findall(text):
        if "://" in target:
            problems.append(f"{target}: external links are not checked")
            continue
        file_part, _, anchor = target.partition("#")
        path = (PEOPLE.parent / file_part).resolve() if file_part else PEOPLE
        if not path.exists():
            problems.append(f"{target}: no such file {path}")
            continue
        if anchor and path.suffix == ".md":
            anchors = {
                _anchor(found) for found in HEADING.findall(path.read_text(encoding="utf-8"))
            }
            if anchor not in anchors:
                problems.append(f"{target}: no such heading in {path.name}")
    assert not problems, "\n".join(problems)


def test_every_command_in_the_people_guide_runs(tmp_path: Path) -> None:
    """Each command in the guide's code blocks runs against a hub in a temporary folder."""
    from typer.testing import CliRunner

    from udl.hub.records import Workspace
    from udl.hub.services import WorkspaceServices
    from udl.interfaces.cli.app import app as cli_app
    from udl.people.records import Membership, Role, User, UserStatus
    from udl.people.tokens import AccessTokens

    async def seed(config: Path) -> UUID:
        services = WorkspaceServices(Settings.load(config))
        await services.hub.connect()
        try:
            await services.hub.upsert_record(Workspace(name="default"))
            await services.hub.upsert_record(
                User(handle="bob", email="bob.old@example.com", status=UserStatus.ACTIVE)
            )
            await services.hub.upsert_record(
                Membership(user="bob", workspace="default", role=Role.MEMBER)
            )
            issued = await AccessTokens(services.hub, clock=services.clock).issue(
                "bob", "old", scopes=["read"], workspaces=["default"]
            )
            return issued.access_token.id
        finally:
            await services.hub.close()

    def hub(name: str) -> tuple[Path, UUID]:
        folder = tmp_path / name
        folder.mkdir()
        config = folder / "config.toml"
        config.write_text(
            "[hub]\n"
            "enabled = true\n"
            'public_url = "https://hub.example"\n'
            f'workspace_db = "sqlite:///{folder / "workspaces" / "{workspace}.db"}"\n'
            "[[hub.db]]\n"
            'name = "hub"\n'
            'plugin = "sqlite"\n'
            f'url = "sqlite:///{folder / "hub.db"}"\n'
            "primary = true\n"
        )
        return config, asyncio.run(seed(config))

    runner = CliRunner()
    ran = 0
    for _, body in _blocks(PEOPLE):
        joined = body.replace("\\\n", " ")
        for found in COMMAND.finditer(joined):
            tokens = shlex.split(COMMENT.sub("", found["rest"]))
            config, token_id = hub(f"cmd-{ran}")
            tokens = [str(token_id) if word == "<token-id>" else word for word in tokens]
            result = runner.invoke(
                cli_app,
                ["--config", str(config), *tokens],
                env={"COLUMNS": "200"},
            )
            assert result.exit_code == 0, f"`udl {' '.join(tokens)}`: {result.output}"
            ran += 1
    assert ran >= 10


# ---------------------------------------------------------------------------------------------
# Installing from a checkout uses the locked versions
# ---------------------------------------------------------------------------------------------

INSTALL: Final = "scripts/install-tool.sh"
INLINE_CODE: Final = re.compile(r"`([^`]+)`", re.S)


def _snippets(page: Path) -> list[str]:
    """The page's code blocks and inline code, joined at backslash continuations."""
    text = page.read_text(encoding="utf-8")
    found = [body for _, body in _blocks(page)]
    found.extend(match.group(1) for match in INLINE_CODE.finditer(BLOCK.sub("", text)))
    return [snippet.replace("\\\n", " ") for snippet in found]


def _commands_with(page: Path, tool: str) -> list[str]:
    """Every command on a page that runs `tool` with something (one per line or inline code)."""
    return [
        " ".join(line.split())
        for snippet in _snippets(page)
        for line in snippet.splitlines()
        if f"{tool} " in line
    ]


def test_every_install_goes_through_the_script_that_checks_the_lock() -> None:
    """(61.3) `uv tool install` by hand reads no `uv.lock` and checks no hash."""
    assert sum(len(_commands_with(page, INSTALL)) for page in PAGES) >= 3

    by_hand = [
        f"{page.relative_to(ROOT)}: `{command}`"
        for page in PAGES
        for command in _commands_with(page, "uv tool install")
    ]
    assert by_hand == []


def test_no_hint_takes_an_extra_away() -> None:
    """Both ways of installing leave only the extras they are given: a hint for one of them alone
    would remove the browser, which is there unless somebody left it out."""
    install = re.compile(r"`((?:scripts/install-tool\.sh|uv sync) [^`]+)`")
    commands = [
        command
        for path in sorted((ROOT / "src").rglob("*.py"))
        for command in install.findall(path.read_text(encoding="utf-8"))
    ]

    assert commands
    assert [c for c in commands if not re.search(r"--all-extras|\bbrowser\b", c)] == []


def test_no_hint_installs_udl_from_pypi() -> None:
    """The `udl` on PyPI is somebody else's package: a hint that named it would have a user run a
    stranger's code."""
    named = re.compile(r"(?:pip|tool) install\s+(?:-\S+\s+)*['\"]?udl\b")
    sources = [*PAGES, *sorted((ROOT / "src").rglob("*.py"))]

    found = [
        str(path.relative_to(ROOT))
        for path in sources
        if named.search(path.read_text(encoding="utf-8"))
    ]
    assert found == []


INLINE = re.compile(r"`([^`\n]+)`")


def test_every_inline_udl_command_in_the_orchestrator_guide_is_one_udl_has() -> None:
    """(63.6: a command in running text is checked as one in a code block is.)"""
    commands = _commands()
    problems: list[str] = []
    text = ORCHESTRATOR.read_text(encoding="utf-8")
    for found in INLINE.finditer(text):
        code = found.group(1).strip()
        if not code.startswith("udl "):
            continue
        try:
            tokens = shlex.split(COMMENT.sub("", code))[1:]
        except ValueError as error:
            problems.append(f"`{code}`: cannot read: {error}")
            continue
        tokens = _before_redirection(tokens)
        path = _named(tokens, commands)
        command = commands[path] if path else None
        if isinstance(command, TyperCommand):
            problem = _refused(command, tokens[len(path) :])
            if problem is not None:
                problems.append(f"`{code}`: {problem}")
        elif not (path and all(_a_value(token) for token in tokens[len(path) :])):
            problems.append(f"`{code}` is not a command udl has")
    assert not problems, "\n".join(problems)

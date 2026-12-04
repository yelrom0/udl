"""
--------------------
- test_adapters.py -
--------------------

The CLI the adapters build for operations udl's own code hands them (`add_commands`), for what
the real app's tests do not reach: an operation whose CLISpec path is a command group's own, and a
group the caller already made.
"""

# System Imports
import inspect
from pathlib import Path
from typing import Any

# Package Imports
import pytest
import typer
import typer.core
import typer.main
from pydantic import BaseModel, create_model
from rich.console import Console
from typer.testing import CliRunner

# Local Imports
from support.engine import settings
from support.interfaces import Harness
from support.operations import ModelledRequest, Things, every_thing, find, modelled
from udl.core.operations import CLISpec, Operation
from udl.core.service import UDLService
from udl.errors import PluginError
from udl.interfaces.adapters import add_commands
from udl.interfaces.cli.common import Runtime, operation_of


def every() -> Operation:
    """The operation whose path is the `things` group's own: `udl gizmo things`."""
    return Operation.of(
        every_thing,
        name="every_thing",
        title="Every thing",
        cli=CLISpec(path=("gizmo", "things"), options={"count": "--count"}),
    )


def finding() -> Operation:
    """The operation under that group: `udl gizmo things find`."""
    return Operation.of(
        find,
        name="find",
        title="Find a thing",
        cli=CLISpec(path=("gizmo", "things", "find"), arguments=("key", "words")),
    )


def group_of(app: typer.Typer, *path: str) -> typer.core.TyperGroup:
    """The group at `path` in `app`, as a person's `udl` sees it."""
    found: object = typer.main.get_group(app)
    for word in path:
        assert isinstance(found, typer.core.TyperGroup)
        found = found.commands[word]
    assert isinstance(found, typer.core.TyperGroup)
    return found


def callback_name(group: typer.core.TyperGroup) -> str | None:
    """The operation a group's own command runs, if it has one."""
    return operation_of(inspect.unwrap(group.callback or print))


def test_an_operation_at_a_group_s_own_path_is_the_group_s_command() -> None:
    app = typer.Typer()

    add_commands(app, [every(), finding()], renderers={}, helps={})

    things = group_of(app, "gizmo", "things")
    assert things.invoke_without_command is True
    assert things.no_args_is_help is False
    assert callback_name(things) == "every_thing"
    assert operation_of(inspect.unwrap(things.commands["find"].callback or print)) == "find"


def test_a_group_the_caller_made_gets_its_commands_and_no_callback() -> None:
    app = typer.Typer()
    made = typer.Typer(help="Things.")
    app.add_typer(made, name="gizmo")

    add_commands(app, [finding()], renderers={}, helps={}, groups={("gizmo",): made})

    things = group_of(app, "gizmo", "things")
    assert things.invoke_without_command is False
    assert things.no_args_is_help is True
    assert callback_name(things) is None
    assert operation_of(inspect.unwrap(things.commands["find"].callback or print)) == "find"


def following() -> Operation:
    """The operation whose command the CLI lets a person follow: `udl gizmo follow`."""
    return Operation.of(
        every_thing, name="every_thing", title="Every thing", cli=CLISpec(path=("gizmo", "follow"))
    )


def modelled_thing() -> Operation:
    """The operation whose request has a field named like `parse`'s own parameter: `udl gizmo
    modelled`."""
    return Operation.of(
        modelled, name="modelled", title="Modelled", cli=CLISpec(path=("gizmo", "modelled"))
    )


_modelled: list[tuple[str, int]] = []


async def watched_model(console: Console, service: UDLService, request: ModelledRequest) -> None:
    """(What the command's watch drew: the request's own model, and its count.)"""
    _modelled.append((request.model, request.count))


_watched: list[tuple[str, str]] = []


async def watched(console: Console, service: UDLService, request: Things) -> None:
    """(What a command's watch does: the inbox redraws on events, so a test records the call.)"""
    _watched.append(("watched", str(request.count)))


@pytest.fixture(autouse=True)
def _nothing_drawn() -> None:
    """(The records of what a watch drew start empty, whatever another test left.)"""
    _watched.clear()
    _modelled.clear()


def test_a_command_that_follows_takes_watch_and_runs_its_watcher(tmp_path: Path) -> None:
    # (The flag is the CLI's own: it is not a field of the request, and the API and MCP never see
    # it — a command that follows is what a person reads, not what an agent calls.)
    app = typer.Typer()
    add_commands(app, [following()], renderers={}, helps={}, watchers={"every_thing": watched})
    # (The watcher is given a real service — the harness's — and records the request it was
    # given; a watch is the CLI's own, so it never reaches the operation.)
    harness = Harness(tmp_path)
    runtime = Runtime(settings=settings(tmp_path), make_service=harness.service, verbosity=0)

    result = CliRunner().invoke(app, ["gizmo", "follow", "--watch"], obj=runtime)

    assert result.exit_code == 0, result.output
    assert _watched == [("watched", "2")]  # (the request's own count)


def test_a_command_that_does_not_follow_has_no_watch() -> None:
    app = typer.Typer()
    add_commands(app, [finding()], renderers={}, helps={})

    result = CliRunner().invoke(app, ["gizmo", "things", "find", "--watch"])

    assert result.exit_code == 2  # (a usage error: there is no such option)
    assert "No such option" in result.output


def test_a_field_named_like_parse_s_own_parameter_is_read_by_its_option(
    tmp_path: Path,
) -> None:
    # (`udl orch agents set --model …` died with "parse() got multiple values for argument
    # 'model'": the request's fields are given to `parse` as keywords, and one named like its own
    # first parameter took its place. The parameter is positional-only now, so a field called
    # `model` — or anything else — is the request's.)
    app = typer.Typer()
    add_commands(
        app, [modelled_thing()], renderers={}, helps={}, watchers={"modelled": watched_model}
    )
    harness = Harness(tmp_path)

    result = CliRunner().invoke(
        app,
        ["gizmo", "modelled", "--model", "opus", "--count", "3", "--watch"],
        obj=Runtime(settings=settings(tmp_path), make_service=harness.service, verbosity=0),
    )

    assert result.exit_code == 0, result.output
    assert _modelled == [("opus", 3)]


def test_a_field_named_like_parse_s_own_parameter_is_read_from_a_file(tmp_path: Path) -> None:
    app = typer.Typer()
    add_commands(
        app, [modelled_thing()], renderers={}, helps={}, watchers={"modelled": watched_model}
    )
    whole = tmp_path / "request.json"
    whole.write_text('{"model": "opus", "count": 3}')
    harness = Harness(tmp_path)

    result = CliRunner().invoke(
        app,
        ["gizmo", "modelled", "-f", str(whole), "--watch"],
        obj=Runtime(settings=settings(tmp_path), make_service=harness.service, verbosity=0),
    )

    assert result.exit_code == 0, result.output
    assert _modelled == [("opus", 3)]


def kept_thing(name: str) -> Operation:
    """An operation whose request has a field named like one the command keeps for itself."""
    fields: dict[str, Any] = {name: (bool, False)}
    request = create_model("KeptRequest", **fields)

    async def kept(service: UDLService, request: BaseModel) -> Things:
        """Say every thing."""
        return Things()

    kept.__annotations__["request"] = request
    return Operation.of(kept, name="kept", title="Kept", cli=CLISpec(path=("gizmo", "kept")))


@pytest.mark.parametrize("name", ["ctx", "input_file", "as_json", "watch"])
def test_a_field_the_command_keeps_for_itself_is_refused_when_the_command_is_made(
    name: str,
) -> None:
    # (The command's own parameters are given to it by name, so a request field named like one
    # would take its place: `model` did until `parse`'s was made positional-only, and the rest
    # would make a duplicate parameter or be dropped. A plugin that adds one is told at build.)
    app = typer.Typer()

    with pytest.raises(PluginError, match=name):
        add_commands(app, [kept_thing(name)], renderers={}, helps={})


def test_a_watch_in_the_request_file_is_the_request_s_and_not_the_command_s(
    tmp_path: Path,
) -> None:
    # (The flag is read from the command's own options now, so a `watch` in `-f` is the request's:
    # no request has that field, so it is a usage error rather than a silent watch.)
    app = typer.Typer()
    add_commands(app, [following()], renderers={}, helps={}, watchers={"every_thing": watched})
    whole = tmp_path / "request.json"
    whole.write_text('{"count": 3, "watch": true}')
    harness = Harness(tmp_path)

    result = CliRunner().invoke(
        app,
        ["gizmo", "follow", "-f", str(whole)],
        obj=Runtime(settings=settings(tmp_path), make_service=harness.service, verbosity=0),
    )

    assert result.exit_code == 2  # (a usage error: the request has no such field)
    assert "watch" in result.output
    assert _watched == []


def test_the_watch_flag_still_follows_when_the_request_comes_from_a_file(tmp_path: Path) -> None:
    app = typer.Typer()
    add_commands(app, [following()], renderers={}, helps={}, watchers={"every_thing": watched})
    whole = tmp_path / "request.json"
    whole.write_text('{"count": 3}')
    harness = Harness(tmp_path)

    result = CliRunner().invoke(
        app,
        ["gizmo", "follow", "-f", str(whole), "--watch"],
        obj=Runtime(settings=settings(tmp_path), make_service=harness.service, verbosity=0),
    )

    assert result.exit_code == 0, result.output
    assert _watched == [("watched", "3")]

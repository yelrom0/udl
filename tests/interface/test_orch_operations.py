"""
---------------------------
- test_orch_operations.py -
---------------------------

26.6's catalogue through the interfaces udl makes for every app's operations: each operation's
CLI command (the card's own path), its API route (`POST /plugins/orch/<op>`) and its MCP tool
(`orch_<op>`), and each of them run for real by the owner over all three.

The harness's in-memory databases keep what they hold from one service to the next, so a project
is set through one service and read through another (each CLI run makes its own).
"""

# System Imports
import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Awaitable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

# Package Imports
import pytest
from mcp.types import TextContent
from typer.core import TyperCommand, TyperGroup

from support.ai_servers import FakeOpenRouter

# Local Imports
from support.api import client_for as api_client_for
from support.cli import CLI
from support.interfaces import Harness
from support.mcp import client_for as mcp_client_for
from support.runners import SharedRunner
from udl.db.manager import DBManager
from udl.interfaces.adapters import cli_groups
from udl.interfaces.cli.common import operation_of
from udl.plugins.ai.base import AIProviderConnection
from udl.plugins.ai.openrouter import OpenRouterProvider
from udl.plugins.apps.base import AppRecords
from udl.plugins.apps.orch.agents import AgentRole, ManagerPowers, SessionState
from udl.plugins.apps.orch.models import Actions
from udl.plugins.apps.orch.plugin import Orch
from udl.plugins.apps.orch.records import (
    Agent,
    AgentRecords,
    AgentSession,
    ModelOutage,
    SessionRecords,
)
from udl.plugins.registry import AI, APPS, RUNNERS
from udl.plugins.runners.base import SessionSpec

CATALOGUE: Final[dict[str, tuple[str, ...]]] = {
    "orch_inbox": ("orch", "inbox"),
    "orch_usage": ("orch", "agents", "usage"),
    "orch_list_projects": ("orch", "projects"),
    "orch_get_project": ("orch", "projects", "show"),
    "orch_set_project": ("orch", "projects", "set"),
    "orch_delete_project": ("orch", "projects", "rm"),
    "orch_set_repo": ("orch", "repos", "set"),
    "orch_delete_repo": ("orch", "repos", "rm"),
    "orch_list_features": ("orch", "features"),
    "orch_get_feature": ("orch", "features", "show"),
    "orch_set_feature": ("orch", "features", "set"),
    "orch_search": ("orch", "search"),
    "orch_list_tasks": ("orch", "tasks"),
    "orch_get_task": ("orch", "tasks", "show"),
    "orch_set_task": ("orch", "tasks", "set"),
    "orch_move_task": ("orch", "tasks", "move"),
    "orch_split_task": ("orch", "tasks", "split"),
    "orch_add_link": ("orch", "links", "add"),
    "orch_remove_link": ("orch", "links", "rm"),
    "orch_find_links": ("orch", "links", "find"),
    "orch_add_note": ("orch", "note"),
    "orch_import_plan": ("orch", "import"),
    "orch_list_agents": ("orch", "agents"),
    "orch_get_agent": ("orch", "agents", "show"),
    "orch_set_agent": ("orch", "agents", "set"),
    "orch_clear_outage": ("orch", "agents", "clear-outage"),
    "orch_delete_agent": ("orch", "agents", "rm"),
    "orch_pause_agent": ("orch", "agents", "pause"),
    "orch_resume_agent": ("orch", "agents", "resume"),
    "orch_get_session": ("orch", "agents", "session"),
    "orch_stop_session": ("orch", "agents", "stop"),
    "orch_send": ("orch", "agents", "send"),
    "orch_get_queue": ("orch", "queue", "show"),
    "orch_my_task": ("orch", "queue", "mine"),
    "orch_assign": ("orch", "queue", "add"),
    "orch_reorder_queue": ("orch", "queue", "set"),
    "orch_unassign": ("orch", "queue", "rm"),
    "orch_suggest": ("orch", "suggest"),
    "orch_report_bug": ("orch", "bugs", "report"),
    "orch_bugs": ("orch", "bugs"),
    "orch_bug_reports": ("orch", "bugs", "reports"),
    "orch_merge_bugs": ("orch", "bugs", "merge"),
    "orch_move_report": ("orch", "bugs", "move"),
    "orch_chat_start": ("orch", "chats", "start"),
    "orch_chat_send": ("orch", "chats", "send"),
    "orch_chat_list": ("orch", "chats"),
    "orch_chat_get": ("orch", "chats", "show"),
    "orch_chat_stop": ("orch", "chats", "stop"),
    "orch_chat_delete": ("orch", "chats", "rm"),
    "orch_chat_permission": ("orch", "chats", "allow"),
}
"""The card's CLI command for each of the catalogue's operations (26.6)."""


@pytest.fixture
def harness(tmp_path: Path) -> Harness:
    """A udl on the fakes, with orch, and one project in it."""
    found = Harness(tmp_path)
    found.registry.register(APPS, Orch)
    found.registry.register(RUNNERS, SharedRunner)  # (the runner a session is started on)
    return found


@pytest.fixture
async def with_a_project(harness: Harness) -> AsyncIterator[Harness]:
    """The harness, with the project every read of the catalogue is of, and a feature of it."""
    async with harness.service() as service:
        await service.call("orch_set_project", {"name": "udl", "title": "udl"})
        await service.call("orch_set_feature", {"key": "26", "title": "Work tracking"})
    yield harness  # noqa: PT022 - (the service closes itself: there is nothing to undo)


# ---------------------------------------------------------------------------------------------
# The command, the route and the tool, one operation at a time
# ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("name", "path"), sorted(CATALOGUE.items()))
async def test_the_cli_command_is_the_card_s(
    harness: Harness, name: str, path: tuple[str, ...]
) -> None:
    # (The groups are the ones the CLI makes for the operations a service has: `udl orch` is one
    # of its plugins' groups, built when a command runs.)
    async with harness.service() as service:
        groups = cli_groups(service.operations)

    command: Any = groups["orch"]
    for part in path[1:]:
        assert isinstance(command, TyperGroup), f"{' '.join(path)} is not a group"
        command = command.commands[part]

    assert isinstance(command, TyperGroup | TyperCommand)
    assert operation_of(inspect.unwrap(command.callback or print)) == name


@pytest.mark.parametrize("name", sorted(CATALOGUE))
async def test_the_api_route_is_there(harness: Harness, name: str) -> None:
    short = name.removeprefix("orch_")

    async with api_client_for(harness) as client:
        document = (await client.get("/openapi.json")).json()

    route = document["paths"][f"/plugins/orch/{short}"]["post"]
    assert route["operationId"] == name


@pytest.mark.parametrize(
    "name",
    # (44.2: clear_outage is a person's own button and CLI, never an agent's MCP tool.)
    sorted(name for name in CATALOGUE if name != "orch_clear_outage"),
)
async def test_the_mcp_tool_is_there(harness: Harness, name: str) -> None:
    async with mcp_client_for(harness) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}

    assert name in tools


def test_the_cli_sets_and_shows_an_agent_s_fallback_models(with_a_project: Harness) -> None:
    """(44.2: `udl orch agents set --fallback A --fallback B` keeps the order, and show reads
    the model it is on, what it switched from and its outages.)"""
    help_result = CLI(with_a_project)("orch", "agents", "set", "--help")
    assert help_result.exit_code == 0, help_result.output
    assert "empty list" in help_result.output.lower()

    async def seed(db: DBManager) -> object:
        until = datetime.now(UTC) + timedelta(hours=2)
        await db.upsert_record(
            Agent(
                name="boss",
                title="Boss",
                runner="fake",
                model="one",
                fallbacks=["two", "three"],
            )
        )
        return await db.upsert_record(
            ModelOutage(agent="boss", model="one", until=until, why="out", since=datetime.now(UTC))
        )

    with_a_project.seed(seed)
    set_result = CLI(with_a_project)(
        "orch",
        "agents",
        "set",
        "--name",
        "boss",
        "--title",
        "Boss",
        "--runner",
        "fake",
        "--model",
        "one",
        "--fallback",
        "two",
        "--fallback",
        "three",
        "--json",
    )
    assert set_result.exit_code == 0, set_result.output
    assert json.loads(set_result.stdout)["fallbacks"] == ["two", "three"]

    shown = CLI(with_a_project)("orch", "agents", "show", "boss", "--json")
    assert shown.exit_code == 0, shown.output
    answer = json.loads(shown.stdout)
    assert answer["current_model"] == "one"
    assert answer["switched_from"] == ""
    assert [one["model"] for one in answer["outages"]] == ["one"]


def test_the_cli_inbox_shows_a_model_ask_for_the_agents_owner(with_a_project: Harness) -> None:
    """(44.2: `udl orch inbox` shows the model ask too, linked to the agent, for its owner.)"""

    async def seed(db: DBManager) -> object:
        now = datetime.now(UTC)
        until = now + timedelta(hours=8)
        await db.upsert_record(Agent(name="boss", title="Boss", runner="fake", model="one"))
        await db.upsert_record(
            ModelOutage(agent="boss", model="one", until=until, why="out", since=now)
        )
        return None

    with_a_project.seed(seed)
    result = CLI(with_a_project)("orch", "inbox", "--json")

    assert result.exit_code == 0, result.output
    found = json.loads(result.stdout)
    asked = [one for one in found["actions"] if one["agent"] == "boss"]
    assert len(asked) == 1
    assert asked[0]["assignee"] == "user:owner"
    assert asked[0]["title"] == "Choose another model for boss"
    plain = CLI(with_a_project)("orch", "inbox")
    assert plain.exit_code == 0, plain.output
    assert "Choose another model for boss" in plain.stdout


def test_the_cli_clears_an_outage(with_a_project: Harness) -> None:
    """(44.2: `udl orch agents clear-outage` tries a model again.)"""

    async def seed(db: DBManager) -> object:
        until = datetime.now(UTC) + timedelta(hours=2)
        await db.upsert_record(Agent(name="boss", title="Boss", runner="fake", model="one"))
        return await db.upsert_record(
            ModelOutage(agent="boss", model="one", until=until, why="out", since=datetime.now(UTC))
        )

    with_a_project.seed(seed)
    result = CLI(with_a_project)("orch", "agents", "clear-outage", "boss", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["outages"] == []


async def test_the_api_clears_an_outage_and_mcp_does_not_offer_it(
    harness: Harness,
) -> None:
    """(44.2: the API has the route; MCP has no `orch_clear_outage` tool.)"""
    async with harness.service() as service:
        await service.call("orch_set_project", {"name": "udl", "title": "udl"})
        await service.call("orch_set_agent", {"name": "boss", "title": "Boss", "runner": "fake"})
        until = datetime.now(UTC) + timedelta(hours=2)
        await service.db.upsert_record(
            ModelOutage(agent="boss", model="", until=until, why="out", since=datetime.now(UTC))
        )
    async with api_client_for(harness) as client:
        answer = await client.post("/plugins/orch/clear_outage", json={"name": "boss"})
    async with mcp_client_for(harness) as client:
        tools = {tool.name for tool in (await client.list_tools()).tools}

    assert answer.status_code == 200, answer.text
    assert answer.json()["outages"] == []
    assert "orch_clear_outage" not in tools


# ---------------------------------------------------------------------------------------------
# Run for real, by the owner, over each interface
# ---------------------------------------------------------------------------------------------


def test_the_owner_reads_the_catalogue_over_the_cli(with_a_project: Harness) -> None:
    result = CLI(with_a_project)("orch", "projects", "--json")

    assert result.exit_code == 0, result.output
    assert [project["name"] for project in json.loads(result.stdout)["projects"]] == ["udl"]


def test_the_owner_sets_a_task_over_the_cli(with_a_project: Harness) -> None:
    result = CLI(with_a_project)(
        "orch", "tasks", "set", "--feature", "26", "--title", "Projects and repos", "--json"
    )

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["key"] == "26.1"


def test_the_owner_moves_a_task_by_its_key_over_the_cli(with_a_project: Harness) -> None:
    # (A key is text: `26.1` read as JSON would be the float 26.1, and the request would refuse
    # it. The same for a feature key of `26`.)
    made = CLI(with_a_project)(
        "orch", "tasks", "set", "--feature", "26", "--title", "One", "--json"
    )
    assert made.exit_code == 0, made.output

    result = CLI(with_a_project)("orch", "tasks", "move", "26.1", "ready", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["state"] == "ready"


async def test_the_owner_reads_the_catalogue_over_the_api(with_a_project: Harness) -> None:
    async with api_client_for(with_a_project) as client:
        answer = await client.post("/plugins/orch/list_projects", json={})

    assert answer.status_code == 200, answer.text
    assert [project["name"] for project in answer.json()["projects"]] == ["udl"]


async def test_a_move_over_the_api_says_who_made_it(with_a_project: Harness) -> None:
    # (The server's owner is a person, so the system note the move writes is `user:owner`'s:
    # `_by`'s owner branch, through the interface that sets it.)
    async with api_client_for(with_a_project) as client:
        await client.post(
            "/plugins/orch/set_task", json={"key": "26.1", "feature": "26", "title": "One"}
        )
        moved = await client.post("/plugins/orch/move_task", json={"key": "26.1", "to": "ready"})
        found = await client.post("/plugins/orch/get_task", json={"key": "26.1"})

    assert moved.status_code == 200, moved.text
    assert [
        (note["note_kind"], note["text"], note["author"]) for note in found.json()["notes"]
    ] == [("system", "open → ready, by user:owner.", "udl")]


async def test_the_owner_sets_a_project_over_the_api(harness: Harness) -> None:
    async with api_client_for(harness) as client:
        answer = await client.post(
            "/plugins/orch/set_project", json={"name": "udl", "title": "udl"}
        )

    assert answer.status_code == 200, answer.text
    assert answer.json()["title"] == "udl"


async def test_the_owner_reads_the_catalogue_over_mcp(with_a_project: Harness) -> None:
    async with mcp_client_for(with_a_project) as client:
        answer = await client.call_tool("orch_list_projects", {})

    assert not answer.is_error
    [found] = answer.content
    assert isinstance(found, TextContent)
    assert [project["name"] for project in json.loads(found.text)["projects"]] == ["udl"]


def test_the_owner_sets_and_reads_an_agent_over_the_cli(with_a_project: Harness) -> None:
    made = CLI(with_a_project)(
        "orch",
        "agents",
        "set",
        "--name",
        "boss",
        "--title",
        "Boss",
        "--runner",
        "fake",
        "--role",
        "manager",
        # (8.2: `model` is a request field named like `parse`'s own parameter, so this died with
        # "parse() got multiple values for argument 'model'" before it was made positional-only.)
        "--model",
        "fake/model",
        "--json",
    )
    assert made.exit_code == 0, made.output
    assert json.loads(made.stdout)["role"] == "manager"
    assert json.loads(made.stdout)["model"] == "fake/model"

    listed = CLI(with_a_project)("orch", "agents", "--json")

    assert listed.exit_code == 0, listed.output
    assert [one["agent"]["name"] for one in json.loads(listed.stdout)["items"]] == ["boss"]


def test_the_owner_reads_a_queue_over_the_cli(with_a_project: Harness) -> None:
    made = CLI(with_a_project)(
        "orch", "agents", "set", "--name", "boss", "--title", "Boss", "--runner", "fake", "--json"
    )
    assert made.exit_code == 0, made.output
    task = CLI(with_a_project)(
        "orch", "tasks", "set", "--feature", "26", "--title", "One", "--json"
    )
    assert task.exit_code == 0, task.output
    assigned = CLI(with_a_project)("orch", "queue", "add", "26.1", "--agent", "boss", "--json")
    assert assigned.exit_code == 0, assigned.output

    queue = CLI(with_a_project)("orch", "queue", "show", "boss", "--json")

    assert queue.exit_code == 0, queue.output
    assert [one["key"] for one in json.loads(queue.stdout)["tasks"]] == ["26.1"]


AN_AGENT: Final = ("agents", "set", "--name", "boss", "--title", "Boss", "--runner", "fake")
A_TASK: Final = ("tasks", "set", "--feature", "26", "--title", "One")
TAKEN: Final = ("queue", "add", "26.1", "--agent", "boss")


@pytest.mark.parametrize(
    ("name", "before", "argv"),
    [
        ("orch_list_agents", (), ("agents",)),
        ("orch_get_agent", (AN_AGENT,), ("agents", "show", "boss")),
        ("orch_set_agent", (), AN_AGENT),
        ("orch_clear_outage", (AN_AGENT,), ("agents", "clear-outage", "boss")),
        ("orch_delete_agent", (AN_AGENT,), ("agents", "rm", "boss")),
        ("orch_pause_agent", (AN_AGENT,), ("agents", "pause", "boss")),
        (
            "orch_resume_agent",
            (AN_AGENT, ("agents", "pause", "boss")),
            ("agents", "resume", "boss"),
        ),
        ("orch_get_queue", (AN_AGENT, A_TASK, TAKEN), ("queue", "show", "boss")),
        ("orch_my_task", (AN_AGENT, A_TASK, TAKEN), ("queue", "mine", "boss")),
        ("orch_assign", (AN_AGENT, A_TASK), TAKEN),
        (
            "orch_reorder_queue",
            (AN_AGENT, A_TASK, TAKEN),
            ("queue", "set", "boss", "--keys", "26.1"),
        ),
        ("orch_search", (A_TASK,), ("search", "One")),
        ("orch_unassign", (AN_AGENT, A_TASK, TAKEN), ("queue", "rm", "26.1")),
        ("orch_suggest", (AN_AGENT, A_TASK), ("suggest",)),
    ],
)
def test_the_owner_runs_each_operation_over_the_cli(
    with_a_project: Harness, name: str, before: tuple[tuple[str, ...], ...], argv: tuple[str, ...]
) -> None:
    """Every one of the card's operations, run for real by the owner over the CLI (the card's
    "an interface test per operation")."""
    for command in before:
        made = CLI(with_a_project)("orch", *command, "--json")
        assert made.exit_code == 0, made.output

    result = CLI(with_a_project)("orch", *argv, "--json")

    assert result.exit_code == 0, result.output
    assert isinstance(json.loads(result.stdout), dict), f"{name} answered no JSON"


def test_tag_bug_lists_exactly_the_two_tagged_tasks_over_the_cli(
    with_a_project: Harness,
) -> None:
    """29.15's Done when, on the CLI: with two tasks tagged `bug`, `tag:bug` lists exactly those
    two (newest change first), and a word of a title finds its task."""
    for argv in (
        ("tasks", "set", "26.1", "--feature", "26", "--title", "A bug one"),
        ("tasks", "set", "26.2", "--feature", "26", "--title", "Another one"),
        ("tasks", "set", "26.3", "--feature", "26", "--title", "Not a bug"),
        ("tasks", "set", "26.1", "--tags", "bug"),
        ("tasks", "set", "26.2", "--tags", "bug"),
    ):
        made = CLI(with_a_project)("orch", *argv, "--json")
        assert made.exit_code == 0, made.output

    found = CLI(with_a_project)("orch", "search", "tag:bug", "--json")
    assert found.exit_code == 0, found.output
    assert [one["key"] for one in json.loads(found.stdout)["tasks"]] == ["26.2", "26.1"]

    word = CLI(with_a_project)("orch", "search", "another", "--json")
    assert word.exit_code == 0, word.output
    assert [one["key"] for one in json.loads(word.stdout)["tasks"]] == ["26.2"]


async def test_tag_bug_lists_exactly_the_two_tagged_tasks_over_the_api_and_mcp(
    with_a_project: Harness,
) -> None:
    """The same, over the API and MCP."""
    async with with_a_project.service() as service:
        for key, title in (("26.1", "A bug one"), ("26.2", "Another one")):
            await service.call("orch_set_task", {"feature": "26", "key": key, "title": title})
        await service.call("orch_set_task", {"feature": "26", "key": "26.3", "title": "Not a bug"})
        await service.call("orch_set_task", {"key": "26.1", "tags": ["bug"]})
        await service.call("orch_set_task", {"key": "26.2", "tags": ["bug"]})

    async with api_client_for(with_a_project) as client:
        answered = await client.post("/plugins/orch/search", json={"query": "tag:bug"})
    assert answered.status_code == 200, answered.text
    assert [one["key"] for one in answered.json()["tasks"]] == ["26.2", "26.1"]

    async with mcp_client_for(with_a_project) as client:
        answer = await client.call_tool("orch_search", {"query": "tag:bug"})

    assert not answer.is_error
    [found] = answer.content
    assert isinstance(found, TextContent)
    assert [one["key"] for one in json.loads(found.text)["tasks"]] == ["26.2", "26.1"]


async def test_the_owner_runs_each_operation_over_the_api(harness: Harness) -> None:
    """The same three the CLI cannot set up on its own: a session's read, its stop and a message
    typed into it (the session is started here, on the harness, as the dispatcher starts one)."""
    async with harness.service() as service:
        await service.call("orch_set_project", {"name": "udl", "title": "udl"})
        await service.call("orch_set_agent", {"name": "boss", "title": "Boss", "runner": "fake"})
        records = AppRecords(service.db)
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        runner = await app.harnesses.runner("local", "fake")
        ref = await runner.start(SessionSpec(cwd=str(harness.tmp_path)))
        found = await SessionRecords(records).save_session(
            AgentSession(agent="boss", ref=ref, state=SessionState.IDLE)
        )
    async with api_client_for(harness) as client:
        read = await client.post("/plugins/orch/get_session", json={"session": str(found.id)})
        sent = await client.post(
            "/plugins/orch/send", json={"agent": "boss", "text": "Go on", "delivery": "turn"}
        )
        stopped = await client.post("/plugins/orch/stop_session", json={"session": str(found.id)})

    assert read.status_code == 200, read.text
    assert read.json()["id"] == str(found.id)
    assert sent.status_code == 200, sent.text
    assert sent.json()["turn"] == 0
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["state"] == "ended"


async def test_the_owner_asks_what_to_do_next_over_mcp(with_a_project: Harness) -> None:
    async with api_client_for(with_a_project) as client:
        made = await client.post(
            "/plugins/orch/set_task", json={"key": "26.1", "feature": "26", "title": "One"}
        )
        agent = await client.post(
            "/plugins/orch/set_agent",
            json={"name": "boss", "title": "Boss", "runner": "fake"},
        )
    assert made.status_code == 200, made.text
    assert agent.status_code == 200, agent.text

    async with mcp_client_for(with_a_project) as client:
        answer = await client.call_tool("orch_suggest", {"project": "udl"})

    assert not answer.is_error
    [found] = answer.content
    assert isinstance(found, TextContent)
    assert [one["task"] for one in json.loads(found.text)["suggestions"]] == ["26.1"]


# ---------------------------------------------------------------------------------------------
# 46.1: bugs and their reports, through each interface
# ---------------------------------------------------------------------------------------------


def test_reporting_a_bug_twice_makes_one_bug_and_the_tenth_makes_it_urgent(
    with_a_project: Harness,
) -> None:
    """46.1's Done when, on the CLI."""
    first = CLI(with_a_project)(
        "orch", "bugs", "report", "--title", "Saving fails", "--fingerprint", "x", "--json"
    )
    assert first.exit_code == 0, first.output
    one = json.loads(first.stdout)
    assert one["new"] is True
    assert one["reports"] == 1
    second = CLI(with_a_project)(
        "orch", "bugs", "report", "--title", "Saving fails", "--fingerprint", "x", "--json"
    )
    assert second.exit_code == 0, second.output
    two = json.loads(second.stdout)
    assert two["task"] == one["task"]
    assert two["new"] is False
    assert two["reports"] == 2
    for number in range(3, 11):
        made = CLI(with_a_project)(
            "orch", "bugs", "report", "--title", "Saving fails", "--fingerprint", "x", "--json"
        )
        assert made.exit_code == 0, made.output
        assert json.loads(made.stdout)["reports"] == number
    listed = CLI(with_a_project)("orch", "bugs", "--json")
    assert listed.exit_code == 0, listed.output
    bugs = json.loads(listed.stdout)["bugs"]
    assert len(bugs) == 1
    assert bugs[0]["key"] == one["task"]
    assert bugs[0]["reports"] == 10
    assert bugs[0]["priority"] == "urgent"


async def test_the_owner_reports_lists_merges_and_moves_bugs_over_the_api(
    with_a_project: Harness,
) -> None:
    async with api_client_for(with_a_project) as client:
        first = await client.post(
            "/plugins/orch/report_bug",
            json={"title": "one", "fingerprint": "api-fp"},
        )
        second = await client.post(
            "/plugins/orch/report_bug",
            json={"title": "one", "fingerprint": "api-fp", "external_id": "api-2"},
        )
        assert first.status_code == 200, first.text
        assert second.status_code == 200, second.text
        key = first.json()["task"]
        assert second.json()["task"] == key
        assert second.json()["reports"] == 2
        other = await client.post(
            "/plugins/orch/report_bug",
            json={"title": "two", "fingerprint": "api-other"},
        )
        assert other.status_code == 200, other.text
        other_key = other.json()["task"]
        listed = await client.post("/plugins/orch/bugs", json={})
        assert listed.status_code == 200, listed.text
        assert len(listed.json()["bugs"]) == 2
        reports = await client.post("/plugins/orch/bug_reports", json={"task": key})
        assert reports.status_code == 200, reports.text
        assert len(reports.json()["reports"]) == 2
        report_id = reports.json()["reports"][0]["id"]
        moved = await client.post(
            "/plugins/orch/move_report", json={"report": report_id, "into": other_key}
        )
        assert moved.status_code == 200, moved.text
        assert moved.json()["task"] == other_key
        merged = await client.post(
            "/plugins/orch/merge_bugs", json={"source": key, "into": other_key}
        )
        assert merged.status_code == 200, merged.text
        assert merged.json()["reports"] == 3


async def test_the_owner_reports_lists_merges_and_moves_bugs_over_mcp(
    with_a_project: Harness,
) -> None:
    async with mcp_client_for(with_a_project) as client:
        first = await client.call_tool("orch_report_bug", {"title": "one", "fingerprint": "mcp-fp"})
        second = await client.call_tool(
            "orch_report_bug",
            {"title": "one", "fingerprint": "mcp-fp", "external_id": "mcp-2"},
        )
        assert not first.is_error
        assert not second.is_error
        [one_content] = first.content
        [two_content] = second.content
        assert isinstance(one_content, TextContent)
        assert isinstance(two_content, TextContent)
        one = json.loads(one_content.text)
        two = json.loads(two_content.text)
        assert two["task"] == one["task"]
        other = await client.call_tool(
            "orch_report_bug", {"title": "two", "fingerprint": "mcp-other"}
        )
        [other_content] = other.content
        assert isinstance(other_content, TextContent)
        other_key = json.loads(other_content.text)["task"]
        listed = await client.call_tool("orch_bugs", {})
        [listed_content] = listed.content
        assert isinstance(listed_content, TextContent)
        assert len(json.loads(listed_content.text)["bugs"]) == 2
        reports = await client.call_tool("orch_bug_reports", {"task": one["task"]})
        [reports_content] = reports.content
        assert isinstance(reports_content, TextContent)
        report_id = json.loads(reports_content.text)["reports"][0]["id"]
        moved = await client.call_tool("orch_move_report", {"report": report_id, "into": other_key})
        assert not moved.is_error
        merged = await client.call_tool(
            "orch_merge_bugs", {"source": one["task"], "into": other_key}
        )
        assert not merged.is_error
        [merged_content] = merged.content
        assert isinstance(merged_content, TextContent)
        assert json.loads(merged_content.text)["reports"] == 3


# ---------------------------------------------------------------------------------------------
# 28.7: the switch, as the card writes it
# ---------------------------------------------------------------------------------------------


@pytest.fixture
async def with_a_merger(harness: Harness) -> AsyncIterator[Harness]:
    """A udl on the fakes, its project, and `claude`, a manager of it (28.7's merger)."""
    async with harness.service() as service:
        await service.call("orch_set_project", {"name": "udl", "title": "udl"})
        await AgentRecords(AppRecords(service.db)).save_agent(
            Agent(
                name="claude",
                title="Claude",
                runner="fake",
                host="local",
                role=AgentRole.MANAGER,
                manages=ManagerPowers(assign=True, answer=True, review=True, plan=True),
            )
        )
    yield harness  # noqa: PT022 - (the service closes itself: there is nothing to undo)


def test_the_owner_turns_auto_merge_on_over_the_cli(with_a_merger: Harness) -> None:
    """(The card's own line: `udl orch projects auto-merge udl --on --merger claude`.)"""
    result = CLI(with_a_merger)(
        "orch", "projects", "auto-merge", "udl", "--on", "--merger", "claude"
    )

    assert result.exit_code == 0, result.output
    shown = CLI(with_a_merger)("orch", "projects", "show", "udl", "--json")
    assert shown.exit_code == 0, shown.output
    found = json.loads(shown.stdout)
    assert (found["project"]["auto_merge"], found["project"]["merger"]) == (True, "claude")


# ---------------------------------------------------------------------------------------------
# 27.14: what each agent has left, on the CLI and over MCP
# ---------------------------------------------------------------------------------------------


def test_the_usage_table_shows_a_paid_and_a_free_agent(harness: Harness) -> None:
    """The card's Done when: a paid agent's money left and a free agent's requests left, with
    its reset time, on the CLI and over MCP."""
    _wire_openrouter(harness)

    def seed(db: DBManager) -> Awaitable[object]:
        return db.upsert_record(
            AIProviderConnection(
                name="openrouter",
                plugin="openrouter",
                options={"api_key": "sk-or-v1-test"},
                default_model="fake-1",
            )
        )

    harness.seed(seed)
    harness.seed(_save_agents)

    result = CLI(harness)("orch", "agents", "usage", "--json")

    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)["items"]
    by = {one["agent"]: one for one in rows}
    # (FakeOpenRouter's key has a limit and is not on the free tier: a paid key, 1,000 a day.)
    assert by["deepseek-b"]["paid"]["left"] == "8.75"
    assert by["ernie-c"]["free"] is not None
    assert by["ernie-c"]["free"]["allowance"] == 1000
    assert by["ernie-c"]["free"]["resets_at"].endswith("T00:00:00Z")

    # (The table, not just --json: the renderer is what a person reads.)
    table = CLI(harness)("orch", "agents", "usage")

    assert table.exit_code == 0, table.output
    assert "deepseek-b" in table.stdout
    assert "ernie-c" in table.stdout
    assert "8.75" in table.stdout
    assert "1,000" in table.stdout


async def _save_agents(db: DBManager) -> None:
    """(The two agents the usage table is of: one paid, one free.)"""
    await db.upsert_record(
        Agent(name="deepseek-b", title="deepseek-b", runner="fake", model="deepseek/chat")
    )
    await db.upsert_record(
        Agent(name="ernie-c", title="ernie-c", runner="fake", model="deepseek/free")
    )


def _wire_openrouter(harness: Harness, fake: FakeOpenRouter | None = None) -> FakeOpenRouter:
    """(The fake OpenRouter, as the provider's transport: the service's HTTP client is the
    fake's, so nothing here patches the provider itself.)"""
    fake = fake or FakeOpenRouter()
    harness.registry.register(AI, OpenRouterProvider)
    harness.http = fake.http()
    return fake


async def test_the_usage_comes_over_mcp(harness: Harness) -> None:
    """(The same answer over MCP: the operation is offered, and its rows are the CLI's —
    the paid key's money and the free agent's requests.)"""
    _wire_openrouter(harness)

    async with harness.service() as service:
        await service.db.upsert_record(
            AIProviderConnection(
                name="openrouter",
                plugin="openrouter",
                options={"api_key": "sk-or-v1-test"},
                default_model="fake-1",
            )
        )
        await _save_agents(service.db)

    async with mcp_client_for(harness) as client:
        listed = (await client.list_tools()).tools
        assert "orch_usage" in {tool.name for tool in listed}

        answer = await client.call_tool("orch_usage", {})

    assert answer is not None
    first = answer.content[0]
    assert isinstance(first, TextContent)
    rows = json.loads(first.text)["items"]
    by = {one["agent"]: one for one in rows}
    assert by["deepseek-b"]["paid"]["left"] == "8.75"
    assert by["ernie-c"]["free"]["allowance"] == 1000


def test_an_agent_s_answer_carries_its_usage_line(harness: Harness) -> None:
    """(27.14: `orch_get_agent` fills `AgentInfo.usage` — the one-line `line` — and asks the
    provider once, not once per agent.)"""
    _wire_openrouter(harness)

    def seed(db: DBManager) -> Awaitable[object]:
        return db.upsert_record(
            AIProviderConnection(
                name="openrouter",
                plugin="openrouter",
                options={"api_key": "sk-or-v1-test"},
                default_model="fake-1",
            )
        )

    harness.seed(seed)
    harness.seed(_save_agents)

    result = CLI(harness)("orch", "agents", "show", "deepseek-b", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["usage"] == "$8.75 of $10 left"


def test_the_provider_is_the_one_the_model_names(harness: Harness) -> None:
    """(27.14: an agent whose model names a provider spends that provider's key, not the first
    enabled connection's — here an `openai` connection that answers nothing is first.)"""
    from udl.plugins.ai.openai import OpenAICompatibleProvider

    _wire_openrouter(harness)
    harness.registry.register(AI, OpenAICompatibleProvider)

    def seed(db: DBManager) -> Awaitable[object]:
        return _two_connections(db)

    harness.seed(seed)
    harness.seed(lambda db: _save_one_agent(db, "deepseek-b", "openrouter/deepseek/chat"))

    result = CLI(harness)("orch", "agents", "usage", "--json")

    assert result.exit_code == 0, result.output
    # (The openrouter key's money: the openai connection was never asked.)
    assert json.loads(result.stdout)["items"][0]["paid"]["left"] == "8.75"


async def _two_connections(db: DBManager) -> None:
    """(An `openai` connection that answers nothing, and the `openrouter` one that does.)"""
    await db.upsert_record(
        AIProviderConnection(
            name="openai",
            plugin="openai",
            options={"api_key": "sk-test", "url": "http://127.0.0.1:9/v1"},
            default_model="gpt-4",
        )
    )
    await db.upsert_record(
        AIProviderConnection(
            name="openrouter",
            plugin="openrouter",
            options={"api_key": "sk-or-v1-test"},
            default_model="fake-1",
        )
    )


async def _save_one_agent(db: DBManager, name: str, model: str) -> None:
    """(One agent, on `model`.)"""
    await db.upsert_record(Agent(name=name, title=name, runner="fake", model=model))


def test_an_agent_with_no_provider_has_an_empty_usage_line(harness: Harness) -> None:
    """(27.14: a paid agent with no provider connection has nothing to measure, and
    `AgentInfo.usage` is empty rather than the placeholder line.)"""
    harness.seed(lambda db: _save_one_agent(db, "deepseek-b", "deepseek/chat"))

    result = CLI(harness)("orch", "agents", "show", "deepseek-b", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["usage"] == ""


def test_the_usage_totals_are_per_account(harness: Harness) -> None:
    """(27.15: the "in all" totals — what each account has spent today across its agents,
    keyed by the udl connection the key was read through.)"""
    _wire_openrouter(harness, FakeOpenRouter(used_daily="0.42"))

    def seed(db: DBManager) -> Awaitable[object]:
        return db.upsert_record(
            AIProviderConnection(
                name="openrouter",
                plugin="openrouter",
                options={"api_key": "sk-or-v1-test"},
                default_model="fake-1",
            )
        )

    harness.seed(seed)
    harness.seed(_save_agents)

    result = CLI(harness)("orch", "agents", "usage", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["totals"] == {"openrouter": "0.42"}


async def _a_project(db: DBManager) -> None:
    """(A project, so the inbox has one to be of.)"""
    from udl.plugins.apps.orch.records import Project as ProjectRecord
    from udl.plugins.apps.orch.records import ProjectRecords

    await ProjectRecords(AppRecords(db)).save_project(ProjectRecord(name="udl", title="udl"))


def test_the_inbox_s_agent_lines_carry_what_each_agent_has_left(harness: Harness) -> None:
    """(27.15: `AgentLine.usage` — the inbox's one-line usage, the same line `orch_usage`
    gives.)"""
    _wire_openrouter(harness)

    def seed(db: DBManager) -> Awaitable[object]:
        return db.upsert_record(
            AIProviderConnection(
                name="openrouter",
                plugin="openrouter",
                options={"api_key": "sk-or-v1-test"},
                default_model="fake-1",
            )
        )

    harness.seed(seed)
    harness.seed(_save_agents)
    harness.seed(_a_project)

    result = CLI(harness)("orch", "inbox", "--json")

    assert result.exit_code == 0, result.output
    lines = {one["name"]: one["usage"] for one in json.loads(result.stdout)["agents"]}
    assert lines["deepseek-b"] == "$8.75 of $10 left"
    # (FakeOpenRouter's key has sent 217 of its 1,000 free-model requests today.)
    assert lines["ernie-c"].startswith("783 of 1,000 requests left")


async def test_a_low_paid_key_raises_one_event_and_one_to_action(
    harness: Harness, caplog: pytest.LogCaptureFixture
) -> None:
    """(27.15: a crossing into `low` publishes `orch.usage.low` once, and raises one To action
    ("raise the cap?") for the key — not one a read.)"""
    from udl.plugins.apps.base import AppEvents

    fake = _wire_openrouter(harness, FakeOpenRouter(used="9.5", limit="10"))

    async with harness.service() as service:
        await _one_connection(service.db)
        await _a_project(service.db)
        await _save_one_agent(service.db, "deepseek-b", "deepseek/chat")
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        events = AppEvents(service.bus, "orch", app.event_types())
        seen: list[str] = []
        said: list[str] = []
        async with events.subscribe("orch.usage.*") as sub:
            await service.call("orch_usage", {})
            await service.call("orch_usage", {})
            while len(seen) < 1:
                event = await asyncio.wait_for(anext(sub), 2)
                seen.append(event.type)
                said.append(event.model_dump_json())
            # (Once: a third read is not a third event.)
            await service.call("orch_usage", {})
            with pytest.raises((TimeoutError, asyncio.TimeoutError)):
                await asyncio.wait_for(anext(sub), 1)
        actions = await service.call("orch_list_actions", {})

    assert seen == ["orch.usage.low"]
    assert isinstance(actions, Actions)
    assert [one.title for one in actions.actions] == ["Raise the cap for openrouter (limit $10)"]
    assert "sk-or-v1-test" not in caplog.text
    assert all("sk-or-v1-test" not in one for one in said)
    assert all("sk-or-v1-xxx" not in one for one in said)
    assert fake.used == "9.5"


async def test_a_re_crossing_publishes_again_and_a_return_to_ok_is_quiet(
    harness: Harness,
) -> None:
    """(27.15: the dedupe key names the crossing, so ok → low → ok → low publishes twice; the
    return to `ok` is recorded without an event.)"""
    from udl.plugins.apps.base import AppEvents

    fake = _wire_openrouter(harness, FakeOpenRouter(used="1", limit="10"))

    async with harness.service() as service:
        await _one_connection(service.db)
        await _a_project(service.db)
        await _save_one_agent(service.db, "deepseek-b", "deepseek/chat")
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        events = AppEvents(service.bus, "orch", app.event_types())
        seen: list[str] = []
        async with events.subscribe("orch.usage.*") as sub:
            await service.call("orch_usage", {})  # ok
            fake.used = "9.5"
            await service.call("orch_usage", {})  # low
            fake.used = "1"
            await service.call("orch_usage", {})  # ok, quiet
            fake.used = "9.5"
            await service.call("orch_usage", {})  # low again
            while len(seen) < 2:
                event = await asyncio.wait_for(anext(sub), 2)
                seen.append(event.type)
            # (No third: the second crossing is the last.)
            with pytest.raises((TimeoutError, asyncio.TimeoutError)):
                await asyncio.wait_for(anext(sub), 1)

    assert seen == ["orch.usage.low", "orch.usage.low"]


async def test_a_harness_limit_is_out_without_a_cap_action(harness: Harness) -> None:
    """(27.15: `out` also covers a limited session, whose remedy is the harness's: a healthy
    key gets no "raise the cap?" action.)"""
    from udl.plugins.apps.base import AppEvents

    _wire_openrouter(harness, FakeOpenRouter(used="1", limit="10"))

    async with harness.service() as service:
        await _one_connection(service.db)
        await _a_project(service.db)
        await _save_one_agent(service.db, "deepseek-b", "deepseek/chat")
        await AppRecords(service.db).save(
            AgentSession.example().model_copy(
                update={
                    "agent": "deepseek-b",
                    "limited_until": datetime.now(UTC) + timedelta(hours=2),
                }
            )
        )
        app = await service.apps.get("orch")
        assert isinstance(app, Orch)
        events = AppEvents(service.bus, "orch", app.event_types())
        seen: list[str] = []
        async with events.subscribe("orch.usage.*") as sub:
            await service.call("orch_usage", {})
            event = await asyncio.wait_for(anext(sub), 2)
            seen.append(event.type)
        actions = await service.call("orch_list_actions", {})

    assert seen == ["orch.usage.out"]
    assert isinstance(actions, Actions)
    assert actions.actions == []


def test_the_totals_are_the_provider_s_spend_today(harness: Harness) -> None:
    """(27.15: the "in all" totals are what the provider says the account spent today, not
    udl's own transcript cost.)"""
    _wire_openrouter(harness, FakeOpenRouter(used="1.25", limit="10", used_daily="0.42"))
    harness.seed(_one_connection)
    harness.seed(_save_agents)

    result = CLI(harness)("orch", "agents", "usage", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["totals"] == {"openrouter": "0.42"}


async def _one_connection(db: DBManager) -> None:
    """(The openrouter connection the usage tests read through.)"""
    await db.upsert_record(
        AIProviderConnection(
            name="openrouter",
            plugin="openrouter",
            options={"api_key": "sk-or-v1-test"},
            default_model="fake-1",
        )
    )


def test_the_totals_count_a_connection_once(harness: Harness) -> None:
    """(27.15: two agents on one connection share one key, so its `spent_today` is counted
    once, not once per agent.)"""
    _wire_openrouter(harness, FakeOpenRouter(used_daily="0.42"))

    def seed(db: DBManager) -> Awaitable[object]:
        return db.upsert_record(
            AIProviderConnection(
                name="openrouter",
                plugin="openrouter",
                options={"api_key": "sk-or-v1-test"},
                default_model="fake-1",
            )
        )

    harness.seed(seed)
    harness.seed(_save_two_paid)

    result = CLI(harness)("orch", "agents", "usage", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["totals"] == {"openrouter": "0.42"}


async def _save_two_paid(db: DBManager) -> None:
    """(Two paid agents on one connection: one key, so its spend is counted once.)"""
    await db.upsert_record(
        Agent(name="deepseek-b", title="deepseek-b", runner="fake", model="deepseek/chat")
    )
    await db.upsert_record(
        Agent(name="claude", title="claude", runner="fake", model="deepseek/chat")
    )


def test_an_allowance_key_that_is_not_provider_glob_is_refused() -> None:
    """(27.15: a malformed key would silently match nothing, so it is refused.)"""
    from pydantic import ValidationError

    from udl.plugins.apps.orch.settings import OrchSettings

    with pytest.raises(ValidationError):
        OrchSettings.model_validate({"allowances": {"openrouter": 5}})

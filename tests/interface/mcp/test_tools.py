"""
-----------------
- test_tools.py -
-----------------

The MCP server's tools: one per operation, whose arguments are the operation's request fields
and whose result is its response (structured), with udl's errors as tool errors an agent can
read and act on
"""

# System Imports
import json
from pathlib import Path
from typing import Any, Final

# Package Imports
import jsonschema
import pytest
from mcp import Client
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel, TypeAdapter

# Local Imports
from support.engine import connection, script
from support.interfaces import A, B, Harness
from support.mcp import client_for
from support.orch import orch_registry
from support.settings import Configurable
from support.tasks import held
from udl.config import APISettings
from udl.core.models import (
    ConfigInfo,
    DatabaseList,
    Deleted,
    DownloadBatch,
    DownloadList,
    JobInfo,
    PluginList,
    PluginSettingsInfo,
    ProbeReport,
    SiteInfo,
    SiteList,
    SyncReport,
)
from udl.core.operations import operations
from udl.db.models import JobStatus, Site, Strategy, StrategySource
from udl.interfaces.mcp.server import DEFAULT_WAIT, PROMPT_TOOL
from udl.plugins.registry import SITES

GONE = "https://example.com/gone"


async def call(client: Client, name: str, /, **arguments: Any) -> dict[str, Any]:
    """The tool's structured result (it must not fail)."""
    result = await client.call_tool(name, arguments)
    assert not result.is_error, text(result)
    assert result.structured_content is not None
    assert json.loads(text(result)) == result.structured_content  # (the same, as text)
    return result.structured_content


def text(result: CallToolResult) -> str:
    [content] = result.content
    assert isinstance(content, TextContent)
    return content.text


async def failure(client: Client, name: str, /, **arguments: Any) -> str:
    """The tool's error, as the agent reads it."""
    result = await client.call_tool(name, arguments)
    assert result.is_error
    return text(result)


# ---------------------------------------------------------------------------------------------
# The tools
# ---------------------------------------------------------------------------------------------


async def test_every_tool_is_an_operation_and_documented_as_one(client: Client) -> None:
    tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    for name, op in operations().items():
        if not op.hints.mcp:
            assert name not in tools  # (an operation no agent is given has no tool)
            continue
        tool = tools[name]
        assert tool.description == op.description
        properties = tool.input_schema.get("properties", {})
        assert set(properties) == set(op.request.model_fields)
        for field, schema in properties.items():
            assert schema.get("description"), f"{name}.{field}"
        required = {f for f, info in op.request.model_fields.items() if info.is_required()}
        assert set(tool.input_schema.get("required", [])) == required
        assert tool.output_schema is not None
        assert tool.annotations is not None
        assert tool.annotations.title


async def test_a_tool_s_schema_allows_what_its_response_sends(tmp_path: Path) -> None:
    """Every tool's output schema is its response as udl *sends* it: a computed field is in the
    schema too, so a client that validates the answer against it accepts it. (29.10's story: an
    agent's own `get_task` came back refused — `points` was in what udl sent and not in the
    schema, which was the validation one.)"""
    # (The orch app, whose task carries a computed field: the story's own `get_task`.)
    harness = Harness(tmp_path, api=APISettings(allowed_output_roots=[tmp_path]))
    harness.registry = orch_registry()
    async with held(client_for(harness)) as client:
        tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    def properties(schema: object) -> dict[str, set[str]]:
        """Each model's property names, by the name its definition has."""
        document = _OBJECT.validate_python(schema)
        found = {
            where: _names(_OBJECT.validate_python(definition))
            for where, definition in _defs(document).items()
        }
        found[""] = _names(document)
        return found

    async with harness.service() as service:
        every = list(service.operations)
    for op in every:
        if not op.hints.mcp:
            continue
        if op.name == PROMPT_TOOL:
            continue  # (the prompt tool answers one text block, not a schema: 27.11)
        name = op.name
        sent = TypeAdapter[BaseModel](op.response).json_schema(mode="serialization")
        assert tools[name].output_schema is not None
        allowed = properties(tools[name].output_schema or {})
        for where, props in properties(sent).items():
            missing = props - allowed.get(where, set())
            assert not missing, f"{name}: {where or 'the response'} sends {sorted(missing)}"


async def test_an_answer_may_get_a_new_field_while_a_client_is_connected(tmp_path: Path) -> None:
    """A client reads the tools once, when it connects, and checks every later answer against
    what it read then. So no tool's schema forbids a field it doesn't name, at any level of it
    (45.62: a field that `orch_readiness` got broke it for everybody connected)."""
    harness = Harness(tmp_path, api=APISettings(allowed_output_roots=[tmp_path]))
    harness.registry = orch_registry()
    async with held(client_for(harness)) as client:
        tools = (await client.list_tools()).tools

    closed = {
        f"{tool.name}{where}" for tool in tools for where in _closed(tool.output_schema or {})
    }

    assert "orch_readiness" in {tool.name for tool in tools}
    assert not closed


async def test_an_answer_of_a_newer_udl_fits_what_a_client_read_before(client: Client) -> None:
    [tool] = [tool for tool in (await client.list_tools()).tools if tool.name == "list_databases"]
    answer = await call(client, "list_databases")
    assert answer["databases"]
    schema = tool.output_schema or {}
    jsonschema.validate(answer, schema)

    answer["new_field"] = 1
    answer["databases"][0]["new_field"] = {"also": "new"}
    jsonschema.validate(answer, schema)

    # (What it does name is still checked.)
    answer["databases"] = "none"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(answer, schema)


def _closed(node: object, where: str = "") -> list[str]:
    """Where a schema forbids the fields it doesn't name."""
    if isinstance(node, list):
        return [at for one in _LIST.validate_python(node) for at in _closed(one, where)]
    if not isinstance(node, dict):
        return []
    found = [where] if _OBJECT.validate_python(node).get("additionalProperties") is False else []
    for name, inner in _OBJECT.validate_python(node).items():
        found += _closed(inner, f"{where}/{name}")
    return found


_LIST: Final = TypeAdapter[list[object]](list[object])

# A JSON object, as a schema's document or one of its definitions is.
_OBJECT: Final = TypeAdapter[dict[str, object]](dict[str, object])


def _defs(document: dict[str, object]) -> dict[str, object]:
    """A schema's `$defs`: its definitions, by the name each has."""
    return _OBJECT.validate_python(document.get("$defs") or {})


def _names(definition: dict[str, object]) -> set[str]:
    """A schema node's property names (none, for a node that has no properties)."""
    return set(_OBJECT.validate_python(definition.get("properties") or {}))


# What each tool said it does when its hints lived in the MCP server (Phase 4): (title,
# read-only, destructive, idempotent, open-world). They now come from the operations.
ANNOTATIONS: dict[str, tuple[str, bool, bool, bool, bool]] = {
    "download": ("Download URLs", False, False, False, True),
    "get_download": ("Show a download", True, False, False, False),
    "list_downloads": ("List the downloads", True, False, False, False),
    "cancel_download": ("Cancel downloads", False, True, True, False),
    "probe_url": ("Probe a URL", True, False, False, True),
    "list_sites": ("List the sites", True, False, False, False),
    "get_site": ("Show a site", True, False, False, False),
    "set_site_strategy": ("Set a site's downloader", False, False, True, False),
    "delete_site": ("Forget a site", False, True, True, False),
    "suggest_chain": ("Suggest tag chains", True, False, False, True),
    "test_chain": ("Test a tag chain", True, False, False, True),
    "set_site_chain": ("Save a site's tag chain", False, False, True, False),
    "import_chains": ("Import tag chains", False, False, True, False),
    "export_chain": ("Export a site's tag chains", True, False, False, False),
    "list_databases": ("List the databases", True, False, False, False),
    "sync_databases": ("Sync the databases", False, True, True, False),
    "list_plugins": ("List the plugins", True, False, False, False),
    "get_config": ("Show the settings", True, False, False, False),
}


async def test_every_tool_keeps_the_annotations_it_had(client: Client) -> None:
    tools = {tool.name: tool for tool in (await client.list_tools()).tools}

    for name, (title, read_only, destructive, idempotent, open_world) in ANNOTATIONS.items():
        annotations = tools[name].annotations
        assert annotations is not None
        assert (
            annotations.title,
            annotations.read_only_hint,
            annotations.destructive_hint,
            annotations.idempotent_hint,
            annotations.open_world_hint,
        ) == (title, read_only, destructive, idempotent, open_world), name


@pytest.mark.parametrize(
    ("name", "read_only", "destructive"),
    [
        ("list_sites", True, False),
        ("probe_url", True, False),
        ("download", False, False),
        ("set_site_strategy", False, False),
        ("delete_site", False, True),
        ("cancel_download", False, True),
    ],
)
async def test_the_tools_say_what_they_change(
    client: Client, name: str, read_only: bool, destructive: bool
) -> None:
    [tool] = [tool for tool in (await client.list_tools()).tools if tool.name == name]

    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is read_only
    assert bool(tool.annotations.destructive_hint) is destructive


# ---------------------------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------------------------


async def test_download_waits_and_returns_what_came_of_each_url(client: Client) -> None:
    batch = DownloadBatch.model_validate(await call(client, "download", urls=[A, GONE]))

    finished, failed = batch.jobs
    assert finished.status is JobStatus.FINISHED
    assert [p.read_bytes() for p in finished.files] == [b"a"]
    assert failed.error is not None
    assert failed.error.code == "no_strategy_found"


async def test_download_waits_no_longer_than_its_timeout_by_default(client: Client) -> None:
    [tool] = [tool for tool in (await client.list_tools()).tools if tool.name == "download"]

    assert tool.input_schema["properties"]["timeout"]["default"] == DEFAULT_WAIT


async def test_download_without_waiting_returns_the_queued_jobs(client: Client) -> None:
    batch = DownloadBatch.model_validate(await call(client, "download", urls=[A], wait=False))

    [job] = batch.jobs
    assert job.status is JobStatus.QUEUED
    shown = JobInfo.model_validate(await call(client, "get_download", id=str(job.id)))
    assert shown.id == job.id


async def test_download_reports_its_progress(client: Client) -> None:
    reported: list[tuple[float, float | None]] = []

    async def report(progress: float, total: float | None, message: str | None) -> None:
        reported.append((progress, total))

    result = await client.call_tool("download", {"urls": [A, B]}, progress_callback=report)

    assert not result.is_error
    assert reported
    assert all(total == 2 for _, total in reported)
    done = [done for done, _ in reported]
    assert done == sorted(set(done))  # (it only ever goes up)
    assert done[-1] == 2


async def test_download_outside_the_allowed_output_roots_is_not_allowed(
    client: Client, tmp_path: Path
) -> None:
    error = await failure(client, "download", urls=[A], output_dir=str(tmp_path.parent / "out"))

    assert "not_allowed" in error
    assert "allowed output roots" in error


async def test_download_passes_the_request_on(client: Client, tmp_path: Path) -> None:
    batch = DownloadBatch.model_validate(
        await call(
            client, "download", urls=[A], tool="http", output_dir=str(tmp_path / "o"), record=False
        )
    )

    [job] = batch.jobs
    assert (job.tool, job.output_dir) == ("http", tmp_path / "o")
    assert DownloadList.model_validate(await call(client, "list_downloads")).downloads == []


async def test_a_bad_download_request_is_a_tool_error(client: Client) -> None:
    assert "urls" in await failure(client, "download", urls=[])
    assert "ftp://example.com" in await failure(client, "download", urls=["ftp://example.com"])
    assert "nope" in await failure(client, "download", urls=[A], tool="nope")


async def test_listing_and_cancelling_downloads(client: Client) -> None:
    [job] = DownloadBatch.model_validate(await call(client, "download", urls=[A])).jobs

    listed = DownloadList.model_validate(
        await call(client, "list_downloads", site_key="example.com")
    )
    cancelled = DownloadList.model_validate(await call(client, "cancel_download", id=str(job.id)))

    assert [shown.id for shown in listed.downloads] == [job.id]
    assert [shown.status for shown in cancelled.downloads] == [JobStatus.FINISHED]


async def test_an_unknown_download_is_a_tool_error_that_says_what_to_do(client: Client) -> None:
    error = await failure(client, "get_download", id="00000000-0000-0000-0000-000000000000")

    assert "does_not_exist" in error
    assert "No download" in error
    assert "history" in error  # (the hint)


# ---------------------------------------------------------------------------------------------
# Probing and sites
# ---------------------------------------------------------------------------------------------


async def test_probe_url(tmp_path: Path) -> None:
    async with client_for(Harness(tmp_path, tools={"yt-dlp": script({A: "video"})})) as client:
        report = ProbeReport.model_validate(await call(client, "probe_url", url=A))

    assert [(r.tool, r.ok) for r in report.results] == [("http", False), ("yt-dlp", True)]


async def test_teaching_udl_a_site(client: Client) -> None:
    strategy = Strategy.model_validate(
        await call(
            client,
            "set_site_strategy",
            site="https://www.example.com/watch",
            tool="http",
            pattern="^/watch",
            options={"confidence": 0.5},
        )
    )
    shown = SiteInfo.model_validate(await call(client, "get_site", site="example.com"))
    listed = SiteList.model_validate(await call(client, "list_sites", search="example"))
    deleted = Deleted.model_validate(await call(client, "delete_site", site="example.com"))

    assert (strategy.site_key, strategy.source, strategy.url_pattern) == (
        "example.com",
        StrategySource.MANUAL,
        "^/watch",
    )
    assert shown.strategies == [strategy]
    assert [site.key for site in listed.sites] == ["example.com"]
    assert deleted.deleted is True
    assert "does_not_exist" in await failure(client, "get_site", site="example.com")


async def test_a_strategy_that_cannot_work_is_a_tool_error(client: Client) -> None:
    assert "plugin_error" in await failure(client, "set_site_strategy", site="a.com", tool="nope")
    error = await failure(
        client, "set_site_strategy", site="a.com", tool="http", options={"nope": 1}
    )
    assert "config_error" in error


# ---------------------------------------------------------------------------------------------
# udl itself
# ---------------------------------------------------------------------------------------------


async def test_syncing_the_databases(tmp_path: Path) -> None:
    harness = Harness(
        tmp_path,
        connections=[connection("local", primary=True), connection("shared", priority=10)],
    )
    async with client_for(harness) as client:
        await harness.db.database("local").upsert_site(Site(key="example.com"))

        dry = SyncReport.model_validate(
            await call(client, "sync_databases", source="local", targets=["shared"], dry_run=True)
        )
        report = SyncReport.model_validate(
            await call(client, "sync_databases", source="local", targets=["shared"])
        )
        error = await failure(client, "sync_databases", source="local", targets=["nas"])

    assert (dry.dry_run, dry.targets[0].sites.added) == (True, 1)
    assert report.targets[0].sites.added == 1
    assert "does_not_exist" in error


async def test_udl_itself(client: Client) -> None:
    databases = DatabaseList.model_validate(await call(client, "list_databases"))
    plugins = PluginList.model_validate(await call(client, "list_plugins"))
    config = ConfigInfo.model_validate(await call(client, "get_config"))

    assert [db.name for db in databases.databases] == ["local"]
    assert {plugin.name for plugin in plugins.plugins} >= {"memory", "http"}
    assert config.settings.max_concurrent == 4


async def test_a_plugin_s_settings(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    harness.registry.register(SITES, Configurable)
    async with client_for(harness) as client:
        changed = PluginSettingsInfo.model_validate(
            await call(
                client,
                "set_plugin_settings",
                name="configurable",
                values={"limit": 7, "client_secret": "s3cret"},
            )
        )
        shown = PluginSettingsInfo.model_validate(
            await call(client, "get_plugin_settings", name="configurable")
        )
        refused = await failure(
            client, "set_plugin_settings", name="configurable", values={"roots": []}
        )

    assert changed.values["limit"] == 7
    assert shown == changed
    assert "not_allowed" in refused

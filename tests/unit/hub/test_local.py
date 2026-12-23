"""
-----------------
- test_local.py -
-----------------

`local` operations and actions: refused in a hub workspace that is not allowed them, allowed
on a standalone node and in a workspace with `local = true`.
"""

# System Imports
from pathlib import Path
from typing import Any

# Package Imports
import pytest
from mcp_types import TextContent
from pydantic import SecretStr

# Local Imports
from support.interfaces import A, Harness
from support.mcp import client_for as mcp_client_for
from udl.automations.models import SetActionRequest
from udl.config import APISettings, AutomationsSettings, Settings
from udl.core.executor import JobSpec
from udl.core.operations import OperationHints, OperationRegistry, operations
from udl.core.service import UDLService
from udl.core.urls import URL
from udl.db.models import JobStatus
from udl.db.records import RecordQuery
from udl.errors import ErrorCode, ErrorInfo, NotAllowed
from udl.fetch.ladder import FetchOptions
from udl.fetch.models import FetchRequest, ItemStatus
from udl.hub.config import HubSettings, WorkspaceSettings
from udl.plugins.actions.base import Action
from udl.plugins.actions.emit import EmitAction
from udl.plugins.actions.notify import NotifyAction
from udl.plugins.actions.operation import OperationAction
from udl.plugins.actions.script import ScriptAction
from udl.plugins.actions.webhook import WebhookAction
from udl.plugins.ai.models import AIModelList
from udl.plugins.ai.openai import OpenAIProvider
from udl.plugins.ai.process import reset_default_pool
from udl.plugins.downloaders.base import CancelToken
from udl.plugins.registry import ACTIONS, AI, APPS, PluginRegistry

LOCAL_OPERATIONS = {
    "download",
    "probe_url",
    "suggest_chain",
    "test_chain",
    "fetch_pages",
    "solve_challenges",
    "retry_fetch",
    "import_cookies",
    "list_cookies",
    "delete_cookies",
    "list_scripts",
    "list_hosts",
    "set_host",
    "delete_host",
    "check_host",
}


def hub_settings(tmp_path: Path, workspaces: dict[str, bool]) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "memory",
                    "url": "memory://",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "workspaces": {name: {"local": flag} for name, flag in workspaces.items()},
        }
    )


class LocalHarness(Harness):
    def __init__(self, tmp_path: Path, workspace: str, **fields: Any) -> None:
        super().__init__(tmp_path, **fields)
        self.workspace = workspace
        self.registry.register(ACTIONS, ScriptAction)
        self.registry.register(AI, OpenAIProvider)

    def service(self, loaded: Settings | None = None) -> UDLService:
        made = super().service(loaded)
        made.workspace = self.workspace
        return made


def test_operation_hints_local_defaults_to_false() -> None:
    assert OperationHints().local is False
    assert {name for name, op in operations().items() if op.hints.local} == LOCAL_OPERATIONS


def test_plugin_operations_that_run_programs_or_use_the_host_are_local() -> None:
    ops = OperationRegistry.discover(PluginRegistry.discover(Settings().plugin_dirs))
    for name in (
        "orch_chat_start",
        "orch_chat_send",
        "orch_chat_permission",
        "orch_import_plan",
    ):
        assert ops.get(name).hints.local, name


def test_workspace_local_defaults_to_false_and_is_file_only() -> None:
    hub = HubSettings.model_validate({"workspaces": {"a": {}}})
    assert hub.workspaces["a"].local is False
    assert HubSettings.model_validate({"workspaces": {"a": {"local": True}}}).workspaces["a"].local
    assert WorkspaceSettings.model_json_schema()["properties"]["local"]["fileOnly"] is True


def test_action_kinds_say_whether_they_are_local() -> None:
    assert ScriptAction.local is True
    assert WebhookAction.local is False
    assert EmitAction.local is False
    assert NotifyAction.local is False
    assert OperationAction.local is False


async def test_a_local_operation_is_refused_over_the_api_in_a_file_only_workspace(
    tmp_path: Path,
) -> None:
    import httpx

    from support.api import BASE_URL
    from udl.hub.records import Workspace
    from udl.interfaces.api.app import create_app

    harness = LocalHarness(
        tmp_path,
        "a",
        hub=hub_settings(tmp_path, {"a": False}),
        api=APISettings(api_key=SecretStr("test-key")),
    )
    app = create_app(harness.settings, make_service=harness.service)
    async with app.router.lifespan_context(app):
        hub = app.state.workspace_services.hub
        await hub.upsert_record(Workspace(name="a"))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE_URL) as client:
            headers = {"X-UDL-Workspace": "a", "X-API-Key": "test-key"}
            refused = await client.post("/downloads", json={"urls": [A]}, headers=headers)
            allowed = await client.get("/sites", headers=headers)

    assert refused.status_code == 403
    info = ErrorInfo.model_validate(refused.json())
    assert info.code is ErrorCode.NOT_ALLOWED
    assert info.message == (
        "This runs programs on the hub's machine. Run it on one of your devices: on=<device>"
    )
    assert allowed.status_code == 200


async def test_a_local_operation_is_refused_over_mcp_in_a_file_only_workspace(
    tmp_path: Path,
) -> None:
    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {"a": False}))
    async with mcp_client_for(harness) as client:
        result = await client.call_tool("download", {"urls": [A]})

    assert result.is_error
    [content] = result.content
    assert isinstance(content, TextContent)
    assert "hub's machine" in content.text
    assert "on=<device>" in content.text


async def test_the_plain_service_method_refuses_a_local_operation(tmp_path: Path) -> None:
    from udl.core.models import DownloadRequest

    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {"a": False}))
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.download(DownloadRequest(urls=[A]))


async def test_a_workspace_with_local_true_runs_local_operations(tmp_path: Path) -> None:
    harness = LocalHarness(tmp_path, "b", hub=hub_settings(tmp_path, {"b": True}))
    async with mcp_client_for(harness) as client:
        result = await client.call_tool("list_hosts", {})
    assert not result.is_error


async def test_a_hubs_own_service_refuses_local_operations(tmp_path: Path) -> None:
    harness = Harness(tmp_path, hub=hub_settings(tmp_path, {"a": True}))
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.call("list_hosts", {})


async def test_orch_chat_start_refuses_in_a_file_only_workspace(tmp_path: Path) -> None:
    from udl.plugins.apps.orch.plugin import Orch

    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {"a": False}))
    harness.registry.register(APPS, Orch)
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.call("orch_chat_start", {"runner": "claude-code"})


async def test_hosts_shell_refuses_in_a_file_only_workspace(tmp_path: Path) -> None:
    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {"a": False}))
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.hosts.shell("local")
        host = await service.hosts.get("local")
        with pytest.raises(NotAllowed, match="hub's machine"):
            service.hosts.shell_of(host)


async def test_a_download_job_and_executor_refuse_when_local_is_not_allowed(
    tmp_path: Path,
) -> None:
    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {"a": False}))
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.executor.run(
                JobSpec(url=URL.parse(A)), db=service.db, cancel=CancelToken()
            )
        batch = await service.jobs.submit([JobSpec(url=URL.parse(A))], db=service.db)
        await service.jobs.wait(batch.id)
        [info] = batch.jobs
        found = service.jobs.get(info.id)
    assert found is not None
    assert found.status is JobStatus.FAILED
    assert found.error is not None
    assert found.error.code is ErrorCode.NOT_ALLOWED


async def test_browsers_for_the_same_profile_share_one_lane_until_both_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.clock import FakeClock
    from udl.config import FetchSettings
    from udl.fetch import kit

    lanes: list[Any] = []
    closed: list[bool] = []

    class FakeLane:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            lanes.append(self)

        async def close(self, *, closing: bool = False) -> None:
            closed.append(closing)

    class FakeBrowser:
        BrowserLane = FakeLane

    monkeypatch.setattr(kit, "_browser_module", lambda: FakeBrowser)
    first = kit.LazyBrowser(tmp_path / "profile", FetchSettings(), FakeClock())
    second = kit.LazyBrowser(tmp_path / "profile", FetchSettings(), FakeClock())
    try:
        lane = await first.lane()
        assert await second.lane() is lane
        await first.close()
        assert closed == []
        await second.close()
        assert closed == [False]
    finally:
        await first.close()
        await second.close()


async def test_fetches_and_its_browser_refuse_when_local_is_not_allowed(
    tmp_path: Path,
) -> None:
    from datetime import timedelta

    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {"a": False}))
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.fetches.fetch_pages(FetchRequest(urls=[A]), asks=False)
        batch = await service.fetches.queue.submit([A], FetchOptions(), asks=False)
        await service.fetches.queue.wait(batch.id, within=timedelta(seconds=2))
        [item] = await service.fetches.queue.items(batch.id)
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.fetches.browser.lane()
    assert item.status is ItemStatus.FAILED
    assert item.error is not None
    assert item.error.code is ErrorCode.NOT_ALLOWED


async def test_a_standalone_node_always_allows_local_operations(tmp_path: Path) -> None:
    harness = Harness(tmp_path)
    async with harness.service() as service:
        result = await service.call("list_hosts", {})
    assert result is not None


async def test_a_workspace_missing_from_the_config_is_file_only(tmp_path: Path) -> None:
    harness = LocalHarness(tmp_path, "a", hub=hub_settings(tmp_path, {}))
    async with harness.service() as service:
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.call("list_hosts", {})


async def test_run_action_refuses_a_script_action_in_a_file_only_workspace(
    tmp_path: Path,
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    program = scripts / "mine.sh"
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    harness = LocalHarness(
        tmp_path,
        "a",
        hub=hub_settings(tmp_path, {"a": False}),
        automations=AutomationsSettings(scripts_dir=scripts),
    )
    async with harness.service() as service:
        await service.call(
            "set_action",
            SetActionRequest(name="mine", plugin="script", options={"command": ["mine.sh"]}),
        )
        with pytest.raises(NotAllowed, match="hub's machine"):
            await service.call("run_action", {"name": "mine"})
        [action] = await service.db.list_records(Action, RecordQuery(where={"name": "mine"}))
        run = await service.runner.run_now(action, None)
    assert run.error is not None
    assert run.error.code is ErrorCode.NOT_ALLOWED


async def test_an_ai_provider_with_a_command_is_refused_in_a_file_only_workspace(
    tmp_path: Path,
) -> None:
    harness = LocalHarness(
        tmp_path,
        "a",
        hub=hub_settings(tmp_path, {"a": False}),
    )
    reset_default_pool()
    scripts = harness.settings.automations.scripts_dir
    scripts.mkdir(parents=True, exist_ok=True)
    program = scripts / "mine.sh"
    program.write_text("#!/bin/sh\nexit 0\n")
    program.chmod(0o755)
    async with harness.service() as service:
        await service.call(
            "set_ai_provider",
            {
                "name": "mine",
                "plugin": "openai",
                "options": {"url": "http://127.0.0.1:9", "command": ["mine.sh"]},
            },
        )
        answer = AIModelList.model_validate(
            await service.call("list_ai_models", {"provider": "mine"})
        )
    assert answer.problems
    assert "hub's machine" in answer.problems[0]

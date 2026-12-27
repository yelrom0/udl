"""
----------------------
- test_operations.py -
----------------------

Operations and the OperationRegistry: udl's own operations, what each says it does to the world
(its hints, and whether it is admin), and the operations plugins add
"""

# System Imports
from pathlib import Path
from typing import TYPE_CHECKING, cast

# Package Imports
import pytest
from pydantic import BaseModel

# Local Imports
from support.engine import registry, settings
from support.operations import (
    Echoed,
    EchoRequest,
    Found,
    Gizmo,
    LookupRequest,
    echo,
    lookup,
    service_operations,
)
from udl.config import Settings
from udl.core.models import GetConfigRequest
from udl.core.operations import (
    APISpec,
    CLISpec,
    Operation,
    OperationHints,
    OperationMethod,
    OperationRegistry,
    needs_local_run,
    operations,
    resolved_view,
    route,
)
from udl.core.service import UDLService
from udl.errors import DoesNotExist, PluginError
from udl.plugins.registry import SITES, PluginRegistry
from udl.plugins.sites.base import SitePlugin

if TYPE_CHECKING:
    from udl.core.service import UDLService as Service


# The operations the Gizmo plugin adds.
GIZMO = [
    "gizmo_echo",
    "gizmo_lookup",
    "gizmo_find",
    "gizmo_every_thing",
    "gizmo_keep",
    "gizmo_caller",
    "gizmo_label",
]


def gizmo_registry(*plugins: type[SitePlugin]) -> PluginRegistry:
    found = registry()
    for plugin in plugins or (Gizmo,):
        found.register(SITES, plugin)
    return found


# ---------------------------------------------------------------------------------------------
# udl's own operations
# ---------------------------------------------------------------------------------------------


def test_every_operation_says_whether_it_is_admin() -> None:
    # admin: it changes automations, accounts, AI setup or settings, so an AI action may never
    # call it. A new operation has to be added here, choosing.
    assert {name: op.hints.admin for name, op in operations().items()} == {
        "download": False,
        "get_download": False,
        "list_downloads": False,
        "cancel_download": False,
        "probe_url": False,
        "list_sites": False,
        "get_site": False,
        "set_site_strategy": False,
        "delete_site": False,
        "suggest_chain": False,
        "test_chain": False,
        "set_site_chain": False,
        "import_chains": False,
        "export_chain": False,
        "list_databases": False,
        # (It copies what one database holds, settings included, over another's.)
        "sync_databases": True,
        "list_plugins": False,
        "get_plugin_settings": False,
        "set_plugin_settings": True,
        "get_config": False,
        # The automations': what changes them, or runs them, is admin.
        "list_event_types": False,
        "list_events": False,
        "get_event": False,
        "emit_event": True,
        "replay_event": True,
        "list_subscriptions": False,
        "get_subscription": False,
        "set_subscription": True,
        "test_subscription": False,
        "delete_subscription": True,
        "list_actions": False,
        "list_scripts": False,
        "get_action": False,
        "set_action": True,
        "run_action": True,
        "delete_action": True,
        "list_runs": False,
        "get_run": False,
        "cancel_run": True,
        "get_status": False,
        "list_schedules": False,
        "get_schedule": False,
        "set_schedule": True,
        "run_schedule": True,
        "preview_schedule": False,
        "delete_schedule": True,
        # The accounts': what connects, changes or disconnects one is admin.
        "list_accounts": False,
        "get_account": False,
        "connect_account": True,
        "set_account": True,
        "check_account": False,
        "disconnect_account": True,
        # The page fetcher's: it reads the web (its history its own), but what puts cookies in
        # udl's browser, or takes them out, signs udl in and out of sites: admin.
        "fetch_pages": False,
        "list_fetches": False,
        "get_fetch": False,
        "get_fetched_page": False,
        "cancel_fetch": False,
        "retry_fetch": False,
        "list_challenges": False,
        "solve_challenges": False,
        "import_cookies": True,
        "list_cookies": False,
        "delete_cookies": True,
        # The hosts': what adds, changes or removes a machine agents run on is admin; reading
        # them, and checking one, is not.
        "list_hosts": False,
        "set_host": True,
        "delete_host": True,
        "check_host": False,
        # The AI providers': reading them, and asking for their models, is not admin; adding,
        # changing or deleting one is.
        "list_ai_providers": False,
        "set_ai_provider": True,
        "delete_ai_provider": True,
        "list_ai_models": False,
        # The secrets': reading what there is is not admin; keeping 1Password's service account
        # token is (an agent never gets it: it has no MCP tool).
        "get_secrets_status": False,
        "set_onepassword_token": True,
        # The web UI's: pairing a browser and ending a session are the owner's own.
        "pair_browser": True,
        "list_browsers": True,
        "forget_browser": True,
        "list_groups": False,
        "get_group": False,
        "set_group": True,
        "delete_group": True,
        "add_to_group": True,
        "remove_from_group": True,
        "list_roles": False,
        "set_role": True,
        "delete_role": True,
        "list_bindings": False,
        "bind_role": True,
        "unbind_role": True,
        "set_access_rule": True,
        "delete_access_rule": True,
    }


def test_udl_s_own_operations_have_titles_and_no_namespace() -> None:
    for op in operations().values():
        assert op.title
        assert op.namespace is None
        assert op.kind is None
        assert op.short_name == op.name


def test_a_read_only_operation_is_never_destructive() -> None:
    for op in operations().values():
        assert not (op.hints.read_only and op.hints.destructive), op.name


# ---------------------------------------------------------------------------------------------
# Operations from functions
# ---------------------------------------------------------------------------------------------


def test_an_operation_is_made_from_an_async_function_of_a_service_and_a_request() -> None:
    op = Operation.of(echo, name="echo", title="Echo", hints=OperationHints(read_only=True))

    assert (op.name, op.title, op.request, op.response) == ("echo", "Echo", EchoRequest, Echoed)
    assert op.summary == "Echo a request back: every field it was given, as udl understood it."
    assert op.description.startswith(op.summary)
    assert op.description.endswith("For testing the adapters udl makes for a plugin's operations.")
    assert op.hints == OperationHints(read_only=True)
    assert op.method is echo


def test_an_operation_needs_a_docstring() -> None:
    async def undocumented(service: Service, request: LookupRequest) -> Found:
        raise AssertionError

    with pytest.raises(PluginError, match="undocumented"):
        Operation.of(undocumented, name="x", title="X")


def test_an_operation_takes_and_gives_models() -> None:
    async def plain(service: Service, request: str) -> Found:
        """Not a model."""
        raise AssertionError

    async def answers_plain(service: Service, request: LookupRequest) -> str:
        """Gives no model."""
        raise AssertionError

    with pytest.raises(PluginError, match="plain"):
        Operation.of(plain, name="x", title="X")
    with pytest.raises(PluginError, match="answers_plain"):
        Operation.of(cast(OperationMethod, answers_plain), name="x", title="X")


@pytest.mark.parametrize("name", ["", "Echo", "two words", "-x", "a/b"])
def test_an_operation_s_name_is_a_lowercase_word(name: str) -> None:
    with pytest.raises(PluginError, match="name"):
        Operation.of(echo, name=name, title="Echo")


def test_an_operation_in_a_namespace_is_named_after_it() -> None:
    op = Operation.of(echo, name="echo", title="Echo").in_namespace("gizmo", kind=SITES.group)

    assert (op.name, op.short_name, op.namespace, op.kind) == (
        "gizmo_echo",
        "echo",
        "gizmo",
        "udl.sites",
    )


@pytest.mark.parametrize(
    ("specs", "named"),
    [
        ({"cli": CLISpec(arguments=("nope",))}, "nope"),
        ({"cli": CLISpec(options={"nope": "--x"})}, "nope"),
        ({"cli": CLISpec(path=())}, "path"),
        ({"cli": CLISpec(pairs=("text",))}, "text"),  # (pairs make a dict, which text is not)
        ({"cli": CLISpec(pairs=("nope",))}, "nope"),
        ({"cli": CLISpec(arguments=("token",))}, "token"),  # (a secret is never an argument)
        ({"api": APISpec(path="/things/{nope}")}, "nope"),
        ({"api": APISpec(method="TRACE")}, "TRACE"),
    ],
)
def test_an_operation_s_specs_name_its_fields(specs: dict[str, object], named: str) -> None:
    with pytest.raises(PluginError, match=named):
        Operation.of(echo, name="echo", title="Echo", **specs)  # pyright: ignore[reportArgumentType]


def test_a_plugin_s_operation_is_routed_by_its_kind() -> None:
    op = Operation.of(echo, name="echo", title="Echo")

    assert route(op.in_namespace("gizmo", kind=SITES.group)) == APISpec(
        method="POST", path="/plugins/gizmo/echo"
    )
    assert route(op.in_namespace("gmail", kind="udl.integrations")).path == (
        "/integrations/gmail/echo"
    )
    assert (
        route(Operation.of(echo, name="echo", title="Echo", api=APISpec(path="/x/{text}"))).path
        == "/x/{text}"
    )


def test_pairs_may_make_an_optional_dict() -> None:
    class Tagged(BaseModel):
        tags: dict[str, str] | None = None

    async def tag(service: Service, request: Tagged) -> Found:
        """Tag."""
        raise AssertionError

    op = Operation.of(tag, name="tag", title="Tag", cli=CLISpec(pairs=("tags",)))

    assert op.cli is not None


def test_a_plugin_s_command_is_in_its_own_group() -> None:
    # (A one-word command is one of udl's own, such as `udl status`.)
    op = Operation.of(echo, name="echo", title="Echo", cli=CLISpec(path=("echo",)))

    with pytest.raises(PluginError, match="two words"):
        op.in_namespace("gizmo", kind=SITES.group)


def test_a_plugin_operation_called_settings_is_refused_unless_an_integration_s() -> None:
    class Settled(SitePlugin):
        name = "settled"

        @classmethod
        def operations(cls) -> list[Operation]:
            return [Operation.of(echo, name="settings", title="Echo")]

    plugins = gizmo_registry(Settled)

    ops = OperationRegistry.discover(plugins)

    assert "settled_settings" not in ops
    [problem] = plugins.problems
    assert "settings" in problem.error


# ---------------------------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------------------------


def test_the_core_registry_holds_udl_s_own_operations_in_order() -> None:
    ops = OperationRegistry.core()

    assert ops.names() == list(operations())
    assert ops.get("download") is operations()["download"]
    assert "download" in ops
    assert len(ops) == len(operations())


def test_an_unknown_operation_does_not_exist() -> None:
    with pytest.raises(DoesNotExist, match="nope") as raised:
        OperationRegistry.core().get("nope")

    assert raised.value.hint is not None
    assert "download" in raised.value.hint


def test_an_operation_named_like_another_is_refused() -> None:
    ops = OperationRegistry.core()
    clash = Operation.of(echo, name="download", title="Echo")

    with pytest.raises(PluginError, match="download"):
        ops.add(clash)

    assert ops.get("download") is operations()["download"]


def test_operations_are_listed_by_namespace() -> None:
    ops = OperationRegistry.core()
    for op in Gizmo.operations():
        ops.add(op.in_namespace("gizmo", kind=SITES.group))

    assert ops.namespaces() == ["gizmo"]
    assert [op.name for op in ops.in_namespace("gizmo")] == GIZMO
    assert [op.name for op in ops.in_namespace(None)] == list(operations())
    assert ops.in_namespace("nope") == []


def test_a_registry_is_discovered_with_every_plugin_s_operations() -> None:
    ops = OperationRegistry.discover(gizmo_registry())

    assert ops.names() == [*operations(), *GIZMO]
    assert ops.get("gizmo_echo").kind == "udl.sites"


def test_a_plugin_operation_named_like_another_is_reported_and_left_out() -> None:
    class Listing(SitePlugin):
        name = "list"

        @classmethod
        def operations(cls) -> list[Operation]:
            # list + sites = list_sites: udl's own.
            return [
                Operation.of(echo, name="sites", title="Echo"),
                Operation.of(lookup, name="things", title="Look up"),
            ]

    plugins = gizmo_registry(Gizmo, Listing)

    ops = OperationRegistry.discover(plugins)

    assert ops.get("list_sites") is operations()["list_sites"]
    assert "list_things" in ops
    [problem] = plugins.problems
    assert (problem.kind, problem.origin) == ("udl.sites", plugins.plugins(SITES)[1].origin)
    assert "list_sites" in problem.error


def test_what_is_not_an_operation_is_reported_and_left_out() -> None:
    class Odd(SitePlugin):
        name = "odd"

        @classmethod
        def operations(cls) -> list[object]:
            return ["echo", Operation.of(echo, name="echo", title="Echo")]

    plugins = gizmo_registry(Odd)

    ops = OperationRegistry.discover(plugins)

    assert "odd_echo" in ops
    [problem] = plugins.problems
    assert "'echo'" in problem.error


def test_a_plugin_whose_name_cannot_name_operations_is_reported() -> None:
    class Shouty(SitePlugin):
        name = "Shouty Plugin"

        @classmethod
        def operations(cls) -> list[Operation]:
            return [Operation.of(echo, name="echo", title="Echo")]

    plugins = gizmo_registry(Gizmo, Shouty)

    ops = OperationRegistry.discover(plugins)

    assert ops.namespaces() == ["gizmo"]
    [problem] = plugins.problems
    assert "'Shouty Plugin'" in problem.error


def test_a_plugin_whose_operations_fail_is_reported_and_the_others_kept() -> None:
    class Broken(SitePlugin):
        name = "broken"

        @classmethod
        def operations(cls) -> list[Operation]:
            raise RuntimeError("no operations today")

    plugins = gizmo_registry(Gizmo, Broken)

    ops = OperationRegistry.discover(plugins)

    assert ops.namespaces() == ["gizmo"]
    [problem] = plugins.problems
    assert "no operations today" in problem.error


def test_a_bad_core_permission_raises_before_a_plugin_is_blamed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def bad(service: object, request: GetConfigRequest) -> GetConfigRequest:
        """A broken core operation."""
        return request

    core = dict(operations())
    core["bad_core"] = Operation.of(
        bad,
        name="bad_core",
        title="Bad core",
        hints=OperationHints(permission="bogus.permission"),
    )
    monkeypatch.setattr("udl.core.operations.operations", lambda: core)
    plugins = gizmo_registry(Gizmo)

    with pytest.raises(PluginError, match="bad_core"):
        OperationRegistry.discover(plugins)

    assert plugins.problems == []


def test_a_plugin_with_an_unknown_permission_is_reported_and_left_out() -> None:
    class Broken(SitePlugin):
        name = "broken"

        @classmethod
        def operations(cls) -> list[Operation]:
            return [
                Operation.of(
                    echo,
                    name="echo",
                    title="Echo",
                    hints=OperationHints(permission="bogus.permission"),
                )
            ]

    plugins = gizmo_registry(Gizmo, Broken)

    ops = OperationRegistry.discover(plugins)

    assert ops.namespaces() == ["gizmo"]
    assert "broken_echo" not in ops
    [problem] = plugins.problems
    assert "bogus.permission" in problem.error
    assert "broken_echo" in problem.error


def test_a_plugin_using_a_named_permission_area_as_its_namespace_is_reported_and_left_out() -> None:
    class Audit(SitePlugin):
        name = "audit"

        @classmethod
        def operations(cls) -> list[Operation]:
            return [Operation.of(echo, name="echo", title="Echo")]

    plugins = gizmo_registry(Gizmo, Audit)

    ops = OperationRegistry.discover(plugins)

    assert ops.namespaces() == ["gizmo"]
    assert "audit_echo" not in ops
    [problem] = plugins.problems
    assert "audit" in problem.error
    assert "audit_echo" in problem.error


# ---------------------------------------------------------------------------------------------
# A service's operations
# ---------------------------------------------------------------------------------------------


def make_service(tmp_path: Path) -> UDLService:
    return UDLService(settings(tmp_path), registry=gizmo_registry())


def test_a_service_s_operations_are_udl_s_and_its_plugins(tmp_path: Path) -> None:
    service = make_service(tmp_path)

    assert service.operations.names() == [
        *operations(),
        *GIZMO,
        *[name for name in service_operations() if name not in operations()],
    ]


async def test_a_plugin_s_operation_is_called_like_udl_s(tmp_path: Path) -> None:
    async with make_service(tmp_path) as service:
        echoed = await service.call("gizmo_echo", {"text": "hi", "tags": ["a"]})
        config = await service.call("get_config", GetConfigRequest())
        with pytest.raises(DoesNotExist, match="nope") as raised:
            await service.call("nope", {})

    assert raised.value.hint is not None
    assert "gizmo_echo" in raised.value.hint

    assert isinstance(echoed, Echoed)
    assert (echoed.text, echoed.tags) == ("hi", ["a"])
    assert isinstance(config, BaseModel)


def test_every_operation_says_whether_it_is_local() -> None:
    # local: it runs programs, opens a browser, or touches files on this machine, so a hub
    # workspace may run it only with local = true. Every operation, plugins included, is
    # listed here so a new one has to choose.
    ops = OperationRegistry.discover(PluginRegistry.discover(Settings().plugin_dirs))
    assert {name: ops.get(name).hints.local for name in ops.names()} == {
        "download": True,
        "get_download": False,
        "list_downloads": False,
        "cancel_download": False,
        "probe_url": True,
        "list_sites": False,
        "get_site": False,
        "set_site_strategy": False,
        "delete_site": False,
        "suggest_chain": True,
        "test_chain": True,
        "set_site_chain": False,
        "import_chains": False,
        "export_chain": False,
        "list_databases": False,
        "sync_databases": False,
        "list_plugins": False,
        "get_plugin_settings": False,
        "set_plugin_settings": False,
        "list_event_types": False,
        "list_events": False,
        "get_event": False,
        "emit_event": False,
        "replay_event": False,
        "list_subscriptions": False,
        "get_subscription": False,
        "set_subscription": False,
        "test_subscription": False,
        "delete_subscription": False,
        "list_actions": False,
        "list_scripts": True,
        "get_action": False,
        "set_action": False,
        "run_action": False,
        "delete_action": False,
        "list_runs": False,
        "get_run": False,
        "cancel_run": False,
        "get_status": False,
        "list_schedules": False,
        "get_schedule": False,
        "set_schedule": False,
        "run_schedule": False,
        "preview_schedule": False,
        "delete_schedule": False,
        "list_accounts": False,
        "get_account": False,
        "connect_account": False,
        "set_account": False,
        "check_account": False,
        "disconnect_account": False,
        "list_hosts": True,
        "set_host": True,
        "delete_host": True,
        "check_host": True,
        "list_ai_providers": False,
        "set_ai_provider": False,
        "delete_ai_provider": False,
        "list_ai_models": False,
        "get_secrets_status": False,
        "set_onepassword_token": False,
        "fetch_pages": True,
        "list_fetches": False,
        "list_challenges": False,
        "solve_challenges": True,
        "get_fetched_page": False,
        "get_fetch": False,
        "cancel_fetch": False,
        "retry_fetch": True,
        "import_cookies": True,
        "list_cookies": True,
        "delete_cookies": True,
        "get_config": False,
        "orch_delete_report": False,
        "orch_report": False,
        "orch_reports": False,
        "orch_issue_token": False,
        "orch_assign": False,
        "orch_reorder_queue": False,
        "orch_unassign": False,
        "orch_push": True,
        "orch_run_checks": True,
        "orch_run_test": True,
        "orch_pr_status": False,
        "orch_gates": False,
        "orch_get_gate": False,
        "orch_stop_gate": False,
        "orch_list_tests": False,
        "orch_stop_test": False,
        "orch_get_queue": False,
        "orch_my_task": False,
        "orch_suggest": False,
        "orch_set_action": False,
        "orch_list_actions": False,
        "orch_finish_action": False,
        "orch_drop_action": False,
        "orch_ask": False,
        "orch_block": False,
        "orch_answer": False,
        "orch_reply": False,
        "orch_escalate": False,
        "orch_close_question": False,
        "orch_list_questions": False,
        "orch_get_question": False,
        "orch_review_task": False,
        "orch_readiness": False,
        "orch_ready": False,
        "orch_merge_list": False,
        "orch_merge": False,
        "orch_promotion": False,
        "orch_promote": False,
        "orch_list_runners": True,
        "orch_runner_install": True,
        "orch_runner_setup": True,
        "orch_runner_login": True,
        "orch_runner_login_reply": True,
        "orch_runner_login_status": True,
        "orch_runner_logout": True,
        "orch_list_sign_ins": True,
        "orch_add_sign_in": True,
        "orch_rename_sign_in": True,
        "orch_remove_sign_in": True,
        "orch_host_health": True,
        "orch_locate": False,
        "orch_inbox": False,
        "orch_list_projects": False,
        "orch_get_project": False,
        "orch_set_project": False,
        "orch_set_auto_merge": False,
        "orch_delete_project": False,
        "orch_set_repo": False,
        "orch_delete_repo": False,
        "orch_remove_guard": False,
        "orch_set_guard": False,
        "orch_list_features": False,
        "orch_list_guards": False,
        "orch_check_guard_image": False,
        "orch_get_feature": False,
        "orch_set_feature": False,
        "orch_progress": False,
        "orch_references": False,
        "orch_progress_day": False,
        "orch_estimate": False,
        "orch_list_tasks": False,
        "orch_search": False,
        "orch_get_task": False,
        "orch_set_task": False,
        "orch_move_task": False,
        "orch_split_task": False,
        "orch_add_link": False,
        "orch_remove_link": False,
        "orch_find_links": False,
        "orch_add_note": False,
        "orch_mark_answers_seen": False,
        "orch_list_mentionable": False,
        "orch_stop_mention": False,
        "orch_retry_mention": False,
        "orch_import_plan": True,
        "orch_list_agents": False,
        "orch_models_in_use": False,
        "orch_model_activity": False,
        "orch_usage": False,
        "orch_get_agent": False,
        "orch_set_agent": False,
        "orch_clear_outage": False,
        "orch_delete_agent": False,
        "orch_pause_agent": False,
        "orch_resume_agent": False,
        "orch_waiting": False,
        "orch_get_session": False,
        "orch_stop_session": False,
        "orch_send": False,
        "orch_chat_start": True,
        "orch_chat_send": True,
        "orch_chat_about": True,
        "orch_chat_list": False,
        "orch_chat_get": False,
        "orch_chat_stop": False,
        "orch_chat_delete": False,
        "orch_chat_ask_permission": False,
        "orch_chat_permission": True,
        "github_list_pulls": False,
        "github_get_pull": False,
        "github_get_branch": False,
        "github_get_commit": False,
        "github_get_issue": False,
        "github_list_paths": False,
        "github_open_pull": False,
        "github_comment": False,
        "github_rerun_checks": False,
        "github_merge_pull": False,
        "github_installations": False,
        "github_signing_key": False,
        "github_make_signing_key": False,
        "github_remove_signing_key": False,
        "pair_browser": False,
        "list_browsers": False,
        "forget_browser": False,
        "list_groups": False,
        "get_group": False,
        "set_group": False,
        "delete_group": False,
        "add_to_group": False,
        "remove_from_group": False,
        "list_roles": False,
        "set_role": False,
        "delete_role": False,
        "list_bindings": False,
        "bind_role": False,
        "unbind_role": False,
        "set_access_rule": False,
        "delete_access_rule": False,
    }


def test_every_local_operation_says_whether_it_needs_local_run() -> None:
    # local.run: on a hub, udl's own local operations need it as well as their own permission;
    # a plugin's local operations (orch) keep their own permissions. Every local operation is
    # listed here so a new one has to choose.
    ops = OperationRegistry.discover(PluginRegistry.discover(Settings().plugin_dirs))
    assert {
        name: needs_local_run(ops.get(name)) for name in ops.names() if ops.get(name).hints.local
    } == {
        "download": True,
        "probe_url": True,
        "suggest_chain": True,
        "test_chain": True,
        "list_scripts": True,
        "list_hosts": True,
        "set_host": True,
        "delete_host": True,
        "check_host": True,
        "fetch_pages": True,
        "solve_challenges": True,
        "retry_fetch": True,
        "import_cookies": True,
        "list_cookies": True,
        "delete_cookies": True,
        "orch_push": False,
        "orch_run_checks": False,
        "orch_run_test": False,
        "orch_list_runners": False,
        "orch_runner_install": False,
        "orch_runner_setup": False,
        "orch_runner_login": False,
        "orch_runner_login_reply": False,
        "orch_runner_login_status": False,
        "orch_runner_logout": False,
        "orch_list_sign_ins": False,
        "orch_add_sign_in": False,
        "orch_rename_sign_in": False,
        "orch_remove_sign_in": False,
        "orch_host_health": False,
        "orch_import_plan": False,
        "orch_chat_start": False,
        "orch_chat_send": False,
        "orch_chat_about": False,
        "orch_chat_permission": False,
    }


def test_test_subscription_opens_in_a_form() -> None:
    assert resolved_view(operations()["test_subscription"]) == "form"


def test_every_operation_opened_as_a_list_may_be_called_with_nothing() -> None:
    for op in operations().values():
        if resolved_view(op) == "list":
            op.request.model_validate({})

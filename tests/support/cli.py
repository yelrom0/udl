"""
----------
- cli.py -
----------

Runs `udl` in the tests, through Typer's CliRunner, on a Harness's fakes
"""

# System Imports
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

# Package Imports
import httpx
from typer import rich_utils
from typer.testing import CliRunner, Result

# Local Imports
from support.api import BASE_URL
from support.interfaces import Harness
from udl.config import Settings
from udl.interfaces.api.app import create_app
from udl.interfaces.cli.app import app
from udl.interfaces.remote import RemoteHub, RemoteService

REMOTE_SKIP_ENTRIES: list[tuple[str, str]] = [
    (
        "test_app.py::test_jobs_sets_how_many_downloads_run_at_once",
        "download is a local operation",
    ),
    (
        "test_app.py::test_the_get_options_can_come_before_the_urls",
        "download is a local operation",
    ),
    (
        "test_app.py::test_udl_s_own_options_can_come_before_the_urls",
        "download is a local operation",
    ),
    (
        "test_app.py::test_udl_with_urls_downloads_them_as_udl_get_does",
        "download is a local operation",
    ),
    (
        "test_browser.py::test_login_opens_the_page_on_udl_s_profile",
        "browser login runs on this machine",
    ),
    (
        "test_browser.py::test_login_without_a_browser_says_what_to_install",
        "browser login runs on this machine",
    ),
    (
        "test_chains.py::test_chain_suggest_lists_chains_best_first",
        "chain suggest/test are local operations",
    ),
    (
        "test_chains.py::test_chain_suggest_with_none_exits_with_1",
        "chain suggest/test are local operations",
    ),
    (
        "test_chains.py::test_chain_test_of_a_chain_that_finds_nothing_exits_with_1",
        "chain suggest/test are local operations",
    ),
    (
        "test_chains.py::test_chain_test_shows_each_step_and_the_media",
        "chain suggest/test are local operations",
    ),
    (
        "test_chains.py::test_chain_test_takes_the_chain_s_options",
        "chain suggest/test are local operations",
    ),
    (
        "test_chains.py::test_the_wizard_can_write_a_chain_file_for_the_site",
        "chain suggest/test are local operations",
    ),
    (
        "test_chains.py::test_the_wizard_suggests_tests_and_saves_a_chain",
        "chain suggest/test are local operations",
    ),
    (
        "test_downloads.py::test_get_json_is_the_batch_with_the_errors",
        "download is a local operation",
    ),
    (
        "test_downloads.py::test_get_no_record_remembers_nothing",
        "download is a local operation",
    ),
    ("test_downloads.py::test_get_passes_its_options_on", "download is a local operation"),
    ("test_downloads.py::test_get_reads_urls_from_a_file", "download is a local operation"),
    ("test_downloads.py::test_get_reads_urls_from_stdin", "download is a local operation"),
    (
        "test_downloads.py::test_get_reprobe_ignores_what_worked_before",
        "download is a local operation",
    ),
    (
        "test_downloads.py::test_get_says_where_each_download_went",
        "download is a local operation",
    ),
    (
        "test_downloads.py::test_get_says_why_a_download_failed_and_exits_with_1",
        "download is a local operation",
    ),
    (
        "test_downloads.py::test_get_with_an_unknown_database_fails",
        "download is a local operation",
    ),
    ("test_downloads.py::test_get_with_an_unknown_tool_fails", "download is a local operation"),
    (
        "test_downloads.py::test_jobs_cancel_leaves_a_download_that_has_ended_as_it_is",
        "download is a local operation",
    ),
    (
        "test_downloads.py::test_jobs_show_of_a_finished_download",
        "download is a local operation",
    ),
    (
        "test_downloads.py::test_jobs_show_shows_a_download_and_why_it_failed",
        "download is a local operation",
    ),
    (
        "test_fetch.py::test_a_page_that_is_not_read_exits_with_1",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_cookies_are_imported_from_stdin_listed_without_values_and_removed",
        "import_cookies is a local operation",
    ),
    (
        "test_fetch.py::test_cookies_that_are_not_cookies_are_refused",
        "import_cookies is a local operation",
    ),
    (
        "test_fetch.py::test_fetch_cancel_leaves_a_fetch_that_ended",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_fetch_challenges_and_solve_when_nothing_waits",
        "fetch_pages or solve_challenges is a local operation",
    ),
    ("test_fetch.py::test_fetch_list_and_show", "starts with the local fetch_pages operation"),
    (
        "test_fetch.py::test_fetch_page_gives_a_page_in_any_format",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_fetch_page_of_a_url_that_failed_says_why",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_fetch_retry_tries_what_failed_again",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_imported_cookies_let_udl_fetch_read_a_members_page",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_its_options_come_before_or_after_the_urls",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_its_progress_goes_to_stderr",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_json_gives_the_fetch",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_one_raw_page_goes_to_stdout_as_it_was_served",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_out_does_not_overwrite_a_page_of_the_same_name",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_out_with_raw_keeps_the_bytes_as_served",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_out_writes_each_page_to_its_sites_folder",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_several_pages_are_listed",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_udl_fetch_get_is_the_same_command",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_udl_fetch_prints_a_pages_main_content",
        "fetch_pages or solve_challenges is a local operation",
    ),
    (
        "test_fetch.py::test_urls_can_come_from_a_file",
        "fetch_pages or solve_challenges is a local operation",
    ),
    ("test_probe.py::test_probe_all_probes_every_tool", "probe_url is a local operation"),
    ("test_probe.py::test_probe_one_tool", "probe_url is a local operation"),
    ("test_probe.py::test_probe_with_an_unknown_tool_fails", "probe_url is a local operation"),
    (
        "test_schedules.py::test_a_schedule_is_run_by_hand",
        "asserts the CLI source; a remote call is recorded as api",
    ),
]
REMOTE_SKIPS: dict[str, str] = dict(REMOTE_SKIP_ENTRIES)


@dataclass
class CLI:
    """Runs `udl` with the harness's services, or through RemoteService to an in-process app on
    the same harness (`remote=True`)."""

    harness: Harness
    runner: CliRunner = field(default_factory=lambda: CliRunner(env={"COLUMNS": "200"}))
    remote: bool = False

    def __call__(self, *args: str | Path, stdin: str | None = None) -> Result:
        # Typer forces a terminal (styled, ANSI-coded output) whenever GITHUB_ACTIONS is set: the
        # tests read the plain text a person's pipe gets, wherever they run.
        env = {"UDL_HUB": "hub"} if self.remote else None
        with patch.object(rich_utils, "FORCE_TERMINAL", False):
            if self.remote:
                with patch("udl.interfaces.remote.open_remote", self._open_remote):
                    return self.runner.invoke(
                        app,
                        [str(arg) for arg in args],
                        input=stdin,
                        obj=self.harness.service,
                        env=env,
                    )
            return self.runner.invoke(
                app, [str(arg) for arg in args], input=stdin, obj=self.harness.service
            )

    @asynccontextmanager
    async def _open_remote(
        self,
        settings: Settings,
        make_service: object,
        name: str,
        workspace: str | None = None,
    ) -> AsyncGenerator[RemoteService]:
        app = create_app(settings, make_service=self.harness.service)
        local = app.state.service
        lifespan = app.router.lifespan_context(app)
        await lifespan.__aenter__()
        remote = RemoteService(
            RemoteHub(name=name or "hub", url=BASE_URL),
            "test-token",
            workspace=workspace,
            transport=httpx.ASGITransport(app=app),
            operations=local.operations,
            integrations=local.integrations,
            clock=local.clock,
        )
        try:
            async with remote:
                yield remote
        finally:
            await lifespan.__aexit__(None, None, None)

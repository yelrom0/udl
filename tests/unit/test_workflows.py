"""
-------------------------
- test_workflows.py -
-------------------------

63.12: CI runs the checks side by side, while `check` and `e2e` stay the required checks.
"""

# System Imports
import re
import subprocess
from pathlib import Path

# Package Imports
import yaml
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


class _Strategy(BaseModel):
    model_config = ConfigDict(extra="allow")

    fail_fast: bool = Field(default=True, alias="fail-fast")
    matrix: dict[str, list[object]] = {}


class _Step(BaseModel):
    model_config = ConfigDict(extra="allow")

    run: str = ""
    uses: str = ""
    condition: str | None = Field(default=None, alias="if")
    with_: dict[str, object] = Field(default={}, alias="with")


class _Job(BaseModel):
    model_config = ConfigDict(extra="allow")

    runs_on: str = Field(default="", alias="runs-on")
    needs: list[str] | str = []
    condition: str | None = Field(default=None, alias="if")
    timeout_minutes: int | None = Field(default=None, alias="timeout-minutes")
    strategy: _Strategy = _Strategy()
    steps: list[_Step] = []


class _Workflow(BaseModel):
    model_config = ConfigDict(extra="allow")

    jobs: dict[str, _Job]


def _ci() -> _Workflow:
    loaded = yaml.safe_load(WORKFLOW.read_text())
    # (PyYAML reads the unquoted `on` key as True; its value is the workflow's triggers.)
    if True in loaded:
        loaded["on"] = loaded[True]
        del loaded[True]
    return _Workflow.model_validate(loaded)


def _runs(job: _Job) -> str:
    return "\n".join(step.run for step in job.steps)


def test_the_required_checks_exist_and_wait_for_their_parts() -> None:
    jobs = _ci().jobs
    assert "check" in jobs
    assert "e2e" in jobs
    assert jobs["check"].needs == ["lint", "tests"]
    assert jobs["e2e"].needs == ["browser"]
    for name, needed in (("check", ["lint", "tests"]), ("e2e", ["browser"])):
        job = jobs[name]
        assert job.condition == "always()"
        text = _runs(job)
        for other in needed:
            assert f"needs.{other}.result" in text


def test_lint_tests_and_browser_are_split_into_parts() -> None:
    jobs = _ci().jobs
    assert "make check-lint" in _runs(jobs["lint"])
    tests = jobs["tests"]
    assert tests.strategy.fail_fast is False
    assert len(tests.strategy.matrix["part"]) == 4
    browser = jobs["browser"]
    assert browser.strategy.fail_fast is False
    assert len(browser.strategy.matrix["part"]) == 2
    assert "--shard" in _runs(browser)
    assert "e2e -- " not in WORKFLOW.read_text()


def test_the_job_that_runs_the_test_parts_installs_chromium_first() -> None:
    steps = _ci().jobs["tests"].steps
    install = next(
        index
        for index, step in enumerate(steps)
        if "playwright install --with-deps chromium" in step.run
    )
    part = next(index for index, step in enumerate(steps) if "make test-part" in step.run)
    assert install < part


def test_coverage_is_combined_and_held_at_90_percent() -> None:
    job = _ci().jobs["check"]
    text = _runs(job)
    assert "make check-coverage" in text
    makefile = (ROOT / "Makefile").read_text()
    assert "coverage combine" in makefile
    assert "coverage report" in makefile
    assert "-lt 4" in makefile
    assert "fail_under = 90" in (ROOT / "pyproject.toml").read_text()


def test_artifacts_include_hidden_files_and_download_is_pinned() -> None:
    jobs = _ci().jobs.values()
    uploads = [
        step
        for job in jobs
        for step in job.steps
        if step.uses.startswith("actions/upload-artifact@")
    ]
    assert uploads
    for step in uploads:
        assert step.with_.get("include-hidden-files") is True
    coverage = next(step for step in uploads if "coverage" in str(step.with_.get("name", "")))
    assert coverage.with_.get("if-no-files-found") == "error"
    downloads = [
        step
        for job in jobs
        for step in job.steps
        if step.uses.startswith("actions/download-artifact@")
    ]
    assert downloads


def test_the_four_lint_commands_live_in_one_target() -> None:
    makefile = (ROOT / "Makefile").read_text()
    static = makefile.split("check-static:", 1)[1].split("\n\n", 1)[0]
    assert "uv lock --check" in static
    assert "ruff format --check" in static
    assert "ruff check" in static
    assert "pyright" in static
    assert "check-py: check-static" in makefile
    assert (
        "check-lint: check-static" in makefile
        or "check-lint: check-openapi check-web check-static" in makefile
    )


def test_time_limits_keep_the_run_short() -> None:
    jobs = _ci().jobs
    assert jobs["lint"].timeout_minutes == 15
    assert jobs["tests"].timeout_minutes == 20
    assert jobs["check"].timeout_minutes == 10
    assert jobs["e2e"].timeout_minutes == 5


def test_every_action_is_pinned_by_forty_hex_digits() -> None:
    pattern = re.compile(r"^- uses: [^@]+@[0-9a-f]{40}\s+# v\S+")
    for line in WORKFLOW.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("- uses:") or stripped.startswith("uses:"):
            assert pattern.match(f"- uses: {stripped.split('uses:', 1)[1].strip()}"), stripped


def _result_script(job: _Job, results: dict[str, str]) -> str:
    script = job.steps[-1].run
    for name, value in results.items():
        script = script.replace(f"${{{{ needs.{name}.result }}}}", value)
    return script


def _run_result(script: str) -> int:
    done = subprocess.run(["/bin/bash", "-e"], input=script, text=True, capture_output=True)
    return done.returncode


def test_the_gate_steps_fail_on_every_result_but_success() -> None:
    jobs = _ci().jobs
    for job_name, needed in (("check", ["lint", "tests"]), ("e2e", ["browser"])):
        job = jobs[job_name]
        assert _run_result(_result_script(job, dict.fromkeys(needed, "success"))) == 0
        for name in needed:
            for result in ("failure", "cancelled", "skipped"):
                script = _result_script(job, {**dict.fromkeys(needed, "success"), name: result})
                assert _run_result(script) == 1, (job_name, name, result)

"""63.12: CI runs the checks side by side and still has one `check` and one `e2e`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _ci() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text())
    if True in loaded:
        loaded["on"] = loaded.pop(True)
    return loaded


def test_the_required_checks_exist_and_wait_for_their_parts() -> None:
    jobs = _ci()["jobs"]
    assert "check" in jobs
    assert "e2e" in jobs
    assert jobs["check"]["needs"] == ["lint", "tests"]
    assert jobs["e2e"]["needs"] == ["browser"]
    for name, needed in (("check", ["lint", "tests"]), ("e2e", ["browser"])):
        job = jobs[name]
        assert job["if"] == "always()"
        text = "\n".join(str(step.get("run", "")) for step in job["steps"])
        for other in needed:
            assert f"needs.{other}.result" in text


def test_lint_tests_and_browser_are_split_into_parts() -> None:
    jobs = _ci()["jobs"]
    assert "make check-lint" in "\n".join(
        str(step.get("run", "")) for step in jobs["lint"]["steps"]
    )
    tests = jobs["tests"]
    assert tests["strategy"]["fail-fast"] is False
    assert len(tests["strategy"]["matrix"]["part"]) == 4
    browser = jobs["browser"]
    assert browser["strategy"]["fail-fast"] is False
    assert len(browser["strategy"]["matrix"]["part"]) == 2
    browser_runs = "\n".join(str(step.get("run", "")) for step in browser["steps"])
    assert "--shard" in browser_runs


def test_coverage_is_combined_and_held_at_90_percent() -> None:
    job = _ci()["jobs"]["check"]
    text = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "make check-coverage" in text
    makefile = (ROOT / "Makefile").read_text()
    assert "coverage combine" in makefile
    assert "coverage report" in makefile
    assert "fail_under = 90" in (ROOT / "pyproject.toml").read_text()


def test_artifacts_include_hidden_files_and_download_is_pinned() -> None:
    workflow = _ci()
    jobs = workflow["jobs"]
    uploads = [
        step
        for job in jobs.values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/upload-artifact@")
    ]
    assert uploads
    for step in uploads:
        assert step["with"].get("include-hidden-files") is True
    downloads = [
        step
        for job in jobs.values()
        for step in job.get("steps", [])
        if str(step.get("uses", "")).startswith("actions/download-artifact@")
    ]
    assert downloads


def test_every_action_is_pinned_by_forty_hex_digits() -> None:
    pattern = re.compile(r"^[^@]+@[0-9a-f]{40}$")
    for job in _ci()["jobs"].values():
        for step in job.get("steps", []):
            uses = step.get("uses")
            if uses:
                assert pattern.match(uses), uses
    for line in WORKFLOW.read_text().splitlines():
        stripped = line.strip()
        if stripped.startswith("uses:"):
            assert re.search(r"@[0-9a-f]{40}\s+# v\S+", stripped), stripped

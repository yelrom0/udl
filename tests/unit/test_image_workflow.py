# ruff: noqa: S603, S607  (a test's own git and the publishing script)
"""
-------------------------
- test_image_workflow.py -
-------------------------

39.13: the image is published after every merge into main, and by hand on main. The workflow
publishes on a push to main, a v* tag or a manual run on main, never on a pull request; only the
publishing job may write packages, and a publishing run is never cancelled. The small publishing
script works out the tags and registry state against a temporary git repository and a fake docker.
"""

# System Imports
import json
import os
import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

# Package Imports
import pytest
import yaml
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "image.yml"
SCRIPT = ROOT / "scripts" / "publish-image.sh"
IMAGE = "ghcr.io/example/udl"


# ---------------------------------------------------------------------------------------------
# The workflow
# ---------------------------------------------------------------------------------------------


class _Push(BaseModel):
    branches: list[str] = []
    tags: list[str] = []
    paths: list[str] | None = None


class _Triggers(BaseModel):
    model_config = ConfigDict(extra="allow")

    push: _Push
    pull_request: dict[str, object] | None = None
    workflow_dispatch: dict[str, object] | None = None


class _Step(BaseModel):
    model_config = ConfigDict(extra="allow")

    run: str = ""
    condition: str | None = Field(default=None, alias="if")


class _Concurrency(BaseModel):
    group: str
    cancel_in_progress: bool | str = Field(alias="cancel-in-progress")


class _Job(BaseModel):
    model_config = ConfigDict(extra="allow")

    condition: str | None = Field(default=None, alias="if")
    permissions: dict[str, str] = {}
    steps: list[_Step] = []
    concurrency: _Concurrency | None = None


class _Workflow(BaseModel):
    model_config = ConfigDict(extra="allow")

    on: _Triggers
    jobs: dict[str, _Job]
    permissions: dict[str, str] = {}
    concurrency: _Concurrency


def _workflow() -> _Workflow:
    loaded = yaml.safe_load(WORKFLOW.read_text())
    # (PyYAML reads the unquoted `on` key as True; its value is the workflow's triggers.)
    if True in loaded:
        loaded["on"] = loaded[True]
        del loaded[True]
    return _Workflow.model_validate(loaded)


def test_the_image_is_published_after_every_merge_to_main_and_by_hand() -> None:
    workflow = _workflow()
    triggers = workflow.on
    assert "main" in triggers.push.branches
    assert "v*" in triggers.push.tags
    # (A path filter on a merge would leave latest behind.)
    assert triggers.push.paths is None
    assert "pull_request" in triggers.model_fields_set
    assert "workflow_dispatch" in triggers.model_fields_set

    condition = workflow.jobs["publish"].condition
    assert condition is not None
    assert "github.event_name == 'push'" in condition
    assert "github.ref == 'refs/heads/main'" in condition
    assert "startsWith(github.ref, 'refs/tags/v')" in condition
    assert "github.event_name == 'workflow_dispatch'" in condition
    assert "pull_request" not in condition


def test_only_the_publishing_job_may_write_packages_and_a_pull_request_never_publishes() -> None:
    workflow = _workflow()
    assert workflow.permissions.get("packages") != "write"
    for name, job in workflow.jobs.items():
        if name == "publish":
            assert job.permissions.get("packages") == "write"
        else:
            assert job.permissions.get("packages") != "write"
    image_condition = workflow.jobs["image"].condition
    assert image_condition is not None
    assert "github.event_name == 'pull_request'" in image_condition


def test_a_publishing_run_is_never_cancelled() -> None:
    workflow = _workflow()
    assert (
        workflow.concurrency.group == "image-${{ github.event.pull_request.number || github.ref }}"
    )
    assert workflow.concurrency.cancel_in_progress == "${{ github.event_name == 'pull_request' }}"


def test_publishing_runs_use_their_ref_as_the_concurrency_group() -> None:
    workflow = _workflow()
    # (One group per branch or tag, so a waiting tag run is not replaced by a merge; only a
    # run on main moves latest, so no two runs can move it at once.)
    assert (
        workflow.concurrency.group == "image-${{ github.event.pull_request.number || github.ref }}"
    )


def test_publishing_runs_for_the_same_commit_are_serialised() -> None:
    workflow = _workflow()
    job = workflow.jobs["publish"]
    assert job.concurrency is not None
    assert job.concurrency.group == "image-publish-${{ github.sha }}"
    assert job.concurrency.cancel_in_progress is False


def test_the_build_stops_if_the_tag_list_fails() -> None:
    workflow = _workflow()
    runs = [
        step.run for step in workflow.jobs["publish"].steps if "publish-image.sh tags" in step.run
    ]
    assert runs
    assert all("tags=$(scripts/publish-image.sh tags)" in run for run in runs)
    assert all("< <(" not in run for run in runs)


def test_the_published_image_revision_is_the_full_commit_sha() -> None:
    workflow = _workflow()
    runs = "\n".join(step.run for step in workflow.jobs["publish"].steps)
    assert "commit=$(git rev-parse HEAD)" in runs
    assert '--build-arg UDL_REVISION="$commit"' in runs
    assert "--short" not in runs
    containerfile = (ROOT / "Containerfile").read_text()
    assert "ARG UDL_REVISION=unknown" in containerfile
    assert 'org.opencontainers.image.revision="${UDL_REVISION}"' in containerfile


def test_the_workflow_uses_the_publishing_script() -> None:
    workflow = _workflow()
    runs = [step.run for step in workflow.jobs["publish"].steps]
    for command in ("prepare", "tags", "push"):
        assert any(f"scripts/publish-image.sh {command}" in run for run in runs)


# ---------------------------------------------------------------------------------------------
# The publishing script
# ---------------------------------------------------------------------------------------------

FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys

args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
with open(os.environ["FAKE_DOCKER_STATE"]) as handle:
    state = json.load(handle)

if args[:3] == ["buildx", "imagetools", "inspect"]:
    if state.get("error"):
        message = state["error"]
        print(message if isinstance(message, str) else "ERROR: denied", file=sys.stderr)
        sys.exit(1)
    ref = args[-1]
    published = state.get("published", {})
    if ref in published:
        print(published[ref])
        sys.exit(0)
    print(f"ERROR: {ref}: not found", file=sys.stderr)
    sys.exit(1)
if args[:1] == ["push"]:
    state.setdefault("published", {})[args[1]] = state.get("push_digest", "sha256:built")
    with open(os.environ["FAKE_DOCKER_STATE"], "w") as handle:
        json.dump(state, handle)
    sys.exit(0)
if args[:3] == ["buildx", "imagetools", "create"]:
    sys.exit(0)
if args[:1] == ["tag"]:
    sys.exit(0)
print(f"unexpected docker arguments: {args}", file=sys.stderr)
sys.exit(2)
"""


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path) -> tuple[Path, str]:
    """A temporary repository with origin/main at HEAD, and the commit's SHA."""
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(origin)], check=True, capture_output=True)
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, capture_output=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "file.txt").write_text("one")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "one")
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-u", "origin", "main")
    return repo, _git(repo, "rev-parse", "HEAD")


def _fake_docker(tmp_path: Path) -> tuple[Path, Path, Path]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    log = tmp_path / "docker.log"
    state = tmp_path / "docker.json"
    return bin_dir, log, state


def _run(
    tmp_path: Path,
    repo: Path,
    state: Mapping[str, object],
    *args: str,
    ref: str = "refs/heads/main",
    ref_name: str | None = None,
    output: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    bin_dir, log, state_file = _fake_docker(tmp_path)
    state_file.write_text(json.dumps(state))
    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["IMAGE"] = IMAGE
    env["GITHUB_REF"] = ref
    if ref_name is not None:
        env["GITHUB_REF_NAME"] = ref_name
    else:
        env.pop("GITHUB_REF_NAME", None)
    env["FAKE_DOCKER_LOG"] = str(log)
    env["FAKE_DOCKER_STATE"] = str(state_file)
    if output is not None:
        env["GITHUB_OUTPUT"] = str(output)
    else:
        env.pop("GITHUB_OUTPUT", None)
    return subprocess.run(
        [str(SCRIPT), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )


def _docker_calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "docker.log"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines() if line]


def _pushed(tmp_path: Path) -> list[str]:
    return [call[1] for call in _docker_calls(tmp_path) if call[:1] == ["push"]]


def _created(tmp_path: Path) -> list[list[str]]:
    return [
        call for call in _docker_calls(tmp_path) if call[:3] == ["buildx", "imagetools", "create"]
    ]


def test_the_newest_commit_gets_latest(git_repo: tuple[Path, str], tmp_path: Path) -> None:
    repo, commit = git_repo

    done = _run(tmp_path, repo, {"published": {}}, "push")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{commit}"]
    assert _created(tmp_path) == [
        ["buildx", "imagetools", "create", "--tag", f"{IMAGE}:latest", f"{IMAGE}:{commit}"]
    ]


def test_an_older_commit_does_not_get_latest(git_repo: tuple[Path, str], tmp_path: Path) -> None:
    repo, older = git_repo
    (repo / "file.txt").write_text("two")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "two")
    newer = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "origin", "main")
    _git(repo, "checkout", older)

    done = _run(tmp_path, repo, {"published": {}}, "push")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{older}"]
    assert newer != older


def test_a_version_tag_on_an_older_commit_does_not_move_latest(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, older = git_repo
    (repo / "file.txt").write_text("two")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "two")
    newer = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "origin", "main")
    _git(repo, "checkout", older)
    tag_ref = "refs/tags/v1.0.0"

    done = _run(tmp_path, repo, {"published": {}}, "push", ref=tag_ref, ref_name="v1.0.0")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{older}"]
    assert _created(tmp_path) == [
        ["buildx", "imagetools", "create", "--tag", f"{IMAGE}:v1.0.0", f"{IMAGE}:{older}"]
    ]
    assert newer != older


def test_a_delayed_run_for_an_older_commit_does_not_move_latest(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, older = git_repo
    output = tmp_path / "github-output"
    prepared = _run(tmp_path, repo, {"published": {}}, "prepare", output=output)
    assert prepared.returncode == 0, prepared.stderr
    assert output.read_text().strip() == "exists=false"

    (repo / "file.txt").write_text("two")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "two")
    newer = _git(repo, "rev-parse", "HEAD")
    _git(repo, "push", "origin", "main")
    _git(repo, "checkout", older)

    done = _run(tmp_path, repo, {"published": {}}, "push")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{older}"]
    assert newer != older


def test_a_version_tag_adds_its_name(git_repo: tuple[Path, str], tmp_path: Path) -> None:
    repo, commit = git_repo
    tag_ref = "refs/tags/v1.2.3"

    tags = _run(tmp_path, repo, {"published": {}}, "tags", ref=tag_ref, ref_name="v1.2.3")
    assert tags.returncode == 0, tags.stderr
    assert tags.stdout.splitlines() == [f"{IMAGE}:{commit}", f"{IMAGE}:v1.2.3"]

    done = _run(tmp_path, repo, {"published": {}}, "push", ref=tag_ref, ref_name="v1.2.3")
    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{commit}"]
    assert _created(tmp_path) == [
        [
            "buildx",
            "imagetools",
            "create",
            "--tag",
            f"{IMAGE}:v1.2.3",
            f"{IMAGE}:{commit}",
        ]
    ]


def test_a_fresh_version_tag_pointing_at_the_same_digest_is_fine(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {"published": {f"{IMAGE}:v1.2.3": "sha256:built"}}
    tag_ref = "refs/tags/v1.2.3"

    done = _run(tmp_path, repo, state, "push", ref=tag_ref, ref_name="v1.2.3")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{commit}"]
    assert _created(tmp_path) == []


def test_a_fresh_version_tag_pointing_at_another_digest_fails_after_pushing_sha(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {"published": {f"{IMAGE}:v1.2.3": "sha256:other"}}
    tag_ref = "refs/tags/v1.2.3"

    done = _run(tmp_path, repo, state, "push", ref=tag_ref, ref_name="v1.2.3")

    assert done.returncode != 0
    assert "different digest" in done.stderr
    assert _pushed(tmp_path) == [f"{IMAGE}:{commit}"]
    assert _created(tmp_path) == []


def test_a_commit_already_published_is_not_pushed_again_and_moves_latest(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {
        "published": {
            f"{IMAGE}:{commit}": "sha256:new",
            f"{IMAGE}:latest": "sha256:old",
        }
    }
    output = tmp_path / "github-output"

    done = _run(tmp_path, repo, state, "prepare", output=output)

    assert done.returncode == 0, done.stderr
    assert "already published" in done.stdout
    assert output.read_text().strip() == "exists=true"
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == [
        ["buildx", "imagetools", "create", "--tag", f"{IMAGE}:latest", f"{IMAGE}:{commit}"]
    ]


def test_a_published_commit_does_not_move_latest_when_it_is_older(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, older = git_repo
    (repo / "file.txt").write_text("two")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "two")
    _git(repo, "push", "origin", "main")
    _git(repo, "checkout", older)
    state = {
        "published": {
            f"{IMAGE}:{older}": "sha256:older",
            f"{IMAGE}:latest": "sha256:newer",
        }
    }

    done = _run(tmp_path, repo, state, "push")

    assert done.returncode == 0, done.stderr
    assert "already published" in done.stdout
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == []


def test_a_published_commit_does_not_move_latest_when_it_already_points_there(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {
        "published": {
            f"{IMAGE}:{commit}": "sha256:same",
            f"{IMAGE}:latest": "sha256:same",
        }
    }

    done = _run(tmp_path, repo, state, "push")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == []


def test_prepare_says_the_commit_is_not_published(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, _ = git_repo
    output = tmp_path / "github-output"

    done = _run(tmp_path, repo, {"published": {}}, "prepare", output=output)

    assert done.returncode == 0, done.stderr
    assert output.read_text().strip() == "exists=false"
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == []


def test_a_registry_error_fails_the_run(git_repo: tuple[Path, str], tmp_path: Path) -> None:
    repo, _ = git_repo

    done = _run(tmp_path, repo, {"error": True}, "push")

    assert done.returncode != 0
    assert "registry error" in done.stderr
    assert _pushed(tmp_path) == []


def test_a_registry_error_mentioning_not_found_is_not_a_missing_image(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, _ = git_repo

    done = _run(tmp_path, repo, {"error": "ERROR: network not found"}, "push")

    assert done.returncode != 0
    assert "registry error" in done.stderr
    assert _pushed(tmp_path) == []


def test_a_version_tag_on_a_published_commit_gets_its_name(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {"published": {f"{IMAGE}:{commit}": "sha256:one"}}
    output = tmp_path / "github-output"
    tag_ref = "refs/tags/v1.2.3"

    done = _run(
        tmp_path,
        repo,
        state,
        "prepare",
        ref=tag_ref,
        ref_name="v1.2.3",
        output=output,
    )

    assert done.returncode == 0, done.stderr
    assert output.read_text().strip() == "exists=true"
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == [
        [
            "buildx",
            "imagetools",
            "create",
            "--tag",
            f"{IMAGE}:v1.2.3",
            f"{IMAGE}:{commit}",
        ]
    ]


def test_a_version_tag_already_pointing_at_the_same_digest_is_fine(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {
        "published": {
            f"{IMAGE}:{commit}": "sha256:one",
            f"{IMAGE}:v1.2.3": "sha256:one",
        }
    }
    output = tmp_path / "github-output"
    tag_ref = "refs/tags/v1.2.3"

    done = _run(
        tmp_path,
        repo,
        state,
        "prepare",
        ref=tag_ref,
        ref_name="v1.2.3",
        output=output,
    )

    assert done.returncode == 0, done.stderr
    assert output.read_text().strip() == "exists=true"
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == []


def test_a_version_tag_pointing_at_another_digest_fails_the_run(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {
        "published": {
            f"{IMAGE}:{commit}": "sha256:one",
            f"{IMAGE}:v1.2.3": "sha256:two",
        }
    }
    output = tmp_path / "github-output"
    tag_ref = "refs/tags/v1.2.3"

    done = _run(
        tmp_path,
        repo,
        state,
        "prepare",
        ref=tag_ref,
        ref_name="v1.2.3",
        output=output,
    )

    assert done.returncode != 0
    assert "different digest" in done.stderr
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == []


def test_a_rerun_after_a_partial_tag_push_makes_the_version_name(
    git_repo: tuple[Path, str], tmp_path: Path
) -> None:
    repo, commit = git_repo
    state = {"published": {f"{IMAGE}:{commit}": "sha256:one"}}
    tag_ref = "refs/tags/v1.2.3"

    done = _run(tmp_path, repo, state, "push", ref=tag_ref, ref_name="v1.2.3")

    assert done.returncode == 0, done.stderr
    assert _pushed(tmp_path) == []
    assert _created(tmp_path) == [
        [
            "buildx",
            "imagetools",
            "create",
            "--tag",
            f"{IMAGE}:v1.2.3",
            f"{IMAGE}:{commit}",
        ]
    ]


IMAGE_CHECK = ROOT / "scripts" / "image-check.sh"


def _has_functions() -> str:
    text = IMAGE_CHECK.read_text()
    start = text.index("fail() {")
    end = text.index("\n}\n", text.index("has() {")) + 3
    return text[start:end]


@pytest.mark.parametrize("needle", ["-m", "-e", "--"])
def test_has_finds_a_needle_that_begins_with_a_dash(needle: str) -> None:
    found = subprocess.run(
        ["bash", "-c", _has_functions() + 'has "$1" "$2"', "x", needle, f"before {needle} after"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert found.returncode == 0, found.stderr
    missing = subprocess.run(
        ["bash", "-c", _has_functions() + 'has "$1" "$2"', "x", needle, "nothing here"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode == 1, missing.stderr


def test_has_fails_loudly_when_grep_fails(tmp_path: Path) -> None:
    fake = tmp_path / "grep"
    fake.write_text("#!/bin/sh\nexit 2\n")
    fake.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{tmp_path}:{env['PATH']}"
    result = subprocess.run(
        ["bash", "-c", _has_functions() + 'has "$1" "$2"', "x", "secret", "logs"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode != 0
    assert "image-check: grep failed" in result.stderr


def test_no_script_grep_takes_a_variable_pattern_without_a_separator() -> None:
    pattern = re.compile(r"""\bgrep\s+(?:-[A-Za-z]+\s+)*"\$""")
    offenders: list[str] = []
    for script in sorted((ROOT / "scripts").glob("*.sh")):
        for number, line in enumerate(script.read_text().splitlines(), 1):
            if pattern.search(line) and " -- " not in line:
                offenders.append(f"{script.name}:{number}: {line}")
    assert offenders == [], "\n".join(offenders)

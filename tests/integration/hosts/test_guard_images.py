"""Containerfile builds for guards (62.6): real Docker, skipped without it."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from udl.errors import NotAllowed
from udl.hosts.container import make_copy, remove_copy
from udl.hosts.images import ensure_built_image, parse_containerfile, resolve_image
from udl.hosts.shell import Host, LocalShell
from udl.plugins.requirements import Requirement

pytestmark = pytest.mark.skipif(
    not Requirement.binary("docker").met(), reason="docker is not installed"
)


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull},
    )
    return done.stdout.strip()


async def test_a_two_stage_build_works_and_a_failing_one_keeps_its_output(tmp_path: Path) -> None:
    done = await asyncio.to_thread(
        subprocess.run,
        ["docker", "info"],
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        pytest.skip("docker daemon is not reachable")
    shell = LocalShell(Host.local(str(tmp_path)))
    base = await resolve_image(shell, engine="docker", image="python:3.12-slim")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "a")
    (repo / "a.txt").write_text("one\n")
    text = f"FROM {base} AS build\nCOPY a.txt /a\nFROM {base}\nCOPY --from=build /a /b\n"
    (repo / "Containerfile").write_text(text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    sha = _git(repo, "rev-parse", "HEAD")
    copy = tmp_path / "copy"
    await make_copy(shell, source=str(repo), sha=sha, dest=str(copy))
    tmp = tmp_path / "job"
    tmp.mkdir()
    tag = ""
    try:
        tag, _ = await ensure_built_image(
            shell,
            engine="docker",
            copy=str(copy),
            sha=sha,
            containerfile="Containerfile",
            tmp_dir=str(tmp),
            labels=["udl-tests"],
        )
        inspected = await asyncio.to_thread(
            subprocess.run,
            ["docker", "image", "inspect", tag],
            capture_output=True,
            text=True,
            check=False,
        )
        assert inspected.returncode == 0
        one, two = await asyncio.gather(
            ensure_built_image(
                shell,
                engine="docker",
                copy=str(copy),
                sha=sha,
                containerfile="Containerfile",
                tmp_dir=str(tmp),
                labels=["udl-tests"],
            ),
            ensure_built_image(
                shell,
                engine="docker",
                copy=str(copy),
                sha=sha,
                containerfile="Containerfile",
                tmp_dir=str(tmp),
                labels=["udl-tests"],
            ),
        )
        assert one[0] == tag
        assert two[0] == tag
    finally:
        await asyncio.to_thread(
            subprocess.run,
            ["docker", "rmi", "-f", tag],
            capture_output=True,
            check=False,
        )
        await remove_copy(shell, str(copy))
    bad = f"FROM {base}\nRUN echo failure-words >&2; exit 1\n"
    (repo / "Containerfile").write_text(bad)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "bad")
    bad_sha = _git(repo, "rev-parse", "HEAD")
    await make_copy(shell, source=str(repo), sha=bad_sha, dest=str(copy))
    try:
        with pytest.raises(NotAllowed) as raised:
            await ensure_built_image(
                shell,
                engine="docker",
                copy=str(copy),
                sha=bad_sha,
                containerfile="Containerfile",
                tmp_dir=str(tmp),
                labels=["udl-tests"],
            )
        assert "failure-words" in (raised.value.hint or "")
    finally:
        await remove_copy(shell, str(copy))


async def test_a_refused_containerfile_never_builds() -> None:
    with pytest.raises(NotAllowed):
        parse_containerfile("FROM python@sha256:" + "a" * 64 + "\nRUN --mount=type=cache true\n")

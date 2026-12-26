"""Container images for guards (62.6): parsing refusals, build hash cache, and tag resolution."""

from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

from udl.errors import NotAllowed
from udl.hosts.images import (
    build_hash,
    ensure_built_image,
    parse_containerfile,
    resolve_image,
)
from udl.hosts.shell import Host, LocalShell


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "a@b.c")
    _git(repo, "config", "user.name", "a")
    (repo / "Containerfile").write_text(
        "FROM python:3.12-slim@sha256:" + "a" * 64 + "\nCOPY a.txt /a\n"
    )
    (repo / "a.txt").write_text("one\n")
    (repo / "b.txt").write_text("unrelated\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo, _git(repo, "rev-parse", "HEAD")


def _fake_docker(tmp_path: Path) -> tuple[Path, Path]:
    folder = tmp_path / "bin"
    folder.mkdir()
    log = tmp_path / "docker.log"
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$1" in\n'
        '  image) if [ "$2" = "inspect" ]; then\n'
        '    case "$3" in udl-built-*) [ -e "$MARK" ] && exit 0 || exit 1;; esac; fi; exit 0;;\n'
        '  build) touch "$MARK"; echo built; exit 0;;\n'
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    return folder, log


async def test_containerfile_refuses_each_unsafe_form() -> None:
    base = "FROM python:3.12-slim@sha256:" + "a" * 64
    cases = [
        "# syntax=docker/dockerfile:1\n" + base,
        base + "\nRUN --mount=type=cache,target=/x true",
        base + "\nRUN --mount=type=secret,id=x true",
        base + "\nRUN --mount=type=ssh true",
        base + "\nRUN --network=host true",
        base + "\nRUN --security=insecure true",
        "FROM python:3.12-slim\nCOPY a /a",
        base + "\nCOPY ../outside /a",
        base + "\nCOPY /etc/passwd /a",
    ]
    for text in cases:
        with pytest.raises(NotAllowed, match="Containerfile"):
            parse_containerfile(text)


async def test_containerfile_reads_bases_and_sources() -> None:
    base = "FROM python:3.12-slim@sha256:" + "a" * 64
    parsed = parse_containerfile(base + "\nCOPY a.txt b.txt /work/\nRUN echo ok\n")
    assert parsed.bases == (base.split(" ", 1)[1],)
    assert parsed.sources == ("a.txt", "b.txt")


async def test_build_hash_changes_only_with_file_sources_and_base() -> None:
    parsed = parse_containerfile("FROM x@sha256:" + "a" * 64 + "\nCOPY a.txt /a")
    one = build_hash(parsed, parsed.bases, {"a.txt": "1"})
    two = build_hash(parsed, parsed.bases, {"a.txt": "2"})
    assert one != two


async def test_built_once_and_again_only_after_a_change(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    folder, log = _fake_docker(tmp_path)
    mark = tmp_path / "built"
    host = Host.local(str(tmp_path))
    host = host.model_copy(
        update={
            "env": {
                "PATH": f"{folder}:{os.environ['PATH']}",
                "MARK": str(mark),
            }
        }
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    first, _ = await ensure_built_image(
        shell,
        engine="docker",
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
    )
    builds = [line for line in log.read_text().splitlines() if line.startswith("build ")]
    assert len(builds) == 1
    second, _ = await ensure_built_image(
        shell,
        engine="docker",
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
    )
    assert second == first
    builds = [line for line in log.read_text().splitlines() if line.startswith("build ")]
    assert len(builds) == 1


async def test_a_build_without_a_network_has_no_network_and_hashes_apart(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    folder = tmp_path / "bin"
    folder.mkdir()
    log = tmp_path / "docker.log"
    built = tmp_path / "built"
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$1" in\n'
        '  image) if [ "$2" = "inspect" ]; then\n'
        '    if [ "$3" = "--format" ]; then exit 0; fi\n'
        f'    grep -qx "$3" {built} 2>/dev/null && exit 0 || exit 1\n'
        "  fi;;\n"
        '  build) tag=""; prev=""\n'
        '    for a in "$@"; do\n'
        '      if [ "$prev" = "--tag" ]; then tag="$a"; fi\n'
        '      prev="$a"\n'
        "    done\n"
        f'    echo "$tag" >> {built}\n'
        "    echo built; exit 0;;\n"
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    open_tag, _ = await ensure_built_image(
        shell,
        engine="docker",
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
    )
    none_tag, _ = await ensure_built_image(
        shell,
        engine="docker",
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
        network="none",
    )
    again_tag, _ = await ensure_built_image(
        shell,
        engine="docker",
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
        network="none",
    )
    assert none_tag != open_tag
    assert again_tag == none_tag
    builds = [line for line in log.read_text().splitlines() if line.startswith("build ")]
    assert len(builds) == 2
    assert "--network=none" not in builds[0]
    assert "--network=none" in builds[1]


async def test_a_docker_build_has_the_guards_memory_when_the_builder_knows_it(
    tmp_path: Path,
) -> None:
    repo, sha = _repo(tmp_path)
    folder = tmp_path / "bin"
    folder.mkdir()
    log = tmp_path / "docker.log"
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$1" in\n'
        '  image) if [ "$2" = "inspect" ]; then exit 1; fi; exit 0;;\n'
        '  build) if [ "$2" = "--help" ]; then\n'
        '    echo "      --resource stringArray          Resource limits for build"\n'
        "    exit 0; fi\n"
        "    echo built; exit 0;;\n"
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    _, said = await ensure_built_image(
        shell,
        engine=str(script),
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
        network="none",
        memory=256 * 1024**2,
    )
    builds = [
        line
        for line in log.read_text().splitlines()
        if line.startswith("build ") and "--help" not in line
    ]
    assert len(builds) == 1
    assert "--network=none" in builds[0]
    assert "--resource memory=268435456" in builds[0]
    assert "cannot limit" not in said


async def test_a_docker_build_without_a_memory_limit_says_so_at_each_build(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    folder = tmp_path / "bin"
    folder.mkdir()
    log = tmp_path / "docker.log"
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$1" in\n'
        '  image) if [ "$2" = "inspect" ]; then exit 1; fi; exit 0;;\n'
        "  build) echo built; exit 0;;\n"
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    first, said_first = await ensure_built_image(
        shell,
        engine=str(script),
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
        memory=128 * 1024**2,
    )
    second, said_second = await ensure_built_image(
        shell,
        engine=str(script),
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
        network="none",
        memory=128 * 1024**2,
    )
    assert first != second
    assert "cannot limit the build's memory" in said_first
    assert "cannot limit the build's memory" in said_second
    lines = log.read_text().splitlines()
    builds = [line for line in lines if line.startswith("build ") and "--help" not in line]
    assert len(builds) == 2
    assert all("--resource" not in line and "--memory" not in line for line in builds)
    assert len([line for line in lines if line.startswith("build --help")]) == 2


async def test_a_podman_build_has_the_guards_memory_and_network(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    folder = tmp_path / "bin"
    folder.mkdir()
    log = tmp_path / "podman.log"
    script = folder / "podman"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$1" in\n'
        '  image) if [ "$2" = "inspect" ]; then exit 1; fi; exit 0;;\n'
        "  build) echo built; exit 0;;\n"
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    _, said = await ensure_built_image(
        shell,
        engine=str(script),
        copy=str(dest),
        sha=sha,
        containerfile="Containerfile",
        tmp_dir=str(tmp),
        network="none",
        memory=128 * 1024**2,
    )
    lines = log.read_text().splitlines()
    builds = [line for line in lines if line.startswith("build ")]
    assert len(builds) == 1
    assert "--network=none" in builds[0]
    assert "--memory 134217728" in builds[0]
    assert "cannot limit" not in said
    assert not any("build --help" in line for line in lines)


async def test_a_failed_build_without_a_network_says_the_guard_has_none(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  image) exit 1;;\n"
        '  build) echo "could not download" >&2; exit 1;;\n'
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    with pytest.raises(NotAllowed) as raised:
        await ensure_built_image(
            shell,
            engine="docker",
            copy=str(dest),
            sha=sha,
            containerfile="Containerfile",
            tmp_dir=str(tmp),
            network="none",
        )
    hint = raised.value.hint or ""
    assert "could not download" in hint
    assert "no network" in hint
    assert "without one" in hint


async def test_two_builds_at_once_build_once(tmp_path: Path) -> None:
    repo, sha = _repo(tmp_path)
    folder, log = _fake_docker(tmp_path)
    mark = tmp_path / "built"
    script = folder / "docker"
    script.write_text(
        script.read_text().replace('build) touch "$MARK"', 'build) sleep 1; touch "$MARK"')
    )
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}", "MARK": str(mark)}}
    )
    shell = LocalShell(host)
    dest = tmp_path / "copy"
    from udl.hosts.container import make_copy

    await make_copy(shell, source=str(repo), sha=sha, dest=str(dest))
    tmp = tmp_path / "job"
    tmp.mkdir()
    one, two = await asyncio.gather(
        ensure_built_image(
            shell,
            engine="docker",
            copy=str(dest),
            sha=sha,
            containerfile="Containerfile",
            tmp_dir=str(tmp),
        ),
        ensure_built_image(
            shell,
            engine="docker",
            copy=str(dest),
            sha=sha,
            containerfile="Containerfile",
            tmp_dir=str(tmp),
        ),
    )
    assert one[0] == two[0]
    assert len([line for line in log.read_text().splitlines() if line.startswith("build ")]) == 1


async def test_resolve_tag_becomes_digest_and_a_digest_stays(tmp_path: Path) -> None:
    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *"RepoDigests"*) echo "python@sha256:' + "b" * 64 + '";;\n'
        '  *"image inspect"*) exit 0;;\n'
        "esac\n"
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    shell = LocalShell(host)
    resolved = await resolve_image(shell, engine="docker", image="python:3.12")
    assert resolved == "python@sha256:" + "b" * 64
    again = await resolve_image(shell, engine="docker", image=resolved)
    assert again == resolved


async def test_inspect_tag_asks_the_registry_without_pulling(tmp_path: Path) -> None:
    from udl.hosts.images import inspect_tag_digest

    folder = tmp_path / "bin"
    folder.mkdir()
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        'echo "$*" >> ' + str(tmp_path / "log") + "\n"
        'case "$*" in *imagetools*) echo "sha256:' + "c" * 64 + '"; exit 0;; esac\n'
        "exit 1\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    digest, problem = await inspect_tag_digest(LocalShell(host), engine="docker", tag="python:3.12")
    assert problem is None
    assert digest == "python@sha256:" + "c" * 64
    assert "pull" not in (tmp_path / "log").read_text()


async def test_cleanup_old_images_goes_by_last_use(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from udl.hosts.images import cleanup_old_images

    folder = tmp_path / "bin"
    folder.mkdir()
    log = tmp_path / "docker.log"
    script = folder / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'if [ "$1" = images ]; then\n'
        '  echo "id1|udl-built:old|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id2|udl-built:used|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id3|udl-built:podman|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id4|udl-built:stuck|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id5|udl-built:bad|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id6|udl-built:naive|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id7|udl-built:noinspect|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "id8|udl-built:empty|2020-01-01 00:00:00 +0000 UTC"\n'
        '  echo "|udl-built:noid|2020-01-01 00:00:00 +0000 UTC"\n'
        "fi\n"
        'if [ "$1" = image ] && [ "$2" = inspect ]; then\n'
        '  case "$5" in\n'
        '    id1) echo "2020-01-01T00:00:00.123456789+00:00";;\n'
        '    id2) echo "2020-01-01T00:00:00.123456789+00:00";;\n'
        '    id3) echo "2020-01-01 00:00:00.123456 +0000 UTC";;\n'
        '    id4) echo "2020-01-01T00:00:00.123456789+00:00";;\n'
        '    id5) echo "not a time";;\n'
        '    id6) echo "2020-01-01T00:00:00";;\n'
        "    id7) exit 1;;\n"
        '    id8) echo "";;\n'
        "  esac\n"
        "fi\n"
        'if [ "$1" = rmi ] && [ "$2" = id4 ]; then exit 1; fi\n'
        "exit 0\n"
    )
    script.chmod(0o755)
    host = Host.local(str(tmp_path)).model_copy(
        update={"env": {"PATH": f"{folder}:{os.environ['PATH']}"}}
    )
    now = datetime(2026, 1, 15, tzinfo=UTC)
    removed = await cleanup_old_images(
        LocalShell(host),
        engine="docker",
        owner_id="o",
        now=now,
        last_used={"id2": now - timedelta(days=1)},
    )
    assert removed == ["id1", "id3"]
    calls = log.read_text().splitlines()
    assert "image inspect --format {{.Created}} id1" in calls
    assert not any(one.endswith(" id2") and "inspect" in one for one in calls)
    assert "rmi id4" in calls

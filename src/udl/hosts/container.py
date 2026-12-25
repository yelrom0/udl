"""ContainerShell (62.5): a HostShell that runs a command in a container on its host.

The container is started through the host's own shell (local or SSH), so the same seam works on
both: the engine argv is built here, and the host's shell only starts the engine.
"""

# System Imports
import contextlib
import os
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

# Local Imports
from udl.errors import Cancelled, NotAllowed, OverCap, PluginFailed, ToolUnavailable
from udl.hosts.shell import Host, HostShell, Interaction, ResourceLimits, size_words
from udl.process import CancelToken, ProcessResult

# The environment names udl itself gives a container; a guard may not set them.
RESERVED_ENV = frozenset({"CI", "HOME", "PATH"})


@dataclass(frozen=True)
class Engine:
    """A container engine on a host."""

    name: Literal["podman", "docker"]
    binary: str
    rootless: bool
    socket: str | None = None


async def choose_engine(
    shell: HostShell, chosen: Literal["auto", "podman", "docker"] = "auto"
) -> Engine:
    """The container engine to use on `shell`'s host: rootless Podman, else Docker, unless the
    host names one. A chosen engine that is not there fails saying which one."""
    if chosen in ("auto", "podman"):
        try:
            found = await shell.run(
                ["podman", "info", "--format", "{{.Host.Security.Rootless}}"],
                check=False,
            )
            podman_ok = found.returncode == 0 and found.stdout.strip() == "true"
        except ToolUnavailable:
            podman_ok = False
        if podman_ok:
            return Engine(name="podman", binary="podman", rootless=True)
        if chosen == "podman":
            raise NotAllowed(
                "The container engine 'podman' is not installed or not rootless on "
                f"{shell.host.name}",
                hint="Install rootless podman there, or choose docker for this host.",
            )
    if chosen in ("auto", "docker"):
        try:
            found = await shell.run(
                ["docker", "version", "--format", "{{.ServerVersion}}"],
                check=False,
            )
            docker_ok = found.returncode == 0
        except ToolUnavailable:
            docker_ok = False
        if docker_ok:
            return Engine(
                name="docker", binary="docker", rootless=False, socket="/var/run/docker.sock"
            )
        if chosen == "docker":
            raise NotAllowed(
                f"The container engine 'docker' is not there on {shell.host.name}",
                hint="Install docker there, or choose podman for this host.",
            )
    raise NotAllowed(
        f"No container engine on {shell.host.name}: neither rootless podman nor docker is there",
        hint="Install rootless podman or docker, or choose the engine on the host.",
    )


@dataclass(frozen=True)
class Mount:
    """One folder or volume mounted into a container."""

    source: str
    target: str
    read_only: bool = False


def container_argv(
    engine: str,
    *,
    name: str,
    image: str,
    argv: Sequence[str],
    cwd: str | None,
    copy: str,
    mounts: Sequence[Mount],
    env: Mapping[str, str],
    network: Literal["open", "none"],
    memory: int | None,
    pids_limit: int,
    user: str | None,
    labels: Sequence[str],
    workdir: str,
    interactive: bool = False,
    source_cwd: str | None = None,
) -> list[str]:
    """The engine command line that starts `argv` in a container for one guard run."""
    result = [
        engine,
        "run",
        "--rm",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--read-only",
        "--tmpfs",
        "/tmp",  # noqa: S108 - (a tmpfs inside the container)
        "--name",
        name,
        "--pids-limit",
        str(pids_limit),
        "--network",
        network,
    ]
    if interactive:
        result.append("-i")
    if Path(engine).name == "podman":
        result.append("--userns=keep-id")
    elif user is not None:
        result += ["--user", user]
    if memory is not None:
        result += ["--memory", str(memory)]
    for label in labels:
        result += ["--label", label]
    result += ["-v", f"{copy}:{workdir}"]
    for mount in mounts:
        spec = f"{mount.source}:{mount.target}"
        if mount.read_only:
            spec += ":ro"
        result += ["-v", spec]
    inside = workdir
    if cwd is not None:
        base = Path(source_cwd) if source_cwd is not None else Path(copy)
        try:
            relative = Path(cwd).resolve().relative_to(base.resolve())
        except ValueError:
            raise ValueError(f"{cwd!r} is not inside the job's copy {copy!r}") from None
        inside = workdir if relative == Path() else f"{workdir}/{relative.as_posix()}"
    result += ["--workdir", inside]
    for key, value in env.items():
        result += ["-e", f"{key}={value}"]
    result += [image, *argv]
    return result


class ContainerShell:
    """A HostShell that runs each command in a fresh container on the host's own shell."""

    def __init__(
        self,
        base: HostShell,
        *,
        engine: str,
        engine_name: str,
        image: str,
        job_id: str,
        copy: str,
        mounts: Sequence[Mount] = (),
        env: Mapping[str, str] | None = None,
        network: Literal["open", "none"] = "open",
        memory: int | None = None,
        pids_limit: int = 512,
        user: str | None = None,
        labels: Sequence[str] = (),
        workdir: str = "/work",
        source_cwd: str | None = None,
    ) -> None:
        self.base = base
        self.host: Host = base.host
        self.engine = engine
        self.engine_name = engine_name
        self.image = image
        self.job_id = job_id
        self.copy = copy
        self.mounts = list(mounts)
        self.own_env = dict(env or {})
        self.network: Literal["open", "none"] = network
        self.memory = memory
        self.pids_limit = pids_limit
        self.user = user
        self.labels = [*labels, f"udl-guard={job_id}"]
        self.workdir = workdir
        self.source_cwd = source_cwd
        self._image_ready = False

    async def _ensure_image(self) -> None:
        """Pull the image first when it is not there yet: a slow pull is not the guard's time."""
        if self._image_ready:
            return
        present = await self.base.run([self.engine, "image", "inspect", self.image], check=False)
        if present.returncode != 0:
            pulled = await self.base.run(
                [self.engine, "pull", self.image],
                check=False,
                within=timedelta(minutes=60),
            )
            if pulled.returncode != 0:
                lines = (pulled.stderr or pulled.stdout).strip().splitlines()
                detail = f": {lines[-1]}" if lines else ""
                raise NotAllowed(
                    f"The container image {self.image!r} is not there and could not be pulled"
                    f"{detail}",
                    hint=f"Pull {self.image} on {self.host.name}, or change the guard's image.",
                )
        self._image_ready = True

    async def _remove(self, name: str) -> None:
        """End a container by name and wait for it to be gone."""
        await self.base.run([self.engine, "rm", "-f", name], check=False)

    def _argv(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        stdin: bytes | None,
        name: str,
    ) -> list[str]:
        merged = {"CI": "1", **self.own_env, **(env or {})}
        for key in merged:
            if key in RESERVED_ENV and key != "CI":
                raise ValueError(f"environment name {key!r} is set by udl itself")
        return container_argv(
            self.engine,
            name=name,
            image=self.image,
            argv=argv,
            cwd=cwd,
            copy=self.copy,
            mounts=self.mounts,
            env=merged,
            network=self.network,
            memory=self.memory,
            pids_limit=self.pids_limit,
            user=self.user,
            labels=self.labels,
            workdir=self.workdir,
            interactive=stdin is not None,
            source_cwd=self.source_cwd,
        )

    async def run(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        cancel: CancelToken | None = None,
        check: bool = True,
        tail: bool = False,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> ProcessResult:
        await self._ensure_image()
        name = f"udl-guard-{self.job_id}-{uuid4().hex[:8]}"
        line = self._argv(argv, cwd=cwd, env=env, stdin=stdin, name=name)
        try:
            result = await self.base.run(
                line,
                stdin=stdin,
                within=within,
                cancel=cancel,
                check=False,
                tail=tail,
            )
        except Cancelled, TimeoutError:
            await self._remove(name)
            raise
        if result.returncode == 127 and self.engine in (result.stderr or result.stdout):
            raise ToolUnavailable(f"{self.engine_name} is not installed on {self.host.name}")
        if self.memory is not None and result.returncode == 137 and check:
            raise OverCap(f"The program passed its memory cap of {size_words(self.memory)}")
        if check and result.returncode != 0:
            lines = [one for one in (result.stderr or result.stdout).strip().splitlines() if one]
            detail = f": {lines[-1]}" if lines else ""
            raise PluginFailed(
                f"{argv[0]} failed with exit code {result.returncode}{detail}",
                hint="\n".join(lines[-5:]) or None,
            )
        return ProcessResult(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            truncated=result.truncated,
            limits="enforced" if self.memory is not None else result.limits,
        )

    def stream(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> AsyncGenerator[bytes]:
        return self._stream(argv, cwd=cwd, env=env, stdin=stdin, within=within)

    async def _stream(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        stdin: bytes | None,
        within: timedelta | None,
    ) -> AsyncGenerator[bytes]:
        await self._ensure_image()
        name = f"udl-guard-{self.job_id}-{uuid4().hex[:8]}"
        line = self._argv(argv, cwd=cwd, env=env, stdin=stdin, name=name)
        try:
            async for chunk in self.base.stream(line, stdin=stdin, within=within):
                yield chunk
        except Cancelled, TimeoutError:
            await self._remove(name)
            raise

    async def interact(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        within: timedelta | None = None,
    ) -> Interaction:
        await self._ensure_image()
        name = f"udl-guard-{self.job_id}-{uuid4().hex[:8]}"
        line = self._argv(argv, cwd=cwd, env=env, stdin=b"", name=name)
        return await self.base.interact(line, within=within)

    def forward(self, port: int):
        """Forward a loopback port of the host (the container is per command)."""
        return self.base.forward(port)


def _git_env() -> dict[str, str]:
    """Git without any user or system configuration, so no filter or credential can run."""
    return {
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
    }


def _sh_quote(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


async def make_copy(base: HostShell, *, source: str, sha: str, dest: str) -> None:
    """A clean copy of `sha` from `source` at `dest`: its own `.git`, no remote, no alternates,
    and nothing of the repo's runs (hooks off, no filter or smudge program)."""
    env = _git_env()
    safe = ["-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=always"]
    await base.run(["git", *safe, "init", "-q", dest], env=env)
    await base.run(
        [
            "git",
            *safe,
            "-C",
            dest,
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            "--quiet",
            source,
            sha,
        ],
        env=env,
    )
    await base.run(["git", *safe, "-C", dest, "checkout", "--detach", "--quiet", sha], env=env)
    await base.run(["git", "-C", dest, "config", "--local", "core.hooksPath", "/dev/null"], env=env)
    await base.run(
        ["sh", "-c", f"rm -f {_sh_quote(dest)}/.git/FETCH_HEAD"],
        env=env,
        check=False,
    )


def remove_copy(path: str) -> None:
    """Throw a copy away without following any symlink, even when a guard made it unreadable."""
    root = Path(path)
    if not os.path.lexists(root):
        return
    if root.is_symlink():
        with contextlib.suppress(OSError):
            root.unlink()
        return
    _remove_tree(root)


def _remove_tree(folder: Path) -> None:
    try:
        entries = list(os.scandir(folder))
    except PermissionError:
        with contextlib.suppress(OSError):
            folder.chmod(0o700)
        entries = list(os.scandir(folder))
    for entry in entries:
        if entry.is_symlink():
            with contextlib.suppress(OSError):
                Path(entry.path).unlink()
        elif entry.is_dir(follow_symlinks=False):
            _remove_tree(Path(entry.path))
        else:
            try:
                Path(entry.path).unlink()
            except PermissionError:
                with contextlib.suppress(OSError):
                    Path(entry.path).chmod(0o600)
                with contextlib.suppress(OSError):
                    Path(entry.path).unlink()
    with contextlib.suppress(OSError):
        folder.rmdir()


async def host_user(base: HostShell) -> str | None:
    """This host user's uid and gid as `uid:gid`, for Docker's `--user`."""
    found = await base.run(["sh", "-c", "id -u; id -g"], check=False)
    lines = [one.strip() for one in found.stdout.splitlines() if one.strip()]
    if len(lines) >= 2 and lines[0].isdigit() and lines[1].isdigit():
        return f"{lines[0]}:{lines[1]}"
    return None


async def cleanup_ended_containers(
    base: HostShell, *, engine: str, active_jobs: set[str]
) -> list[str]:
    """Remove containers labelled `udl-guard=<job>` whose job is not active any more."""
    listed = await base.run(
        [
            engine,
            "ps",
            "-aq",
            "--filter",
            "label=udl-guard",
            "--format",
            '{{.ID}}|{{.Label "udl-guard"}}',
        ],
        check=False,
    )
    removed: list[str] = []
    for line in listed.stdout.splitlines():
        container_id, _, job = line.strip().partition("|")
        if not container_id or job in active_jobs:
            continue
        await base.run([engine, "rm", "-f", container_id], check=False)
        removed.append(container_id)
    return removed

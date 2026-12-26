"""ContainerShell (62.5): a HostShell that runs a command in a container on its host.

The container is started through the host's own shell (local or SSH), so the same seam works on
both: the engine argv is built here, and the host's shell only starts the engine.
"""

from __future__ import annotations

# System Imports
import asyncio
import contextlib
import hashlib
import logging
import os
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

# Local Imports
from udl.errors import NotAllowed, OverCap, PluginFailed, ToolUnavailable
from udl.hosts.shell import Host, HostShell, Interaction, ResourceLimits, size_words
from udl.process import CancelToken, ProcessResult

log = logging.getLogger(__name__)

# The environment names udl itself gives a container; a guard may not set them.
RESERVED_ENV = frozenset({"CI", "HOME", "PATH"})
IMAGE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/:@-]*")
"""What an image reference may look like: a name with registry, port, path, tag or digest."""
ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def check_image(image: str) -> None:
    """Refuse an image that is an option or otherwise not an image reference."""
    if IMAGE_RE.fullmatch(image) is None or image.startswith("-"):
        raise ValueError(f"{image!r} is not a container image reference")


def env_lines(env: Mapping[str, str]) -> str:
    """The environment as NAME=value lines for the engine's create stdin; a bad name or a
    value with a line break is refused, naming only the variable."""
    lines: list[str] = []
    for name, value in env.items():
        if ENV_NAME_RE.fullmatch(name) is None:
            raise ValueError(f"environment name {name!r} is not a valid variable name")
        if any(bad in value for bad in ("\n", "\r")):
            raise ValueError(f"the value of environment name {name!r} holds a line break")
        lines.append(f"{name}={value}")
    return "\n".join(lines) + ("\n" if lines else "")


def _mount_spec(mount: Mount) -> str:
    for value in (mount.source, mount.target):
        if any(bad in value for bad in (",", "\n", "\r")):
            raise ValueError(f"a mount path may not hold a comma or a line break: {value!r}")
    spec = f"type={mount.kind},src={mount.source},dst={mount.target}"
    if mount.read_only:
        spec += ",readonly"
    return spec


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
                ["docker", "version", "--format", "{{.Server.Version}}"],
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
    kind: Literal["bind", "volume"] = "bind"


def container_argv(
    engine: str,
    *,
    name: str,
    image: str,
    argv: Sequence[str],
    cwd: str | None,
    copy: str | None,
    mounts: Sequence[Mount],
    env: Mapping[str, str],
    network: str,
    memory: int | None,
    pids_limit: int,
    user: str | None,
    labels: Sequence[str],
    workdir: str,
    interactive: bool = False,
    source_cwd: str | None = None,
    read_only: bool = True,
    cap_add: Sequence[str] = (),
    network_alias: str | None = None,
    tmpfs: Sequence[str] = (),
) -> list[str]:
    """The engine command line that makes a container for one guard run."""
    check_image(image)
    result = [
        engine,
        "create",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--ulimit",
        "nofile=64000:64000",
    ]
    if read_only:
        result += [
            "--read-only",
            "--tmpfs",
            "/tmp:rw,exec",  # noqa: S108 - (a tmpfs inside the container)
        ]
    for one in tmpfs:
        result += ["--tmpfs", one]
    for capability in cap_add:
        result.append(f"--cap-add={capability}")
    result += ["--name", name, "--pids-limit", str(pids_limit)]
    if network == "none":
        result += ["--network", "none"]
    elif network != "open":
        result += ["--network", network]
        if network_alias is not None:
            result += ["--network-alias", network_alias]
    if interactive:
        result.append("-i")
    if Path(engine).name == "podman":
        result.append("--userns=keep-id")
    elif user is not None:
        result += ["--user", user]
    if memory is not None:
        result += ["--memory", str(memory), "--memory-swap", str(memory)]
    for label in labels:
        result += ["--label", label]
    if copy is not None:
        result += ["--mount", _mount_spec(Mount(copy, workdir))]
    for mount in mounts:
        result += ["--mount", _mount_spec(mount)]
    inside = workdir
    if cwd is not None:
        base = Path(source_cwd) if source_cwd is not None else Path(copy or workdir)
        try:
            relative = Path(cwd).resolve().relative_to(base.resolve())
        except ValueError:
            raise ValueError(f"{cwd!r} is not inside the job's copy {copy!r}") from None
        inside = workdir if relative == Path() else f"{workdir}/{relative.as_posix()}"
    result += ["--workdir", inside]
    env_lines(env)
    if env:
        result += ["--env-file", "/dev/stdin"]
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
        network: str = "open",
        memory: int | None = None,
        pids_limit: int = 4096,
        user: str | None = None,
        labels: Sequence[str] = (),
        workdir: str = "/work",
        source_cwd: str | None = None,
        owner_id: str | None = None,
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
        self.network = network
        self.memory = memory
        self.pids_limit = pids_limit
        self.user = user
        self.owner_id = owner_id or udl_id()
        self.labels = [*labels, f"udl-guard={job_id}", f"udl-owner={self.owner_id}"]
        self.workdir = workdir
        self.source_cwd = source_cwd
        self._image_ready = False

    async def _ensure_image(
        self,
        *,
        cancel: CancelToken | None = None,
        within: timedelta | None = None,
    ) -> None:
        """Pull the image first when it is not there yet: a slow pull is not the guard's time."""
        if self._image_ready:
            return
        present = await self.base.run(
            [self.engine, "image", "inspect", self.image], check=False, cancel=cancel
        )
        if present.returncode != 0:
            pulled = await self.base.run(
                [self.engine, "pull", self.image],
                check=False,
                cancel=cancel,
                within=within or timedelta(minutes=60),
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

    async def remove(self, name: str) -> None:
        """End a container by name and wait for it to be gone."""
        await self.base.run([self.engine, "rm", "-f", "-v", name], check=False)

    def _merged_env(
        self,
        env: Mapping[str, str] | None,
        secret_env: Mapping[str, str] | None,
    ) -> dict[str, str]:
        defaults = {
            "CI": "1",
            "USER": "udl",
            "LOGNAME": "udl",
            "HOME": "/tmp",  # noqa: S108 - (a tmpfs inside the container)
            "XDG_CACHE_HOME": "/cache",
            "UV_CACHE_DIR": "/cache/uv",
            "PIP_CACHE_DIR": "/cache/pip",
            "npm_config_store_dir": "/cache/pnpm",
            "UV_LINK_MODE": "copy",
        }
        merged = {**defaults, **self.own_env, **(env or {}), **(secret_env or {})}
        merged["USER"] = "udl"
        merged["LOGNAME"] = "udl"
        for key in merged:
            if key in RESERVED_ENV and key not in ("CI", "HOME"):
                raise ValueError(f"environment name {key!r} is set by udl itself")
        return merged

    def _argv(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str],
        stdin: bytes | None,
        name: str,
    ) -> list[str]:
        return container_argv(
            self.engine,
            name=name,
            image=self.image,
            argv=argv,
            cwd=cwd,
            copy=self.copy,
            mounts=self.mounts,
            env=env,
            network=self.network,
            memory=self.memory,
            pids_limit=self.pids_limit,
            user=self.user,
            labels=self.labels,
            workdir=self.workdir,
            interactive=stdin is not None,
            source_cwd=self.source_cwd,
        )

    async def _create(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        secret_env: Mapping[str, str] | None,
        stdin: bytes | None,
        name: str,
    ) -> list[str]:
        """Make the container and wait for the engine to have made it; answer its client env."""
        merged = self._merged_env(env, secret_env)
        env_text = env_lines(merged).encode()
        line = self._argv(argv, cwd=cwd, env=merged, stdin=stdin, name=name)
        made = await self.base.run(
            line,
            stdin=env_text,
            check=False,
            within=timedelta(minutes=2),
        )
        if made.returncode != 0:
            if made.returncode == 127 and self.engine in (made.stderr or made.stdout):
                raise ToolUnavailable(f"{self.engine_name} is not installed on {self.host.name}")
            lines = [one for one in (made.stderr or made.stdout).strip().splitlines() if one]
            detail = f": {lines[-1]}" if lines else ""
            raise NotAllowed(f"the container could not be made{detail}")
        return line

    async def _inspect(self, name: str) -> tuple[int, bool]:
        """The container's exit code and whether the kernel ended it at its memory cap."""
        done = await self.base.run(
            [self.engine, "inspect", "--format", "{{.State.ExitCode}} {{.State.OOMKilled}}", name],
            check=False,
        )
        parts = done.stdout.strip().split()
        if len(parts) >= 2 and parts[0].lstrip("-").isdigit():
            return int(parts[0]), parts[1].lower() == "true"
        return 1, False

    async def _create_ready(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        secret_env: Mapping[str, str] | None,
        stdin: bytes | None,
        name: str,
    ) -> None:
        """Make the container; if we are ended in the middle, let create finish, then remove it."""
        task = asyncio.ensure_future(
            self._create(argv, cwd=cwd, env=env, secret_env=secret_env, stdin=stdin, name=name)
        )
        try:
            await asyncio.shield(task)
        except BaseException:
            with contextlib.suppress(Exception):
                await task
            await asyncio.shield(self.remove(name))
            raise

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
        await self._ensure_image(cancel=cancel)
        name = f"udl-guard-{self.job_id}-{uuid4().hex[:8]}"
        await self._create_ready(
            argv,
            cwd=cwd,
            env=env,
            secret_env=secret_env,
            stdin=stdin,
            name=name,
        )
        try:
            started = await self.base.run(
                [
                    self.engine,
                    "start",
                    "--attach",
                    *(["--interactive"] if stdin is not None else []),
                    name,
                ],
                stdin=stdin,
                within=within,
                cancel=cancel,
                check=False,
                tail=tail,
            )
            code, oom = await self._inspect(name)
        finally:
            await asyncio.shield(self.remove(name))
        if started.returncode == 127 and self.engine in (started.stderr or started.stdout):
            raise ToolUnavailable(f"{self.engine_name} is not installed on {self.host.name}")
        capped = self.memory is not None and (oom or code == 137)
        if capped:
            oom = True
            code = 137
        if capped and check:
            raise OverCap(f"The program passed its memory cap of {size_words(self.memory or 0)}")
        started_text = (started.stderr or "") + (started.stdout or "")
        if (
            check
            and code == 127
            and ("executable file not found" in started_text or "not found" in started_text)
        ):
            raise ToolUnavailable(f"{argv[0]} is not installed in the container")
        if check and code != 0:
            lines = [one for one in (started.stderr or started.stdout).strip().splitlines() if one]
            detail = f": {lines[-1]}" if lines else ""
            raise PluginFailed(
                f"{argv[0]} failed with exit code {code}{detail}",
                hint="\n".join(lines[-5:]) or None,
            )
        return ProcessResult(
            returncode=code,
            stdout=started.stdout,
            stderr=started.stderr,
            truncated=started.truncated,
            limits="enforced" if self.memory is not None else "unenforced",
            oom=oom,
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
        return self._stream(
            argv, cwd=cwd, env=env, secret_env=secret_env, stdin=stdin, within=within
        )

    async def _stream(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        secret_env: Mapping[str, str] | None,
        stdin: bytes | None,
        within: timedelta | None,
    ) -> AsyncGenerator[bytes]:
        await self._ensure_image(within=within)
        name = f"udl-guard-{self.job_id}-{uuid4().hex[:8]}"
        await self._create_ready(
            argv, cwd=cwd, env=env, secret_env=secret_env, stdin=stdin, name=name
        )
        try:
            start = [self.engine, "start", "--attach"]
            if stdin is not None:
                start.append("--interactive")
            start.append(name)
            async for chunk in self.base.stream(start, stdin=stdin, within=within):
                yield chunk
        finally:
            await asyncio.shield(self.remove(name))

    async def interact(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        within: timedelta | None = None,
    ) -> Interaction:
        await self._ensure_image(within=within)
        name = f"udl-guard-{self.job_id}-{uuid4().hex[:8]}"
        await self._create_ready(
            argv, cwd=cwd, env=env, secret_env=secret_env, stdin=b"", name=name
        )
        try:
            inner = await self.base.interact(
                [self.engine, "start", "--attach", "--interactive", name], within=within
            )
        except BaseException:
            await asyncio.shield(self.remove(name))
            raise
        return _ContainerInteraction(inner, self, name)

    def forward(self, port: int):
        """Forward a loopback port of the host (the container is per command)."""
        return self.base.forward(port)


class _ContainerInteraction:
    """An interaction inside a container; the container goes when it ends or is closed."""

    def __init__(self, inner: Interaction, shell: ContainerShell, name: str) -> None:
        self.inner = inner
        self.shell = shell
        self.name = name
        self._removed = False

    async def remove(self) -> None:
        if not self._removed:
            self._removed = True
            await asyncio.shield(self.shell.remove(self.name))

    @property
    def running(self) -> bool:
        return self.inner.running

    async def read(self) -> str:
        text = await self.inner.read()
        if not self.inner.running:
            await self.remove()
        return text

    async def write(self, text: str) -> None:
        await self.inner.write(text)

    async def close(self) -> None:
        try:
            await self.inner.close()
        finally:
            await self.remove()

    async def wait(self) -> int:
        try:
            return await self.inner.wait()
        finally:
            await self.remove()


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


async def remove_copy(base: HostShell, path: str) -> None:
    """Throw a copy away on its host without following any symlink, even when a guard made it
    unreadable. The removal goes through the host's own shell, local or SSH."""
    script = (
        'p=$1; [ -L "$p" ] && { rm -f -- "$p"; exit 0; }; [ -e "$p" ] || exit 0; '
        'find "$p" -type d -exec chmod u+rwx {} + 2>/dev/null; rm -rf -- "$p"'
    )
    await base.run(["sh", "-c", script, "sh", path], check=False)


def remove_local_tree(path: str) -> None:
    """The same removal on this machine's own disk (for udl's temporary job folders)."""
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


def udl_id() -> str:
    """This udl's own id, made once and kept in its data folder (0600), for labels."""
    from udl.config import data_dir

    folder = data_dir()
    path = folder / "udl-id"
    try:
        found = path.read_text().strip()
        if found:
            return found
    except FileNotFoundError:
        pass
    folder.mkdir(parents=True, exist_ok=True)
    made = uuid4().hex
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return path.read_text().strip() or made
    with os.fdopen(fd, "w") as handle:
        handle.write(made)
    return made


async def host_user(base: HostShell) -> str | None:
    """This host user's uid and gid as `uid:gid`, for Docker's `--user`."""
    found = await base.run(["sh", "-c", "id -u; id -g"], check=False)
    lines = [one.strip() for one in found.stdout.splitlines() if one.strip()]
    if len(lines) >= 2 and lines[0].isdigit() and lines[1].isdigit():
        return f"{lines[0]}:{lines[1]}"
    return None


async def docker_user(base: HostShell, *, engine: str) -> str | None:
    """The `--user` Docker gets: rootless Docker uses 0:0 (the person themselves there),
    otherwise this host user's uid:gid. None: it could not be told, and root is not a guess."""
    try:
        info = await base.run([engine, "info", "--format", "{{.SecurityOptions}}"], check=False)
    except ToolUnavailable:
        return None
    if info.returncode == 0 and "rootless" in info.stdout.lower():
        return "0:0"
    try:
        return await host_user(base)
    except ToolUnavailable:
        return None


CACHE_TARGET = "/cache"


def cache_volume(kind: str, project: str, name: str) -> str:
    """The deterministic name of a repo's or a task's cache volume."""
    digest = hashlib.sha256(f"{project}/{name}".encode()).hexdigest()[:16]
    return f"udl-cache-{udl_id()}-{kind}-{digest}"


async def _ensure_volume(
    base: HostShell, *, engine: str, volume: str, labels: Sequence[str] = ()
) -> bool:
    """Make `volume` when it isn't there; answer whether it was made now."""
    seen = await base.run([engine, "volume", "inspect", volume], check=False)
    if seen.returncode == 0:
        return False
    args = [engine, "volume", "create"]
    for label in labels:
        args += ["--label", label]
    args.append(volume)
    made = await base.run(args, check=False)
    if made.returncode != 0:
        lines = (made.stderr or made.stdout).strip().splitlines()
        raise NotAllowed(f"could not make the cache volume {volume}: {lines[-1] if lines else ''}")
    return True


async def _run_container(
    base: HostShell, *, engine: str, create_argv: list[str], stdin: bytes = b""
) -> tuple[int, str, str]:
    """Create, start and remove one container; answer its exit code and output."""
    name = create_argv[create_argv.index("--name") + 1]
    try:
        made = await base.run(create_argv, stdin=stdin, check=False)
        if made.returncode != 0:
            lines = (made.stderr or made.stdout).strip().splitlines()
            return made.returncode, made.stdout, "\n".join(lines)
        started = await base.run([engine, "start", "--attach", name], check=False)
        inspected = await base.run(
            [engine, "inspect", "--format", "{{.State.ExitCode}}", name], check=False
        )
        code = (
            int(inspected.stdout.strip()) if inspected.stdout.strip().lstrip("-").isdigit() else 1
        )
        return code, started.stdout, started.stderr
    finally:
        await asyncio.shield(base.run([engine, "rm", "-f", "-v", name], check=False))


async def prepare_volume(
    base: HostShell,
    *,
    engine: str,
    image: str,
    volume: str,
    owner: str,
    labels: Sequence[str] = (),
) -> bool:
    """Make the volume's /cache belong to the guard's user, once, in a hardened container."""
    uid, _, gid = owner.partition(":")
    name = f"udl-cache-prep-{uuid4().hex[:8]}"
    all_labels = [*labels, f"udl-owner={udl_id()}"]
    argv = container_argv(
        engine,
        name=name,
        image=image,
        argv=[
            "sh",
            "-c",
            f'if [ "$(stat -c %u:%g {CACHE_TARGET} 2>/dev/null)" != "{uid}:{gid or uid}" ]; '
            f"then chown -R {uid}:{gid or uid} {CACHE_TARGET}; fi",
        ],
        cwd=None,
        copy=None,
        mounts=[Mount(volume, CACHE_TARGET, kind="volume")],
        env={},
        network="none",
        memory=None,
        pids_limit=512,
        user="0:0",
        labels=all_labels,
        workdir="/",
    )
    argv.insert(2, "--cap-add=CHOWN")
    code, _out, err = await _run_container(base, engine=engine, create_argv=argv)
    if code != 0:
        log.warning("could not prepare the cache volume %s: %s", volume, err)
        return False
    return True


_CACHE_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
_CACHE_READY: set[tuple[str, str]] = set()


def _cache_lock(host: str, volume: str) -> asyncio.Lock:
    key = (host, volume)
    lock = _CACHE_LOCKS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _CACHE_LOCKS[key] = lock
    return lock


class CacheMounts(list[Mount]):
    """The mounts a job gets, with a one-line note when its cache could not be made ready."""

    note: str | None = None


async def cache_mounts(
    base: HostShell,
    *,
    engine: str,
    image: str,
    project: str,
    repo_name: str,
    task: str,
    branch: str,
    base_branch: str,
    owner: str | None = None,
    labels: Sequence[str] = (),
    job_id: str | None = None,
) -> CacheMounts:
    """The job's cache volume: the repo's own for a run of the base branch; a task's own copy
    for any other branch, filled once from the repo's own and never written back."""
    host = base.host.name
    owner_id = udl_id()
    repo_volume = cache_volume("repo", project, repo_name)
    task_volume = cache_volume("task", project, task)
    task_label = f"udl-task={project}/{task}"
    repo_label = f"udl-task=repo:{project}/{repo_name}"
    all_labels = [*labels, f"udl-owner={owner_id}"]
    result = CacheMounts()

    async def ready(volume: str, volume_labels: Sequence[str], task_text: str) -> bool:
        key = (host, volume)
        async with _cache_lock(host, volume):
            if key in _CACHE_READY:
                return True
            made = await _ensure_volume(
                base, engine=engine, volume=volume, labels=[*all_labels, task_text]
            )
            if made or owner is not None:
                if owner is not None and Path(engine).name != "podman":
                    ok = await prepare_volume(
                        base,
                        engine=engine,
                        image=image,
                        volume=volume,
                        owner=owner,
                        labels=[
                            *labels,
                            task_text,
                            f"udl-guard={job_id or uuid4().hex}",
                        ],
                    )
                    if not ok:
                        return False
                _CACHE_READY.add(key)
            return True

    try:
        if not await ready(repo_volume, all_labels, repo_label):
            result.note = f"cache not ready for {repo_volume}; the guard runs without it"
            return result
        if branch == base_branch:
            result.append(Mount(repo_volume, CACHE_TARGET, kind="volume"))
            return result
        if not await ready(task_volume, all_labels, task_label):
            result.note = f"cache not ready for {task_volume}; the guard runs without it"
            return result
        async with _cache_lock(host, task_volume):
            fill_labels = [
                *labels,
                f"udl-owner={owner_id}",
                task_label,
                f"udl-guard={job_id or uuid4().hex}",
            ]
            argv = container_argv(
                engine,
                name=f"udl-cache-fill-{uuid4().hex[:8]}",
                image=image,
                argv=[
                    "sh",
                    "-c",
                    f"if [ ! -e {CACHE_TARGET}/.udl-filled ]; then "
                    f"cp -a /from/. {CACHE_TARGET}/ && touch {CACHE_TARGET}/.udl-filled; fi",
                ],
                cwd=None,
                copy=None,
                mounts=[
                    Mount(repo_volume, "/from", read_only=True, kind="volume"),
                    Mount(task_volume, CACHE_TARGET, kind="volume"),
                ],
                env={},
                network="none",
                memory=None,
                pids_limit=512,
                user=owner if Path(engine).name != "podman" else None,
                labels=fill_labels,
                workdir="/",
            )
            code, _out, err = await _run_container(base, engine=engine, create_argv=argv)
            if code != 0:
                log.warning(
                    "could not fill the cache volume %s from %s: %s", task_volume, repo_volume, err
                )
                result.note = f"cache not ready for {task_volume}; the guard runs without it"
                return result
        result.append(Mount(task_volume, CACHE_TARGET, kind="volume"))
        return result
    except Exception as error:  # noqa: BLE001 - (a cache failure must not fail the guard)
        log.warning("could not prepare the cache: %s", error)
        result.note = "cache not ready; the guard runs without it"
        return result


def remember_container_host(host_name: str) -> None:
    """Remember a host where a container guard has run, so start-up looks only there."""
    from udl.config import data_dir

    folder = data_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "orch-container-hosts"
    found = container_hosts()
    if host_name in found:
        return
    found.add(host_name)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    tmp.write_text("\n".join(sorted(found)) + "\n")
    tmp.replace(path)


def container_hosts() -> set[str]:
    """The hosts where a container guard has run."""
    from udl.config import data_dir

    try:
        text = (data_dir() / "orch-container-hosts").read_text()
    except FileNotFoundError:
        return set()
    return {one.strip() for one in text.splitlines() if one.strip()}


async def cleanup_ended_task_volumes(
    base: HostShell,
    *,
    engine: str,
    owner_id: str,
    finished: set[str],
) -> list[str]:
    """Remove this udl's task cache volumes whose task is finished (or gone)."""
    listed = await base.run(
        [
            engine,
            "volume",
            "ls",
            "--filter",
            f"label=udl-owner={owner_id}",
            "--format",
            '{{.Name}}|{{.Label "udl-task"}}',
        ],
        check=False,
    )
    removed: list[str] = []
    for line in listed.stdout.splitlines():
        name, _, task = line.strip().partition("|")
        if not name or not task or task not in finished:
            continue
        await base.run([engine, "volume", "rm", "-f", name], check=False)
        _CACHE_READY.discard((base.host.name, name))
        removed.append(name)
    return removed


async def cleanup_ended_containers(
    base: HostShell,
    *,
    engine: str,
    active_jobs: set[str],
    owner_id: str | None = None,
) -> list[str]:
    """Remove this udl's containers whose job is not active any more, never another udl's."""
    owner = owner_id or udl_id()
    listed = await base.run(
        [
            engine,
            "ps",
            "-a",
            "--filter",
            f"label=udl-owner={owner}",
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
        if not container_id or not job or job in active_jobs:
            continue
        await base.run([engine, "rm", "-f", "-v", container_id], check=False)
        removed.append(container_id)
    return removed


async def cleanup_ended_networks(
    base: HostShell,
    *,
    engine: str,
    active_jobs: set[str],
    owner_id: str,
) -> list[str]:
    """Remove this udl's job networks whose job is not active, after their containers."""
    listed = await base.run(
        [
            engine,
            "network",
            "ls",
            "-q",
            "--filter",
            f"label=udl-owner={owner_id}",
            "--filter",
            "label=udl-guard",
        ],
        check=False,
    )
    removed: list[str] = []
    for name in [line.strip() for line in listed.stdout.splitlines() if line.strip()]:
        found = await base.run(
            [engine, "network", "inspect", "--format", '{{index .Labels "udl-guard"}}', name],
            check=False,
        )
        job = found.stdout.strip()
        if not job or job in active_jobs:
            continue
        done = await base.run([engine, "network", "rm", name], check=False)
        if done.returncode == 0:
            removed.append(name)
    return removed

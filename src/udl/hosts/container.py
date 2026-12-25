"""ContainerShell (62.5): a HostShell that runs a command in a container on its host.

The container is started through the host's own shell (local or SSH), so the same seam works on
both: the engine argv is built here, and the host's shell only starts the engine.
"""

# System Imports
from collections.abc import AsyncGenerator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

# Local Imports
from udl.errors import OverCap, PluginFailed, ToolUnavailable
from udl.hosts.shell import Host, HostShell, Interaction, ResourceLimits, size_words
from udl.process import CancelToken, ProcessResult

# The environment names udl itself gives a container; a guard may not set them.
RESERVED_ENV = frozenset({"CI", "HOME", "PATH"})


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
        try:
            relative = Path(cwd).resolve().relative_to(Path(copy).resolve())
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

    def _argv(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None,
        env: Mapping[str, str] | None,
        stdin: bytes | None,
    ) -> list[str]:
        merged = {"CI": "1", **self.own_env, **(env or {})}
        for name in merged:
            if name in RESERVED_ENV and name != "CI":
                raise ValueError(f"environment name {name!r} is set by udl itself")
        return container_argv(
            self.engine,
            name=f"udl-guard-{self.job_id}-{uuid4().hex[:8]}",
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
        line = self._argv(argv, cwd=cwd, env=env, stdin=stdin)
        result = await self.base.run(
            line,
            stdin=stdin,
            within=within,
            cancel=cancel,
            check=False,
            tail=tail,
        )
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
        line = self._argv(argv, cwd=cwd, env=env, stdin=stdin)
        async for chunk in self.base.stream(line, stdin=stdin, within=within):
            yield chunk

    async def interact(
        self,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        within: timedelta | None = None,
    ) -> Interaction:
        line = self._argv(argv, cwd=cwd, env=env, stdin=b"")
        return await self.base.interact(line, within=within)

    def forward(self, port: int):
        """Forward a loopback port of the host (the container is per command)."""
        return self.base.forward(port)

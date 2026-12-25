"""Helper services for a container guard (62.6): each on the job's own network, ready before
the guard starts, and gone with the job. No published port, hardened as far as the image lets."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Protocol

from udl.errors import NotAllowed
from udl.hosts.container import container_argv, env_lines
from udl.hosts.images import ImageShell, resolve_image
from udl.process import CancelToken, ProcessResult

RunShell = ImageShell


class ServiceLike(Protocol):
    @property
    def image(self) -> str: ...
    @property
    def env(self) -> Mapping[str, str]: ...
    @property
    def port(self) -> int: ...
    @property
    def ready(self) -> Sequence[str]: ...
    @property
    def memory(self) -> int: ...
    @property
    def args(self) -> Sequence[str]: ...
    @property
    def in_memory(self) -> Sequence[str]: ...


_BACKGROUND: set[asyncio.Task[None]] = set()

SERVICE_CAPS: dict[str, tuple[str, ...]] = {
    "postgres": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "mysql": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "mariadb": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "mongo": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "redis": (),
}
"""The exact extra capabilities known service images need (never --privileged, never all)."""


def image_name(image: str) -> str:
    """The last part of an image name, without tag or digest (the image's own name)."""
    name = image.split("@", 1)[0]
    last_slash = name.rfind("/")
    last_colon = name.rfind(":")
    if last_colon > last_slash:
        name = name[:last_colon]
    return name.rsplit("/", 1)[-1].lower()


def service_caps(image: str) -> tuple[str, ...]:
    return SERVICE_CAPS.get(image_name(image), ())


def service_user(image: str, default: str | None) -> str | None:
    if image_name(image) in ("postgres", "mysql", "mariadb", "mongo"):
        return "0:0"
    return default


def tmpfs_specs(in_memory: Sequence[str]) -> list[str]:
    """Turn a service's in_memory entries (path or path=size) into --tmpfs specs."""
    specs: list[str] = []
    for entry in in_memory:
        path, _, size = entry.partition("=")
        specs.append(f"{path}:rw,size={size or '2g'}")
    return specs


def service_env_name(name: str) -> str:
    return "".join(char if char.isalnum() else "_" for char in name).upper()


async def _shielded_run(
    base: RunShell,
    argv: Sequence[str],
    *,
    stdin: bytes | None = None,
    cancel: CancelToken | None = None,
    cleanup: Sequence[Sequence[str]] = (),
) -> ProcessResult:
    """Run `argv`; if this call is stopped, let it finish in the background and then remove
    whatever it made, so a stop answers at once and nothing appears after it."""
    future: asyncio.Future[ProcessResult] = asyncio.ensure_future(
        base.run(argv, stdin=stdin, check=False, cancel=cancel)
    )
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:

        async def later() -> None:
            with contextlib.suppress(Exception):
                await future
            for one in cleanup:
                with contextlib.suppress(Exception):
                    await base.run(list(one), check=False)

        task: asyncio.Task[None] = asyncio.create_task(later())
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
        raise


async def start_services(
    base: RunShell,
    *,
    engine: str,
    job_id: str,
    services: Mapping[str, ServiceLike],
    network: str,
    internal: bool,
    user: str | None,
    owner_id: str,
    labels: Sequence[str] = (),
    ready_timeout: float = 120.0,
    cancel: CancelToken | None = None,
    run_key: str = "",
) -> tuple[dict[str, str], list[str], str]:
    """Make the job's network and start its services; answer the guard's env, containers,
    network."""
    suffix = f"-{run_key}" if run_key else ""
    net = f"udl-job-{job_id[:12]}{suffix}"
    net_labels = [*labels, f"udl-owner={owner_id}", f"udl-guard={job_id}"]
    containers: list[str] = []
    env: dict[str, str] = {}
    try:
        created = await base.run(
            [
                engine,
                "network",
                "create",
                *(["--internal"] if internal else []),
                *[arg for label in net_labels for arg in ("--label", label)],
                net,
            ],
            check=False,
            cancel=cancel,
        )
        if created.returncode != 0:
            lines = (created.stderr or created.stdout).strip().splitlines()
            raise NotAllowed(f"could not make the job's network: {lines[-1] if lines else ''}")
        for name, service in services.items():
            image = await resolve_image(base, engine=engine, image=service.image, cancel=cancel)
            container = f"udl-svc-{job_id[:12]}{suffix}-{name}"
            containers.append(container)
            caps = service_caps(image)
            svc_labels = [
                *labels,
                f"udl-owner={owner_id}",
                f"udl-guard={job_id}",
                f"udl-service={name}",
            ]
            argv = container_argv(
                engine,
                name=container,
                image=image,
                argv=list(service.args),
                cwd=None,
                copy=None,
                mounts=[],
                env=service.env,
                network=net,
                memory=service.memory,
                pids_limit=512,
                user=service_user(image, user),
                labels=svc_labels,
                workdir="/",
                read_only=False,
                cap_add=caps,
                network_alias=name,
                tmpfs=tmpfs_specs(service.in_memory),
            )
            made = await _shielded_run(
                base,
                argv,
                stdin=env_lines(service.env).encode(),
                cancel=cancel,
                cleanup=[
                    [engine, "rm", "-f", "-v", container],
                    [engine, "network", "rm", net],
                ],
            )
            if made.returncode != 0:
                lines = (made.stderr or made.stdout).strip().splitlines()
                raise NotAllowed(f"could not make service {name}: {lines[-1] if lines else ''}")
            started = await base.run([engine, "start", container], check=False, cancel=cancel)
            if started.returncode != 0:
                lines = (started.stderr or started.stdout).strip().splitlines()
                raise NotAllowed(f"could not start service {name}: {lines[-1] if lines else ''}")
            await _wait_ready(
                base,
                engine=engine,
                container=container,
                name=name,
                ready=service.ready,
                timeout=ready_timeout,
                cancel=cancel,
            )
            env[f"UDL_SERVICE_{service_env_name(name)}_HOST"] = name
            env[f"UDL_SERVICE_{service_env_name(name)}_PORT"] = str(service.port)
        return env, containers, net
    except BaseException:
        await asyncio.shield(
            stop_services(
                base,
                engine=engine,
                containers=containers,
                network=net,
            )
        )
        raise


async def _wait_ready(
    base: RunShell,
    *,
    engine: str,
    container: str,
    name: str,
    ready: Sequence[str],
    timeout: float,  # noqa: ASYNC109 - (a service's ready limit)
    cancel: CancelToken | None,
) -> None:
    deadline = time.monotonic() + timeout
    while True:
        if cancel is not None and cancel.cancelled:
            raise NotAllowed(f"service {name} was stopped while waiting for it to be ready")
        try:
            done = await base.run(
                [engine, "exec", container, *ready],
                within=timedelta(seconds=10),
                check=False,
                cancel=cancel,
            )
            failed_text = (done.stderr or done.stdout).strip()
            code = done.returncode
        except asyncio.CancelledError:
            raise
        except TimeoutError as err:
            failed_text = str(err)
            code = 1
        if code == 0:
            return
        alive = await base.run(
            [engine, "inspect", "--format", "{{.State.Running}}", container],
            check=False,
            cancel=cancel,
        )
        if alive.returncode == 0 and alive.stdout.strip() == "false":
            logs = await base.run(
                [engine, "logs", "--tail", "20", container], check=False, cancel=cancel
            )
            tail = ((logs.stdout or "") + (logs.stderr or "")).strip()
            detail = f": {tail}" if tail else ""
            raise NotAllowed(f"service {name} ended before it was ready{detail}")
        if time.monotonic() >= deadline:
            lines = failed_text.splitlines()
            detail = f": {lines[-1]}" if lines else ""
            raise NotAllowed(f"service {name} was not ready in {int(timeout)} seconds{detail}")
        await asyncio.sleep(0.2)


async def stop_services(
    base: RunShell,
    *,
    engine: str,
    containers: Sequence[str],
    network: str,
) -> None:
    for container in containers:
        with contextlib.suppress(Exception):
            await base.run([engine, "rm", "-f", "-v", container], check=False)
    if network:
        with contextlib.suppress(Exception):
            await base.run([engine, "network", "rm", network], check=False)

"""Helper services for a container guard (62.6): each on the job's own network, ready before
the guard starts, and gone with the job. No published port, hardened as far as the image lets."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Mapping, Sequence
from datetime import timedelta
from typing import Protocol

from udl.errors import NotAllowed
from udl.hosts.container import container_argv, env_lines
from udl.hosts.shell import ResourceLimits
from udl.process import CancelToken, ProcessResult


class RunShell(Protocol):
    """The part of HostShell the services need: run a program and read its result."""

    def run(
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
    ) -> Awaitable[ProcessResult]: ...


class ServiceLike(Protocol):
    @property
    def image(self) -> str: ...
    @property
    def env(self) -> Mapping[str, str]: ...
    @property
    def port(self) -> int: ...
    @property
    def ready(self) -> Sequence[str] | None: ...
    @property
    def memory(self) -> int | None: ...


SERVICE_CAPS: dict[str, tuple[str, ...]] = {
    "postgres": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "mysql": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "mariadb": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "mongo": ("CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE", "FOWNER"),
    "redis": (),
}
"""The exact extra capabilities known service images need (never --privileged, never all)."""


def service_caps(image: str) -> tuple[str, ...]:
    lowered = image.lower()
    for name, caps in SERVICE_CAPS.items():
        if name in lowered:
            return caps
    return ()


def service_user(image: str, default: str | None) -> str | None:
    lowered = image.lower()
    if any(name in lowered for name in ("postgres", "mysql", "mariadb", "mongo")):
        return "0:0"
    return default


def service_env_name(name: str) -> str:
    return "".join(char if char.isalnum() else "_" for char in name).upper()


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
) -> tuple[dict[str, str], list[str], str]:
    """Make the job's network and start its services; answer the guard's env, containers,
    network."""
    net = f"udl-job-{job_id[:12]}"
    net_labels = [*labels, f"udl-owner={owner_id}", f"udl-guard={job_id}"]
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
    containers: list[str] = []
    env: dict[str, str] = {}
    try:
        for name, service in services.items():
            container = f"udl-svc-{job_id[:12]}-{name}"
            caps = service_caps(service.image)
            svc_labels = [
                *labels,
                f"udl-owner={owner_id}",
                f"udl-guard={job_id}",
                f"udl-service={name}",
            ]
            argv = container_argv(
                engine,
                name=container,
                image=service.image,
                argv=[],
                cwd=None,
                copy=None,
                mounts=[],
                env=service.env,
                network=net,
                memory=service.memory,
                pids_limit=512,
                user=service_user(service.image, user),
                labels=svc_labels,
                workdir="/",
                read_only=False,
                cap_add=caps,
                network_alias=name,
            )
            made = await base.run(
                argv,
                stdin=env_lines(service.env).encode(),
                check=False,
                cancel=cancel,
            )
            if made.returncode != 0:
                lines = (made.stderr or made.stdout).strip().splitlines()
                raise NotAllowed(f"could not make service {name}: {lines[-1] if lines else ''}")
            containers.append(container)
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
        await asyncio.shield(stop_services(base, engine=engine, containers=containers, network=net))
        raise


async def _wait_ready(
    base: RunShell,
    *,
    engine: str,
    container: str,
    name: str,
    ready: Sequence[str] | None,
    timeout: float,  # noqa: ASYNC109 - (a service's ready limit)
    cancel: CancelToken | None,
) -> None:
    if ready is None:
        return
    deadline = time.monotonic() + timeout
    while True:
        if cancel is not None and cancel.cancelled:
            raise NotAllowed(f"service {name} was stopped while waiting for it to be ready")
        done = await base.run([engine, "exec", container, *ready], check=False, cancel=cancel)
        if done.returncode == 0:
            return
        if time.monotonic() >= deadline:
            lines = (done.stderr or done.stdout).strip().splitlines()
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
            await base.run([engine, "rm", "-f", container], check=False)
    with contextlib.suppress(Exception):
        await base.run([engine, "network", "rm", network], check=False)

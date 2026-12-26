"""Helper services for a container guard (62.6)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path

import pytest

from udl.errors import NotAllowed
from udl.hosts.services import start_services
from udl.hosts.shell import Host, ResourceLimits
from udl.plugins.apps.orch.models import Guard, Service
from udl.process import CancelToken, ProcessResult


class FakeShell:
    def __init__(self, ready_after: int = 0) -> None:
        self.host = Host.local(str(Path.cwd()))
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.ready_after = ready_after
        self.execs = 0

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
        self.calls.append((list(argv), stdin))
        if len(argv) > 2 and argv[1] == "exec" and argv[2].startswith("udl-svc-job-"):
            self.execs += 1
            code = 0 if self.execs > self.ready_after else 1
            return ProcessResult(returncode=code, stdout="", stderr="")
        return ProcessResult(returncode=0, stdout="", stderr="")


async def test_guard_services_model_checks_image_env_and_place() -> None:
    good = Guard(
        command=["true"],
        run_in="container",
        image="python:3.12",
        services={
            "db": Service(
                image="postgres@sha256:" + "a" * 64,
                env={"POSTGRES_DB": "x"},
                port=5432,
                ready=["true"],
            )
        },
    )
    assert "db" in good.services
    with pytest.raises(ValueError, match="secret"):
        Service(
            image="postgres@sha256:" + "a" * 64,
            env={"PASSWORD": "hunter2"},
            port=5432,
            ready=["true"],
        )
    with pytest.raises(ValueError, match="services"):
        Guard(
            command=["true"],
            run_in="host",
            services={"db": Service(image="postgres", port=5432, ready=["true"])},
        )


async def test_services_get_their_own_internal_network_and_no_published_port() -> None:
    shell = FakeShell(ready_after=2)
    service = Service(
        image="postgres@sha256:" + "a" * 64,
        env={"POSTGRES_DB": "x"},
        port=5432,
        ready=["pg_isready"],
        memory=128 * 1024 * 1024,
    )
    env, containers, network = await start_services(
        shell,
        engine="docker",
        job_id="job-abcdef1234567890",
        services={"db": service},
        network="none",
        internal=True,
        user="1000:1000",
        owner_id="owner1",
        labels=["udl-guard=job-abcdef1234567890"],
    )
    assert env == {"UDL_SERVICE_DB_HOST": "db", "UDL_SERVICE_DB_PORT": "5432"}
    assert containers == ["udl-svc-job-abcdef12-db"]
    assert network == "udl-job-job-abcdef12"
    net_call = next(argv for argv, _ in shell.calls if argv[1] == "network")
    assert "--internal" in net_call
    assert "udl-owner=owner1" in net_call
    create, stdin = next((argv, data) for argv, data in shell.calls if argv[1] == "create")
    assert "--network" in create
    assert "udl-job-job-abcdef12" in create
    assert "--publish" not in create
    assert "-p" not in create
    assert "--cap-add=CHOWN" in create
    assert "--memory" in create
    assert "--read-only" not in create
    assert stdin == b"POSTGRES_DB=x\n"
    assert shell.execs == 3


async def test_services_pass_args_tmpfs_and_a_high_nofile_limit() -> None:
    shell = FakeShell()
    service = Service(
        image="mongo@sha256:" + "a" * 64,
        args=["--wiredTigerCacheSizeGB", "0.25"],
        in_memory=["/data/db=2g", "/data/configdb=64m"],
        port=27017,
        ready=["mongosh"],
    )
    await start_services(
        shell,
        engine="docker",
        job_id="job-abcdef1234567890",
        services={"db": service},
        network="open",
        internal=False,
        user="1000:1000",
        owner_id="owner1",
    )
    create, _stdin = next((argv, data) for argv, data in shell.calls if argv[1] == "create")
    assert "--ulimit" in create
    assert create[create.index("--ulimit") + 1] == "nofile=64000:64000"
    assert create[-2:] == ["--wiredTigerCacheSizeGB", "0.25"]
    assert "/data/db:rw,size=2g" in create
    assert "/data/configdb:rw,size=64m" in create


def test_service_in_memory_refuses_bad_paths_and_sizes() -> None:
    for bad in ("relative", "/a:b", "/a,b", "/a=3g", "/a=huge", "/a=0m"):
        with pytest.raises(ValueError, match="in_memory"):
            Service(
                image="mongo@sha256:" + "a" * 64,
                port=27017,
                ready=["true"],
                in_memory=[bad],
            )


async def test_a_service_that_is_never_ready_is_stopped_and_refused() -> None:
    shell = FakeShell(ready_after=999)
    service = Service(image="postgres@sha256:" + "a" * 64, port=5432, ready=["pg_isready"])
    with pytest.raises(NotAllowed, match="not ready"):
        await start_services(
            shell,
            engine="docker",
            job_id="job-abcdef1234567890",
            services={"db": service},
            network="open",
            internal=False,
            user="1000:1000",
            owner_id="owner1",
            ready_timeout=0.01,
        )
    calls = [argv for argv, _ in shell.calls]
    assert any(argv[1] == "rm" and "-f" in argv for argv in calls)
    assert any(argv[1] == "network" and argv[2] == "rm" for argv in calls)


async def test_services_of_two_guards_have_their_own_names() -> None:
    service = Service(image="postgres@sha256:" + "a" * 64, port=5432, ready=["true"])
    one = FakeShell()
    two = FakeShell()
    env_one, containers_one, net_one = await start_services(
        one,
        engine="docker",
        job_id="job-abcdef1234567890",
        services={"db": service},
        network="open",
        internal=False,
        user="1000:1000",
        owner_id="o",
        run_key="aaaa",
    )
    _, containers_two, net_two = await start_services(
        two,
        engine="docker",
        job_id="job-abcdef1234567890",
        services={"db": service},
        network="open",
        internal=False,
        user="1000:1000",
        owner_id="o",
        run_key="bbbb",
    )
    assert env_one == {"UDL_SERVICE_DB_HOST": "db", "UDL_SERVICE_DB_PORT": "5432"}
    assert containers_one != containers_two
    assert net_one != net_two


async def test_a_service_that_ends_says_so_at_once() -> None:
    class DeadShell(FakeShell):
        async def run(self, argv: Sequence[str], **kwargs: object) -> ProcessResult:
            self.calls.append((list(argv), None))
            if len(argv) > 2 and argv[1] == "exec":
                return ProcessResult(returncode=1, stdout="", stderr="")
            if argv[1] == "inspect":
                return ProcessResult(returncode=0, stdout="false\n", stderr="")
            if argv[1] == "logs":
                return ProcessResult(returncode=0, stdout="fatal: boom\n", stderr="")
            return ProcessResult(returncode=0, stdout="", stderr="")

    service = Service(image="postgres@sha256:" + "a" * 64, port=5432, ready=["true"])
    with pytest.raises(NotAllowed, match=r"ended before it was ready.*boom"):
        await start_services(
            DeadShell(),
            engine="docker",
            job_id="job-abcdef1234567890",
            services={"db": service},
            network="open",
            internal=False,
            user="1000:1000",
            owner_id="o",
            ready_timeout=120,
        )

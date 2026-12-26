"""
--------------
- manager.py -
--------------

Hosts (UDLService.hosts): the machines agents run on, as the operations see them.

`local` is always there (made the first time udl runs, so a host is never missing), and cannot
be deleted or turned into anything else. Another host is added by name; its `ssh` is a
`~/.ssh/config` host name, never a command line the user typed. Checking one runs `uname -a`
there and looks for the tools the runners need (git, gh, claude, opencode).

What a host can do is a HostShell (udl.hosts.shell_for): nothing here knows which transport a
host uses, and neither does anything above it.
"""

# System Imports
import asyncio
import fnmatch
import logging
import os
import pwd
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

# Package Imports
from pydantic import ValidationError

# Local Imports
from udl.config import data_dir
from udl.db.models import JsonObject
from udl.db.records import RecordQuery
from udl.errors import DoesNotExist, NotAllowed
from udl.hosts.container import Engine, choose_engine
from udl.hosts.models import (
    ContainerEngineInfo,
    HostCheck,
    HostInfo,
    HostList,
    SetHostRequest,
    ToolStatus,
)
from udl.hosts.shell import (
    LOCAL,
    SSH_CONFIG,
    Host,
    HostShell,
    HostTransport,
    shell_for,
)

if TYPE_CHECKING:
    from udl.core.service import UDLService

log = logging.getLogger(__name__)

# The tools the runners need on a host (25.8's and 25.9's), each looked for with `--version`.
TOOLS: tuple[str, ...] = ("git", "gh", "claude", "opencode")


class Hosts:
    """The hosts of a service, and what checking one found."""

    def __init__(self, service: UDLService) -> None:
        self._service = service
        self._caps: dict[str, bool] = {}
        """Whether each host runs a capped program under user systemd, by name (27.12): a host is
        probed once, not before every gate and every turn (a shell is made per call)."""
        self._cap_forms: dict[str, bool] = {}
        """Whether each host accepts `--expand-environment=no`, by name (63.8)."""
        self._groups: dict[str, asyncio.subprocess.Process] = {}
        """The process groups local shells started without systemd, by unit (63.8), shared by
        every shell this service makes so the reaper can end a run after another call."""

    # -- reading -------------------------------------------------------------------------------

    async def all(self) -> list[Host]:
        """Every host, local first, then by name."""
        found = await self._service.db.list_records(Host, RecordQuery())
        return sorted(found, key=lambda host: (host.name != LOCAL, host.name))

    async def get(self, name: str) -> Host:
        """The host called `name`, making `local` if this is the first time it is asked for.
        Raises DoesNotExist (naming the hosts there are) for any other there is not."""
        found = await self._service.db.list_records(
            Host, RecordQuery(where={"name": name}, limit=1)
        )
        if found:
            return found[0]
        if name == LOCAL:
            return await self._make_local()
        others = [host.name for host in await self.all()]
        raise DoesNotExist(f"No host called {name!r}", hint=f"The hosts: {', '.join(others)}.")

    async def _make_local(self) -> Host:
        """The `local` host, made and kept (it is this machine, so it is always there)."""
        host = Host.local(str(data_dir() / "work"))
        saved = await self._service.db.upsert_record(host)
        log.info("Made the local host")
        return saved

    async def shell(self, name: str) -> HostShell:
        """The shell that acts on the host called `name` (its own, or an SSH one)."""
        self._service.require_local()
        return self.shell_of(await self.get(name))

    def shell_of(self, host: Host) -> HostShell:
        """The shell for a host already read (its own, or an SSH one): one read, not two."""
        self._service.require_local()
        return shell_for(host, self._caps, self._cap_forms, self._groups)

    def shown(self, host: Host) -> HostInfo:
        return HostInfo.of(host)

    async def shown_list(self) -> HostList:
        """Every host, as the operations show them (local first)."""
        await self.get(LOCAL)  # (makes it, the first time)
        return HostList(hosts=[self.shown(host) for host in await self.all()])

    # -- changing ------------------------------------------------------------------------------

    async def set(self, request: SetHostRequest) -> HostInfo:
        """Add the host `request.host` names, or change the one that is there (`update` names the
        fields to change)."""
        found = await self._service.db.list_records(
            Host, RecordQuery(where={"name": request.host.name}, limit=1)
        )
        host = self._changed(found[0], dict(request.update)) if found else request.host
        saved = await self._service.db.upsert_record(host)
        self._service.memory.forget("runner", saved.name)
        log.info("Saved the host %s", saved.name)
        return self.shown(saved)

    def _changed(self, host: Host, update: JsonObject) -> Host:
        """`host` with the fields `update` names. Raises NotAllowed for a field it has none of,
        or a change that does not fit its transport."""
        unknown = sorted(set(update) - set(Host.model_fields))
        if unknown:
            raise NotAllowed(
                f"There is no such field: {', '.join(unknown)}",
                hint=f"The host has: {', '.join(sorted(Host.model_fields))}.",
            )
        # (Validated first, and only then kept: an invalid record would be re-validated on every
        # read, so it must never reach the database.)
        try:
            changed = type(host).model_validate({**host.model_dump(), **update})
        except ValidationError as e:
            raise NotAllowed(f"That change does not fit the host {host.name!r}: {e}") from e
        if changed.name != host.name:
            raise NotAllowed(
                f"The host {host.name!r} cannot be renamed to {changed.name!r}",
                hint="Add a new host, and delete this one.",
            )
        if changed.transport is not host.transport:
            raise NotAllowed(
                f"{host.name!r} is reached over {host.transport.value}: it cannot be changed to "
                f"{changed.transport.value}",
                hint="Add another host for the other transport, and delete this one.",
            )
        return changed

    async def delete(self, name: str) -> bool:
        """Delete the host called `name`. Raises NotAllowed for `local` (always there) and
        DoesNotExist for one there is not."""
        if name == LOCAL:
            raise NotAllowed(
                f"{LOCAL!r} is this machine and is always there: it cannot be deleted",
                hint="Set another host's `enabled` to false to leave it alone.",
            )
        host = await self.get(name)
        deleted = await self._service.db.delete_record(Host, host.id)
        self._service.memory.forget("runner", name)
        return deleted

    # -- checking ------------------------------------------------------------------------------

    async def check(self, name: str) -> HostCheck:
        """Run `uname -a` on the host, then look for the tools the runners need: whether udl can
        act there at all, and what it has."""
        self._service.require_local()
        host = await self.get(name)
        if host.transport is HostTransport.SSH and shutil.which("ssh") is None:
            return HostCheck(
                host=name,
                ok=False,
                problem=(
                    "ssh is not installed on this machine, so udl cannot reach another computer. "
                    "Install an SSH client (the udl image includes one)."
                ),
            )
        shell = self.shell_of(host)
        try:
            uname = await shell.run(["uname", "-a"])
        except Exception as e:  # noqa: BLE001 - (any failure is reported, not raised)
            said = str(e)
            if host.transport is HostTransport.SSH:
                problem = self._ssh_failure(host, said)
                if problem is not None:
                    return HostCheck(host=name, ok=False, problem=problem)
            return HostCheck(host=name, ok=False, problem=said)
        engines = await self.containers(shell)
        chosen: Engine | None = None
        try:
            chosen = await choose_engine(shell, shell.host.container_engine)
        except Exception:  # noqa: BLE001 - (a missing engine is reported, not a failed check)
            chosen = None
        return HostCheck(
            host=name,
            ok=True,
            uname=uname.stdout.strip(),
            tools=await self.tools(shell),
            containers=engines,
            container_engine=None if chosen is None else chosen.name,
        )

    @staticmethod
    async def containers(shell: HostShell) -> list[ContainerEngineInfo]:
        """The container engines on a host: rootless podman and docker (with its socket)."""
        found: list[ContainerEngineInfo] = []
        try:
            podman = await shell.run(
                ["podman", "info", "--format", "{{.Host.Security.Rootless}}"], check=False
            )
            rootless = podman.returncode == 0 and podman.stdout.strip() == "true"
            found.append(
                ContainerEngineInfo(name="podman", found=podman.returncode == 0, rootless=rootless)
            )
        except Exception:  # noqa: BLE001
            found.append(ContainerEngineInfo(name="podman", found=False, rootless=True))
        try:
            docker = await shell.run(
                ["docker", "version", "--format", "{{.Server.Version}}"], check=False
            )
            found.append(
                ContainerEngineInfo(
                    name="docker",
                    found=docker.returncode == 0,
                    rootless=False,
                    socket="/var/run/docker.sock",
                )
            )
        except Exception:  # noqa: BLE001
            found.append(
                ContainerEngineInfo(
                    name="docker", found=False, rootless=False, socket="/var/run/docker.sock"
                )
            )
        return found

    @staticmethod
    def _ssh_failure(host: Host, said: str) -> str | None:
        """What an SSH failure means, in words, or None to keep ssh's own words: a refused key,
        or an unresolved name that has no Host entry in the ssh config. Only a connection that
        ssh itself refused is explained (its messages start with `Could not reach the host over
        SSH`); a command that ran on a reached host keeps its own words. The connection is always
        tried first, since ssh also reaches a host through an Include, a Match block, Host * or
        a plain name or address; Include files are not read here, so the answer says so."""
        if not said.startswith("Could not reach the host over SSH"):
            return None
        ssh_name = host.ssh or host.name
        if "Permission denied (" in said:
            return (
                f"The SSH key for {ssh_name!r} was refused by the host (Permission denied)."
                f" Put the key's public half in the other computer's authorized_keys, and"
                f" check IdentityFile in {_ssh_config_path()}."
            )
        if "Could not resolve hostname" in said:
            config = _ssh_config_path()
            if _ssh_config_names(ssh_name, config) is False:
                return (
                    f"The name {ssh_name!r} has no 'Host {ssh_name}' entry in {config} "
                    f"(included files are not read): add one there (with HostName, User and "
                    f"IdentityFile). ssh said: {said}"
                )
        return None

    @staticmethod
    async def tools(shell: HostShell) -> list[ToolStatus]:
        """Each tool a runner needs, and whether it is on the host (and its version).

        A host's shell is a login shell (udl.hosts.shell.remote_line), so a tool its user
        installs in ~/.local/bin is found, as it would be for the user themselves."""
        found: list[ToolStatus] = []
        for tool in TOOLS:
            try:
                result = await shell.run([tool, "--version"])
            except Exception:  # noqa: BLE001 - (not installed, or it will not say: not found)
                found.append(ToolStatus(name=tool, found=False))
                continue
            first = result.stdout.strip().splitlines()
            found.append(ToolStatus(name=tool, found=True, version=first[0] if first else None))
        return found


def _ssh_config_path() -> Path:
    """The ssh config udl's ssh reads: UDL_SSH_CONFIG when set, else ~/.ssh/config (from the
    passwd entry, as ssh reads it, not $HOME)."""
    named = os.environ.get(SSH_CONFIG)
    if named:
        return Path(named)
    return Path(pwd.getpwuid(os.getuid()).pw_dir) / ".ssh" / "config"


def _ssh_config_names(name: str, config: Path) -> bool | None:
    """Whether `config` has a Host entry naming `name` (a wildcard `*` alone is not a name, and
    a negated pattern excludes a host). None when the config cannot be read (no permission, a
    folder). Include files are not read."""
    try:
        text = config.read_text(errors="replace")
    except FileNotFoundError:
        return False
    except OSError:
        return None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        parts = line.split(None, 1)
        if len(parts) != 2 or parts[0].lower() != "host":
            continue
        matched = False
        excluded = False
        for pattern in parts[1].split():
            if pattern.startswith("!"):
                if fnmatch.fnmatchcase(name, pattern[1:]):
                    excluded = True
            elif pattern != "*" and fnmatch.fnmatchcase(name, pattern):
                matched = True
        if matched and not excluded:
            return True
    return False

"""
---------------------
- test_host_ops.py -
---------------------

The host operations: which hosts there are (local is always one, and cannot be deleted), adding
and changing one, and checking one (it runs `uname` there and reports the tools the runners
need: git, gh, claude, opencode)
"""

# System Imports
import os
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from types import SimpleNamespace

# Package Imports
import pytest

# Local Imports
from support.engine import connection, registry
from udl.config import DBSettings, SecretsSettings, Settings
from udl.core.jobs import InstanceLock
from udl.core.service import UDLService
from udl.errors import DoesNotExist, NotAllowed, PluginFailed
from udl.hosts import Host, HostTransport
from udl.hosts.models import HostCheck, HostInfo, HostRequest, ListHostsRequest, SetHostRequest
from udl.plugins.secrets.memory import MemorySecretStore
from udl.process import ProcessResult


@pytest.fixture
async def service(tmp_path: Path) -> AsyncIterator[UDLService]:
    settings = Settings(
        download_dir=tmp_path / "downloads",
        db=DBSettings(connections=[connection(primary=True)]),
        secrets=SecretsSettings(store="memory"),
    )
    made = UDLService(
        settings,
        registry=registry(),
        secrets=MemorySecretStore(settings.secrets),
        lock=InstanceLock(tmp_path / "udl.lock"),
    )
    await made.start()
    try:
        yield made
    finally:
        await made.close()


def ssh_host(name: str = "thevault") -> Host:
    return Host(name=name, transport=HostTransport.SSH, ssh=name, work_dir="/srv/udl/work")


class _RefusingShell:
    """A shell whose every command fails as ssh does when the host refuses the key."""

    async def run(self, argv: Sequence[str], **kwargs: object) -> ProcessResult:
        raise PluginFailed("Could not reach the host over SSH: Permission denied (publickey).")


def _refusing_shell(*args: object, **kwargs: object) -> _RefusingShell:
    return _RefusingShell()


class _UnresolvedShell:
    """A shell that fails as ssh does when the name does not resolve."""

    async def run(self, argv: Sequence[str], **kwargs: object) -> ProcessResult:
        raise PluginFailed(
            "Could not reach the host over SSH: ssh: Could not resolve hostname thevault: "
            "Name or service not known"
        )


def _unresolved_shell(*args: object, **kwargs: object) -> _UnresolvedShell:
    return _UnresolvedShell()


class _WorkingShell:
    """A shell on a host that answers."""

    async def run(self, argv: Sequence[str], **kwargs: object) -> ProcessResult:
        if argv and argv[0] == "uname":
            return ProcessResult(returncode=0, stdout="Linux buildbox 6.1 x86_64\n", stderr="")
        return ProcessResult(returncode=0, stdout=f"{argv[0]} 1.0\n", stderr="")


def _working_shell(*args: object, **kwargs: object) -> _WorkingShell:
    return _WorkingShell()


# ---------------------------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------------------------


async def test_the_local_host_is_always_there(service: UDLService) -> None:
    listed = await service.list_hosts(ListHostsRequest())

    assert [host.name for host in listed.hosts] == ["local"]
    assert listed.hosts[0].transport is HostTransport.LOCAL


async def test_a_host_is_added_and_listed(service: UDLService) -> None:
    added = await service.set_host(SetHostRequest(host=ssh_host()))

    assert isinstance(added, HostInfo)
    assert added.name == "thevault"
    listed = await service.list_hosts(ListHostsRequest())
    assert [host.name for host in listed.hosts] == ["local", "thevault"]


async def test_an_unknown_host_is_refused(service: UDLService) -> None:
    with pytest.raises(DoesNotExist):
        await service.delete_host(HostRequest(host="nope"))


async def test_the_local_host_cannot_be_deleted(service: UDLService) -> None:
    with pytest.raises(NotAllowed, match="local"):
        await service.delete_host(HostRequest(host="local"))


async def test_a_host_is_deleted(service: UDLService) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))

    deleted = await service.delete_host(HostRequest(host="thevault"))

    assert deleted.deleted is True
    assert [host.name for host in (await service.list_hosts(ListHostsRequest())).hosts] == ["local"]


async def test_deleting_a_host_that_is_not_there_says_so(service: UDLService) -> None:
    with pytest.raises(DoesNotExist):
        await service.delete_host(HostRequest(host="nope"))


async def test_a_host_is_changed_by_its_name(service: UDLService) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))

    changed = await service.set_host(
        SetHostRequest(host=ssh_host(), update={"work_dir": "/srv/other", "enabled": False})
    )

    assert changed.work_dir == "/srv/other"
    assert changed.enabled is False


async def test_a_change_to_a_field_a_host_has_not_is_refused(service: UDLService) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))

    with pytest.raises(NotAllowed, match="There is no such field"):
        await service.set_host(SetHostRequest(host=ssh_host(), update={"no_such": 1}))


async def test_a_host_cannot_be_changed_into_another_transport(service: UDLService) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))

    with pytest.raises(NotAllowed, match="is not this machine"):
        await service.set_host(
            SetHostRequest(host=ssh_host(), update={"transport": "local", "ssh": None})
        )


# ---------------------------------------------------------------------------------------------
# Checking
# ---------------------------------------------------------------------------------------------


async def test_checking_a_host_runs_uname_and_looks_for_the_tools(
    service: UDLService, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (The suite runs with a PATH of the venv's own: put the system's back, as the ssh tests do,
    # so `uname` is found — a check's job is to say what a host has.)
    monkeypatch.setenv("PATH", f"{os.defpath}:/usr/local/bin:{os.environ.get('PATH', '')}")

    report = await service.check_host(HostRequest(host="local"))

    assert isinstance(report, HostCheck)
    assert report.host == "local"
    assert report.ok is True
    assert report.uname
    assert {tool.name for tool in report.tools} == {"git", "gh", "claude", "opencode"}
    assert all(isinstance(tool.found, bool) for tool in report.tools)


async def test_checking_a_host_that_is_not_there_says_so(service: UDLService) -> None:
    with pytest.raises(DoesNotExist):
        await service.check_host(HostRequest(host="nope"))


async def test_checking_an_ssh_host_without_an_ssh_program_says_so(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.write_text("Host thevault\n  HostName 127.0.0.1\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "ssh" in (report.problem or "").lower()
    assert (
        "not installed" in (report.problem or "").lower()
        or "not found" in (report.problem or "").lower()
    )


async def test_checking_an_ssh_host_without_its_name_in_the_config_says_so(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.write_text("Host another\n  HostName 127.0.0.1\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _unresolved_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "not in" in (report.problem or "")
    assert "thevault" in (report.problem or "")
    assert str(config) in (report.problem or "")
    assert "Could not resolve hostname" in (report.problem or "")


async def test_checking_an_ssh_host_whose_config_entry_has_a_wrong_hostname_keeps_ssh_words(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.write_text("Host thevault\n  HostName wrong.invalid\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _unresolved_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "not in" not in (report.problem or "")
    assert "Could not resolve hostname" in (report.problem or "")


async def test_checking_an_ssh_host_with_an_unreadable_config_keeps_ssh_words(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _unresolved_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "not in" not in (report.problem or "")
    assert "Could not resolve hostname" in (report.problem or "")


async def test_checking_an_ssh_host_that_works_through_an_include_is_ok(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    included = tmp_path / "included.conf"
    included.write_text("Host thevault\n  HostName 127.0.0.1\n")
    config = tmp_path / "config"
    config.write_text(f"Include {included}\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _working_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is True
    assert report.uname == "Linux buildbox 6.1 x86_64"
    assert all(tool.found for tool in report.tools)


async def test_checking_an_ssh_host_by_plain_name_is_ok(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    host = Host(
        name="buildbox",
        transport=HostTransport.SSH,
        ssh="buildbox.example.com",
        work_dir="/srv/udl/work",
    )
    await service.set_host(SetHostRequest(host=host))
    config = tmp_path / "config"
    config.write_text("Host another\n  HostName 127.0.0.1\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _working_shell)

    report = await service.check_host(HostRequest(host="buildbox"))

    assert report.ok is True
    assert report.uname == "Linux buildbox 6.1 x86_64"


async def test_checking_an_ssh_host_whose_key_is_refused_says_so(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.write_text("Host thevault\n  HostName 127.0.0.1\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))

    monkeypatch.setattr("udl.hosts.manager.shell_for", _refusing_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "key" in (report.problem or "").lower()
    assert "refused" in (report.problem or "").lower()


async def test_checking_an_ssh_host_without_a_config_file_says_its_name_is_not_in_it(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "missing-config"
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _unresolved_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "not in" in (report.problem or "")
    assert str(config) in (report.problem or "")


async def test_a_wildcard_alone_does_not_name_an_ssh_host(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.write_text("# a comment\nHost *\n  User someone\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))
    monkeypatch.setattr("udl.hosts.manager.shell_for", _unresolved_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "not in" in (report.problem or "")


async def test_a_wildcard_config_entry_names_the_hosts_it_matches(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    config = tmp_path / "config"
    config.write_text("Host the*\n  HostName 127.0.0.1\n")
    monkeypatch.setenv("UDL_SSH_CONFIG", str(config))

    monkeypatch.setattr("udl.hosts.manager.shell_for", _refusing_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert "refused" in (report.problem or "").lower()


async def test_the_ssh_config_is_the_users_when_none_is_named(
    service: UDLService, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    await service.set_host(SetHostRequest(host=ssh_host()))
    monkeypatch.delenv("UDL_SSH_CONFIG", raising=False)
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "config").write_text("Host another\n  HostName 127.0.0.1\n")

    def fake_getpwuid(uid: int) -> SimpleNamespace:
        return SimpleNamespace(pw_dir=str(home))

    monkeypatch.setattr("udl.hosts.manager.pwd.getpwuid", fake_getpwuid)
    monkeypatch.setattr("udl.hosts.manager.shell_for", _unresolved_shell)

    report = await service.check_host(HostRequest(host="thevault"))

    assert report.ok is False
    assert str(home / ".ssh" / "config") in (report.problem or "")

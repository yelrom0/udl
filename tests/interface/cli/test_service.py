"""
-------------------
- test_service.py -
-------------------

udl service install / uninstall: a systemd user unit, run through fakes on a PATH of the
test's own, with HOME and XDG_CONFIG_HOME under tmp_path.
"""

# System Imports
import os
import pwd
import subprocess
import sys
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support.cli import CLI
from support.interfaces import Harness
from udl.interfaces.cli.commands import service

pytestmark = pytest.mark.usefixtures("no_real_service")


@pytest.fixture
def no_real_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Never let a test reach the real systemctl or the real home."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.write_text("")
    monkeypatch.setenv("FAKE_CALLS", str(calls))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    (tmp_path / "home").mkdir()
    (tmp_path / "config").mkdir()
    script = bin_dir / "systemctl"
    script.write_text('#!/bin/sh\nprintf \'%s %s\\n\' "${0##*/}" "$*" >> "$FAKE_CALLS"\n')
    script.chmod(0o755)
    monkeypatch.setattr(sys, "argv", ["/opt/udl/bin/udl"])
    monkeypatch.setattr(sys, "platform", "linux")


def calls_of(tmp_path: Path) -> list[str]:
    return (tmp_path / "calls").read_text().splitlines()


def unit_path(tmp_path: Path) -> Path:
    return tmp_path / "config" / "systemd" / "user" / "udl.service"


def test_install_writes_the_systemd_unit_reloads_and_prints_the_linger_hint(
    tmp_path: Path, harness: Harness
) -> None:
    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    unit = unit_path(tmp_path)
    assert unit.is_file()
    text = unit.read_text()
    assert "ExecStart=/opt/udl/bin/udl serve" in text
    assert "Restart=on-failure" in text
    assert "RestartSec=5" in text
    assert "UDL_CONFIG" not in text
    assert "After=" not in text
    assert "Wants=" not in text
    assert calls_of(tmp_path) == ["systemctl --user daemon-reload"]
    assert "loginctl enable-linger $USER" in result.output


def test_install_with_config_sets_udl_config_and_now_enables(
    tmp_path: Path, harness: Harness
) -> None:
    config = tmp_path / "my config.toml"
    config.write_text("")

    result = CLI(harness)("--config", config, "service", "install", "--now")

    assert result.exit_code == 0, result.output
    text = unit_path(tmp_path).read_text()
    assert f'Environment="UDL_CONFIG={config.resolve()}"' in text
    assert calls_of(tmp_path) == [
        "systemctl --user daemon-reload",
        "systemctl --user enable --now udl",
    ]


def test_uninstall_disables_and_removes_the_unit(tmp_path: Path, harness: Harness) -> None:
    cli = CLI(harness)
    assert cli("service", "install").exit_code == 0
    (tmp_path / "calls").write_text("")

    result = cli("service", "uninstall")

    assert result.exit_code == 0, result.output
    assert not unit_path(tmp_path).exists()
    assert calls_of(tmp_path) == [
        "systemctl --user disable --now udl",
        "systemctl --user daemon-reload",
    ]


def test_install_refuses_to_overwrite_a_unit_udl_did_not_write(
    tmp_path: Path, harness: Harness
) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    original = "[Unit]\nDescription=Someone else's udl\n"
    unit.write_text(original)

    result = CLI(harness)("service", "install")

    assert result.exit_code != 0
    assert "udl.service" in result.output
    assert "not written by udl" in result.output
    assert unit.read_text() == original
    assert calls_of(tmp_path) == []


def test_install_refuses_when_an_unmanaged_udl_serve_unit_is_already_there(
    tmp_path: Path, harness: Harness
) -> None:
    existing = unit_path(tmp_path).with_name("udl-serve.service")
    existing.parent.mkdir(parents=True)
    existing.write_text("[Unit]\nDescription=The user's own udl\n")

    result = CLI(harness)("service", "install")

    assert result.exit_code != 0
    assert "udl-serve.service" in result.output
    assert "already runs udl serve" in result.output
    assert not unit_path(tmp_path).exists()
    assert existing.read_text() == "[Unit]\nDescription=The user's own udl\n"
    assert calls_of(tmp_path) == []


def test_install_updates_a_unit_udl_wrote(tmp_path: Path, harness: Harness) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    unit.write_text(f"{service.MANAGED}\n[Unit]\nDescription=old\n")

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert "ExecStart=/opt/udl/bin/udl serve" in unit.read_text()


def test_install_reports_a_failing_systemctl(tmp_path: Path, harness: Harness) -> None:
    script = tmp_path / "bin" / "systemctl"
    script.write_text("#!/bin/sh\necho 'Failed to reload' >&2\nexit 1\n")
    script.chmod(0o755)

    result = CLI(harness)("service", "install")

    assert result.exit_code == 1
    assert "systemctl --user daemon-reload failed" in result.output
    assert "Failed to reload" in result.output


def test_nothing_is_written_outside_home_and_xdg_config_home(
    tmp_path: Path, harness: Harness
) -> None:
    real_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    real_units = real_home / ".config" / "systemd" / "user"
    real_before = (
        {path.name: path.stat().st_mtime_ns for path in real_units.iterdir()}
        if real_units.exists()
        else None
    )
    before = set(tmp_path.rglob("*"))
    result = CLI(harness)("service", "install")
    assert result.exit_code == 0, result.output
    unit = unit_path(tmp_path)
    assert unit.is_file()
    # The only paths made are the unit and its directories, all under tmp_path's
    # XDG_CONFIG_HOME; the real home's systemd directory is untouched.
    assert set(tmp_path.rglob("*")) - before == {unit, unit.parent, unit.parent.parent}
    real_after = (
        {path.name: path.stat().st_mtime_ns for path in real_units.iterdir()}
        if real_units.exists()
        else None
    )
    assert real_after == real_before


def test_install_escapes_percent_and_dollar_for_systemd(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "a%hb" / "$bin" / "udl"
    config = tmp_path / "c%fg$h.toml"
    config.write_text("")
    monkeypatch.setattr(sys, "argv", [str(executable)])

    result = CLI(harness)("--config", config, "service", "install")

    assert result.exit_code == 0, result.output
    text = unit_path(tmp_path).read_text()
    assert f"ExecStart={str(executable).replace('%', '%%').replace('$', '$$')} serve" in text
    assert "a%%hb" in text
    assert "$$bin" in text
    assert f"UDL_CONFIG={str(config).replace('%', '%%')}" in text
    assert "c%%fg$h.toml" in text


def test_install_keeps_the_udl_path_not_its_symlink_target(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "real" / "udl"
    target.parent.mkdir()
    target.write_text("")
    link = tmp_path / "bin-udl" / "udl"
    link.parent.mkdir()
    link.symlink_to(target)
    monkeypatch.setattr(sys, "argv", [str(link)])

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    text = unit_path(tmp_path).read_text()
    assert f"ExecStart={link} serve" in text
    assert str(target) not in text


def test_install_without_a_udl_command_fails_without_writing(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "pytest")])

    result = CLI(harness)("service", "install")

    assert result.exit_code == 1
    assert "udl" in result.output
    assert "not found" in result.output
    assert not unit_path(tmp_path).exists()
    assert calls_of(tmp_path) == []


def test_install_without_systemctl_fails_before_writing_anything(
    tmp_path: Path, harness: Harness
) -> None:
    (tmp_path / "bin" / "systemctl").unlink()

    result = CLI(harness)("service", "install")

    assert result.exit_code == 1
    assert "systemctl" in result.output
    assert "not found" in result.output
    assert not unit_path(tmp_path).exists()
    assert calls_of(tmp_path) == []


def test_macos_says_service_management_comes_later(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    cli = CLI(harness)

    installed = cli("service", "install")
    uninstalled = cli("service", "uninstall")

    assert installed.exit_code == 1
    assert uninstalled.exit_code == 1
    assert "macOS" in installed.output
    assert "35.1" in installed.output
    assert "macOS" in uninstalled.output
    assert "35.1" in uninstalled.output
    assert not unit_path(tmp_path).exists()
    assert calls_of(tmp_path) == []


def _set_systemctl_active(tmp_path: Path, active: bool) -> None:
    """Make the fake systemctl answer is-active as asked (and log every call)."""
    script = tmp_path / "bin" / "systemctl"
    code = "0" if active else "3"
    script.write_text(
        "#!/bin/sh\n"
        'printf \'%s %s\\n\' "${0##*/}" "$*" >> "$FAKE_CALLS"\n'
        'if [ "$*" = "--user is-active --quiet udl" ]; then exit '
        f"{code}; fi\n"
    )
    script.chmod(0o755)


def test_install_when_the_unit_changed_and_active_says_restart_is_needed(
    tmp_path: Path, harness: Harness
) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    unit.write_text(f"{service.MANAGED}\n[Unit]\nDescription=old\n")

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert "systemctl --user restart udl" in result.output
    assert calls_of(tmp_path) == [
        "systemctl --user daemon-reload",
        "systemctl --user is-active --quiet udl",
    ]


def test_install_now_restarts_an_active_service_when_the_unit_changed(
    tmp_path: Path, harness: Harness
) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    unit.write_text(f"{service.MANAGED}\n[Unit]\nDescription=old\n")

    result = CLI(harness)("service", "install", "--now")

    assert result.exit_code == 0, result.output
    assert calls_of(tmp_path) == [
        "systemctl --user daemon-reload",
        "systemctl --user is-active --quiet udl",
        "systemctl --user enable --now udl",
        "systemctl --user restart udl",
    ]


def test_install_when_the_unit_changed_and_inactive_does_not_say_restart(
    tmp_path: Path, harness: Harness
) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    unit.write_text(f"{service.MANAGED}\n[Unit]\nDescription=old\n")
    _set_systemctl_active(tmp_path, active=False)

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert "restart udl" not in result.output
    assert calls_of(tmp_path) == [
        "systemctl --user daemon-reload",
        "systemctl --user is-active --quiet udl",
    ]


def test_install_with_an_unchanged_unit_does_not_check_or_restart(
    tmp_path: Path, harness: Harness
) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    unit.write_text(service.systemd_unit(Path("/opt/udl/bin/udl"), None))

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert "restart udl" not in result.output
    assert calls_of(tmp_path) == ["systemctl --user daemon-reload"]


def test_install_now_with_an_unchanged_unit_only_enables(tmp_path: Path, harness: Harness) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    unit.write_text(service.systemd_unit(Path("/opt/udl/bin/udl"), None))

    result = CLI(harness)("service", "install", "--now")

    assert result.exit_code == 0, result.output
    assert calls_of(tmp_path) == [
        "systemctl --user daemon-reload",
        "systemctl --user enable --now udl",
    ]


def test_uninstall_with_nothing_installed_says_so(tmp_path: Path, harness: Harness) -> None:
    result = CLI(harness)("service", "uninstall")

    assert result.exit_code == 0, result.output
    assert "No udl service is installed" in result.output
    assert calls_of(tmp_path) == []


def test_uninstall_refuses_a_unit_udl_did_not_write(tmp_path: Path, harness: Harness) -> None:
    unit = unit_path(tmp_path)
    unit.parent.mkdir(parents=True)
    original = "[Unit]\nDescription=Someone else's udl\n"
    unit.write_text(original)

    result = CLI(harness)("service", "uninstall")

    assert result.exit_code != 0
    assert "not written by udl" in result.output
    assert unit.read_text() == original
    assert calls_of(tmp_path) == []


def test_uninstall_removes_the_unit_even_when_disable_fails(
    tmp_path: Path, harness: Harness
) -> None:
    cli = CLI(harness)
    assert cli("service", "install").exit_code == 0
    (tmp_path / "calls").write_text("")
    script = tmp_path / "bin" / "systemctl"
    script.write_text(
        "#!/bin/sh\n"
        'printf \'%s %s\\n\' "${0##*/}" "$*" >> "$FAKE_CALLS"\n'
        'if [ "$*" = "--user disable --now udl" ]; then\n'
        "  echo 'Failed to connect to bus' >&2\n"
        "  exit 1\n"
        "fi\n"
    )
    script.chmod(0o755)

    result = cli("service", "uninstall")

    assert result.exit_code == 1
    assert not unit_path(tmp_path).exists()
    assert "Failed to connect to bus" in result.output
    assert "disable" in result.output
    assert calls_of(tmp_path) == [
        "systemctl --user disable --now udl",
        "systemctl --user daemon-reload",
    ]


def test_uninstall_without_systemctl_fails_with_a_clear_message(
    tmp_path: Path, harness: Harness
) -> None:
    cli = CLI(harness)
    assert cli("service", "install").exit_code == 0
    (tmp_path / "bin" / "systemctl").unlink()

    result = cli("service", "uninstall")

    assert result.exit_code == 1
    assert "systemctl" in result.output
    assert "not found" in result.output
    assert unit_path(tmp_path).exists()


def test_uninstall_when_systemctl_disappears_before_it_runs_reports_it(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = CLI(harness)
    assert cli("service", "install").exit_code == 0

    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(subprocess, "run", missing)

    result = cli("service", "uninstall")

    assert result.exit_code == 1
    assert "systemctl was not found" in result.output
    assert not unit_path(tmp_path).exists()


def test_install_when_systemctl_disappears_before_it_runs_reports_it(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(subprocess, "run", missing)

    result = CLI(harness)("service", "install")

    assert result.exit_code == 1
    assert "systemctl" in result.output
    assert "not found" in result.output


def test_install_finds_udl_on_path_when_invoked_by_another_name(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    udl = tmp_path / "bin" / "udl"
    udl.write_text("")
    udl.chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(tmp_path / "pytest")])

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert f"ExecStart={udl} serve" in unit_path(tmp_path).read_text()


def test_install_quotes_an_executable_path_with_spaces(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "my udl" / "udl"
    monkeypatch.setattr(sys, "argv", [str(executable)])

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert f'ExecStart="{executable}" serve' in unit_path(tmp_path).read_text()


def test_install_quotes_an_executable_path_with_quotes_and_backslashes(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / 'a "quoted" and \\ slash' / "udl"
    monkeypatch.setattr(sys, "argv", [str(executable)])
    escaped = str(executable).replace("\\", "\\\\").replace('"', '\\"')

    result = CLI(harness)("service", "install")

    assert result.exit_code == 0, result.output
    assert f'ExecStart="{escaped}" serve' in unit_path(tmp_path).read_text()


def test_install_refuses_a_config_path_with_a_control_character(
    tmp_path: Path, harness: Harness
) -> None:
    config = tmp_path / "x\nExecStartPre=evil"
    config.write_text("")

    result = CLI(harness)("--config", config, "service", "install")

    assert result.exit_code == 1
    assert "control character" in result.output
    assert not unit_path(tmp_path).exists()
    assert calls_of(tmp_path) == []


def test_install_refuses_an_executable_path_with_a_control_character(
    tmp_path: Path, harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable = tmp_path / "udl\nExecStartPre=evil" / "udl"
    monkeypatch.setattr(sys, "argv", [str(executable)])

    result = CLI(harness)("service", "install")

    assert result.exit_code == 1
    assert "control character" in result.output
    assert not unit_path(tmp_path).exists()
    assert calls_of(tmp_path) == []

"""
---------------
- test_web.py -
---------------

`udl web`: pairing a browser (pair, browsers, forget) and opening this machine's browser (open),
with the pairing code in a 0600 file that is gone once it is spent.
"""

# System Imports
import asyncio
import json
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

# Package Imports
import pytest
from pydantic import SecretStr

# Local Imports
from support.cli import CLI
from support.interfaces import Harness
from udl.config import APISettings, WebSettings

KEY = "s3cret"


def secured(tmp_path: Path) -> Harness:
    return Harness(
        tmp_path,
        api=APISettings(api_key=SecretStr(KEY)),
        web=WebSettings(enabled=True),
    )


def config_file(tmp_path: Path) -> Path:
    config = tmp_path / "config.toml"
    config.write_text(f'[api]\napi_key = "{KEY}"\n[web]\nenabled = true\n')
    return config


def test_web_pair_gives_a_link_with_the_code_in_the_fragment(tmp_path: Path) -> None:
    cli = CLI(secured(tmp_path))
    result = cli("--config", config_file(tmp_path), "web", "pair")

    assert result.exit_code == 0, result.output
    assert "http://127.0.0.1:8765/ui/pair#" in result.stdout
    link = result.stdout.strip().split()[-1]
    code = link.split("#", 1)[1]
    assert len(code) >= 43


def test_web_pair_without_a_key_prints_a_usable_link(tmp_path: Path) -> None:
    config = tmp_path / "open.toml"
    config.write_text("[web]\nenabled = true\n")
    harness = Harness(tmp_path, web=WebSettings(enabled=True))
    result = CLI(harness)("--config", config, "web", "pair")

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == f"http://127.0.0.1:{harness.settings.api.port}/ui/"


def test_web_browsers_lists_and_forget_ends_a_session(tmp_path: Path) -> None:
    harness = secured(tmp_path)

    async def sign_in() -> str:
        async with harness.service() as service:
            return await service.sessions.sign_in("Firefox on Linux")

    token = asyncio.run(sign_in())
    cli = CLI(harness)
    config = config_file(tmp_path)
    listed = cli("--config", config, "web", "browsers", "--json")
    assert listed.exit_code == 0, listed.output
    [browser] = json.loads(listed.stdout)["browsers"]
    assert browser["label"] == "Firefox on Linux"
    assert "hash" not in browser
    assert token not in listed.stdout

    forgotten = cli("--config", config, "web", "forget", browser["id"], "--json")
    assert forgotten.exit_code == 0, forgotten.output
    assert json.loads(forgotten.stdout) == {"deleted": True}

    async def live() -> bool:
        async with harness.service() as service:
            return await service.sessions.is_live(token)

    assert not asyncio.run(live())


def test_web_open_puts_no_link_in_argv_and_its_file_is_0600_and_gone_afterwards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    harness = secured(tmp_path)
    cli = CLI(harness)
    opened: list[str] = []

    def fake_open(target: str) -> bool:
        opened.append(target)
        path = Path(urlparse(target).path)
        assert path.stat().st_mode & 0o777 == 0o600
        content = path.read_text()
        link = re.search(r"https?://[^\"'<> ]+", content)
        assert link is not None
        code = link.group(0).split("#", 1)[1]

        async def redeem() -> None:
            await harness.service().sessions.pair(code, "Test browser")

        asyncio.get_running_loop().create_task(redeem())
        return True

    monkeypatch.setattr("webbrowser.open", fake_open)
    result = cli("--config", config_file(tmp_path), "web", "open")

    assert result.exit_code == 0, result.output
    assert len(opened) == 1
    assert "http://" not in opened[0]
    assert "#" not in opened[0]
    assert "ui/pair#" not in " ".join(sys.argv)
    assert not any(one.is_file() for one in runtime.rglob("*"))


def test_web_browsers_prints_a_browser_label_as_text_not_markup(tmp_path: Path) -> None:
    harness = secured(tmp_path)

    async def sign_in() -> None:
        async with harness.service() as service:
            await service.sessions.sign_in("[red]x[/red]")

    asyncio.run(sign_in())
    cli = CLI(harness)
    listed = cli("--config", config_file(tmp_path), "web", "browsers")

    assert listed.exit_code == 0, listed.output
    assert "[red]x[/red]" in listed.stdout


def test_web_open_without_a_key_uses_the_one_address_api_host_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "open.toml"
    config.write_text('[api]\nhost = "192.0.2.10"\nport = 9999\n[web]\nenabled = true\n')
    harness = Harness(
        tmp_path,
        api=APISettings(host="192.0.2.10", port=9999),
        web=WebSettings(enabled=True),
    )
    opened: list[str] = []

    def fake_open(url: str) -> bool:
        opened.append(url)
        return True

    monkeypatch.setattr("webbrowser.open", fake_open)

    result = CLI(harness)("--config", config, "web", "open")

    assert result.exit_code == 0, result.output
    assert opened == ["http://192.0.2.10:9999/ui/"]


def test_without_xdg_runtime_dir_the_pair_file_is_in_a_private_temp_folder_and_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    harness = secured(tmp_path)
    cli = CLI(harness)
    opened: list[str] = []
    seen: list[Path] = []

    def fake_open(target: str) -> bool:
        opened.append(target)
        path = Path(urlparse(target).path)
        seen.append(path)
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        assert path.parent.parent == tmp_path
        link = re.search(r"https?://[^\"'<> ]+", path.read_text())
        assert link is not None
        code = link.group(0).split("#", 1)[1]

        async def redeem() -> None:
            await harness.service().sessions.pair(code, "Test browser")

        asyncio.get_running_loop().create_task(redeem())
        return True

    monkeypatch.setattr("webbrowser.open", fake_open)
    result = cli("--config", config_file(tmp_path), "web", "open")

    assert result.exit_code == 0, result.output
    assert len(opened) == 1
    assert len(seen) == 1
    assert not seen[0].exists()
    assert not seen[0].parent.exists()

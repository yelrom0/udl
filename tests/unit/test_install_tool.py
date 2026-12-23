# ruff: noqa: S603  (the test's own script, with a fake uv)
"""
------------------------
- test_install_tool.py -
------------------------

61.3: scripts/install-tool.sh installs udl as a uv tool on the packages in uv.lock. `uv tool
install` doesn't check the hashes in its constraints, so the script downloads and checks them first
and then installs from uv's cache alone. A fake uv writes down what it was asked.
"""

# System Imports
import json
import os
import subprocess
import sys
from pathlib import Path

# Package Imports
import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "install-tool.sh"

FAKE_UV = """#!{python}
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with Path(os.environ["CALLS"]).open("a") as calls:
    calls.write(json.dumps(args) + "\\n")
if " ".join(args).startswith(os.environ.get("FAILS", "nothing")):
    sys.exit(3)
if args[0] == "export":
    Path(args[args.index("-o") + 1]).write_text("idna==3.20 --hash=sha256:00\\n")
"""


class Install:
    def __init__(self, tmp_path: Path) -> None:
        self.calls_file = tmp_path / "calls.jsonl"
        self.tmp = tmp_path / "tmp"
        self.tmp.mkdir()
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        uv = bin_dir / "uv"
        uv.write_text(FAKE_UV.format(python=sys.executable))
        uv.chmod(0o755)
        self.env = {
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "CALLS": str(self.calls_file),
            "TMPDIR": str(self.tmp),
        }

    def __call__(self, *args: str, fails: str = "nothing") -> int:
        done = subprocess.run(
            [SCRIPT, *args], env={**self.env, "FAILS": fails}, cwd=self.tmp, check=False
        )
        return done.returncode

    @property
    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]


@pytest.fixture
def install(tmp_path: Path) -> Install:
    return Install(tmp_path)


def test_the_locked_packages_are_checked_before_udl_is_installed(install: Install) -> None:
    assert install() == 0

    export, venv, check, tool = install.calls
    assert export[:2] == ["export", "--locked"]
    assert "--no-hashes" not in export
    constraints = export[export.index("-o") + 1]
    assert venv[0] == "venv"
    assert check[:2] == ["pip", "install"]
    assert "--require-hashes" in check
    assert check[check.index("-r") + 1] == constraints
    assert check[check.index("--python") + 1] == venv[-1]
    assert tool[:2] == ["tool", "install"]
    # (Only what was just checked: nothing comes from the network any more.)
    assert "--offline" in tool
    # (The udl that is there is replaced, also when uv takes it for up to date.)
    assert "--reinstall" in tool
    assert tool[tool.index("--constraints") + 1] == constraints
    assert tool[tool.index("--editable") + 1] == ".[browser]"


def test_the_extras_and_uvs_own_options_are_passed_on(install: Install) -> None:
    assert install("browser,postgres", "--with", "../udl-example") == 0

    tool = install.calls[-1]
    assert tool[tool.index("--editable") + 1] == ".[browser,postgres]"
    assert tool[-2:] == ["--with", "../udl-example"]


def test_options_alone_keep_the_usual_extras(install: Install) -> None:
    assert install("--with", "../udl-example") == 0

    tool = install.calls[-1]
    assert tool[tool.index("--editable") + 1] == ".[browser]"
    assert tool[-2:] == ["--with", "../udl-example"]


@pytest.mark.parametrize("step", ["export", "venv", "pip install"])
def test_a_step_that_fails_stops_the_install(install: Install, step: str) -> None:
    """A wrong hash is `uv pip install` failing: the udl that was installed stays as it was."""
    assert install(fails=step) == 3

    assert " ".join(install.calls[-1]).startswith(step)


@pytest.mark.parametrize("fails", ["nothing", "pip install"])
def test_nothing_is_left_behind(install: Install, fails: str) -> None:
    install(fails=fails)

    assert list(install.tmp.iterdir()) == []

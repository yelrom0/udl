"""
----------------
- test_pins.py -
----------------

61.3: what runs in a build, in CI or in the image is pinned by hash, so a tag that is moved to other
code changes nothing here. Packages are pinned by the two lock files; this is the rest: GitHub
Actions, images, uv, pnpm, the build backend and the pre-commit hooks.
"""

# System Imports
import re
import tomllib
from collections.abc import Iterator
from pathlib import Path

# Package Imports
import pytest
import yaml
from packaging.requirements import Requirement
from pydantic import BaseModel, ConfigDict, Field

# Local Imports
from support import servers

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
CONTAINERFILE = ROOT / "Containerfile"

# The review workflow is pinned in a PR of its own (61.4): one that changes it gets no bot review.
UNPINNED_WORKFLOWS = {"claude-review.yml"}
# udl's own image: a deployment sets UDL_IMAGE to the build it wants.
OWN_IMAGE = "${UDL_IMAGE:-ghcr.io/yelrom0/udl:latest}"

ACTION = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}")
IMAGE = re.compile(r"[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}")


# ---------------------------------------------------------------------------------------------
# GitHub Actions
# ---------------------------------------------------------------------------------------------


class _Image(BaseModel):
    model_config = ConfigDict(extra="allow")

    image: str


class _Step(BaseModel):
    model_config = ConfigDict(extra="allow")

    uses: str | None = None
    options: dict[str, str | int | bool] = Field(default={}, alias="with")


class _Job(BaseModel):
    model_config = ConfigDict(extra="allow")

    uses: str | None = None
    steps: list[_Step] = []
    container: str | _Image | None = None
    services: dict[str, _Image] = {}


class _Workflow(BaseModel):
    model_config = ConfigDict(extra="allow")

    jobs: dict[str, _Job]

    def actions(self) -> Iterator[str]:
        for job in self.jobs.values():
            yield from (uses for uses in (job.uses, *(s.uses for s in job.steps)) if uses)

    def images(self) -> Iterator[str]:
        for job in self.jobs.values():
            if job.container is not None:
                yield job.container if isinstance(job.container, str) else job.container.image
            yield from (service.image for service in job.services.values())


def _workflow(path: Path) -> _Workflow:
    loaded = yaml.safe_load(path.read_text())
    # (PyYAML reads the unquoted `on` key as True.)
    loaded.pop(True, None)
    return _Workflow.model_validate(loaded)


def _workflows() -> list[Path]:
    return sorted(path for path in WORKFLOWS.iterdir() if path.name not in UNPINNED_WORKFLOWS)


@pytest.mark.parametrize("path", _workflows(), ids=lambda path: path.name)
def test_a_workflow_pins_its_actions_by_commit_and_names_the_release(path: Path) -> None:
    text = path.read_text()
    actions = [uses for uses in _workflow(path).actions() if not uses.startswith("./")]

    assert actions
    assert [uses for uses in actions if not ACTION.fullmatch(uses)] == []
    # (A commit says nothing to a reader, so its release stands beside it.)
    unnamed = [
        uses for uses in actions if not re.search(rf"{re.escape(uses)}  # v\d+\.\d+\.\d+\n", text)
    ]
    assert unnamed == []


@pytest.mark.parametrize("path", _workflows(), ids=lambda path: path.name)
def test_a_workflow_pins_the_images_it_runs_in(path: Path) -> None:
    assert [image for image in _workflow(path).images() if not IMAGE.fullmatch(image)] == []


@pytest.mark.parametrize(
    ("uses", "pinned"),
    [
        ("actions/checkout@v7", False),
        ("actions/checkout@v7.0.1", False),
        ("actions/checkout@main", False),
        ("actions/checkout@3d3c42e", False),
        ("actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1", True),
        ("docker://alpine:3", False),
    ],
)
def test_only_a_whole_commit_pins_an_action(uses: str, pinned: bool) -> None:
    assert bool(ACTION.fullmatch(uses)) is pinned


# ---------------------------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------------------------


def _containerfile_images() -> list[str]:
    """Every image the Containerfile takes anything from: its bases, what it copies out of, and
    the build frontend a `# syntax=` line would download."""
    text = CONTAINERFILE.read_text()
    stages = set(re.findall(r"^FROM\s.*\sAS\s+(\S+)", text, re.M | re.I))
    named = [
        *re.findall(r"^FROM\s+(?:--\S+\s+)*(\S+)", text, re.M | re.I),
        *re.findall(r"--from=(\S+)", text),
        *re.findall(r"^#\s*syntax=(\S+)", text, re.M),
    ]
    return [image for image in named if image not in stages]


def test_the_containerfile_pins_its_images_by_digest() -> None:
    images = _containerfile_images()

    assert images
    assert [image for image in images if not IMAGE.fullmatch(image)] == []


def test_the_deployment_pins_its_images_by_digest() -> None:
    compose = yaml.safe_load((ROOT / "deploy" / "compose.yaml").read_text())
    images = [_Image.model_validate(service).image for service in compose["services"].values()]

    assert OWN_IMAGE in images
    others = [image for image in images if image != OWN_IMAGE]
    assert others
    assert [image for image in others if not IMAGE.fullmatch(image)] == []


@pytest.mark.parametrize("server", [servers.POSTGRES, servers.MONGODB], ids=lambda s: s.image)
def test_the_tests_database_servers_are_pinned_by_digest(server: servers.Server) -> None:
    assert IMAGE.fullmatch(server.image)


# ---------------------------------------------------------------------------------------------
# uv, pnpm, the build backend and the hooks
# ---------------------------------------------------------------------------------------------


def _image_version(name: str) -> str:
    [version] = {
        image.partition("@")[0].rpartition(":")[2]
        for image in _containerfile_images()
        if image.partition(":")[0] == name
    }
    return version


def test_ci_installs_the_images_uv_checked_against_its_hash() -> None:
    installs = [
        step.options
        for path in _workflows()
        for job in _workflow(path).jobs.values()
        for step in job.steps
        if (step.uses or "").startswith("astral-sh/setup-uv@")
    ]

    assert installs
    for options in installs:
        assert options.get("version") == _image_version("ghcr.io/astral-sh/uv")
        assert re.fullmatch(r"[0-9a-f]{64}", str(options.get("checksum")))


class _Locked(BaseModel):
    model_config = ConfigDict(extra="allow")

    version: str


class _Resolution(BaseModel):
    integrity: str = ""


class _Package(BaseModel):
    model_config = ConfigDict(extra="allow")

    resolution: _Resolution


class _Importer(BaseModel):
    model_config = ConfigDict(extra="allow")

    tools: dict[str, _Locked] = Field(alias="packageManagerDependencies")


class _ToolLock(BaseModel):
    """The first document of pnpm-lock.yaml: pnpm itself. pnpm refuses to switch to one whose
    bytes don't match (it doesn't look at a `+sha512…` in `packageManager`)."""

    model_config = ConfigDict(extra="allow")

    importers: dict[str, _Importer]
    packages: dict[str, _Package]


def test_pnpm_is_the_same_locked_version_everywhere() -> None:
    web = ROOT / "web"
    manager = re.search(r'"packageManager": "pnpm@([\d.]+)"', (web / "package.json").read_text())
    assert manager
    lock = _ToolLock.model_validate(
        next(iter(yaml.safe_load_all((web / "pnpm-lock.yaml").read_text())))
    )

    assert lock.importers["."].tools["pnpm"].version == manager[1]
    assert f"pnpm@{manager[1]}" in lock.packages
    assert all(p.resolution.integrity.startswith("sha512-") for p in lock.packages.values())
    assert _image_version("ghcr.io/pnpm/pnpm") == manager[1]


def _apt_problems(text: str) -> list[str]:
    """What is wrong with the Containerfile's use of apt: none from a Debian snapshot, or a
    package not named with its exact version, or package lists left behind."""
    problems: list[str] = []
    if "apt-get" not in text:
        return problems
    if not re.search(r"https://snapshot\.debian\.org/archive/debian/\d{8}T\d{6}Z/", text):
        problems.append("apt-get without a fixed Debian snapshot archive")
    if not re.search(r"\[signed-by=/usr/share/keyrings/debian-archive-keyring\.gpg\]", text):
        problems.append("the snapshot source is not checked by Debian's archive keyring")
    for url in re.findall(r"(?<![\w.])deb\s+(?:\[[^\]]*\]\s+)?(\S+)", text):
        if not re.fullmatch(r"https://snapshot\.debian\.org/archive/debian/\d{8}T\d{6}Z/", url):
            problems.append(f"an apt source is not the fixed Debian snapshot: {url}")
    for line in text.splitlines():
        match = re.search(r"apt-get\s+install\b(.*)", line)
        if not match:
            continue
        rest = match.group(1).split("&&")[0].split("\\")[0]
        packages = [token for token in rest.split() if not token.startswith("-")]
        if not packages or any("=" not in package for package in packages):
            problems.append(f"an apt-get install is not pinned by version: {line.strip()}")
    if not re.search(r"rm\s+-rf?\s+[^\n]*/var/lib/apt/lists", text):
        problems.append("package lists are left in the image")
    if not re.search(r"rm\s+-rf?\s+[^\n]*/var/cache/apt/archives", text):
        problems.append("package archives are left in the image")
    return problems


@pytest.mark.parametrize(
    ("line", "bad"),
    [
        ("RUN apt-get install -y openssh-client", True),
        ("RUN apt-get install -y openssh-client=1:10.0p1-7+deb13u4", False),
    ],
)
def test_an_unpinned_apt_line_still_fails(line: str, bad: bool) -> None:
    text = (
        "RUN echo 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] "
        "https://snapshot.debian.org/archive/debian/20261201T000000Z/ trixie main' "
        "> /etc/apt/sources.list \\\n"
        f" && {line} \\\n"
        " && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*\n"
    )

    problems = _apt_problems(text)

    assert any("not pinned by version" in problem for problem in problems) is bad


@pytest.mark.parametrize(
    ("extra", "bad"),
    [
        ("", False),
        (
            ' && echo "deb http://deb.debian.org/debian trixie main"'
            " > /etc/apt/sources.list.d/extra.list",
            True,
        ),
    ],
)
def test_another_apt_source_beside_the_snapshot_fails(extra: str, bad: bool) -> None:
    text = (
        "RUN echo 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] "
        "https://snapshot.debian.org/archive/debian/20261201T000000Z/ trixie main' "
        "> /etc/apt/sources.list \\\n"
        " && apt-get install -y openssh-client=1:10.0p1-7+deb13u4 \\\n"
        " && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*"
        f"{extra}\n"
    )

    problems = _apt_problems(text)

    assert any("fixed Debian snapshot" in problem for problem in problems) is bad


def test_an_apt_line_not_from_a_snapshot_fails() -> None:
    text = (
        "RUN echo 'deb [signed-by=/usr/share/keyrings/debian-archive-keyring.gpg] "
        "http://deb.debian.org/debian trixie main' > /etc/apt/sources.list \\\n"
        " && apt-get install -y openssh-client=1:10.0p1-7+deb13u4 \\\n"
        " && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*\n"
    )

    problems = _apt_problems(text)

    assert any("fixed Debian snapshot" in problem for problem in problems)


def test_the_containerfile_installs_nothing_outside_the_lock_files() -> None:
    text = CONTAINERFILE.read_text()

    assert re.findall(r"npm install --global.*|pip install.*|curl .*", text) == []
    assert _apt_problems(text) == []


def test_the_runtime_installs_the_ssh_client_from_a_pinned_snapshot() -> None:
    text = CONTAINERFILE.read_text()

    assert "https://snapshot.debian.org/archive/debian/" in text
    assert "openssh-client=1:10.0p1-7+deb13u4" in text
    assert "ssh -V" in text


def test_the_runtime_installs_git_from_the_same_pinned_snapshot() -> None:
    text = CONTAINERFILE.read_text()

    assert "openssh-client=1:10.0p1-7+deb13u4" in text
    assert "git=1:2.47.3-0+deb13u1" in text
    assert "git --version" in text


def test_uv_builds_udl_itself() -> None:
    """uv builds a `uv_build` project without downloading the backend when its own version is in
    the range, and `uv.lock` doesn't cover a backend that is downloaded."""
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    [backend] = [Requirement(text) for text in data["build-system"]["requires"]]

    assert data["build-system"]["build-backend"] == "uv_build"
    assert backend.name == "uv_build"
    assert backend.specifier.contains(_image_version("ghcr.io/astral-sh/uv"))


class _Hooks(BaseModel):
    model_config = ConfigDict(extra="allow")

    repo: str


class _PreCommit(BaseModel):
    repos: list[_Hooks]


def test_the_pre_commit_hooks_are_this_repos_own() -> None:
    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())

    assert {hooks.repo for hooks in _PreCommit.model_validate(config).repos} == {"local"}

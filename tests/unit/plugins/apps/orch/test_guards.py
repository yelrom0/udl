"""Guards (62.4): one model for a push's gate and named checks, and old records read as guards."""

# Package Imports
import pytest
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from pydantic import ValidationError

from udl.interfaces.api.app import validation_error_response

# Local Imports
from udl.plugins.apps.orch.models import Guard
from udl.plugins.apps.orch.models import Guard as GuardData
from udl.plugins.apps.orch.models import Project as ProjectData
from udl.plugins.apps.orch.models import Repo as RepoData
from udl.plugins.apps.orch.records import Project as ProjectRecord
from udl.plugins.apps.orch.records import Repo as RepoRecord


def a_guard(value: object) -> GuardData:
    assert isinstance(value, GuardData)
    return value


def test_a_container_guard_keeps_its_image_and_needs_one() -> None:
    guard = GuardData(command=["make", "check"], run_in="container", image="python:3.12")
    assert (guard.run_in, guard.image) == ("container", "python:3.12")
    with pytest.raises(ValidationError, match="image"):
        GuardData(command=["make"], run_in="container")
    with pytest.raises(ValidationError, match="image"):
        GuardData(command=["make"], run_in="container", image="   ")
    with pytest.raises(ValidationError, match="image"):
        GuardData(command=["make"], image="python:3.12")


def test_a_guard_has_sensible_defaults() -> None:
    guard = GuardData(command=["make", "check"], title="Check")

    assert guard.command == ["make", "check"]
    assert guard.title == "Check"
    assert guard.on == "push"
    assert guard.required is True
    assert guard.paths == []
    assert guard.step == 1
    assert guard.within is None
    assert guard.memory is None
    assert guard.env == {}
    assert guard.run_in is None


def test_a_guards_command_is_an_argv() -> None:
    with pytest.raises(ValidationError):
        GuardData(command=["make check"])


@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "my_secret", "DB_PASSWORD", "API_KEY", "AUTH"])
def test_a_guard_refuses_an_environment_name_that_looks_like_a_secret(name: str) -> None:
    with pytest.raises(ValidationError) as caught:
        GuardData(command=["make"], env={name: "value"})
    assert "secret" in str(caught.value).lower()


@pytest.mark.parametrize("name", ["CI", "HOME", "PATH"])
def test_a_guard_refuses_an_environment_name_udl_sets_itself(name: str) -> None:
    with pytest.raises(ValidationError) as caught:
        GuardData(command=["make"], env={name: "x"})
    assert name in str(caught.value)


def test_a_guard_takes_plain_environment_values() -> None:
    guard = GuardData(command=["make"], env={"NODE_ENV": "test", "PYTHONUNBUFFERED": "1"})

    assert guard.env == {"NODE_ENV": "test", "PYTHONUNBUFFERED": "1"}


def test_a_guard_can_ask_for_a_later_step_and_a_limit() -> None:
    guard = GuardData(command=["make"], step=2, within=20, memory=1024)

    assert (guard.step, guard.within, guard.memory) == (2, 20, 1024)


def test_a_repo_reads_an_old_gate_and_checks_as_guards() -> None:
    old = {
        "project": "udl",
        "name": "udl",
        "github": "yelrom0/udl",
        "account": "github:yelrom0",
        "gate": ["make", "check"],
        "checks": {"unit": ["make", "test-unit"], "e2e": ["make", "e2e"]},
    }
    for kind in (RepoData, RepoRecord):
        found = kind.model_validate(old)
        assert set(found.guards) == {"gate", "unit", "e2e"}
        assert a_guard(found.guards["gate"]).command == ["make", "check"]
        assert a_guard(found.guards["gate"]).on == "push"
        assert a_guard(found.guards["gate"]).required is True
        assert a_guard(found.guards["unit"]).on == "request"
        assert a_guard(found.guards["e2e"]).command == ["make", "e2e"]
        dumped = found.model_dump()
        assert "guards" in dumped
        if kind is RepoRecord:
            assert "gate" not in dumped
            assert "checks" not in dumped
        assert kind.model_validate(dumped).guards == found.guards


def test_a_repo_reads_an_old_record_with_only_a_gate() -> None:
    found = RepoRecord.model_validate(
        {
            "project": "udl",
            "name": "udl",
            "github": "yelrom0/udl",
            "account": "github:yelrom0",
            "gate": ["pytest"],
        }
    )

    assert list(found.guards) == ["gate"]
    assert a_guard(found.guards["gate"]).command == ["pytest"]


def test_a_repo_reads_an_old_record_with_only_checks() -> None:
    found = RepoRecord.model_validate(
        {
            "project": "udl",
            "name": "udl",
            "github": "yelrom0/udl",
            "account": "github:yelrom0",
            "checks": {"unit": ["pytest"]},
        }
    )

    assert set(found.guards) == {"gate", "unit"}
    assert a_guard(found.guards["gate"]).command == ["make", "check"]
    assert a_guard(found.guards["unit"]).on == "request"


def test_a_repo_reads_an_old_record_with_neither_as_its_default_gate() -> None:
    found = RepoRecord.model_validate(
        {
            "project": "udl",
            "name": "udl",
            "github": "yelrom0/udl",
            "account": "github:yelrom0",
        }
    )

    assert a_guard(found.guards["gate"]).command == ["make", "check"]
    assert a_guard(found.guards["gate"]).on == "push"


def test_a_repo_keeps_its_old_names_reading_and_writing() -> None:
    found = RepoData.model_validate(
        {
            "project": "udl",
            "name": "udl",
            "github": "yelrom0/udl",
            "account": "github:yelrom0",
            "gate": ["pytest"],
            "checks": {"unit": ["pytest", "tests/unit"]},
        }
    )

    gate_guard = found.guards["gate"]
    assert isinstance(gate_guard, Guard)
    assert gate_guard.command == ["pytest"]
    unit_guard = found.guards["unit"]
    assert isinstance(unit_guard, Guard)
    assert (unit_guard.on, unit_guard.command) == ("request", ["pytest", "tests/unit"])


def test_a_repo_refuses_an_old_check_named_gate() -> None:
    with pytest.raises(ValidationError):
        RepoData.model_validate(
            {
                "project": "udl",
                "name": "udl",
                "github": "yelrom0/udl",
                "account": "github:yelrom0",
                "checks": {"gate": ["make"]},
            }
        )


def test_a_project_holds_guards_for_all_its_repos() -> None:
    project = ProjectData(
        name="udl",
        title="udl",
        guards={"format": GuardData(command=["ruff", "format", "--check", "."])},
    )
    assert project.guards["format"].command == ["ruff", "format", "--check", "."]
    stored = ProjectRecord.model_validate(project.model_dump())
    assert a_guard(stored.guards["format"]).command == ["ruff", "format", "--check", "."]


"""Guards (62.4), beside test_guards.py: switching off, removing, and what `env` takes."""

# Package Imports

# Local Imports
REPO = {"project": "udl", "name": "udl", "github": "acme/widgets", "account": "github:work"}


@pytest.mark.parametrize("kind", [RepoData, RepoRecord], ids=["shape", "record"])
def test_a_repo_switches_a_projects_guard_off(kind: type[RepoData] | type[RepoRecord]) -> None:
    repo = kind.model_validate({**REPO, "guards": {"format": "off"}})

    assert repo.guards == {"format": "off"}
    assert kind.model_validate(repo.model_dump(mode="json")).guards == {"format": "off"}


def test_a_project_has_no_guard_to_switch_off() -> None:
    with pytest.raises(ValidationError):
        ProjectData.model_validate({"name": "udl", "title": "udl", "guards": {"format": "off"}})


def test_a_guard_that_is_off_keeps_its_settings() -> None:
    guard = Guard(command=["make", "e2e"], step=5, enabled=False)

    assert (guard.enabled, guard.command, guard.step) == (False, ["make", "e2e"], 5)
    assert Guard(command=["make"]).enabled is True


@pytest.mark.parametrize("kind", [RepoData, RepoRecord], ids=["shape", "record"])
def test_a_removed_gate_does_not_come_back(kind: type[RepoData] | type[RepoRecord]) -> None:
    repo = kind.model_validate({**REPO, "guards": {}})

    assert repo.guards == {}


@pytest.mark.parametrize(
    "name",
    [
        "APIKEY",
        "GITHUB_PAT",
        "GH_TOKENS",
        "githubToken",
        "PGPASSWORD",
        "DB_PWD",
        "SSH_PASSPHRASE",
        "aws-secret-access-key",
    ],
)
def test_more_names_that_look_like_a_secret(name: str) -> None:
    with pytest.raises(ValidationError, match="looks like a secret"):
        Guard(command=["make"], env={name: "hunter2-value"})


@pytest.mark.parametrize("name", ["NODE_ENV", "KEYBOARD", "COMPASS", "XDG_SESSION_TYPE"])
def test_names_that_only_look_a_little_like_one(name: str) -> None:
    assert Guard(command=["make"], env={name: "1"}).env == {name: "1"}


@pytest.mark.parametrize(
    "value",
    ["postgres://udl:hunter2-value@db/udl", "ghp_" + "a" * 36],
    ids=["a login in an address", "a token's shape"],
)
def test_a_value_that_holds_a_secret_is_refused(value: str) -> None:
    with pytest.raises(ValidationError, match="secret"):
        Guard(command=["make"], env={"TARGET": value})


@pytest.mark.parametrize(
    "env",
    [{"API_TOKEN": "hunter2-value"}, {"TARGET": "postgres://udl:hunter2-value@db/udl"}],
    ids=["by its name", "by its value"],
)
def test_a_refusal_never_repeats_the_value(env: dict[str, str]) -> None:
    with pytest.raises(ValidationError) as caught:
        Guard(command=["make"], env=env)

    assert "hunter2-value" not in str(caught.value)


@pytest.mark.parametrize("within", [0, -1, 1441])
def test_a_time_limit_is_between_a_minute_and_a_day(within: int) -> None:
    with pytest.raises(ValidationError):
        Guard(command=["make"], within=within)


def test_a_memory_limit_is_more_than_nothing() -> None:
    with pytest.raises(ValidationError):
        Guard(command=["make"], memory=0)


def test_the_apis_422_answer_never_repeats_a_secret_env_value() -> None:
    app = FastAPI()

    async def refuse(_request: Request, error: Exception) -> Response:
        assert isinstance(error, RequestValidationError)
        return validation_error_response(error)

    app.add_exception_handler(RequestValidationError, refuse)

    @app.post("/guards")
    def set_guard(guard: GuardData) -> dict[str, object]:
        return {"ok": guard.enabled}

    client = TestClient(app)
    for env in ({"TARGET": "postgres://udl:hunter2-value@db/udl"}, {"API_TOKEN": "hunter2-value"}):
        answer = client.post("/guards", json={"command": ["make"], "env": env})
        assert answer.status_code == 422
        assert "hunter2-value" not in answer.text


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        (ProjectData, {"name": "udl", "title": "udl"}),
        (ProjectRecord, {"name": "udl", "title": "udl"}),
        (
            RepoData,
            {"project": "udl", "name": "udl", "github": "acme/x", "account": "github:work"},
        ),
        (
            RepoRecord,
            {"project": "udl", "name": "udl", "github": "acme/x", "account": "github:work"},
        ),
    ],
    ids=["project", "project record", "repo", "repo record"],
)
def test_a_refusal_from_inside_never_repeats_the_value(
    kind: type[ProjectData] | type[ProjectRecord] | type[RepoData] | type[RepoRecord],
    fields: dict[str, str],
) -> None:
    guard = {"command": ["make"], "env": {"API_TOKEN": "hunter2-value"}}

    with pytest.raises(ValidationError) as caught:
        kind.model_validate({**fields, "guards": {"check": guard}})

    assert "hunter2-value" not in str(caught.value)


def test_a_project_names_the_guard_files_and_a_change_matches_them() -> None:
    from udl.plugins.apps.orch.guard_plan import matches
    from udl.plugins.apps.orch.models import DEFAULT_GUARD_FILES, Project

    project = Project(name="udl", title="udl")
    assert project.guard_files == list(DEFAULT_GUARD_FILES)
    assert matches(project.guard_files, ["Makefile"])
    assert matches(project.guard_files, [".github/workflows/ci.yml"])
    assert not matches(project.guard_files, ["src/udl/core.py"])


def test_a_repo_or_project_may_set_the_container_and_a_guards_own_value_wins() -> None:
    from udl.plugins.apps.orch.guard_plan import effective_run_in

    project = ProjectRecord(
        name="p",
        title="p",
        run_in="container",
        image="proj:1",
        guards={"a": GuardData(command=["make"])},
    )
    repo = RepoRecord(
        project="p",
        name="r",
        github="o/r",
        account="github:o",
        run_in="container",
        image="repo:1",
        guards={"b": GuardData(command=["make"], run_in="host")},
    )
    assert effective_run_in(GuardData(command=["make"]), project, repo) == ("container", "repo:1")
    own = repo.guards["b"]
    assert isinstance(own, GuardData)
    assert effective_run_in(own, project, repo) == ("host", None)
    plain = RepoRecord(project="p", name="r2", github="o/r2", account="github:o")
    assert effective_run_in(GuardData(command=["make"]), project, plain) == ("container", "proj:1")


def test_service_names_are_plain_and_do_not_collide() -> None:
    from udl.plugins.apps.orch.models import Guard

    service = {
        "image": "postgres@sha256:" + "a" * 64,
        "port": 5432,
        "ready": ["true"],
    }
    with pytest.raises(ValidationError, match="service name"):
        Guard.model_validate(
            {
                "command": ["true"],
                "run_in": "container",
                "image": "python@sha256:" + "b" * 64,
                "services": {"Bad_Name": service},
            }
        )

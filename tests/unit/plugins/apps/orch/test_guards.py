"""Guards (62.4): one model for a push's gate and named checks, and old records read as guards."""

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.plugins.apps.orch.models import Guard as GuardData
from udl.plugins.apps.orch.models import Project as ProjectData
from udl.plugins.apps.orch.models import Repo as RepoData
from udl.plugins.apps.orch.records import Guard as GuardRecord
from udl.plugins.apps.orch.records import Project as ProjectRecord
from udl.plugins.apps.orch.records import Repo as RepoRecord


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
    assert guard.run_in == "host"


def test_a_guards_command_is_an_argv() -> None:
    with pytest.raises(ValidationError):
        GuardData(command=["make check"])


@pytest.mark.parametrize("name", ["GITHUB_TOKEN", "my_secret", "DB_PASSWORD", "API_KEY", "AUTH"])
def test_a_guard_refuses_an_environment_name_that_looks_like_a_secret(name: str) -> None:
    with pytest.raises(ValidationError) as caught:
        GuardData(command=["make"], env={name: "value"})
    assert "secret" in str(caught.value).lower()


def test_a_guard_takes_plain_environment_values() -> None:
    guard = GuardData(command=["make"], env={"CI": "1", "PYTHONUNBUFFERED": "1"})

    assert guard.env == {"CI": "1", "PYTHONUNBUFFERED": "1"}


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
        assert found.guards["gate"].command == ["make", "check"]
        assert found.guards["gate"].on == "push"
        assert found.guards["gate"].required is True
        assert found.guards["unit"].on == "request"
        assert found.guards["e2e"].command == ["make", "e2e"]
        dumped = found.model_dump()
        assert "gate" not in dumped
        assert "checks" not in dumped
        assert "guards" in dumped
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
    assert found.guards["gate"].command == ["pytest"]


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
    assert found.guards["gate"].command == ["make", "check"]
    assert found.guards["unit"].on == "request"


def test_a_repo_reads_an_old_record_with_neither_as_its_default_gate() -> None:
    found = RepoRecord.model_validate(
        {
            "project": "udl",
            "name": "udl",
            "github": "yelrom0/udl",
            "account": "github:yelrom0",
        }
    )

    assert found.guards["gate"].command == ["make", "check"]
    assert found.guards["gate"].on == "push"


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

    assert found.gate == ["pytest"]
    assert found.checks == {"unit": ["pytest", "tests/unit"]}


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


def test_a_guard_record_and_model_share_the_same_shape() -> None:
    assert GuardRecord is GuardData


def test_a_project_holds_guards_for_all_its_repos() -> None:
    project = ProjectData(
        name="udl",
        title="udl",
        guards={
            "format": GuardData(command=["ruff", "format", "--check", "."]),
            "old": "off",
        },
    )
    format_guard = project.guards["format"]
    assert isinstance(format_guard, GuardData)
    assert format_guard.command == ["ruff", "format", "--check", "."]
    assert project.guards["old"] == "off"
    stored = ProjectRecord.model_validate(project.model_dump())
    stored_guard = stored.guards["format"]
    assert isinstance(stored_guard, GuardData)
    assert stored_guard.command == ["ruff", "format", "--check", "."]

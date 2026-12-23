"""
------------------
- test_config.py -
------------------

The [hub] table and the node's role: a standalone udl (the default) or a hub; the hub's own
database; its public URL (file-only); and the workspace database URL template.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest
from pydantic import ValidationError

# Local Imports
from udl.config import Settings, data_dir
from udl.hub.config import HubSettings, NodeRole, OAuthRegistration, schema_name, workspace_url


def test_the_hub_is_off_by_default_and_the_node_is_standalone(isolated_user_dirs: Path) -> None:
    settings = Settings()

    assert settings.hub.enabled is False
    assert settings.hub.role is NodeRole.STANDALONE
    assert settings.hub.public_url is None


def test_a_hub_is_a_node_with_hub_enabled() -> None:
    settings = Settings.model_validate({"hub": {"enabled": True}})

    assert settings.hub.enabled is True
    assert settings.hub.role is NodeRole.HUB


def test_the_hub_database_defaults_to_its_own_sqlite_file(isolated_user_dirs: Path) -> None:
    hub = HubSettings()

    assert len(hub.db) == 1
    connection = hub.db[0]
    assert (connection.name, connection.plugin, connection.primary) == ("hub", "sqlite", True)
    assert connection.url == f"sqlite:///{data_dir() / 'hub.db'}"


def test_the_hub_database_is_a_list_of_connections_like_db() -> None:
    settings = Settings.model_validate(
        {
            "hub": {
                "enabled": True,
                "db": [
                    {
                        "name": "hub",
                        "plugin": "postgres",
                        "url": "postgresql://udl@db/udl",
                        "primary": True,
                    }
                ],
            }
        }
    )

    assert [(c.name, c.plugin, c.url) for c in settings.hub.db] == [
        ("hub", "postgres", "postgresql://udl@db/udl")
    ]


def test_the_hub_database_follows_the_database_connection_rules() -> None:
    with pytest.raises(ValidationError, match="duplicate connection name 'hub'"):
        HubSettings.model_validate(
            {
                "db": [
                    {"name": "hub", "plugin": "sqlite", "url": "sqlite:///a.db"},
                    {"name": "hub", "plugin": "sqlite", "url": "sqlite:///b.db"},
                ]
            }
        )

    with pytest.raises(ValidationError, match="more than one primary connection"):
        HubSettings.model_validate(
            {
                "db": [
                    {"name": "a", "plugin": "sqlite", "url": "sqlite:///a.db", "primary": True},
                    {"name": "b", "plugin": "sqlite", "url": "sqlite:///b.db", "primary": True},
                ]
            }
        )


def test_the_public_url_is_a_http_url_and_is_file_only() -> None:
    hub = HubSettings.model_validate({"public_url": "https://hub.example.com"})

    assert hub.public_url is not None
    assert str(hub.public_url) == "https://hub.example.com/"
    schema = HubSettings.model_json_schema()["properties"]["public_url"]
    assert schema["fileOnly"] is True

    with pytest.raises(ValidationError):
        HubSettings.model_validate({"public_url": "not a url"})


def test_the_workspace_database_template_defaults_to_sqlite_files(isolated_user_dirs: Path) -> None:
    hub = HubSettings()

    assert hub.workspace_db == f"sqlite:///{data_dir() / 'workspaces' / '{workspace}.db'}"
    assert (
        workspace_url(hub.workspace_db, "acme-corp")
        == f"sqlite:///{data_dir() / 'workspaces' / 'acme-corp.db'}"
    )


def test_a_workspace_database_template_must_name_the_workspace() -> None:
    with pytest.raises(ValidationError, match=r"\{workspace\}"):
        HubSettings.model_validate({"workspace_db": "sqlite:///workspaces.db"})


def test_a_workspace_name_in_a_schema_turns_hyphens_into_underscores() -> None:
    assert schema_name("acme-corp") == "acme_corp"
    assert schema_name("acme") == "acme"
    assert (
        workspace_url("postgresql://udl@db/udl?udl_schema=ws_{workspace}", "acme-corp")
        == "postgresql://udl@db/udl?udl_schema=ws_acme_corp"
    )


def test_a_workspace_name_elsewhere_in_the_template_keeps_its_hyphens() -> None:
    assert (
        workspace_url("mongodb://db/udl_{workspace}", "acme-corp") == "mongodb://db/udl_acme-corp"
    )
    assert (
        workspace_url("sqlite:///data/{workspace}.db?mode=rwc", "acme-corp")
        == "sqlite:///data/acme-corp.db?mode=rwc"
    )
    assert (
        workspace_url(
            "postgresql://udl@db/udl?application_name=udl-{workspace}&udl_schema=ws_{workspace}",
            "acme-corp",
        )
        == "postgresql://udl@db/udl?application_name=udl-acme-corp&udl_schema=ws_acme_corp"
    )


def test_oauth_registration_defaults_to_open_and_can_be_admin_approval_or_closed() -> None:
    assert HubSettings().oauth.registration is OAuthRegistration.OPEN
    assert (
        HubSettings.model_validate({"oauth": {"registration": "admin_approval"}}).oauth.registration
        is OAuthRegistration.ADMIN_APPROVAL
    )
    assert (
        HubSettings.model_validate({"oauth": {"registration": "closed"}}).oauth.registration
        is OAuthRegistration.CLOSED
    )
    with pytest.raises(ValidationError):
        HubSettings.model_validate({"oauth": {"registration": "anyone"}})


def test_oauth_is_on_by_default_and_can_be_disabled() -> None:
    assert HubSettings().oauth.enabled is True
    assert HubSettings.model_validate({"oauth": {"enabled": False}}).oauth.enabled is False

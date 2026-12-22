"""
------------------
- test_secrets.py -
------------------

Secrets per workspace (31.3): NamespacedStore wraps the hub's store and keeps each workspace's
secrets under `ws/<workspace>/`, lists only its own with the prefix taken off, and refuses a
reference that tries to leave its namespace; a workspace's 1Password resolver reads only its
own allowed vaults, its token is in its own namespace, and one workspace's config and secrets
status show nothing of another's.
"""

# System Imports
import tomllib
from pathlib import Path

# Package Imports
import pytest
from pydantic import SecretStr, ValidationError

# Local Imports
from support.clock import FakeClock
from support.engine import registry, settings
from udl.config import AutomationsSettings, OnePasswordSettings, SecretsSettings, Settings
from udl.core.models import GetConfigRequest
from udl.errors import ConfigError
from udl.hub.config import HubSettings, WorkspaceOnePasswordSettings, WorkspaceSettings
from udl.hub.init import config_lines, init_hub
from udl.hub.records import Workspace
from udl.hub.secrets import NamespacedStore
from udl.hub.services import WorkspaceServices
from udl.plugins.databases.sqlite import SQLitePlugin
from udl.plugins.registry import DATABASES, SECRET_RESOLVERS, PluginRegistry
from udl.plugins.secrets.base import SecretRef
from udl.plugins.secrets.memory import MemorySecretStore
from udl.plugins.secrets.models import GetSecretsStatusRequest
from udl.plugins.secrets.onepassword import TOKEN_REF, OnePasswordResolver
from udl.plugins.secrets.resolvers import ResolverHealth, ResolvingStore, SecretResolver


def memory() -> tuple[MemorySecretStore, SecretsSettings]:
    config = SecretsSettings(store="memory")
    return MemorySecretStore(config), config


async def test_a_workspace_keeps_its_secrets_under_its_prefix() -> None:
    base, _ = memory()
    a = NamespacedStore(base, "a")

    await a.set(SecretRef("accounts/1/token"), SecretStr("one"))

    found = await base.get(SecretRef("ws/a/accounts/1/token"))
    assert found is not None
    assert found.get_secret_value() == "one"
    assert await a.get(SecretRef("accounts/1/token")) is not None


async def test_a_cannot_read_b_secrets_by_any_reference() -> None:
    base, _ = memory()
    a = NamespacedStore(base, "a")
    b = NamespacedStore(base, "b")
    await a.set(SecretRef("token"), SecretStr("a-secret"))
    await b.set(SecretRef("token"), SecretStr("b-secret"))

    found_b = await b.get(SecretRef("token"))
    found_a = await a.get(SecretRef("token"))
    assert found_b is not None
    assert found_b.get_secret_value() == "b-secret"
    assert found_a is not None
    assert found_a.get_secret_value() == "a-secret"
    for ref in (
        SecretRef("ws/a/token"),
        SecretRef("ws/b/token"),
        SecretRef.model_construct(".."),
        SecretRef.model_construct("/abs"),
        SecretRef.model_construct("a/../b"),
    ):
        with pytest.raises(ConfigError):
            await a.get(ref)
        with pytest.raises(ConfigError):
            await a.set(ref, SecretStr("x"))
        with pytest.raises(ConfigError):
            await a.delete(ref)
        with pytest.raises(ConfigError):
            await a.delete_prefix(ref)


async def test_listing_answers_only_the_workspace_own_with_the_prefix_taken_off() -> None:
    base, _ = memory()
    a = NamespacedStore(base, "a")
    b = NamespacedStore(base, "b")
    await a.set(SecretRef("one"), SecretStr("1"))
    await b.set(SecretRef("two"), SecretStr("2"))
    await a.set(SecretRef("nested/three"), SecretStr("3"))

    assert {str(ref) for ref in await a.list()} == {"one", "nested/three"}
    assert {str(ref) for ref in await b.list()} == {"two"}


async def test_deleting_a_prefix_stays_in_the_namespace() -> None:
    base, _ = memory()
    a = NamespacedStore(base, "a")
    b = NamespacedStore(base, "b")
    await a.set(SecretRef("accounts/1/token"), SecretStr("a1"))
    await b.set(SecretRef("accounts/1/token"), SecretStr("b1"))

    assert await a.delete_prefix(SecretRef("accounts/1")) == 1
    assert await a.get(SecretRef("accounts/1/token")) is None
    assert await b.get(SecretRef("accounts/1/token")) is not None


def test_the_workspace_onepassword_table_is_file_only() -> None:
    hub = HubSettings.model_validate(
        {"workspaces": {"a": {"onepassword": {"vaults": ["Vault A"]}}}}
    )

    assert hub.workspaces["a"].onepassword.vaults == ["Vault A"]
    schema = HubSettings.model_json_schema()
    workspace = schema["$defs"]["WorkspaceSettings"]
    # (vaults is a nested model's field, checked through WorkspaceOnePasswordSettings.)
    assert WorkspaceSettings.model_json_schema()["properties"]["onepassword"]
    assert (
        WorkspaceOnePasswordSettings.model_json_schema()["properties"]["vaults"]["fileOnly"] is True
    )
    assert workspace


def test_the_workspace_onepassword_table_refuses_a_bad_type() -> None:
    with pytest.raises(ValidationError):
        HubSettings.model_validate({"workspaces": {"a": {"onepassword": {"vaults": "nope"}}}})


def hub_settings(
    tmp_path: Path, workspaces: dict[str, dict[str, object]] | None = None
) -> HubSettings:
    return HubSettings.model_validate(
        {
            "enabled": True,
            "db": [
                {
                    "name": "hub",
                    "plugin": "sqlite",
                    "url": f"sqlite:///{tmp_path / 'hub.db'}",
                    "primary": True,
                }
            ],
            "workspace_db": f"sqlite:///{tmp_path / 'workspaces' / '{workspace}.db'}",
            "workspaces": workspaces or {},
        }
    )


def settings_for(
    tmp_path: Path, hub: HubSettings, *, secrets: SecretsSettings | None = None
) -> Settings:
    return settings(
        tmp_path,
        hub=hub,
        secrets=secrets or SecretsSettings(store="memory"),
        automations=AutomationsSettings(scripts_dir=tmp_path / "scripts"),
    )


class FakeOp(SecretResolver):
    """An `op` resolver that resolves without the `op` binary, and is on when [secrets.onepassword]
    says so."""

    scheme = "op"

    @property
    def enabled(self) -> bool:
        return self.settings.onepassword.enabled

    @property
    def settings_table(self) -> str:
        return "onepassword"

    async def resolve(self, reference: str) -> SecretStr:
        return SecretStr(f"resolved:{reference}")

    async def check(self) -> ResolverHealth:
        return ResolverHealth(ok=True, vaults=list(self.settings.onepassword.vaults))


def with_sqlite(found: PluginRegistry) -> PluginRegistry:
    found.register(DATABASES, SQLitePlugin)
    return found


def with_resolver(found: PluginRegistry) -> PluginRegistry:
    with_sqlite(found)
    found.register(SECRET_RESOLVERS, OnePasswordResolver)
    return found


async def test_one_workspace_status_shows_nothing_of_another(tmp_path: Path) -> None:
    clock = FakeClock()
    base, _ = memory()
    found = with_sqlite(registry())
    services = WorkspaceServices(
        settings_for(tmp_path, hub_settings(tmp_path, {"a": {}, "b": {}})),
        found,
        clock=clock,
        secrets=base,
    )
    await services.hub.connect()
    await services.hub.upsert_record(Workspace(name="a"))
    await services.hub.upsert_record(Workspace(name="b"))
    try:
        a = await services.get("a")
        b = await services.get("b")
        await a.secrets.set(TOKEN_REF, SecretStr("token-a"))
        await b.secrets.set(TOKEN_REF, SecretStr("token-b"))
        a_status = await a.get_secrets_status(GetSecretsStatusRequest())
        b_status = await b.get_secrets_status(GetSecretsStatusRequest())
        a_config = await a.get_config(GetConfigRequest())
        b_config = await b.get_config(GetConfigRequest())
        assert a_status.onepassword is True
        assert b_status.onepassword is True
        # (a's own token is under ws/a; b's under ws/b, and neither sees the other's.)
        assert await base.get(SecretRef("ws/a/secrets/onepassword/token")) is not None
        assert await base.get(SecretRef("ws/b/secrets/onepassword/token")) is not None
        assert "token-a" not in a_config.model_dump_json()
        assert "token-b" not in b_config.model_dump_json()
        assert set(a_config.settings.hub.workspaces) == {"a"}
        assert set(b_config.settings.hub.workspaces) == {"b"}
    finally:
        await services.close_all()
        await services.hub.close()


async def test_each_workspace_has_its_own_onepassword_vaults(tmp_path: Path) -> None:
    clock = FakeClock()
    base, _ = memory()
    found = with_resolver(registry())
    services = WorkspaceServices(
        settings_for(
            tmp_path,
            hub_settings(
                tmp_path,
                {
                    "a": {"onepassword": {"vaults": ["Vault A"]}},
                    "b": {"onepassword": {"vaults": ["Vault B"]}},
                },
            ),
        ),
        found,
        clock=clock,
        secrets=base,
    )
    await services.hub.connect()
    await services.hub.upsert_record(Workspace(name="a"))
    await services.hub.upsert_record(Workspace(name="b"))
    try:
        a = await services.get("a")
        b = await services.get("b")
        assert isinstance(a.secrets, ResolvingStore)
        assert isinstance(b.secrets, ResolvingStore)
        a_resolver = a.secrets.resolvers[0]
        b_resolver = b.secrets.resolvers[0]
        assert a_resolver.allows("Vault A/item/field") is True
        assert a_resolver.allows("Vault B/item/field") is False
        assert b_resolver.allows("Vault B/item/field") is True
        assert b_resolver.allows("Vault A/item/field") is False
        assert a.settings.secrets.onepassword.vaults == ["Vault A"]
        assert b.settings.secrets.onepassword.vaults == ["Vault B"]
        await a.secrets.set(TOKEN_REF, SecretStr("token-a"))
        kept = await base.get(SecretRef("ws/a/secrets/onepassword/token"))
        assert kept is not None
        assert kept.get_secret_value() == "token-a"
        assert await base.get(SecretRef("ws/b/secrets/onepassword/token")) is None
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_node_db_workspace_keeps_the_nodes_own_secrets(tmp_path: Path) -> None:
    clock = FakeClock()
    secrets_settings = SecretsSettings(
        store="memory",
        onepassword=OnePasswordSettings(enabled=True, vaults=["Vault A"]),
    )
    base = MemorySecretStore(secrets_settings)
    await base.set(SecretRef("accounts/1/credentials"), SecretStr("account-secret"))
    await base.set(SecretRef("plugins/foo/token"), SecretStr("plugin-secret"))
    await base.set(
        SecretRef("ai/providers/openrouter/api_key"), SecretStr("op://Vault A/item/field")
    )
    found = with_sqlite(registry())
    found.register(SECRET_RESOLVERS, FakeOp)
    config = settings_for(tmp_path, hub_settings(tmp_path), secrets=secrets_settings)
    await init_hub(config, found, clock=clock)

    services = WorkspaceServices(config, found, clock=clock, secrets=base)
    await services.hub.connect()
    await services.hub.upsert_record(Workspace(name="b"))
    try:
        default = await services.get("default")
        account = await default.secrets.get(SecretRef("accounts/1/credentials"))
        plugin = await default.secrets.get(SecretRef("plugins/foo/token"))
        resolved = await default.secrets.get(SecretRef("ai/providers/openrouter/api_key"))
        assert account is not None
        assert account.get_secret_value() == "account-secret"
        assert plugin is not None
        assert plugin.get_secret_value() == "plugin-secret"
        assert resolved is not None
        assert resolved.get_secret_value() == "resolved:Vault A/item/field"
        assert default.settings.secrets.onepassword.enabled is True
        assert default.settings.secrets.onepassword.vaults == ["Vault A"]

        b = await services.get("b")
        assert await b.secrets.get(SecretRef("accounts/1/credentials")) is None
        assert await b.secrets.get(SecretRef("plugins/foo/token")) is None
        assert await b.secrets.get(SecretRef("ai/providers/openrouter/api_key")) is None
        for ref in (
            SecretRef.model_construct("../default/accounts/1/credentials"),
            SecretRef("ws/default/accounts/1/credentials"),
            SecretRef("hub/users/1/token"),
        ):
            with pytest.raises(ConfigError):
                await b.secrets.get(ref)
    finally:
        await services.close_all()
        await services.hub.close()


async def test_a_node_db_store_keeps_unprefixed_secrets_and_refuses_reserved_names() -> None:
    base, _ = memory()
    await base.set(SecretRef("accounts/1/token"), SecretStr("one"))
    await base.set(SecretRef("ws/b/token"), SecretStr("b"))
    await base.set(SecretRef("hub/users/1/token"), SecretStr("hub"))
    node = NamespacedStore(base, "default", node_db=True)

    assert await node.get(SecretRef("accounts/1/token")) is not None
    assert {str(ref) for ref in await node.list()} == {"accounts/1/token"}
    for ref in (
        SecretRef("ws/b/token"),
        SecretRef("hub/users/1/token"),
        SecretRef.model_construct(".."),
        SecretRef.model_construct("/abs"),
        SecretRef.model_construct("a/../b"),
    ):
        with pytest.raises(ConfigError):
            await node.get(ref)
        with pytest.raises(ConfigError):
            await node.set(ref, SecretStr("x"))
        with pytest.raises(ConfigError):
            await node.delete(ref)
        with pytest.raises(ConfigError):
            await node.delete_prefix(ref)


async def test_hub_prefix_is_reserved_for_every_workspace() -> None:
    base, _ = memory()
    a = NamespacedStore(base, "a")
    for ref in (SecretRef("hub/users/1/token"), SecretRef("ws/b/token")):
        with pytest.raises(ConfigError):
            await a.get(ref)


async def test_config_lines_local_table_keeps_the_node_onepassword_for_node_db(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    secrets_settings = SecretsSettings(
        store="memory",
        onepassword=OnePasswordSettings(enabled=True, vaults=["Vault A"]),
    )
    base = MemorySecretStore(secrets_settings)
    await base.set(
        SecretRef("ai/providers/openrouter/api_key"), SecretStr("op://Vault A/item/field")
    )
    found = with_sqlite(registry())
    found.register(SECRET_RESOLVERS, FakeOp)
    config = settings_for(tmp_path, hub_settings(tmp_path), secrets=secrets_settings)
    _, _, names = await init_hub(config, found, clock=clock)
    printed = config_lines(config.hub, names, local="default")
    hub = HubSettings.model_validate(tomllib.loads(printed)["hub"])
    assert hub.workspaces["default"].local is True
    config = settings_for(tmp_path, hub, secrets=secrets_settings)

    services = WorkspaceServices(config, found, clock=clock, secrets=base)
    await services.hub.connect()
    try:
        default = await services.get("default")
        assert default.settings.secrets.onepassword.enabled is True
        assert default.settings.secrets.onepassword.vaults == ["Vault A"]
        resolved = await default.secrets.get(SecretRef("ai/providers/openrouter/api_key"))
        assert resolved is not None
        assert resolved.get_secret_value() == "resolved:Vault A/item/field"
    finally:
        await services.close_all()
        await services.hub.close()


async def test_namespaced_store_does_not_resolve_through_the_wrapped_store() -> None:
    secrets_settings = SecretsSettings(
        store="memory",
        onepassword=OnePasswordSettings(enabled=True, vaults=["Vault A"]),
    )
    base = MemorySecretStore(secrets_settings)
    resolving = ResolvingStore(base, [FakeOp(secrets_settings)], clock=FakeClock())
    store = NamespacedStore(resolving, "a")

    value = SecretStr("op://Vault A/item/field")
    assert (await store.resolved(value)).get_secret_value() == value.get_secret_value()


def test_workspace_services_refuses_a_resolving_store(tmp_path: Path) -> None:
    secrets_settings = SecretsSettings(
        store="memory",
        onepassword=OnePasswordSettings(enabled=True, vaults=["Vault A"]),
    )
    base = MemorySecretStore(secrets_settings)
    resolving = ResolvingStore(base, [FakeOp(secrets_settings)], clock=FakeClock())
    with pytest.raises(ConfigError):
        WorkspaceServices(
            settings_for(tmp_path, hub_settings(tmp_path)),
            with_sqlite(registry()),
            secrets=resolving,
        )


async def test_a_workspace_onepassword_vaults_can_be_explicitly_disabled(tmp_path: Path) -> None:
    clock = FakeClock()
    base, _ = memory()
    found = with_resolver(registry())
    services = WorkspaceServices(
        settings_for(
            tmp_path,
            hub_settings(
                tmp_path,
                {"a": {"onepassword": {"vaults": ["Vault A"], "enabled": False}}},
            ),
        ),
        found,
        clock=clock,
        secrets=base,
    )
    await services.hub.connect()
    await services.hub.upsert_record(Workspace(name="a"))
    try:
        a = await services.get("a")
        assert a.settings.secrets.onepassword.enabled is False
        assert a.settings.secrets.onepassword.vaults == ["Vault A"]
        assert not isinstance(a.secrets, ResolvingStore)
        value = SecretStr("op://Vault A/item/field")
        await a.secrets.set(SecretRef("token"), value)
        kept = await a.secrets.get(SecretRef("token"))
        assert kept is not None
        assert kept.get_secret_value() == value.get_secret_value()
    finally:
        await services.close_all()
        await services.hub.close()


def test_lazy_store_opens_only_when_used_and_reports_the_real_name() -> None:
    from udl.hub.services import _LazyStore  # pyright: ignore[reportPrivateUsage]

    base, config = memory()
    opened: list[bool] = []

    def factory() -> MemorySecretStore:
        opened.append(True)
        return base

    store = _LazyStore(factory, config)
    assert "__getattr__" not in _LazyStore.__dict__
    assert opened == []
    assert store.name == base.name
    assert opened == [True]

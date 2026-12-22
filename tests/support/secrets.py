"""
--------------
- secrets.py -
--------------

A keyring backend that lives in memory, so the keyring secret store is tested without touching
the user's real keyring (tests/conftest.py gives every other test a keyring that has none)
"""

# System Imports
from typing import ClassVar

# Package Imports
from keyring.backend import KeyringBackend
from keyring.errors import KeyringLocked, PasswordDeleteError
from pydantic import SecretStr

# Local Imports
from udl.config import SecretsSettings
from udl.errors import SecretStoreError
from udl.plugins.secrets.base import SecretStore
from udl.plugins.secrets.resolvers import ResolverHealth, SecretResolver


class MemoryKeyring(KeyringBackend):
    """Passwords by service and username, in memory."""

    priority: ClassVar[float] = 1  # pyright: ignore[reportIncompatibleVariableOverride]

    def __init__(self) -> None:
        super().__init__()
        self.passwords: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.passwords.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.passwords[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        if self.passwords.pop((service, username), None) is None:
            raise PasswordDeleteError("not found")


class LockedKeyring(MemoryKeyring):
    """A keyring that refuses (e.g. the user did not unlock it)."""

    def get_password(self, service: str, username: str) -> str | None:
        raise KeyringLocked("the keyring is locked")

    def set_password(self, service: str, username: str, password: str) -> None:
        raise KeyringLocked("the keyring is locked")

    def delete_password(self, service: str, username: str) -> None:
        raise KeyringLocked("the keyring is locked")


class FakeResolver(SecretResolver):
    """A resolver that knows every reference of its scheme: `fake://<anything>` resolves to
    `resolved:<anything>`, so a test of the store that resolves needs no `op`. It can be told
    to fail, records what it was asked (`asked`), and answers `value` when one is set."""

    scheme = "fake"

    def __init__(
        self,
        settings: SecretsSettings,
        *,
        store: SecretStore | None = None,
        fails: bool = False,
        value: str | None = None,
    ) -> None:
        super().__init__(settings, store=store)
        self.fails = fails
        """Whether every resolve fails (the resolver is down)."""
        self.value = value
        """What every reference resolves to when set (else `resolved:<reference>`)."""
        self.asked: list[str] = []
        """The references it was asked to resolve, in order."""

    def allows(self, reference: str) -> bool:
        """Whether it may read `reference`: any but the ones called "outside"."""
        return not reference.startswith("outside/")

    async def resolve(self, reference: str) -> SecretStr:
        self.asked.append(reference)
        if self.fails:
            raise SecretStoreError("the fake resolver is down")
        return SecretStr(f"resolved:{reference}" if self.value is None else self.value)

    async def check(self) -> ResolverHealth:
        if self.fails:
            return ResolverHealth(ok=False, problems=["it is down"])
        return ResolverHealth(ok=True, vaults=["any"])

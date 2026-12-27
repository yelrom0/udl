"""
-----------
- base.py -
-----------

SecretStore: the interface every secret store implements, and SecretRef, how a secret is named.

A secret is named by a path (e.g. `accounts/<account id>/refresh_token`), which a record keeps
in place of the secret. Values are SecretStr, so they are never shown by accident (in a repr, a
log line or an answer). tests/contract/test_secret_contract.py is the behaviour every store must
have.

A model that udl keeps (an action's options, an account's credentials...) types its secret
fields SecretField: store_secrets() moves each SecretStr in it into the store and leaves a
KeptSecret (`{"secret": "<ref>"}`) in its place, and load_secrets() brings them back.
"""

# System Imports
import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TYPE_CHECKING, Annotated, Any, ClassVar, Final, Self

# Package Imports
from pydantic import BaseModel, ConfigDict, RootModel, SecretStr, StringConstraints

# Local Imports
from udl.errors import ConfigError, MissingSecretError
from udl.plugins.requirements import Requirement, unmet
from udl.plugins.ui.base import UIBundle

if TYPE_CHECKING:
    from udl.plugins.registry import PluginRegistry

log = logging.getLogger(__name__)

# A part of a reference: letters, digits, `.`, `_` and `-`, not starting with a dot (so never `.`
# or `..`).
_PART: Final = r"[A-Za-z0-9_-][A-Za-z0-9._-]*"


class SecretRef(RootModel[Annotated[str, StringConstraints(pattern=rf"^{_PART}(/{_PART})*$")]]):
    """What names a secret: a path of plain parts, e.g. `accounts/<account id>/refresh_token`."""

    model_config = ConfigDict(frozen=True)

    @classmethod
    def of(cls, *parts: object) -> Self:
        """The reference made of `parts`, e.g. of("accounts", account.id, "refresh_token")."""
        return cls("/".join(str(part) for part in parts))

    def __str__(self) -> str:
        return self.root

    def within(self, prefix: SecretRef) -> bool:
        """Whether this reference is `prefix` or under it (`accounts/1` holds `accounts/1/x`,
        not `accounts/12`)."""
        return self.root == prefix.root or self.root.startswith(f"{prefix.root}/")


# (Imported after SecretRef is defined: udl.config's HubSettings imports FileOnly, whose module
# imports SecretRef, so this module may be imported while udl.config is still loading.)
from udl.config import SecretsSettings  # noqa: E402


class SecretStore(ABC):
    """Where secrets are kept, by reference."""

    name: str  # what [secrets] store names it by, e.g. "keyring"
    audit_secret_values: tuple[float, list[str]] | None = None
    """The values kept for audit redaction and when they were read, if any."""
    # What it needs installed (`udl plugins list` says what is missing).
    requires: ClassVar[tuple[Requirement, ...]] = ()
    ui: ClassVar[UIBundle | None] = None  # its UI plugin, if it has one (18.7)

    def __init__(self, settings: SecretsSettings) -> None:
        self.settings = settings

    def __repr__(self) -> str:
        return f"<{type(self).__name__}>"

    def forget_audit_values(self) -> None:
        """Forget the values the audit writer kept for redaction: called when a secret changes."""
        self.audit_secret_values = None
        wrapped = getattr(self, "wrapped", None)
        if isinstance(wrapped, SecretStore):
            wrapped.forget_audit_values()

    def unavailable(self) -> str | None:
        """Why the store cannot keep secrets on this machine (e.g. there is no keyring), or None
        when it can."""
        return None

    async def resolved(self, value: SecretStr, *, fresh: bool = False) -> SecretStr:
        """`value`, resolved when it names a reference: a store without resolvers has none to
        read, so it is the value itself (see ResolvingStore.resolved). `fresh` reads the
        reference again rather than answering from the cache."""
        return value

    @abstractmethod
    async def get(self, ref: SecretRef) -> SecretStr | None:
        """The secret `ref` names, if it is kept. Raises SecretStoreError when the store fails."""

    @abstractmethod
    async def set(self, ref: SecretRef, value: SecretStr) -> None:
        """Keep `value` as the secret `ref` names (replacing any). Raises SecretStoreError."""

    @abstractmethod
    async def delete(self, ref: SecretRef) -> bool:
        """Forget the secret `ref` names. Returns whether there was one."""

    @abstractmethod
    async def delete_prefix(self, prefix: SecretRef) -> int:
        """Forget every secret under `prefix` (e.g. an account's). Returns how many."""

    async def list(self) -> list[SecretRef]:
        """Every reference the store keeps (never the secrets themselves). A store that cannot
        say returns none."""
        return []

    def known_values(self) -> set[str]:
        """The secret values this store can read now, for masking output (63.1). A store that
        cannot list its values synchronously returns none."""
        return set()


_AUTO: Final = "auto"


class LazySecretStore(SecretStore):
    """A secret store opened only when something really needs it: a key or a secret's value.
    Starting udl, and calling an operation while the audit log is off, must not open the store
    (it may need a keyring that is not there)."""

    def __init__(self, factory: Callable[[], SecretStore], settings: SecretsSettings) -> None:
        super().__init__(settings)
        self._factory = factory
        self._store: SecretStore | None = None
        self._audit_values: tuple[float, list[str]] | None = None

    def _get(self) -> SecretStore:
        if self._store is None:
            self._store = self._factory()
        return self._store

    @property
    def name(self) -> str:  # pyright: ignore[reportIncompatibleVariableOverride] - (lazy)
        return self._get().name

    @property
    def audit_secret_values(self) -> tuple[float, list[str]] | None:
        if self._store is None:
            return self._audit_values
        return self._store.audit_secret_values

    @audit_secret_values.setter
    def audit_secret_values(  # pyright: ignore[reportIncompatibleVariableOverride] - (lazy)
        self, value: tuple[float, list[str]] | None
    ) -> None:
        self._audit_values = value
        if self._store is not None:
            self._store.audit_secret_values = value

    def forget_audit_values(self) -> None:
        self._audit_values = None
        if self._store is not None:
            self._store.forget_audit_values()

    def unavailable(self) -> str | None:
        return self._get().unavailable()

    async def resolved(self, value: SecretStr, *, fresh: bool = False) -> SecretStr:
        return await self._get().resolved(value, fresh=fresh)

    async def get(self, ref: SecretRef) -> SecretStr | None:
        return await self._get().get(ref)

    async def set(self, ref: SecretRef, value: SecretStr) -> None:
        await self._get().set(ref, value)

    async def delete(self, ref: SecretRef) -> bool:
        return await self._get().delete(ref)

    async def delete_prefix(self, prefix: SecretRef) -> int:
        return await self._get().delete_prefix(prefix)

    async def list(self) -> list[SecretRef]:
        return await self._get().list()


def open_secret_store(settings: SecretsSettings, plugins: PluginRegistry) -> SecretStore:
    """The secret store [secrets] store names: `auto` is the keyring when there is one, else the
    file. Raises PluginError for a store udl does not have, and ConfigError for one that cannot
    be used here."""
    from udl.plugins.registry import SECRETS  # (the registry imports this module)

    if settings.store == _AUTO:
        keyring = plugins.get(SECRETS, "keyring")(settings)
        if not (unmet(keyring.requires) or keyring.unavailable()):
            return keyring
        return plugins.get(SECRETS, "file")(settings)
    store = plugins.get(SECRETS, settings.store)(settings)
    missing = unmet(store.requires)
    reason = (
        f"it needs {', '.join(requirement.name for requirement in missing)}"
        if missing
        else store.unavailable()
    )
    if reason is not None:
        raise ConfigError(
            f"The {settings.store} secret store cannot be used here: {reason}",
            hint='Set [secrets] store = "auto" (the keyring when there is one, else a file) '
            "in the config.",
        )
    if store.name == "memory":
        log.warning("[secrets] store is memory: the secrets udl is given are forgotten on exit")
    return store


# ---------------------------------------------------------------------------------------------
# A model's secrets
# ---------------------------------------------------------------------------------------------


class KeptSecret(BaseModel):
    """What a model keeps in place of a secret the store has: its reference."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    secret: SecretRef


type SecretField = SecretStr | KeptSecret
"""A secret field of a model udl keeps: the secret (given as text), or, once kept, where the
store has it."""


async def store_secrets[M: BaseModel](model: M, store: SecretStore, prefix: SecretRef) -> M:
    """`model` with each secret in it (its own fields', and its models') kept in `store`, at
    `<prefix>/<field>`, and a KeptSecret in its place."""
    changes: dict[str, Any] = {}
    for name, value in model:
        if isinstance(value, SecretStr):
            ref = SecretRef(f"{prefix}/{name}")
            await store.set(ref, value)
            changes[name] = KeptSecret(secret=ref)
        elif isinstance(value, BaseModel) and not isinstance(value, KeptSecret):
            changes[name] = await store_secrets(value, store, SecretRef(f"{prefix}/{name}"))
    return model.model_copy(update=changes)


async def load_secrets[M: BaseModel](model: M, store: SecretStore) -> M:
    """`model` with each KeptSecret in it (its own fields', and its models') replaced by the
    secret `store` has. Raises MissingSecretError when the store has lost one."""
    changes: dict[str, Any] = {}
    for name, value in model:
        if isinstance(value, KeptSecret):
            secret = await store.get(value.secret)
            if secret is None:
                raise MissingSecretError(
                    f"The secret store has no {value.secret} (it was kept on another machine, or "
                    "deleted)",
                    hint="Set it again (connect the account again).",
                )
            changes[name] = secret
        elif isinstance(value, BaseModel):
            changes[name] = await load_secrets(value, store)
    return model.model_copy(update=changes)

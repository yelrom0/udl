"""
--------------
- secrets.py -
--------------

A workspace's view of the hub's secret store (31.3): every reference a workspace sets, reads,
deletes or lists is under `ws/<workspace>/`, and a reference that tries to leave that namespace
(`..`, an absolute path or another workspace's prefix) is refused.
"""

# Package Imports
from pydantic import SecretStr

# Local Imports
from udl.errors import ConfigError
from udl.plugins.secrets.base import SecretRef, SecretStore


class NamespacedStore(SecretStore):
    """The hub's secret store as one workspace sees it: each reference is kept under
    `ws/<workspace>/`, and `list()` answers only the workspace's own, with that prefix taken
    off."""

    def __init__(self, wrapped: SecretStore, workspace: str) -> None:
        super().__init__(wrapped.settings)
        self.wrapped = wrapped
        self.workspace = workspace
        self.prefix = SecretRef.of("ws", workspace)
        self.name = wrapped.name

    def unavailable(self) -> str | None:
        return self.wrapped.unavailable()

    async def resolved(self, value: SecretStr, *, fresh: bool = False) -> SecretStr:
        return await self.wrapped.resolved(value, fresh=fresh)

    def _scoped(self, ref: SecretRef) -> SecretRef:
        """`ref` under the workspace's prefix, refusing a reference that tries to leave its
        namespace."""
        text = ref.root
        parts = text.split("/")
        if (
            not text
            or text.startswith("/")
            or parts[0] == "ws"
            or any(part in ("", ".", "..") for part in parts)
        ):
            raise ConfigError(
                f"{ref} is outside workspace {self.workspace}'s secrets and is refused",
                hint="Use a plain reference in this workspace's own namespace.",
            )
        return SecretRef(f"{self.prefix}/{text}")

    async def get(self, ref: SecretRef) -> SecretStr | None:
        return await self.wrapped.get(self._scoped(ref))

    async def set(self, ref: SecretRef, value: SecretStr) -> None:
        await self.wrapped.set(self._scoped(ref), value)

    async def delete(self, ref: SecretRef) -> bool:
        return await self.wrapped.delete(self._scoped(ref))

    async def delete_prefix(self, prefix: SecretRef) -> int:
        return await self.wrapped.delete_prefix(self._scoped(prefix))

    async def list(self) -> list[SecretRef]:
        base = f"{self.prefix}/"
        return [
            SecretRef(ref.root[len(base) :])
            for ref in await self.wrapped.list()
            if ref.root.startswith(base)
        ]

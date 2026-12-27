"""Legacy per-pass plaintext memo contract."""

from __future__ import annotations

from typing import Any, cast

from server.app.services.node_memo_vault import VersionedSecrets


class VaultMemo:
    _memo: dict[Any, Any] | None

    def get_versioned(self, workspace_id: str, name: str) -> VersionedSecrets:
        raise NotImplementedError

    def _drop_memo(self, workspace_id: str, name: str) -> None:
        if self._memo is not None:
            self._memo.pop((workspace_id, name), None)
            self._memo.pop(("versioned", workspace_id, name), None)

    def get(self, workspace_id: str, name: str) -> str | None:
        """Return decrypted plaintext with the legacy str|None memo contract."""
        key = (workspace_id, name)
        if self._memo is not None and key in self._memo:
            return cast("str | None", self._memo[key])
        value = self.get_versioned(workspace_id, name).values[name]
        if self._memo is not None:
            self._memo[key] = value
        return str(value) if value is not None else None

from __future__ import annotations

from typing import Any

from server.app.jobs.queries.artifact_key_gc import load_existing_object_storage_keys
from server.app.jobs.queries.artifact_reconcile import ArtifactReconcileQueriesMixin


class ObjectReferenceQueriesMixin(ArtifactReconcileQueriesMixin):
    def scan_object_storage_keys(self, storage_keys: list[str]) -> set[str]:
        """Bounded candidate-only probe shared by every registered scan root."""
        return self.existing_object_storage_keys(storage_keys)

    def existing_object_storage_keys_tx(
        self,
        conn: Any,
        storage_keys: list[str],
        *,
        ignored_material_ids: tuple[str, ...] = (),
    ) -> set[str]:
        """Probe every registered root on a caller-held transaction connection."""
        if not storage_keys:
            return set()
        return load_existing_object_storage_keys(conn, storage_keys, ignored_material_ids)

    def existing_object_storage_keys(
        self, storage_keys: list[str], *, ignored_material_ids: tuple[str, ...] = ()
    ) -> set[str]:
        """Fresh candidate-batch revalidation across permanent and temporary roots.

        ``ignored_material_ids`` lets an owner delete ignore its own material row
        and same-ID Share receipt items; copying sources and every other object's
        roots remain active. Target deletion separately rechecks other Share IDs.
        """
        if not storage_keys:
            return set()
        with self._connect_read() as conn:
            return load_existing_object_storage_keys(conn, storage_keys, ignored_material_ids)

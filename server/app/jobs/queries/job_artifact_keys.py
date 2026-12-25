from __future__ import annotations

from collections.abc import Collection

from server.app.jobs.queries.artifact_key_gc import (
    load_all_object_storage_keys,
    load_existing_object_storage_keys,
)
from server.app.jobs.queries.artifact_reconcile import ArtifactReconcileQueriesMixin


# #714: the reconciler's batched reads ride this mixin's facade slot.
class JobArtifactKeyQueriesMixin(ArtifactReconcileQueriesMixin):
    def job_artifact_manifest_names_for_nodes(
        self, job_id: str, node_keys: Collection[str]
    ) -> set[tuple[str, str]]:
        """(node_key, name) 清单行集合，限定给定节点（inherit 升级预检）。

        继承模式判断一个拟继承节点的产物是否仍可从对象存储回填：有清单
        行 = 执行前 restore_missing_inputs 可达（EXEC-ARTIFACT-STORE-001）。
        返回空集合时调用方按「全部本地缺失 → 退化重跑」处理。
        """
        if not node_keys:
            return set()
        placeholders = ",".join("%s" for _ in node_keys)
        with self._connect_read() as conn:
            rows = conn.execute(
                f"select node_key, name from job_artifacts"
                f" where job_id=%s and node_key in ({placeholders})",
                (job_id, *node_keys),
            ).fetchall()
        return {(str(row["node_key"]), str(row["name"])) for row in rows}

    def all_artifact_storage_keys(self) -> set[str]:
        """Return every ``storage_key`` present in ``job_artifacts``.

        S3 jobs GC（#340）的孤儿判定用：列举出的对象 key 不在此集合中
        且超宽限窗即孤儿。``storage_key`` 无索引，按 key 反查会退化为
        每批一次全表扫描，故一次性单遍全量载入（运维 CLI 的有意取舍；
        运行时路径不得使用本方法）。
        """
        with self._connect_read() as conn:
            rows = conn.execute("select storage_key from job_artifacts")
            return {str(row["storage_key"]) for row in rows}

    def all_object_storage_keys(self) -> set[str]:
        """Legacy permanent-root snapshot for old callers and test doubles.

        This cannot represent temporary/staging roots and is unbounded; current
        scan and deletion paths use ``scan_object_storage_keys`` instead.
        """
        with self._connect_read() as conn:
            return load_all_object_storage_keys(conn)

    def scan_object_storage_keys(self, storage_keys: list[str]) -> set[str]:
        """Bounded candidate-only probe shared by every registered scan root."""
        return self.existing_object_storage_keys(storage_keys)

    def existing_object_storage_keys(
        self, storage_keys: list[str], *, ignored_material_ids: tuple[str, ...] = ()
    ) -> set[str]:
        """Fresh candidate-batch revalidation across permanent and temporary roots.

        ``ignored_material_ids`` lets an owner delete ignore only its own material
        row; copying shared-resource sources and every other root remain active.
        """
        if not storage_keys:
            return set()
        with self._connect_read() as conn:
            return load_existing_object_storage_keys(conn, storage_keys, ignored_material_ids)

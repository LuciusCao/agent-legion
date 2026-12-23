"""Generic package-share → expanded run-item/job lineage (#1565)."""

from __future__ import annotations

import json
from typing import Any

from server.app.services.job_errors import ConflictError


def _canonical(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )


class RunItemSourceQueries:
    """JobQueries-hosted SQL for immutable expansion provenance."""

    def __init__(self, job_db: Any) -> None:
        self._job_db = job_db

    def load_manifest(
        self, workspace_id: str, material_id: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        with self._job_db.read() as conn:
            material = conn.execute(
                "select * from materials where workspace_id=%s and id=%s",
                (workspace_id, material_id),
            ).fetchone()
            if material is None:
                return {}, []
            rows = conn.execute(
                """
                select * from material_provenances
                where workspace_id=%s and material_id=%s and source_kind='package_share_manifest'
                order by created_at, id
                """,
                (workspace_id, material_id),
            ).fetchall()
        return dict(material), [dict(row) for row in rows]

    def load_share(
        self, workspace_id: str, share_id: str, generation: int
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        with self._job_db.read() as conn:
            share = conn.execute(
                "select s.*, t.status as authorization_status,"
                " t.generation as current_target_generation from package_shares s"
                " join package_share_targets t on t.id=s.target_id"
                " where s.id=%s and s.target_workspace_id=%s",
                (share_id, workspace_id),
            ).fetchone()
            if share is None:
                return None, []
            items = conn.execute(
                """
                select * from package_share_items
                where share_id=%s and generation=%s and status in ('ready', 'reused')
                order by seq, id
                """,
                (share_id, generation),
            ).fetchall()
            members = conn.execute(
                """
                select bundle_id, material_id, path, ordinal from material_bundle_members
                where bundle_id in (
                  select distinct target_bundle_id from package_share_items
                  where share_id=%s and generation=%s and target_bundle_id<>''
                )
                order by bundle_id, ordinal, path
                """,
                (share_id, generation),
            ).fetchall()
            materials = conn.execute(
                "select id, workspace_id, content_hash, status from materials where id in "
                "(select distinct target_material_id from package_share_items"
                " where share_id=%s and generation=%s and target_material_id<>'')",
                (share_id, generation),
            ).fetchall()
            provenances = conn.execute(
                "select source_id, material_id, source_workspace_id, source_version, source_hash,"
                " provenance_json from material_provenances where workspace_id=%s"
                " and operation_id=%s and source_kind='release_package_item'",
                (workspace_id, share_id),
            ).fetchall()
        result = dict(share)
        result.update(_bundle_members=[dict(row) for row in members], _target_materials=[dict(row) for row in materials], _artifact_provenances=[dict(row) for row in provenances])  # fmt: skip
        return result, [dict(row) for row in items]

    @staticmethod
    def _check_job(
        job: dict[str, Any], expected: dict[str, Any], workspace_id: str, run_id: str
    ) -> None:
        input_doc = json.loads(str(job.get("input_json") or "{}"))
        if (
            str(job["workspace_id"]) != workspace_id
            or str(job["run_id"]) != run_id
            or str(job["source_type"]) != "bundle"
            or str(job["source_id"]) != expected["source_id"]
            or str(input_doc.get("bundle_id") or "") != expected["bundle_id"]
            or _canonical(input_doc.get("params", {})) != _canonical(expected["params"])
        ):
            raise ConflictError(
                "Expanded job identity, input params or workspace does not match lineage"
            )

    def ensure_lineage(
        self,
        workspace_id: str,
        run_id: str,
        *,
        share_id: str,
        generation: int,
        source_workspace_id: str,
        source_package_id: int,
        expected: list[dict[str, Any]],
    ) -> None:
        """Insert/replay lineage only after revalidating every deciding identity."""
        if not expected:
            return
        job_ids = [str(item["job_id"]) for item in expected]
        package_item_ids = sorted(
            {
                str(source["source_package_item_id"])
                for item in expected
                for source in item["sources"]
            }
        )
        with self._job_db.write() as conn:
            share = conn.execute(
                "select * from package_shares where id=%s and target_workspace_id=%s"
                " and source_workspace_id=%s and source_package_id=%s and generation=%s"
                " and status='ready'",
                (share_id, workspace_id, source_workspace_id, source_package_id, generation),
            ).fetchone()
            if share is None:
                raise ConflictError("Package share no longer matches the frozen expansion")
            jobs = conn.execute("select * from jobs where id=ANY(%s)", (job_ids,)).fetchall()
            by_job = {str(row["id"]): dict(row) for row in jobs}
            source_rows = (
                conn.execute(
                    """
                    select * from package_share_items
                    where share_id=%s and generation=%s and source_package_item_id=ANY(%s)
                      and item_kind='artifact' and status in ('ready', 'reused')
                    """,
                    (share_id, generation, package_item_ids),
                ).fetchall()
                if package_item_ids
                else []
            )
            by_source = {str(row["source_package_item_id"]): dict(row) for row in source_rows}
            if len(by_source) != len(package_item_ids):
                raise ConflictError(
                    "Expanded lineage references an artifact outside the package share"
                )
            rows: list[tuple[Any, ...]] = []
            for item in expected:
                job = by_job.get(str(item["job_id"]))
                if job is None:
                    continue
                self._check_job(job, item, workspace_id, run_id)
                for source in item["sources"]:
                    source_id = str(source["source_package_item_id"])
                    current = by_source[source_id]
                    for key in (
                        "source_job_id",
                        "source_workflow_revision_id",
                        "source_node_key",
                        "source_artifact_name",
                        "source_artifact_version",
                        "source_content_hash",
                        "target_bundle_id",
                        "target_material_id",
                        "target_content_hash",
                    ):
                        if str(current[key]) != str(source[key]):
                            raise ConflictError(
                                "Package-share artifact identity does not match lineage"
                            )
                    if str(current["target_bundle_id"]) != str(item["bundle_id"]):
                        raise ConflictError(
                            "Expanded bundle does not match its source job artifacts"
                        )
                    rows.append(
                        (
                            f"{item['job_id']}:{source_id}",
                            workspace_id,
                            run_id,
                            str(item["job_id"]),
                            int(item["item_index"]),
                            source_workspace_id,
                            source_package_id,
                            source_id,
                            str(source["source_job_id"]),
                            str(source["source_workflow_revision_id"]),
                            str(source["source_node_key"]),
                            str(source["source_artifact_name"]),
                            str(source["source_artifact_version"]),
                            str(source["source_content_hash"]),
                            str(source["target_bundle_id"]),
                            str(source["target_material_id"]),
                            str(source["target_content_hash"]),
                            _canonical(item["params"]),
                        )
                    )
            conn.executemany(
                """
                insert into run_item_sources(
                  id, workspace_id, run_id, job_id, item_index, source_workspace_id,
                  source_package_id, source_package_item_id, source_job_id,
                  source_workflow_revision_id, source_node_key, source_artifact_name,
                  source_artifact_version, source_content_hash, target_bundle_id,
                  target_material_id, target_content_hash, params_json
                ) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                on conflict(id) do nothing
                """,
                rows,
            )
            if rows:
                existing = conn.execute(
                    "select * from run_item_sources where id=ANY(%s)",
                    ([row[0] for row in rows],),
                ).fetchall()
                actual = {str(row["id"]): dict(row) for row in existing}
                for row in rows:
                    stored = actual.get(str(row[0]))
                    if stored is None or any(
                        str(stored[column]) != str(value)
                        for column, value in zip(
                            (
                                "id",
                                "workspace_id",
                                "run_id",
                                "job_id",
                                "item_index",
                                "source_workspace_id",
                                "source_package_id",
                                "source_package_item_id",
                                "source_job_id",
                                "source_workflow_revision_id",
                                "source_node_key",
                                "source_artifact_name",
                                "source_artifact_version",
                                "source_content_hash",
                                "target_bundle_id",
                                "target_material_id",
                                "target_content_hash",
                                "params_json",
                            ),
                            row,
                            strict=True,
                        )
                    ):
                        raise ConflictError(
                            "Existing run item lineage differs from the frozen expansion"
                        )

    def for_job(self, workspace_id: str, job_id: str) -> list[dict[str, Any]]:
        with self._job_db.read() as conn:
            rows = conn.execute(
                """
                select * from run_item_sources
                where workspace_id=%s and job_id=%s
                order by item_index, source_package_item_id, id
                """,
                (workspace_id, job_id),
            ).fetchall()
        return [dict(row) for row in rows]

"""Run item resolution helpers (#467 A1).

Split out of ``run_service.py`` for the file-size budget (same precedent as
``run_bundle_candidate``). The resolvers map items to job candidates using
chunked set-based existence probes behind the JobQueries facade
(BOUNDARY-DATA-001: ``run_item_probes`` + ``external_connections``); the old
shape ran one query per item. ``create_run_response`` (#1157 phase0, same
budget split) assembles the POST /runs response dict — it takes the
already-shaped run record so this module never imports back into
``run_service`` (which owns ``_run_record``).
"""

from __future__ import annotations

from typing import Any

from server.app.services.job_errors import InvalidOperationError, NotFoundError
from server.app.services.package_shares.identity import canonical_run_item_id
from server.app.services.run_item_client_token import item_client_token, scoped_entity_id
from server.app.services.run_item_params import input_with_params, validate_run_item_params
from server.app.workflows.start_run_expansion import expansion_item_title


def create_run_response(
    record: dict[str, Any], job_ids: list[str], submitted_count: int
) -> dict[str, Any]:
    """POST /runs 的响应组装（#1157 phase0）。

    ``skipped_count`` = submitted − created，涵盖 dedup 探测过滤（条目已
    存在）与写入竞态被并发 run 先行认领两类跳过——前端据此展示「新建 N
    跳过 M」，无需二次请求；#501 治愈路径传 ``job_ids=[]``，全部提交条目
    计入 skipped。
    """
    return {
        "run": record,
        "created_count": len(job_ids),
        "job_ids": job_ids,
        "skipped_count": submitted_count - len(job_ids),
    }


def resolve_run_items(
    job_db: Any, workspace_id: str, items: list[dict[str, Any]], *, start_index: int = 0
) -> list[dict]:
    """Resolve items into job candidates, preserving item order.

    Error mapping per item type is the pre-chunking contract verbatim
    (material not found → 404; not ready → 400; bundle not fully ready →
    400; unknown/disabled connection key → 400). Shape errors (non-object
    items, missing ids, unsupported types, invalid ``client_token``) raise
    before any probe runs. #813: a ``client_token`` scopes the candidate's
    ``entity_id`` (run_item_client_token) — dedup key and job id follow it.
    Explicit generic params ride the material/bundle input document verbatim;
    omitted params preserve the legacy two-key shape. Token identity itself
    never enters the input.
    """
    validate_run_item_params(items)
    material_specs: list[tuple[int, dict[str, Any]]] = []
    bundle_specs: list[tuple[int, int, dict[str, Any]]] = []
    ref_specs: list[tuple[int, dict[str, Any]]] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise InvalidOperationError("Each item must be an object")
        item_type = item.get("type")
        item_client_token(item)
        if item_type == "material":
            material_id = canonical_run_item_id(item, "material")
            if not material_id:
                raise InvalidOperationError("material item requires material_id")
            material_specs.append((index, item))
        elif item_type == "bundle":
            bundle_id = canonical_run_item_id(item, "bundle")
            if not bundle_id:
                raise InvalidOperationError("bundle item requires bundle_id")
            bundle_specs.append((index, index + start_index, item))
        elif item_type == "ref":
            connection_key = str(item.get("connection_key") or "").strip()
            external_id = str(item.get("external_id") or "").strip()
            if not connection_key or not external_id:
                raise InvalidOperationError("ref item requires connection_key and external_id")
            ref_specs.append((index, item))
        else:
            raise InvalidOperationError(f"Unsupported item type: {item_type!r}")

    resolved: dict[int, dict[str, Any]] = {}
    _resolve_materials(job_db, workspace_id, material_specs, resolved)
    _resolve_bundles(job_db, workspace_id, bundle_specs, resolved)
    _resolve_refs(job_db, ref_specs, resolved)
    return [resolved[index] for index in sorted(resolved)]


def _resolve_materials(
    job_db: Any, workspace_id: str, specs: list[tuple[int, dict]], resolved: dict[int, dict]
) -> None:
    ids = [str(item["material_id"]).strip() for _, item in specs]
    by_id = job_db.fetch_materials_by_ids(workspace_id, ids)
    for (index, item), material_id in zip(specs, ids, strict=True):
        row = by_id.get(material_id)
        if row is None:
            raise NotFoundError(f"Material not found: {material_id}")
        if str(row["status"]) != "ready":
            raise InvalidOperationError(
                f"Material is not ready: {material_id} (status: {row['status']})"
            )
        resolved[index] = {
            "entity_type": "material",
            "entity_id": scoped_entity_id(material_id, item),
            "title": str(row["filename"]),
            "stem": "",
            "input": input_with_params(item, "material", material_id),
        }


def _resolve_bundles(
    job_db: Any, workspace_id: str, specs: list[tuple[int, int, dict]], resolved: dict[int, dict]
) -> None:
    ids = [str(item["bundle_id"]).strip() for _, _, item in specs]
    by_id = job_db.fetch_bundles_by_ids(workspace_id, ids)
    for (index, title_index, item), bundle_id in zip(specs, ids, strict=True):
        row = by_id.get(bundle_id)
        if row is None:
            raise NotFoundError(f"Material bundle not found: {bundle_id}")
        ready_count = int(row["ready_count"])
        if ready_count != int(row["file_count"]):
            raise InvalidOperationError(
                f"Material bundle is not fully ready: {bundle_id}"
                f" ({ready_count}/{row['file_count']} members ready)"
            )
        resolved[index] = {
            "entity_type": "bundle",
            "entity_id": scoped_entity_id(bundle_id, item),
            "title": (
                expansion_item_title(item, title_index)
                if "source_job_id" in item or "title" in item
                else str(row["name"])
            ),
            "stem": "",
            "input": input_with_params(item, "bundle", bundle_id),
        }


def _resolve_refs(
    job_db: Any, specs: list[tuple[int, dict[str, Any]]], resolved: dict[int, dict]
) -> None:
    # Instance-level connections shared across workspaces
    # (SECURITY-EXTERNAL-CONNECTION-001). Existence AND enabled state are
    # checked here (#425 review) in one chunked probe over the distinct
    # keys (key/enabled only — no config material). Probe keys are stripped
    # the same way as the lookup keys below (codex round-1 #4: a key with
    # surrounding whitespace used to resolve fine per-item and became a
    # spurious 400 after the probe batching).
    enabled_by_key = job_db.external_connection_enabled_map(
        list(dict.fromkeys(str(item.get("connection_key") or "").strip() for _, item in specs))
    )
    for index, item in specs:
        connection_key = str(item.get("connection_key") or "").strip()
        external_id = str(item.get("external_id") or "").strip()
        enabled = enabled_by_key.get(connection_key)
        if enabled is None:
            raise InvalidOperationError(f"Unknown connection key: {connection_key}")
        if not enabled:
            raise InvalidOperationError(f"Connection is disabled: {connection_key}")
        # Ref identity is connection-scoped: the same external_id reachable
        # through two connections denotes two distinct items, so the dedup
        # key, the job id and cross-request dedup all derive from
        # connection_key + external_id (a bare external_id would silently
        # drop the second connection's item as a duplicate).
        resolved[index] = {
            "entity_type": "ref",
            "entity_id": f"{connection_key}:{external_id}",
            "title": external_id,
            "stem": "",
            "input": dict(item),
        }

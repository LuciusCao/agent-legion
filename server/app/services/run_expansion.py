"""Generic batch expansion on run_batches, without a RunPlan entity (#1565).

A package-share manifest is the only expansion input. An internal until_node
job produces bounded descriptors containing just source_job_id and params;
the platform resolves those IDs back to that share's ordinary target bundles.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from botocore.exceptions import BotoCoreError, ClientError

from server.app.db.rowmap import iso_optional, parse_object
from server.app.fs_safety import resolve_within
from server.app.jobs.queries.run_expansion_batches import RunExpansionBatchQueries
from server.app.jobs.queries.run_item_sources import RunItemSourceQueries
from server.app.jobs.queries.shared_resources.job_bulk_pins import scoped_job_id
from server.app.scheduler_wakeup import notify_schedulable_work
from server.app.services.job_artifact_names import is_downloadable_artifact_name
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_artifact_row_prefix import refuse_row_outside_job_prefix
from server.app.services.job_creation_pipeline import JobCreationPipeline
from server.app.services.job_errors import ConflictError, InvalidOperationError, NotFoundError
from server.app.services.run_expansion_share import RUN_ITEMS_MAX_BYTES
from server.app.services.run_expansion_share import (
    parse_json_strict as _parse_json,
)
from server.app.services.run_expansion_share import (
    share_context_spec as _share_context_spec,
)
from server.app.services.run_expansion_submission import ITEMS_SOURCE_KIND
from server.app.services.run_item_client_token import scoped_entity_id
from server.app.services.run_item_params import canonical_item_params, validate_item_params
from server.app.services.run_item_resolution import resolve_run_items
from server.app.storage_paths import resolve_job_dir
from server.app.workflows.definition import workflow_definition_from_dict
from server.app.workflows.shared_resource_run import accept_items_run
from server.app.workflows.shared_resources import declarations_for
from server.app.workflows.start_run_expansion import expansion_item_title, public_config_schema

if TYPE_CHECKING:
    from server.app.services.run_service import RunService

RUN_ITEMS_FORMAT = "agent-legion-run-items-v1"
MAX_EXPANSION_ITEMS = 30000
_WAITING_JOB_STATUSES = {"created", "queued", "running", "paused", "pending"}


class PlanningRetryError(RuntimeError):
    pass


def parse_run_items(payload: bytes, max_items: int) -> list[dict[str, Any]]:
    """Validate the deliberately small, business-agnostic planning artifact."""
    document = _parse_json(payload, "run expansion artifact")
    if not isinstance(document, dict) or set(document) != {"format", "items"}:
        raise InvalidOperationError("run_items.json must contain exactly format and items")
    if document.get("format") != RUN_ITEMS_FORMAT or not isinstance(document.get("items"), list):
        raise InvalidOperationError(f"run_items.json format must be {RUN_ITEMS_FORMAT!r}")
    raw_items = document["items"]
    if not raw_items:
        raise InvalidOperationError("run expansion produced zero items")
    if len(raw_items) > max_items:
        raise InvalidOperationError(
            f"run expansion produced too many items: {len(raw_items)} > {max_items}"
        )
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(raw_items):
        if not isinstance(raw, dict) or not set(raw) <= {"source_job_id", "params", "title"}:
            raise InvalidOperationError(
                f"run item {index} allows only source_job_id, params and optional title"
            )
        source_job_id = raw.get("source_job_id")
        if not isinstance(source_job_id, str) or not source_job_id.strip():
            raise InvalidOperationError(f"run item {index} requires a non-empty source_job_id")
        params = validate_item_params(raw.get("params", {}))
        fingerprint = canonical_item_params([source_job_id, params])
        if fingerprint in seen:
            raise InvalidOperationError(
                f"run item {index} duplicates an earlier source/params descriptor"
            )
        seen.add(fingerprint)
        item = dict(raw)
        item["title"] = expansion_item_title(raw, index)
        if "params" not in raw:
            item.pop("params", None)
        items.append(item)
    return items


def expansion_client_token(run_id: str, index: int, source_job_id: str) -> str:
    """Opaque identity: no business params or variant names enter the token."""
    raw = f"{run_id}\0{index}\0{source_job_id}".encode()
    return "x" + hashlib.sha256(raw).hexdigest()[:63]


def _planning_client_token(planning_run_id: str, attempt: int) -> str:
    raw = f"{planning_run_id}\0{attempt}".encode()
    return "p" + hashlib.sha256(raw).hexdigest()[:63]


def resume_expansion_batch(
    job_db: Any, workspace_id: str, run_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    run = job_db.get_run(run_id)
    batch = job_db.get_run_batch(run_id)
    if run is None or str(run["workspace_id"]) != workspace_id or batch is None:
        raise NotFoundError("Run not found")
    updated = RunExpansionBatchQueries(job_db).resume(run_id)
    if updated is None:
        raise ConflictError(
            f"Run batch is not paused or awaiting confirmation (status: {batch['status']})"
        )
    return run, updated


class RunExpansionService:
    def __init__(self, owner: RunService) -> None:
        self.job_db = owner.job_db
        self.settings = owner.settings
        self.pipeline: JobCreationPipeline = owner.pipeline
        self.materials_service = owner.materials_service
        storage = self.materials_service.storage if self.materials_service is not None else None
        self.artifact_objects = JobArtifactObjectStore(self.job_db, storage)
        self.sources = RunItemSourceQueries(self.job_db)
        self.batch_queries = RunExpansionBatchQueries(self.job_db)

    @property
    def enabled(self) -> bool:
        return self.materials_service is not None and self.materials_service.storage is not None

    def prepare_accept(
        self,
        workspace_id: str,
        *,
        workflow_key: str,
        prepared: tuple[dict[str, Any], dict[str, Any], Any, list[dict[str, Any]]],
    ) -> dict[str, Any]:
        from server.app.services.run_expansion_submission import prepare_expansion_accept

        return prepare_expansion_accept(
            self, workspace_id, workflow_key=workflow_key, prepared=prepared
        )

    def accept(
        self,
        workspace_id: str,
        *,
        workflow_key: str,
        items: list[dict[str, Any]],
        created_by: str,
        prepared: tuple[dict[str, Any], dict[str, Any], Any, list[dict[str, Any]]],
        preparation: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        preparation = preparation or self.prepare_accept(
            workspace_id, workflow_key=workflow_key, prepared=prepared
        )
        active_revision = preparation["revision"]
        definition = preparation["definition"]
        items = preparation["items"]
        expansion = preparation["expansion"]
        node_config = preparation["node_config"]
        node_code_versions = preparation["node_code_versions"]
        context = preparation["context"]
        digest_payload = preparation["digest_payload"]
        run_id = self.batch_queries.accepted_run_id(workspace_id, workflow_key, ITEMS_SOURCE_KIND, digest_payload, declarations_for(definition))  # fmt: skip
        batch = self.job_db.get_run_batch(run_id)
        if batch is not None:
            run = self.job_db.get_run(run_id)
            planning_run_id = str(batch["planning_run_id"])
        else:
            run, pins_hash = accept_items_run(
                self.job_db,
                definition=definition,
                workspace_id=workspace_id,
                workflow_key=workflow_key,
                source_kind=ITEMS_SOURCE_KIND,
                digest_payload=digest_payload,
                status="created",
                node_code_versions=node_code_versions,
            )
            planning_run = self.batch_queries.accept_planning_run(
                run,
                workspace_id=workspace_id,
                workflow_key=workflow_key,
            )
            run_id = str(run["id"])
            planning_run_id = str(planning_run["id"])
            batch = self.job_db.get_run_batch(run_id)
            if batch is None:
                spec = {
                    "phase": "planning",
                    "items": items,
                    "workflow_revision_id": str(active_revision["id"]),
                    "node_config": node_config,
                    "node_code_versions": node_code_versions,
                    "resource_pins_hash": pins_hash,
                    "run_expansion": asdict(expansion),
                    "share": _share_context_spec(context),
                    "planning_attempt": 1,
                }
                self.job_db.create_run_batch(
                    run_id,
                    workspace_id,
                    spec,
                    0,
                    created_by,
                    status="planning",
                    planning_run_id=planning_run_id,
                )
                batch = self.job_db.get_run_batch(run_id)
        if run is None or batch is None:
            raise RuntimeError("run expansion accept did not return its rows")
        if str(batch["planning_run_id"]) != planning_run_id:
            raise ConflictError("Existing expansion has a different internal planning run")
        if batch["status"] in ("failed", "cancelled") or (
            batch["status"] == "completed"
            and self.job_db.count_jobs_in_run(run_id) < int(batch["jobs_created"])
        ):
            current = json.loads(str(batch["target_spec_json"]))
            restart = current.get("phase") == "planning"
            observed_planning_attempt = None
            if restart:
                observed_planning_attempt = int(current.get("planning_attempt") or 1)
                current["planning_attempt"] = observed_planning_attempt + 1
                current.pop("expanded_items", None)
                current.pop("planning_artifact", None)
            reset = self.batch_queries.reset(
                run_id,
                target_spec=current,
                items_total=0 if restart else len(current.get("expanded_items") or []),
                restart_planning=restart,
                observed_planning_attempt=observed_planning_attempt,
                created_by=created_by,
            )
            if restart and reset is None:
                raise ConflictError("Planning reset is stale; retry the submission")
            if reset is not None:
                batch = reset
                run = self.job_db.update_intake_run(
                    run_id,
                    created_count=self.job_db.count_jobs_in_run(run_id),
                    status="created",
                    error_message="",
                )
        current = json.loads(str(batch["target_spec_json"]))
        if current.get("phase") == "planning":
            self.ensure_planning_job(batch)
            batch = self.job_db.get_run_batch(run_id) or batch
        self.job_db.assert_studio_agent_async_acceptable(
            created_by, run_id, json.dumps(current, ensure_ascii=False, sort_keys=True)
        )
        self.job_db.record_studio_agent_run_acceptance(created_by, run_id)
        return run, batch

    def ensure_planning_job(self, batch: dict[str, Any]) -> str:
        run_id = str(batch["run_id"])
        workspace_id = str(batch["workspace_id"])
        payload = json.loads(str(batch["target_spec_json"]))
        existing_id = str(batch.get("planning_job_id") or "")
        if existing_id:
            return existing_id
        revision = self.job_db.get_workflow_revision(
            workspace_id, workspace_id, str(payload["workflow_revision_id"])
        )
        if revision is None:
            raise InvalidOperationError("Frozen planning workflow revision no longer exists")
        definition = workflow_definition_from_dict(json.loads(revision["definition_json"]))
        attempt = int(payload.get("planning_attempt") or 1)
        item = dict(payload["items"][0])
        item["client_token"] = _planning_client_token(str(batch["planning_run_id"]), attempt)
        candidate = resolve_run_items(self.job_db, workspace_id, [item])[0]
        pins_hash = str(payload.get("resource_pins_hash") or "")
        job_id = scoped_job_id(workspace_id, workspace_id, str(candidate["entity_id"]), pins_hash)
        job = self.job_db.get_job(job_id)
        if job is None:
            fresh = self.pipeline.collect_fresh_candidates(workspace_id, [candidate], pins_hash)
            if fresh:
                created = self.pipeline.insert_jobs(
                    candidates=fresh,
                    workflow_key=workspace_id,
                    run_id=str(batch["planning_run_id"]),
                    definition=definition,
                    workspace_id=workspace_id,
                    revision=revision,
                    node_config=payload.get("node_config") or {},
                    notify=notify_schedulable_work,
                    resource_pins_hash=pins_hash,
                )
                self.pipeline.record_jobs_created(workspace_id, [str(value) for value in created])
            job = self.job_db.get_job(job_id)
        if job is None or str(job["run_id"]) != str(batch["planning_run_id"]):
            raise ConflictError("Internal planning job identity is owned by another run")
        updated = self.batch_queries.set_planning_job(batch, job_id)
        if updated is None:
            current = self.job_db.get_run_batch(run_id)
            if current is None or str(current.get("planning_job_id") or "") != job_id:
                raise ConflictError("Internal planning job assignment was superseded")
        return job_id

    def poll_planning(self, batch: dict[str, Any]) -> str:
        run_id = str(batch["run_id"])
        job_id = self.ensure_planning_job(batch)
        batch["planning_job_id"] = job_id
        job = self.job_db.get_job(job_id)
        if job is None or str(job["workspace_id"]) != str(batch["workspace_id"]):
            raise InvalidOperationError("Internal planning job no longer exists")
        payload = json.loads(str(batch["target_spec_json"]))
        declaration = payload["run_expansion"]
        target_reached = (
            str(job["status"]) == "paused"
            and str(job.get("pause_reason") or "") == "target_reached"
            and str(job.get("execution_mode") or "") == "until_node"
            and str(job.get("target_node_key") or "") == str(declaration["node"])
        )
        if str(job["status"]) in _WAITING_JOB_STATUSES and not target_reached:
            self.batch_queries.release_planning(batch)
            return "waiting"
        if str(job["status"]) != "completed" and not target_reached:
            raise InvalidOperationError(
                f"Internal planning job ended as {job['status']}: {str(job.get('error_message') or '')[:300]}"
            )
        artifact, digest = self._read_planning_artifact(
            job, str(declaration["node"]), str(declaration["artifact"])
        )
        limit = int(
            self.settings.executor_runtime.workflows.max_items_per_run or MAX_EXPANSION_ITEMS
        )
        descriptors = parse_run_items(artifact, min(limit, MAX_EXPANSION_ITEMS))
        bundles = payload["share"]["bundles"]
        expanded: list[dict[str, Any]] = []
        for index, descriptor in enumerate(descriptors):
            source_job = str(descriptor["source_job_id"])
            bundle_id = bundles.get(source_job)
            if not isinstance(bundle_id, str) or not bundle_id:
                raise InvalidOperationError(
                    f"run item {index} references a source_job_id outside the package share"
                )
            item = {
                "type": "bundle",
                "bundle_id": bundle_id,
                "source_job_id": source_job,
                "client_token": expansion_client_token(run_id, index, source_job),
                "title": descriptor["title"],
            }
            if "params" in descriptor:
                item["params"] = descriptor["params"]
            expanded.append(item)
        payload["phase"] = "awaiting_confirmation"
        payload["expanded_items"] = expanded
        payload["planning_artifact"] = {
            "node": str(declaration["node"]),
            "name": str(declaration["artifact"]),
            "content_hash": digest,
        }
        updated = self.batch_queries.complete_planning(
            batch, target_spec=payload, items_total=len(expanded)
        )
        return "completed" if updated is not None else "superseded"

    def _read_planning_artifact(
        self, job: dict[str, Any], node_key: str, name: str
    ) -> tuple[bytes, str]:
        if not is_downloadable_artifact_name(name):
            raise InvalidOperationError("Invalid run_expansion artifact name")
        row = self.artifact_objects.row_for_node(str(job["id"]), node_key, name)
        if row is not None and refuse_row_outside_job_prefix(row, job):
            raise InvalidOperationError("Planning artifact storage key escapes its job prefix")
        if row is not None and self.artifact_objects.enabled:
            try:
                stream = self.artifact_objects.open_stream(row)
                payload = stream.read(RUN_ITEMS_MAX_BYTES + 1)
            except (ClientError, BotoCoreError, OSError) as exc:
                raise PlanningRetryError(
                    "Planning artifact storage is temporarily unavailable"
                ) from exc
            digest = hashlib.sha256(payload).hexdigest()
            if str(row.get("content_hash") or "") != digest:
                raise InvalidOperationError(
                    "Planning artifact bytes do not match their manifest hash"
                )
        else:
            base = resolve_job_dir(job, self.job_db.jobs_dir)
            path = resolve_within(base, name, allow_root=True)
            try:
                if not path.is_file() or path.stat().st_size > RUN_ITEMS_MAX_BYTES:
                    raise InvalidOperationError("Exact planning artifact was not produced")
                payload = path.read_bytes()
            except FileNotFoundError as exc:
                raise InvalidOperationError("Exact planning artifact was not produced") from exc
            except OSError as exc:
                raise PlanningRetryError(
                    "Planning artifact local cache is temporarily unavailable"
                ) from exc
            digest = hashlib.sha256(payload).hexdigest()
        if len(payload) > RUN_ITEMS_MAX_BYTES:
            raise InvalidOperationError("Planning artifact exceeds the size limit")
        return payload, digest

    def runtime_declaration(self, workspace_id: str) -> dict[str, Any]:
        revision = self.job_db.get_active_workflow_revision(workspace_id, workspace_id)
        if revision is None:
            raise NotFoundError("No active workflow revision")
        definition = workflow_definition_from_dict(json.loads(str(revision["definition_json"])))
        start = definition.start_node
        expansion = start.run_expansion if start is not None else None
        if expansion is None:
            return {"run_expansion": None, "node": None}
        node = definition.nodes[str(expansion.node)]
        return {
            "run_expansion": asdict(expansion),
            "node": {
                "key": node.key,
                "label": node.label or node.key,
                "config_schema": public_config_schema(node.config_schema),
            },
        }

    def preview(self, workspace_id: str, run_id: str, *, cursor: int, limit: int) -> dict[str, Any]:
        run = self.job_db.get_run(run_id)
        batch = self.job_db.get_run_batch(run_id)
        if run is None or str(run["workspace_id"]) != workspace_id or batch is None:
            raise NotFoundError("Run expansion not found")
        payload = json.loads(str(batch["target_spec_json"]))
        if payload.get("phase") == "planning" or "expanded_items" not in payload:
            raise ConflictError("Run expansion items are not ready for preview")
        items = payload["expanded_items"]
        page = items[cursor : cursor + limit]
        next_cursor = cursor + len(page)
        return {
            "items": [
                {
                    "position": cursor + offset,
                    "source_job_id": str(item["source_job_id"]),
                    "bundle_id": str(item["bundle_id"]),
                    "params": item.get("params", {}),
                    "title": expansion_item_title(item, cursor + offset),
                }
                for offset, item in enumerate(page)
            ],
            "total": len(items),
            "next_cursor": next_cursor if next_cursor < len(items) else None,
            "planning_content_hash": str(payload["planning_artifact"]["content_hash"]),
        }

    def ensure_lineage(self, batch: dict[str, Any], start: int, end: int) -> None:
        payload = json.loads(str(batch["target_spec_json"]))
        share = payload["share"]
        artifacts = share["artifacts"]
        artifacts_by_source: dict[str, list[dict[str, Any]]] = {}
        for row in artifacts:
            artifacts_by_source.setdefault(str(row["source_job_id"]), []).append(row)
        workspace_id = str(batch["workspace_id"])
        run_id = str(batch["run_id"])
        pins_hash = str(payload.get("resource_pins_hash") or "")
        expected = []
        for index in range(start, min(end, len(payload["expanded_items"]))):
            item = payload["expanded_items"][index]
            source_id = scoped_entity_id(str(item["bundle_id"]), item)
            expected.append(
                {
                    "job_id": scoped_job_id(workspace_id, workspace_id, source_id, pins_hash),
                    "source_id": source_id,
                    "bundle_id": str(item["bundle_id"]),
                    "item_index": index,
                    "params": item.get("params", {}),
                    "sources": artifacts_by_source.get(str(item["source_job_id"]), []),
                }
            )
        self.sources.ensure_lineage(
            workspace_id,
            run_id,
            share_id=str(share["share_id"]),
            generation=int(share["generation"]),
            source_workspace_id=str(share["source_workspace_id"]),
            source_package_id=int(share["source_package_id"]),
            expected=expected,
        )

    def input_sources(self, workspace_id: str, job_id: str) -> dict[str, Any]:
        job = self.job_db.get_job(job_id)
        if job is None or self.job_db.get_job_workspace(job_id) != workspace_id:
            raise NotFoundError("Job not found")
        rows = self.sources.for_job(workspace_id, job_id)
        input_doc = parse_object(job.get("input_json"))
        return {
            "job_id": job_id,
            "run_id": str(job["run_id"]),
            "item_index": int(rows[0]["item_index"]) if rows else None,
            "params": input_doc.get("params", {}),
            "sources": [
                {
                    field: (int(row[field]) if field == "source_package_id" else str(row[field]))
                    for field in (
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
                    )
                }
                | {"created_at": iso_optional(row["created_at"])}
                for row in rows
            ],
        }

from __future__ import annotations

import json
import textwrap
import uuid
from typing import Any

from server.app.jobs.queries.run_item_sources import RunItemSourceQueries
from server.app.services.materials import MaterialsService
from server.app.services.node_codes import NodeCodeService
from server.app.services.package_shares import PackageSharesService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.services.run_expansion import RunExpansionService
from server.app.services.run_service import RunService
from server.app.services.workflow_revisions import WorkflowRevisionService
from server.app.storage_paths import resolve_job_dir
from server.app.workflows.definition import workflow_definition_from_dict
from tests.fakes.storage import FakeObjectStorage
from tests.services.artifact_release.release_package_helpers import (
    create_job,
    put_artifact,
    set_manifest,
)
from tests.services.package_shares.helpers import ready_package

PLANNING_CODE = textwrap.dedent(
    """
    from workspace_libs.node_sdk import NodeContext, entrypoint

    @entrypoint
    def run(ctx: NodeContext) -> None:
        candidate = ctx.batch_payload["task_candidates"][0]
        if candidate["type"] == "bundle":
            items = []
        else:
            options = candidate.get("params", {})
            items = [
                {"source_job_id": source_job, "params": {"variant": variant, "ordinal": index}}
                for source_job in options.get("source_job_ids", [])
                for index, variant in enumerate(options.get("variants", []))
            ]
        ctx.artifacts.write_json(
            "run_items.json", {"format": "agent-legion-run-items-v1", "items": items}
        )
    """
)

CONSUME_CODE = textwrap.dedent(
    """
    import hashlib
    from pathlib import Path
    from workspace_libs.node_sdk import NodeContext, entrypoint

    @entrypoint
    def run(ctx: NodeContext) -> None:
        candidate = ctx.batch_payload["task_candidates"][0]
        payload = (Path(ctx.material["path"]) / "result.json").read_bytes()
        ctx.artifacts.write_json(
            "output.json",
            {"content_hash": hashlib.sha256(payload).hexdigest(), "params": candidate["params"]},
        )
    """
)


def publish_expansion_workflow(
    job_db: Any,
    workspace_id: str,
    *,
    shared_resource_id: str = "",
    planning_config_schema: dict[str, Any] | None = None,
    with_expansion: bool = True,
) -> dict[str, Any]:
    codes = NodeCodeService(job_db)
    for node_key, code in (("prepare", PLANNING_CODE), ("consume", CONSUME_CODE)):
        codes.save_draft(workspace_id, workspace_id, node_key, code, "user:test")
        codes.publish(workspace_id, workspace_id, node_key)
    shared_resources = [shared_resource_id] if shared_resource_id else []
    raw = {
        "key": workspace_id,
        "label": workspace_id,
        "nodes": {
            "start": {
                "type": "start",
                "accepted_item_types": ["material", "bundle"],
                **(
                    {"run_expansion": {"node": "prepare", "artifact": "run_items.json"}}
                    if with_expansion
                    else {}
                ),
            },
            "prepare": {
                "type": "code",
                "outputs": ["run_items.json"],
                "shared_resources": shared_resources,
                "config_schema": planning_config_schema or {},
            },
            "consume": {
                "type": "code",
                "outputs": ["output.json"],
                "shared_resources": shared_resources,
            },
        },
        "edges": [
            {"source": "start", "target": "prepare"},
            {"source": "start", "target": "consume"},
        ],
    }
    return WorkflowRevisionService(job_db).publish_workspace_revision(
        workspace_id, workflow_definition_from_dict(raw)
    )


def seed_share(
    job_db: Any,
    settings: Any,
    storage: FakeObjectStorage,
    *,
    source_workspace_id: str,
    target_workspace_id: str,
    payloads: list[bytes] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    payloads = payloads or [b"first-source", b"second-source"]
    package, jobs, _ = ready_package(
        job_db,
        settings,
        storage,
        payloads,
        source_workspace_id=source_workspace_id,
        target_workspace_id=target_workspace_id,
    )
    receipt = PackageSharesService(job_db, storage).share(
        source_workspace_id,
        int(package["package_id"]),
        target_workspace_id=target_workspace_id,
        idempotency_key=f"share-{uuid.uuid4().hex}",
        created_by="user:test",
    )
    return receipt, jobs


def expansion_service(job_db: Any, settings: Any, storage: FakeObjectStorage) -> RunService:
    return RunService(job_db, settings, materials_service=MaterialsService(job_db, storage))


def manifest_item(receipt: dict[str, Any], jobs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "type": "material",
        "material_id": str(receipt["manifest_material_id"]),
        "params": {
            "source_job_ids": [str(job["id"]) for job in jobs],
            "variants": ["v-a", "v-b", "v-c"],
        },
    }


def complete_planning_with_items(
    job_db: Any,
    settings: Any,
    batch: dict[str, Any],
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    job = job_db.get_job(str(batch["planning_job_id"]))
    assert job is not None
    payload = json.dumps(
        {"format": "agent-legion-run-items-v1", "items": items}, ensure_ascii=False
    ).encode("utf-8")
    path = resolve_job_dir(job, settings.jobs_dir) / "run_items.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    job_db.pause_job(str(job["id"]), "target_reached")
    with job_db.write() as conn:
        conn.execute("update jobs set status='paused' where id=%s", (str(job["id"]),))
    return job_db.get_job(str(job["id"]))


def drain_feeder(feeder: RunBatchFeeder, *, max_ticks: int = 100) -> None:
    for _ in range(max_ticks):
        if not feeder.consume_once():
            return
    raise AssertionError("feeder did not become idle")


def preview_items(
    service: RunService, workspace_id: str, run_id: str, *, cursor: int = 0, limit: int = 100
) -> dict[str, Any]:
    return RunExpansionService(service).preview(workspace_id, run_id, cursor=cursor, limit=limit)


def input_sources(service: RunService, workspace_id: str, job_id: str) -> dict[str, Any]:
    return RunExpansionService(service).input_sources(workspace_id, job_id)


def source_rows(job_db: Any, job_id: str) -> list[dict[str, Any]]:
    return RunItemSourceQueries(job_db).for_job(str(job_db.get_job(job_id)["workspace_id"]), job_id)


def upload_planning_artifact(
    job_db: Any,
    storage: FakeObjectStorage,
    job: dict[str, Any],
    payload: bytes,
    *,
    content_hash: str | None = None,
) -> None:
    put_artifact(
        job_db,
        storage,
        job,
        payload,
        name="run_items.json",
        node_key="prepare",
        content_hash=content_hash,
    )


def create_plain_job(job_db: Any, workspace_id: str, source_id: str) -> dict[str, Any]:
    set_manifest(job_db, workspace_id, ["result.json"])
    return create_job(job_db, workspace_id, source_id, status="queued")


def create_visible_expansion_job(
    job_db: Any, workspace_id: str, revision: dict[str, Any], source_id: str
) -> dict[str, Any]:
    return job_db.create_job(
        workflow_key=workspace_id,
        source_type="bundle",
        source_id=source_id,
        run_id="",
        title=source_id,
        node_keys=["consume"],
        workspace_id=workspace_id,
        workflow_revision_id=str(revision["id"]),
        workflow_version=int(revision["version"]),
        workflow_definition_hash=str(revision["definition_hash"]),
        workflow_definition_snapshot_json=str(revision["definition_json"]),
    )


def fail_expansion_node(
    job_db: Any,
    job: dict[str, Any],
    node_key: str,
    error_message: str,
    *,
    category: str = "technical",
) -> dict[str, Any]:
    run = job_db.start_node_run(
        str(job["id"]), node_key, ["cmd"], f"logs/{job['id']}-{node_key}.log"
    )
    assert run is not None
    with job_db.write() as conn:
        conn.execute(
            "update node_runs set status='failed', error_message=%s,"
            " failure_category=%s, failure_detail='injected', finished_at=current_timestamp"
            " where id=%s",
            (error_message, category, run["id"]),
        )
        conn.execute(
            "update job_nodes set status='failed', error_message=%s"
            " where job_id=%s and node_key=%s",
            (error_message, job["id"], node_key),
        )
        conn.execute("update jobs set status='failed' where id=%s", (job["id"],))
    return run


def seed_failed_expansion_pair(
    job_db: Any,
    settings: Any,
    storage: FakeObjectStorage,
    *,
    source_workspace_id: str,
    target_workspace_id: str,
) -> dict[str, Any]:
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id=source_workspace_id,
        target_workspace_id=target_workspace_id,
    )
    revision = publish_expansion_workflow(job_db, target_workspace_id)
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        target_workspace_id,
        workflow_key=target_workspace_id,
        items=[manifest_item(receipt, source_jobs)],
        created_by="user:test",
    )
    batch = job_db.get_run_batch(accepted["run"]["id"])
    planning = job_db.get_job(str(batch["planning_job_id"]))
    ordinary = create_visible_expansion_job(
        job_db, target_workspace_id, revision, "ordinary-failed-target"
    )
    planning_run = fail_expansion_node(
        job_db, planning, "prepare", "review planning failure marker"
    )
    fail_expansion_node(job_db, ordinary, "consume", "ordinary visible failure")
    return {
        "service": service,
        "receipt": receipt,
        "source_jobs": source_jobs,
        "revision": revision,
        "accepted": accepted,
        "planning": planning,
        "planning_node_run": planning_run,
        "ordinary": ordinary,
    }

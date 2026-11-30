from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from server.app.executors.code import CodeExecutor
from server.app.executors.models import ExecutionContext
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.node_codes import NodeCodeService
from server.app.services.run_batch_feeder import RunBatchFeeder
from server.app.storage_paths import resolve_job_dir
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.velites_sandbox import sandboxed
from tests.services.run_expansion.helpers import (
    CONSUME_CODE,
    PLANNING_CODE,
    drain_feeder,
    expansion_service,
    input_sources,
    manifest_item,
    preview_items,
    publish_expansion_workflow,
    seed_share,
    upload_planning_artifact,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _execute_node(job_db, settings, storage, cache_root, job, node_key, code, output_name):
    job_dir = resolve_job_dir(job, settings.jobs_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    executor = CodeExecutor(
        repo_root=REPO_ROOT,
        job_db=job_db,
        materials_cache_root=cache_root,
    )
    executor._object_storage = storage
    executor._storage_probed = True
    executor._artifact_objects = JobArtifactObjectStore(job_db, storage)
    context = ExecutionContext(
        execution_id=uuid.uuid4().hex,
        lease_id="",
        node_run_id=1,
        executor_id="code",
        workspace_id=str(job["workspace_id"]),
        job_id=str(job["id"]),
        workflow_key=str(job["workspace_id"]),
        node_key=node_key,
        capability="",
        workspace=job_db.get_workspace(str(job["workspace_id"])),
        job=job,
        job_dir=job_dir,
        log_path=job_dir / f"{node_key}.log",
        inputs=(),
        expected_outputs=(output_name,),
        node_config=json.loads(str(job["frozen_config_json"] or "{}")).get(node_key, {}),
        node_code=code,
    )
    result = executor.execute(context)
    assert result.status == "completed", result.error_message
    return job_dir / output_name


def test_two_source_jobs_by_three_variants_execute_real_code_nodes(
    job_db, settings, tmp_path, monkeypatch
) -> None:
    sandboxed(monkeypatch)
    monkeypatch.setattr(settings.executor_runtime.workflows, "custom_nodes_enabled", True)
    storage = FakeObjectStorage()
    receipt, source_jobs = seed_share(
        job_db,
        settings,
        storage,
        source_workspace_id="code-e2e-source",
        target_workspace_id="code-e2e-target",
        payloads=[b"source-bytes-a", b"source-bytes-b"],
    )
    publish_expansion_workflow(job_db, "code-e2e-target")
    service = expansion_service(job_db, settings, storage)
    accepted = service.create_run_async(
        "code-e2e-target",
        workflow_key="code-e2e-target",
        items=[manifest_item(receipt, source_jobs)],
        created_by="user:test",
    )
    run_id = accepted["run"]["id"]
    batch = job_db.get_run_batch(run_id)
    planning = job_db.get_job(batch["planning_job_id"])
    assert planning["execution_mode"] == "until_node"
    assert planning["target_node_key"] == "prepare"

    codes = NodeCodeService(job_db)
    codes.save_draft(
        "code-e2e-target",
        "code-e2e-target",
        "prepare",
        "def run():\n    return True\n",
        "user:test",
    )
    codes.publish("code-e2e-target", "code-e2e-target", "prepare")
    planning_output = _execute_node(
        job_db,
        settings,
        storage,
        tmp_path / "cache",
        planning,
        "prepare",
        PLANNING_CODE,
        "run_items.json",
    )
    planning_document = json.loads(planning_output.read_text(encoding="utf-8"))
    assert len(planning_document["items"]) == 6
    planning_document["items"][0]["title"] = "第 1 题 · 三角形 📐"
    planning_document["items"][1]["title"] = "重复条目"
    planning_document["items"][2]["title"] = "重复条目"
    planning_bytes = json.dumps(planning_document, ensure_ascii=False).encode("utf-8")
    upload_planning_artifact(job_db, storage, planning, planning_bytes)
    job_db.pause_job(str(planning["id"]), "target_reached")
    with job_db.write() as conn:
        conn.execute("update jobs set status='paused' where id=%s", (planning["id"],))

    feeder = RunBatchFeeder(job_db, settings, materials_service=service.materials_service)
    assert feeder.consume_once() is True
    assert job_db.get_run_batch(run_id)["status"] == "awaiting_confirmation"
    preview = preview_items(service, "code-e2e-target", run_id)
    expected_titles = {item["position"]: item["title"] for item in preview["items"]}
    assert preview["planning_content_hash"] == hashlib.sha256(planning_bytes).hexdigest()
    assert expected_titles[0] == "第 1 题 · 三角形 📐"
    assert expected_titles[1] == expected_titles[2] == "重复条目"
    fallback = preview["items"][3]
    assert fallback["title"] == f"{fallback['source_job_id'][-12:]} · item 4"
    assert all("handoff~" not in title for title in expected_titles.values())
    service.resume_run_batch("code-e2e-target", run_id)
    drain_feeder(feeder)
    with job_db.read() as conn:
        rows = conn.execute(
            "select * from jobs where run_id=%s order by source_id", (run_id,)
        ).fetchall()
    assert len(rows) == 6
    expected_payloads = {
        str(source_jobs[0]["id"]): b"source-bytes-a",
        str(source_jobs[1]["id"]): b"source-bytes-b",
    }
    seen = set()
    actual_titles = {}
    for row in rows:
        job = dict(row)
        _execute_node(
            job_db,
            settings,
            storage,
            tmp_path / "cache",
            job,
            "prepare",
            PLANNING_CODE,
            "run_items.json",
        )
        output_path = _execute_node(
            job_db,
            settings,
            storage,
            tmp_path / "cache",
            job,
            "consume",
            CONSUME_CODE,
            "output.json",
        )
        output = json.loads(output_path.read_text(encoding="utf-8"))
        input_doc = json.loads(job["input_json"])
        lineage = input_sources(service, "code-e2e-target", str(job["id"]))
        actual_titles[int(lineage["item_index"])] = job["title"]
        assert len(lineage["sources"]) == 1
        source = lineage["sources"][0]
        expected_hash = hashlib.sha256(expected_payloads[source["source_job_id"]]).hexdigest()
        assert output == {"content_hash": expected_hash, "params": input_doc["params"]}
        assert source["source_content_hash"] == expected_hash
        assert source["target_content_hash"] == expected_hash
        seen.add((source["source_job_id"], input_doc["params"]["variant"]))
    assert len(seen) == 6
    assert actual_titles == expected_titles
    assert job_db.get_run_batch(run_id)["jobs_created"] == 6
    replayed = service.create_run_async(
        "code-e2e-target",
        workflow_key="code-e2e-target",
        items=[manifest_item(receipt, source_jobs)],
        created_by="user:test",
    )
    assert replayed["batch"]["status"] == "completed"
    assert job_db.count_jobs_in_run(run_id) == 6
    frozen = json.loads(job_db.get_run(batch["planning_run_id"])["frozen_pins_json"])
    assert frozen["node_code_versions"]["prepare"]["version"] == 1

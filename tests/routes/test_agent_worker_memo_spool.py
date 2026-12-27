from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from server.app.agent_broker import claim_promote
from server.app.db.transaction import write_transaction
from server.app.services.node_codes import NodeCodeService
from server.app.workflows.definition import workflow_definition_from_mapping
from server.app.workflows.revision_format import serialize_definition
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.agent_worker_api import (
    claim as _claim,
)
from tests.helpers.agent_worker_api import (
    empty_archive as _empty_archive,
)
from tests.helpers.agent_worker_api import (
    enqueue_code as _enqueue_code,
)
from tests.helpers.agent_worker_api import (
    insert_code_job_rows as _insert_code_job_rows,
)
from tests.helpers.agent_worker_api import (
    make_app as _make_app,
)
from tests.helpers.agent_worker_api import (
    register as _register,
)

_PAYLOAD = b"remote-artifact-bytes" * 100


def _http_error(status: int) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": str(status), "Message": "injected"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "HeadObject",
    )


class _OneShotFaultStorage(FakeObjectStorage):
    def __init__(self, error: Exception) -> None:
        super().__init__()
        self.error = error
        self.staging_key = ""
        self.failures = 0

    def head_object(self, storage_key: str) -> Any:
        if storage_key == self.staging_key and self.failures == 0:
            self.failures += 1
            raise self.error
        return super().head_object(storage_key)


def _declare_output(app: Any, name: str) -> None:
    with write_transaction(app.state.job_db.dsn_identity) as conn:
        row = conn.execute(
            "select execution_id, manifest_json from agent_execution_requests where job_id='job-1'"
        ).fetchone()
        manifest = json.loads(row["manifest_json"])
        manifest["execution_id"] = row["execution_id"]
        manifest["workspace_id"] = "test-workspace"
        manifest["expected_outputs"] = [name]
        manifest["config_schema"] = {
            "type": "object",
            "properties": {"mode": {"type": "string"}},
        }
        conn.execute(
            "update agent_execution_requests set manifest_json=%s where job_id='job-1'",
            (json.dumps(manifest),),
        )


def _report(
    client: TestClient, token: str, claimed: dict[str, Any], ref: dict[str, Any], name: str
):
    return client.post(
        f"/api/agent-executions/{claimed['execution_id']}/result",
        headers={
            "X-Agent-Worker-Token": token,
            "X-Agent-Lease-Id": claimed["lease_id"],
            "X-Agent-Result": json.dumps(
                {"status": "completed", "exit_code": 0, "output_artifacts": {name: ref}}
            ),
        },
        content=_empty_archive(),
    )


def _running_state(app: Any) -> tuple[str, str, str, int]:
    with app.state.job_db._connect_read() as conn:
        node = conn.execute("select status from job_nodes where job_id='job-1'").fetchone()
        lease = conn.execute("select status from executor_leases where job_id='job-1'").fetchone()
        request = conn.execute(
            "select state from agent_execution_requests where job_id='job-1'"
        ).fetchone()
        manifest = conn.execute(
            "select count(*) as count from job_artifacts where job_id='job-1'"
        ).fetchone()
    return node["status"], lease["status"], request["state"], int(manifest["count"])


CODE = "def run(ctx):\n    return None\n"
CODE_HASH = hashlib.sha256(CODE.encode()).hexdigest()


def _memoize_job(job_db) -> None:
    definition = workflow_definition_from_mapping(
        {
            "key": "test-workspace",
            "label": "Memo",
            "nodes": {
                "_start": {"type": "start"},
                "node_a": {"type": "code", "memoize": True, "outputs": ["out.json"]},
            },
            "edges": [{"from": "_start", "to": "node_a"}],
        }
    )
    with job_db.write() as conn:
        conn.execute(
            "update jobs set workflow_definition_snapshot_json=%s where id='job-1'",
            (serialize_definition(definition),),
        )
    codes = NodeCodeService(job_db.dsn_identity)
    codes.save_draft("test-workspace", "test-workspace", "node_a", CODE, "test")
    codes.publish("test-workspace", "test-workspace", "node_a")


def _entries(job_db) -> list[dict]:
    with job_db.read() as conn:
        return [dict(row) for row in conn.execute("select * from node_memo_entries").fetchall()]


def test_nonfinite_config_disables_memo_without_breaking_remote_claim(
    job_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _make_app(tmp_path)
    _insert_code_job_rows(app.state.job_db, job_id="job-1", node_key="node_a")
    _memoize_job(app.state.job_db)
    _enqueue_code(app.state.agent_broker, job_id="job-1", node_key="node_a")
    _declare_output(app, "out.json")
    attach_audit = claim_promote.attach_remote_node_memo_audit

    def inject_nonfinite_manifest(conn, selected, manifest, kind, snapshot_json):
        manifest["config_schema"] = {
            "type": "object",
            "properties": {"value": {"type": "number"}},
        }
        manifest["config"] = {"value": float("inf")}
        return attach_audit(conn, selected, manifest, kind, snapshot_json)

    monkeypatch.setattr(claim_promote, "attach_remote_node_memo_audit", inject_nonfinite_manifest)
    with TestClient(app) as client:
        token = _register(client, protocol_version=2, max_code_concurrency=1)["worker_token"]
        claimed = _claim(client, token)

    assert claimed["kind"] == "code"
    with app.state.job_db.read() as conn:
        run = conn.execute(
            "select config_snapshot_json from node_runs where job_id='job-1'"
        ).fetchone()
    audit = json.loads(run["config_snapshot_json"])["_node_memo"]
    assert audit == {"version": 2, "supported": False, "reason": "non_canonical_config"}
    assert _entries(app.state.job_db) == []


def test_pending_spool_has_no_entry_until_same_execution_recovers(job_db, tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    _insert_code_job_rows(app.state.job_db, job_id="job-1", node_key="node_a")
    _memoize_job(app.state.job_db)
    _enqueue_code(app.state.agent_broker, job_id="job-1", node_key="node_a")
    _declare_output(app, "out.json")
    storage = _OneShotFaultStorage(_http_error(503))
    app.state.job_artifact_objects.storage = storage

    with TestClient(app) as client:
        token = _register(client, protocol_version=2, max_code_concurrency=1)["worker_token"]
        claimed = _claim(client, token)
        with write_transaction(app.state.job_db.dsn_identity) as conn:
            conn.execute(
                "update node_runs set agent_definition_hash=%s where job_id='job-1'",
                (CODE_HASH,),
            )
        staging_key = f"jobs-staging/test-workspace/job-1/{claimed['execution_id']}/out.json"
        storage.staging_key = staging_key
        storage.objects[staging_key] = _PAYLOAD
        ref = {
            "storage_key": staging_key,
            "size_bytes": len(_PAYLOAD),
            "content_hash": hashlib.sha256(_PAYLOAD).hexdigest(),
        }
        (app.state.settings.jobs_dir / "job-1").mkdir(parents=True, exist_ok=True)

        first = _report(client, token, claimed, ref, "out.json")
        assert first.status_code == 503, first.text
        assert _running_state(app) == ("running", "active", "claimed", 0)
        assert _entries(app.state.job_db) == []

        second = _report(client, token, claimed, ref, "out.json")
        assert second.status_code == 204, second.text
        entries = _entries(app.state.job_db)
        assert len(entries) == 1
        assert entries[0]["source_job_id"] == "job-1"
        with app.state.job_db.read() as conn:
            refs = conn.execute("select * from node_memo_object_refs").fetchall()
            authority = conn.execute(
                "select storage_key from job_artifacts where job_id='job-1'"
            ).fetchone()
            status = conn.execute("select status from job_nodes where job_id='job-1'").fetchone()
        assert len(refs) == 1 and refs[0]["released_at"] is None
        assert refs[0]["storage_key"] == authority["storage_key"] != staging_key
        assert status["status"] == "completed"

        third = _report(client, token, claimed, ref, "out.json")
        assert third.status_code == 409, third.text
        assert len(_entries(app.state.job_db)) == 1


def test_worker_requeue_preserves_force_until_real_terminal_result(job_db, tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    _insert_code_job_rows(app.state.job_db, job_id="job-1", node_key="node_a")
    _memoize_job(app.state.job_db)
    marker = "node_memo:force_recompute"
    with write_transaction(app.state.job_db.dsn_identity) as conn:
        conn.execute("update job_nodes set stale_reason=%s where job_id='job-1'", (marker,))
    _enqueue_code(app.state.agent_broker, job_id="job-1", node_key="node_a")
    app.state.job_artifact_objects.storage = FakeObjectStorage()

    with TestClient(app) as client:
        token = _register(client, protocol_version=2, max_code_concurrency=1)["worker_token"]
        claimed = _claim(client, token)
        with app.state.job_db.read() as conn:
            row = conn.execute(
                "select status, stale_reason from job_nodes where job_id='job-1'"
            ).fetchone()
        assert row["status"] == "running" and row["stale_reason"] == marker
        with write_transaction(app.state.job_db.dsn_identity) as conn:
            conn.execute(
                "update agent_execution_requests set heartbeat_at='2000-01-01 00:00:00+00'"
                " where execution_id=%s",
                (claimed["execution_id"],),
            )
            conn.execute("update agent_workers set last_seen_at='2000-01-01 00:00:00+00'")
        assert app.state.agent_broker.sweep_expired_claims() == [claimed["execution_id"]]
        with app.state.job_db.read() as conn:
            row = conn.execute(
                "select status, stale_reason from job_nodes where job_id='job-1'"
            ).fetchone()
        assert row["status"] == "pending" and row["stale_reason"] == marker

        reclaimed = _claim(client, token)
        failed = client.post(
            f"/api/agent-executions/{reclaimed['execution_id']}/result",
            headers={
                "X-Agent-Worker-Token": token,
                "X-Agent-Lease-Id": reclaimed["lease_id"],
                "X-Agent-Result": json.dumps(
                    {"status": "failed", "exit_code": 1, "error_message": "forced failure"}
                ),
            },
            content=_empty_archive(),
        )
        assert failed.status_code == 204
        with app.state.job_db.read() as conn:
            row = conn.execute(
                "select status, stale_reason from job_nodes where job_id='job-1'"
            ).fetchone()
        assert row["status"] == "failed" and row["stale_reason"] == ""

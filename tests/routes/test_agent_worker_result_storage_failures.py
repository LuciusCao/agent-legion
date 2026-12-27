"""Storage-failure barriers on the real Agent Worker /result route (#1695)."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import urllib3
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError
from botocore.response import StreamingBody
from fastapi.testclient import TestClient

from server.app.db.transaction import write_transaction
from server.app.executors import _artifact_promotion as promotion
from tests.fakes.storage import FakeObjectStorage
from tests.helpers.agent_worker_api import (
    claim as _claim,
)
from tests.helpers.agent_worker_api import (
    empty_archive as _empty_archive,
)
from tests.helpers.agent_worker_api import (
    make_app as _make_app,
)
from tests.helpers.agent_worker_api import (
    register as _register,
)
from tests.helpers.agent_worker_api import (
    seed_request as _seed_request,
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


def _copy_precondition_failed() -> ClientError:
    return ClientError(
        {
            "Error": {"Code": "PreconditionFailed", "Message": "source changed"},
            "ResponseMetadata": {"HTTPStatusCode": 412},
        },
        "CopyObject",
    )


class _ProtocolErrorStream(io.BytesIO):
    def read(self, amt: int | None = None) -> bytes:
        raise urllib3.exceptions.ProtocolError("injected mid-stream reset")


class _OneShotFaultStorage(FakeObjectStorage):
    def __init__(self, operation: str, error: Exception | None) -> None:
        super().__init__()
        self.operation = operation
        self.error = error
        self.staging_key = ""
        self.failures = 0

    def _maybe_fail(self, operation: str, key: str) -> None:
        if operation == self.operation and key == self.staging_key and self.failures == 0:
            self.failures += 1
            assert self.error is not None
            raise self.error

    def head_object(self, storage_key: str):  # noqa: ANN202
        self._maybe_fail("head", storage_key)
        return super().head_object(storage_key)

    def open_stream(self, storage_key: str, *, if_match: str = ""):  # noqa: ANN202
        if self.operation == "stream" and storage_key == self.staging_key and self.failures == 0:
            self.failures += 1
            payload = self.objects[storage_key]
            return StreamingBody(_ProtocolErrorStream(payload), len(payload))
        self._maybe_fail("get", storage_key)
        return super().open_stream(storage_key, if_match=if_match)

    def copy_object(self, source_key: str, destination_key: str, *, source_etag: str = "") -> None:
        self._maybe_fail("copy", source_key)
        super().copy_object(source_key, destination_key, source_etag=source_etag)


def _declare_output(app: Any, name: str) -> None:
    with write_transaction(app.state.job_db.dsn_identity) as conn:
        row = conn.execute(
            "select execution_id, manifest_json from agent_execution_requests where job_id='job-1'"
        ).fetchone()
        manifest = json.loads(row["manifest_json"])
        manifest["execution_id"] = row["execution_id"]
        manifest["workspace_id"] = "test-workspace"
        manifest["expected_outputs"] = [name]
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
                {
                    "status": "completed",
                    "exit_code": 0,
                    "output_artifacts": {name: ref},
                }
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


def _exercise_outage(
    tmp_path: Path,
    operation: str,
    error: Exception | None,
    *,
    name: str = "out.json",
    raw: bytes = _PAYLOAD,
    stored: bytes | None = None,
) -> None:
    app = _make_app(tmp_path)
    _seed_request(app.state.job_db, job_id="job-1", limit=2)
    _declare_output(app, name)
    storage = _OneShotFaultStorage(operation, error)
    app.state.job_artifact_objects.storage = storage

    with TestClient(app) as client:
        token = _register(client)["worker_token"]
        claimed = _claim(client, token)
        suffix = ".gz" if stored is not None else ""
        staging_key = f"jobs-staging/test-workspace/job-1/{claimed['execution_id']}/{name}{suffix}"
        storage.staging_key = staging_key
        storage.objects[staging_key] = raw if stored is None else stored
        ref = {
            "storage_key": staging_key,
            "size_bytes": len(storage.objects[staging_key]),
            "content_hash": hashlib.sha256(raw).hexdigest(),
        }
        (app.state.settings.jobs_dir / "job-1").mkdir(parents=True, exist_ok=True)

        first = _report(client, token, claimed, ref, name)
        assert first.status_code == 503, first.text
        assert _running_state(app) == ("running", "active", "claimed", 0)
        bundle_dir = Path(app.state.agent_broker.bundle_dir)
        assert list(bundle_dir.glob(".result-*")) == []
        assert list(bundle_dir.glob("*.result.tar.gz")) == []
        assert staging_key in storage.objects

        second = _report(client, token, claimed, ref, name)
        assert second.status_code == 204, second.text
        third = _report(client, token, claimed, ref, name)
        assert third.status_code == 409, third.text

        row = app.state.job_artifact_objects.lookup("job-1", name)
        assert row is not None
        assert row["content_hash"] == hashlib.sha256(raw).hexdigest()
        assert row["size_bytes"] == len(storage.objects[row["storage_key"]])
        assert row["storage_key"] != staging_key
        assert storage.objects[row["storage_key"]] == (raw if stored is None else stored)
        output = app.state.settings.jobs_dir / "job-1" / name
        assert output.read_bytes() == raw
        with app.state.job_db._connect_read() as conn:
            cas = conn.execute(
                "select count(*) as count from artifact_refs where job_id='job-1' and name=%s",
                (name,),
            ).fetchone()
            done = conn.execute("select status from job_nodes where job_id='job-1'").fetchone()
            manifest = conn.execute(
                "select count(*) as count from job_artifacts where job_id='job-1' and name=%s",
                (name,),
            ).fetchone()
            runs = conn.execute(
                "select count(*) as count from node_runs where job_id='job-1'"
            ).fetchone()
            requests = conn.execute(
                "select count(*) as count from agent_execution_requests where job_id='job-1'"
            ).fetchone()
        assert int(cas["count"]) == 0
        assert int(manifest["count"]) == 1
        assert int(runs["count"]) == 1
        assert int(requests["count"]) == 1
        assert done["status"] == "completed"
        assert staging_key not in storage.objects


@pytest.mark.parametrize(
    ("operation", "error"),
    [
        ("head", _http_error(503)),
        ("get", ReadTimeoutError(endpoint_url="https://s3.test")),
        ("copy", EndpointConnectionError(endpoint_url="https://s3.test")),
        ("stream", None),
    ],
)
def test_result_storage_outage_retries_same_execution_then_late_duplicate_409(
    tmp_path: Path, operation: str, error: Exception | None
) -> None:
    _exercise_outage(tmp_path, operation, error)


def test_legacy_copy_precondition_retries_then_late_duplicate_409(tmp_path: Path) -> None:
    _exercise_outage(tmp_path, "copy", _copy_precondition_failed())


def test_nested_gzip_large_output_recovers_without_cas(tmp_path: Path) -> None:
    raw = b"large-media-block" * 131072
    _exercise_outage(
        tmp_path,
        "get",
        ReadTimeoutError(endpoint_url="https://s3.test"),
        name="reports/final.bin",
        raw=raw,
        stored=gzip.compress(raw),
    )


def test_head_403_remains_a_failed_verdict_not_a_retryable_503(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    _seed_request(app.state.job_db, job_id="job-1", limit=2)
    _declare_output(app, "out.json")
    storage = _OneShotFaultStorage("head", _http_error(403))
    app.state.job_artifact_objects.storage = storage

    with TestClient(app) as client:
        token = _register(client)["worker_token"]
        claimed = _claim(client, token)
        assert claimed["manifest"]["expected_outputs"] == ["out.json"]
        assert app.state.agent_completion.object_store is app.state.job_artifact_objects
        assert app.state.agent_completion.object_store.storage is storage
        staging_key = f"jobs-staging/test-workspace/job-1/{claimed['execution_id']}/out.json"
        storage.staging_key = staging_key
        storage.objects[staging_key] = _PAYLOAD
        ref = {
            "storage_key": staging_key,
            "size_bytes": len(_PAYLOAD),
            "content_hash": hashlib.sha256(_PAYLOAD).hexdigest(),
        }
        (app.state.settings.jobs_dir / "job-1").mkdir(parents=True, exist_ok=True)

        response = _report(client, token, claimed, ref, "out.json")

        assert response.status_code == 204, response.text
        with app.state.job_db._connect_read() as conn:
            node = conn.execute("select status from job_nodes where job_id='job-1'").fetchone()
            run = conn.execute(
                "select status, error_message from node_runs where job_id='job-1'"
            ).fetchone()
            manifest = conn.execute(
                "select count(*) as count from job_artifacts where job_id='job-1'"
            ).fetchone()
        assert node["status"] == "failed"
        assert int(manifest["count"]) == 0
        assert "403" in run["error_message"], (claimed, run)
        assert storage.failures == 1
        assert staging_key in storage.objects


def _exercise_db_ack_fault(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    committed: bool,
    error: Exception,
) -> None:
    app = _make_app(tmp_path)
    _seed_request(app.state.job_db, job_id="job-1", limit=2)
    _declare_output(app, "out.json")
    storage = FakeObjectStorage()
    app.state.job_artifact_objects.storage = storage
    real_write_transaction = promotion.write_transaction

    @contextmanager
    def lose_db_ack(*args: Any, **kwargs: Any):
        with real_write_transaction(*args, **kwargs) as conn:
            yield conn
            if not committed:
                raise error
        if committed:
            raise error

    monkeypatch.setattr(promotion, "write_transaction", lose_db_ack)
    with TestClient(app) as client:
        token = _register(client)["worker_token"]
        claimed = _claim(client, token)
        staging_key = f"jobs-staging/test-workspace/job-1/{claimed['execution_id']}/out.json"
        storage.objects[staging_key] = _PAYLOAD
        ref = {
            "storage_key": staging_key,
            "size_bytes": len(_PAYLOAD),
            "content_hash": hashlib.sha256(_PAYLOAD).hexdigest(),
        }
        (app.state.settings.jobs_dir / "job-1").mkdir(parents=True, exist_ok=True)

        response = _report(client, token, claimed, ref, "out.json")
        row = app.state.job_artifact_objects.lookup("job-1", "out.json")
        assert (response.status_code, row is not None) == (204, committed)

        retry = _report(client, token, claimed, ref, "out.json")
        assert retry.status_code == 409, retry.text
        with app.state.job_db._connect_read() as conn:
            manifest = conn.execute(
                "select count(*) as count from job_artifacts where job_id='job-1' and name='out.json'"
            ).fetchone()
            run = conn.execute(
                "select status, error_message from node_runs where job_id='job-1'"
            ).fetchone()
        assert int(manifest["count"]) == (1 if committed else 0)
        assert run["status"] == "failed"
        assert "db ack lost" in run["error_message"]
        if not committed:
            assert not (app.state.settings.jobs_dir / "job-1" / "out.json").exists()


@pytest.mark.parametrize("committed", [True, False], ids=["commit-then-ack-loss", "rollback"])
@pytest.mark.parametrize(
    "error",
    [ConnectionError("db ack lost"), TimeoutError("db ack lost")],
    ids=["connection-error", "timeout-error"],
)
def test_db_commit_outcomes_never_enter_remote_storage_503(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    committed: bool,
    error: Exception,
) -> None:
    _exercise_db_ack_fault(tmp_path, monkeypatch, committed=committed, error=error)

"""Key grammar, bounded probes and per-key deletion primitives for S3 GC."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from server.app.services import s3_jobs_gc
from server.app.services.s3_gc_report import AtomicJsonlReport, GcSummary
from server.app.services.s3_job_authority_gc import material_key_single_use
from server.app.services.s3_jobs_gc import ObjectEntry

pytestmark = pytest.mark.no_db


def _entry(key: str) -> ObjectEntry:
    return ObjectEntry(key, datetime.now(UTC) - timedelta(hours=48), 10)


def test_make_db_key_existence_uses_targeted_batches_without_full_root_load() -> None:
    calls: list[list[str]] = []

    class _Queries:
        def scan_object_storage_keys(self, keys: list[str]) -> set[str]:
            calls.append(list(keys))
            return {key for key in keys if key.endswith("live.json")}

        def all_object_storage_keys(self) -> set[str]:
            raise AssertionError("full root materialization is forbidden")

    exists = s3_jobs_gc.make_db_key_existence(_Queries())  # type: ignore[arg-type]
    assert exists(["jobs/ws/job/dead.json", "jobs/ws/job/live.json"]) == {"jobs/ws/job/live.json"}
    assert calls == [["jobs/ws/job/dead.json", "jobs/ws/job/live.json"]]


def test_material_shaped_key_grammar() -> None:
    assert s3_jobs_gc.material_shaped_key(f"ws1/{'a' * 64}/g0/doc.txt")
    assert s3_jobs_gc.material_shaped_key(f"ws1/{'a' * 64}/v2g0/m_{'e' * 32}/doc.txt")
    assert s3_jobs_gc.material_shaped_key(f"jobs-staging/{'b' * 64}/g2/dir/.rollback/f.bin")
    assert not s3_jobs_gc.material_shaped_key("jobs/ws-x/ws-x_q1/dead.json")
    assert not s3_jobs_gc.material_shaped_key(f"jobs/{'c' * 64}/old-name.txt")
    assert not s3_jobs_gc.material_shaped_key("ws1/hash/g2")
    assert not s3_jobs_gc.material_shaped_key("ws1/hash/g2x/f.txt")


def test_material_key_single_use_grammar() -> None:
    mid = "m_" + "a" * 32
    assert material_key_single_use(f"ws1/{'b' * 64}/v2g0/{mid}/doc.txt")
    assert material_key_single_use(f"jobs-staging/{'c' * 64}/v2g1/{mid}/f.bin")
    assert not material_key_single_use(f"ws1/{'b' * 64}/g0/doc.txt")
    assert not material_key_single_use(f"ws1/{'b' * 64}/g0/{'a' * 32}/doc.txt")
    assert not material_key_single_use(f"ws1/{'b' * 64}/g0/{mid}/doc.txt")
    assert not material_key_single_use(f"ws1/{'b' * 64}/doc.txt")
    assert not material_key_single_use(f"ws1/{'b' * 64}/inline-{'d' * 32}")
    assert not material_key_single_use(f"ws1/{'b' * 64}/v2g0/notanid/doc.txt")
    assert not material_key_single_use(f"ws1/{'b' * 64}/v2g0/m_{'a' * 31}/doc.txt")
    assert not material_key_single_use(f"ws1/{'b' * 64}/v2gx/{mid}/doc.txt")
    assert not material_key_single_use("jobs/ws-x/ws-x_q1/dead.json")


def test_job_authority_key_single_use_grammar() -> None:
    attempt = "a" * 32
    assert s3_jobs_gc.job_authority_key_single_use(f"jobs/ws/job/.v/{attempt}/out.json")
    assert s3_jobs_gc.job_authority_key_single_use(f"jobs/ws/job/.v/{attempt}/dir/out.json.gz")
    assert not s3_jobs_gc.job_authority_key_single_use("jobs/ws/job/out.json")
    assert not s3_jobs_gc.job_authority_key_single_use(f"jobs/ws/job/.v/{attempt}/")
    assert not s3_jobs_gc.job_authority_key_single_use(f"jobs/ws/job/.v/{'A' * 32}/out.json")
    assert not s3_jobs_gc.job_authority_key_single_use(f"other/ws/job/.v/{attempt}/out.json")


def test_staging_key_requires_exact_single_use_identity_shape() -> None:
    assert s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job/execution/out.json")
    assert s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job/lease/a/out.json")
    assert not s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job/out.json")
    assert not s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job//out.json")
    assert not s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job/execution/")


def test_rollback_exemption_is_scoped_and_excludes_material_shapes() -> None:
    assert s3_jobs_gc._rollback_backup_exempt("jobs/ws/job/.rollback/out.json")
    assert s3_jobs_gc._rollback_backup_exempt(
        "jobs-staging/ws/job/execution/.rollback/attempt/out.json"
    )
    assert not s3_jobs_gc._rollback_backup_exempt("ws/hash/g0/dir/.rollback/file.bin")
    assert not s3_jobs_gc._rollback_backup_exempt(
        f"jobs-staging/{'a' * 64}/g2/dir/.rollback/file.bin"
    )
    assert not s3_jobs_gc._rollback_backup_exempt("other/ws/job/.rollback/out.json")


class _Deleter:
    def __init__(self, response: dict | Exception | None) -> None:
        self.response = response
        self.calls: list[list[str]] = []

    def delete_objects(self, Bucket, Delete):  # noqa: ANN001, N803 - boto3 shape
        keys = [item["Key"] for item in Delete["Objects"]]
        self.calls.append(keys)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def test_delete_batch_records_per_key_errors_without_counting_them_as_deleted() -> None:
    failed = _entry("jobs/ws/job/.v/" + "a" * 32 + "/failed.json")
    deleted = _entry("jobs/ws/job/.v/" + "b" * 32 + "/deleted.json")
    client = _Deleter({"Errors": [{"Key": failed.key, "Code": "SlowDown"}]})
    summary = GcSummary("apply")

    s3_jobs_gc.delete_batch(client, "bucket", [failed, deleted], "authority", summary, None)

    assert summary.stat("authority", "delete_error", phase="apply").objects == 1
    assert summary.stat("authority", "deleted", phase="apply").objects == 1
    assert summary.error_count == 1


def test_delete_batch_transport_failure_records_every_key_and_redacts_logs(caplog) -> None:
    entries = [_entry("jobs/ws/job/.v/" + "a" * 32 + "/secret-name.json")]
    client = _Deleter(RuntimeError("https://s3.invalid/?X-Amz-Signature=do-not-log"))
    summary = GcSummary("apply")

    with caplog.at_level("WARNING"):
        s3_jobs_gc.delete_batch(client, "bucket", entries, "authority", summary, None)

    assert summary.stat("authority", "delete_error", phase="apply").objects == 1
    assert entries[0].key not in caplog.text
    assert "do-not-log" not in caplog.text
    assert "RuntimeError" not in caplog.text
    assert "error_sha256_16=" in caplog.text


@pytest.mark.parametrize("response", [{"Errors": [{"Code": "MissingKey"}]}, {"Errors": None}, None])
def test_malformed_delete_response_does_not_claim_unattributed_success(tmp_path, response) -> None:
    entries = [_entry("jobs/ws/job/.v/" + "a" * 32 + "/out.json")]
    client = _Deleter(response)
    summary = GcSummary("apply")
    destination = tmp_path / "report.jsonl"

    with AtomicJsonlReport(destination) as reporter:
        s3_jobs_gc.delete_batch(client, "bucket", entries, "authority", summary, reporter)
        reporter.finish(summary)

    assert summary.stat("authority", "delete_error", phase="apply").objects == 1
    assert summary.stat("authority", "deleted", phase="apply").objects == 0
    assert "InvalidDeleteResponse" in destination.read_text()

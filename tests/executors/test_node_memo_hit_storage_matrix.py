from __future__ import annotations

import io
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

from server.app.jobs import JobQueries
from tests.executors.node_memo_hit_helpers import completed_case, lookup, target_case
from tests.executors.node_memo_store_helpers import _entries
from tests.fakes.storage import FakeObjectStorage


class _OperationFaultStorage(FakeObjectStorage):
    def __init__(self, operation: str, code: str) -> None:
        super().__init__()
        self.operation = operation
        self.code = code
        self.source_keys: set[str] = set()

    def _raise(self) -> None:
        if self.code == "timeout":
            raise TimeoutError("injected timeout")
        raise ClientError({"Error": {"Code": self.code, "Message": "injected"}}, "MemoOperation")

    def _matches(self, key: str, domain: str) -> bool:
        return (key in self.source_keys) == (domain == "source")

    def head_object(self, storage_key: str):
        domain, _, operation = self.operation.partition("_")
        if operation == "head" and self._matches(storage_key, domain):
            self._raise()
        return super().head_object(storage_key)

    def open_stream(self, storage_key: str, *, if_match: str = ""):
        domain, _, operation = self.operation.partition("_")
        if operation == "get" and self._matches(storage_key, domain):
            if self.code == "truncated":
                payload = self.objects[storage_key]
                return io.BytesIO(payload[:-1])
            self._raise()
        return super().open_stream(storage_key, if_match=if_match)

    def copy_object(self, source_key: str, destination_key: str, *, source_etag: str = "") -> None:
        if self.operation == "copy":
            self._raise()
        super().copy_object(source_key, destination_key, source_etag=source_etag)


@pytest.mark.parametrize(
    ("operation", "code"),
    [
        ("source_head", "401"),
        ("source_get", "403"),
        ("source_get", "truncated"),
        ("copy", "404"),
        ("copy", "412"),
        ("copy", "500"),
        ("copy", "503"),
        ("copy", "timeout"),
        ("target_head", "500"),
        ("target_head", "timeout"),
        ("target_get", "403"),
        ("target_get", "503"),
        ("target_get", "truncated"),
    ],
)
def test_storage_fault_matrix_defers_without_target_authority_or_entry_mutation(
    job_db: JobQueries, tmp_path: Path, operation: str, code: str
) -> None:
    storage = _OperationFaultStorage(operation, code)
    compressed = operation == "source_get"
    source = completed_case(job_db, tmp_path, storage, compressed=compressed)
    target = target_case(source, job_db, tmp_path)
    storage.source_keys = set(storage.objects)
    old_entry = _entries(source)[0]

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert set(storage.objects) == storage.source_keys
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
    assert _entries(source)[0]["updated_at"] == old_entry["updated_at"]


class _FirstCandidateFaultStorage(FakeObjectStorage):
    def __init__(self, failure: str) -> None:
        super().__init__()
        self.failure = failure
        self.failed_key = ""
        self.headed: list[str] = []

    def head_object(self, storage_key: str):
        self.headed.append(storage_key)
        if storage_key == self.failed_key:
            if self.failure == "missing":
                return None
            if self.failure == "timeout":
                raise TimeoutError("first candidate timeout")
            raise ClientError({"Error": {"Code": self.failure}}, "HeadObject")
        return super().head_object(storage_key)


@pytest.mark.parametrize("failure", ["timeout", "403", "500", "503"])
def test_first_candidate_unknown_never_falls_back_to_second_healthy_entry(
    job_db: JobQueries, tmp_path: Path, failure: str
) -> None:
    storage = _FirstCandidateFaultStorage(failure)
    first = completed_case(job_db, tmp_path, storage)
    first_key = next(iter(storage.objects))
    second = completed_case(job_db, tmp_path, storage, workspace=first)
    second_key = next(key for key in storage.objects if key != first_key)
    target = target_case(first, job_db, tmp_path)
    storage.failed_key = first_key
    with job_db.write() as conn:
        conn.execute(
            "update node_memo_entries set created_at='2099-01-01 00:00:00+00'"
            " where source_job_id=%s",
            (first.job_id,),
        )

    decision = lookup(first, target, storage)

    assert decision.kind == "defer"
    assert second_key not in storage.headed
    assert storage.copy_calls == []
    assert second.job_id != first.job_id


def test_deterministic_source_missing_may_use_another_complete_entry(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = _FirstCandidateFaultStorage("missing")
    first = completed_case(job_db, tmp_path, storage)
    first_key = next(iter(storage.objects))
    completed_case(job_db, tmp_path, storage, workspace=first)
    target = target_case(first, job_db, tmp_path)
    storage.failed_key = first_key
    with job_db.write() as conn:
        conn.execute(
            "update node_memo_entries set created_at='2099-01-01 00:00:00+00'"
            " where source_job_id=%s",
            (first.job_id,),
        )

    decision = lookup(first, target, storage)

    assert decision.kind == "hit"
    assert decision.hit is not None
    assert decision.hit.entry["source_job_id"] != first.job_id

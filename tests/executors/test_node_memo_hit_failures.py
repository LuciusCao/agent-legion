from __future__ import annotations

import gzip
from pathlib import Path

import pytest

from server.app.jobs import JobQueries
from server.app.services.node_memo_hit import _valid_source_objects
from tests.executors.node_memo_hit_helpers import (
    completed_case,
    lookup,
    memo_fingerprint,
    target_case,
)
from tests.executors.node_memo_store_helpers import _entries
from tests.fakes.storage import FakeObjectStorage


class _FailHeadStorage(FakeObjectStorage):
    def head_object(self, storage_key: str):
        raise TimeoutError("injected HEAD timeout")


class _FailGetStorage(FakeObjectStorage):
    def open_stream(self, storage_key: str, *, if_match: str = ""):
        raise ConnectionError("injected GET failure")


class _PartialCopyStorage(FakeObjectStorage):
    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    def copy_object(self, source_key: str, destination_key: str, *, source_etag: str = "") -> None:
        self.attempts += 1
        super().copy_object(source_key, destination_key, source_etag=source_etag)
        if self.attempts == 2:
            raise ConnectionError("injected copy acknowledgement failure")


class _CorruptCopyStorage(FakeObjectStorage):
    def copy_object(self, source_key: str, destination_key: str, *, source_etag: str = "") -> None:
        super().copy_object(source_key, destination_key, source_etag=source_etag)
        payload = self.objects[destination_key]
        self.objects[destination_key] = b"X" + payload[1:]


def test_empty_active_entry_set_is_deterministic_miss_without_storage_io(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path, inputs=("input.json",))

    decision = lookup(source, target, storage)

    assert decision.kind == "miss"
    assert decision.metadata["reason"] == "no_active_entry"
    assert storage.copy_calls == [] and storage.opened == 0


def test_db_timeout_defers_without_copy_or_entry_mutation(
    job_db: JobQueries, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)

    def unavailable(*args, **kwargs):
        raise TimeoutError("injected DB timeout")

    monkeypatch.setattr(job_db, "list_node_memo_lookup_entries", unavailable)
    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert decision.metadata["reason"] == "lookup_unavailable"
    assert storage.copy_calls == [] and len(_entries(source)) == 1


@pytest.mark.parametrize("storage_type", [_FailHeadStorage, _FailGetStorage])
def test_source_storage_failure_defers_before_any_target_authority(
    job_db: JobQueries, tmp_path: Path, storage_type: type[FakeObjectStorage]
) -> None:
    storage = storage_type()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    source_keys = set(storage.objects)

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert decision.metadata["reason"] == "source_authority_unavailable"
    assert set(storage.objects) == source_keys
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
    assert len(_entries(source)) == 1


def test_partial_second_copy_cleans_every_attempted_target_and_preserves_entry(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = _PartialCopyStorage()
    outputs = ("a.json", "b.json")
    source = completed_case(job_db, tmp_path, storage, outputs=outputs)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    source_keys = set(storage.objects)

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert storage.attempts == 2
    assert set(storage.objects) == source_keys
    assert set(storage.deleted).isdisjoint(source_keys)
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 2


def test_same_size_target_corruption_fails_streaming_hash_verification(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = _CorruptCopyStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    source_keys = set(storage.objects)

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert set(storage.objects) == source_keys
    assert storage.copy_calls[0][2]


def test_gzip_source_content_mismatch_defers_before_copy(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage, compressed=True)
    target = target_case(source, job_db, tmp_path)
    source_key = next(iter(storage.objects))
    storage.objects[source_key] = gzip.compress(b'{"output":"forged"}\n')

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert storage.copy_calls == []
    assert set(storage.objects) == {source_key}


def test_duplicate_normalized_expected_outputs_are_not_a_valid_source_full_set(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    entry = job_db.get_node_memo_entry(source.workspace_id, _entries(source)[0]["id"])

    assert _valid_source_objects(entry, memo_fingerprint(source), ("out.json", "out.json")) is None
    assert storage.copy_calls == []


def test_incomplete_active_refs_are_defer_not_a_proven_miss(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = FakeObjectStorage()
    source = completed_case(job_db, tmp_path, storage)
    target = target_case(source, job_db, tmp_path)
    with job_db.write() as conn:
        conn.execute("update node_memo_object_refs set released_at=current_timestamp")

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert storage.copy_calls == []


def test_cleanup_failure_leaves_unpublished_objects_without_authority(
    job_db: JobQueries, tmp_path: Path
) -> None:
    storage = _PartialCopyStorage()
    outputs = ("a.json", "b.json")
    source = completed_case(job_db, tmp_path, storage, outputs=outputs)
    target = target_case(source, job_db, tmp_path, outputs=outputs)
    source_keys = set(storage.objects)
    storage.fail_deletes = True

    decision = lookup(source, target, storage)

    assert decision.kind == "defer"
    assert set(storage.objects) - source_keys
    with job_db.read() as conn:
        assert (
            conn.execute(
                "select count(*) as n from job_artifacts where job_id=%s", (target.job_id,)
            ).fetchone()["n"]
            == 0
        )
        assert conn.execute("select count(*) as n from node_memo_entries").fetchone()["n"] == 1
        assert conn.execute("select count(*) as n from node_memo_object_refs").fetchone()["n"] == 2

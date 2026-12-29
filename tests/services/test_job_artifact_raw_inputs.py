from __future__ import annotations

import gzip
import hashlib
from pathlib import Path

import pytest

from server.app.executors._lease_memo_hit_local import normalize_verified_restore_name
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_artifact_raw_inputs import (
    FAILED,
    RESTORED,
    restore_outcome_from_manifest_row,
)
from tests.fakes.storage import FakeObjectStorage

pytestmark = pytest.mark.no_db


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (".out.json", ".out.json"),
        ("./.out.json", ".out.json"),
        (".hidden", ".hidden"),
        ("nested/.hidden/out.json", "nested/.hidden/out.json"),
        ("./nested//.hidden/out.json", "nested/.hidden/out.json"),
        ("nested/.memo/output.json", "nested/.memo/output.json"),
        ("", None),
        (".", None),
        ("..", None),
        ("../escape.json", None),
        ("nested/../escape.json", None),
        ("/absolute.json", None),
        ("runs/out.json", None),
        ("nested/runs/out.json", None),
        ("x\\y", None),
        ("a\nb", None),
        ("a\x00b", None),
        ("a\x7fb", None),
        (".memo-hit-attempt/out.json", None),
        ("nested/.memo-hit-attempt/out.json", None),
        (".memo-lookup-attempt/out.json", None),
        (".result-staging-attempt/out.json", None),
        (".promote-rollback-attempt/out.json", None),
        (".trash/out.json", None),
        (".rollback/out.json", None),
        (".v/out.json", None),
    ],
)
def test_verified_restore_name_matrix(name: str, expected: str | None) -> None:
    assert normalize_verified_restore_name(name) == expected


def _row(name: str, payload: bytes, stored: bytes, *, job_id: str = "job-hidden") -> dict:
    return {
        "job_id": job_id,
        "node_key": "step",
        "name": name,
        "storage_key": f"jobs/ws/{job_id}/.v/0123456789abcdef0123456789abcdef/{name}"
        + (".gz" if stored != payload else ""),
        "size_bytes": len(stored),
        "content_hash": hashlib.sha256(payload).hexdigest(),
    }


@pytest.mark.parametrize("compressed", [False, True])
def test_verified_restore_reads_hidden_raw_and_gzip_into_controlled_root(
    tmp_path: Path, compressed: bool
) -> None:
    payload = b'{"output":".out.json"}\n'
    stored = gzip.compress(payload) if compressed else payload
    row = _row(".out.json", payload, stored)
    storage = FakeObjectStorage(objects={row["storage_key"]: stored})
    store = JobArtifactObjectStore("postgresql://unused", storage)
    root = tmp_path / "controlled"
    root.mkdir()

    outcome = restore_outcome_from_manifest_row(
        store,
        job_id="job-hidden",
        job_dir=root,
        name="./.out.json",
        row=row,
        verified_name=normalize_verified_restore_name,
    )

    assert outcome == RESTORED
    assert (root / ".out.json").read_bytes() == payload
    assert list(root.glob("*.part")) == []


@pytest.mark.parametrize(
    ("name", "row_name", "row_job_id"),
    [
        ("../escape.json", "../escape.json", "job-hidden"),
        (".memo-hit-attempt/out.json", ".memo-hit-attempt/out.json", "job-hidden"),
        ("runs/out.json", "runs/out.json", "job-hidden"),
        (".out.json", "other.json", "job-hidden"),
        (".out.json", ".out.json", "other-job"),
    ],
)
def test_verified_restore_rejects_unsafe_names_and_row_identity_drift_without_writes(
    tmp_path: Path, name: str, row_name: str, row_job_id: str
) -> None:
    payload = b"payload"
    row = _row(row_name, payload, payload, job_id=row_job_id)
    storage = FakeObjectStorage(objects={row["storage_key"]: payload})
    store = JobArtifactObjectStore("postgresql://unused", storage)
    root = tmp_path / "controlled"
    root.mkdir()

    outcome = restore_outcome_from_manifest_row(
        store,
        job_id="job-hidden",
        job_dir=root,
        name=name,
        row=row,
        verified_name=normalize_verified_restore_name,
    )

    assert outcome == FAILED
    assert list(root.iterdir()) == []

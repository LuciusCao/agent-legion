"""Content-addressed artifact store with reference counting baseline."""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from server.app.db.dialect import ConnectSource
from server.app.db.transaction import read_connection, write_transaction
from server.app.services.artifact_authority_cas import (
    artifact_cas_hash_lock,
    purge_quarantined_artifact,
    quarantine_artifact_blob,
    recover_quarantined_artifacts,
)
from server.app.storage_paths import resolve_managed_path

_HASH_RE = re.compile(r"^[0-9a-f]{64}$")

# Freshly stored artifacts may still be in flight between ``put`` and
# ``add_ref`` (or between a worker upload and its result report), so GC must
# not reclaim blobs younger than this grace window.
GC_GRACE_SECONDS = 600


def _as_utc(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


class ArtifactStoreError(Exception):
    """Base class for artifact store failures."""


class ArtifactNotFoundError(ArtifactStoreError):
    """Raised when an artifact hash is malformed or unknown."""


def open_blob(root: Path, hash: str) -> Path:
    """Resolve ``hash`` to its blob path under ``root`` (read-only).

    Module-level so read-only consumers without a DB handle (the
    result-validate pool worker opening dispatch-frozen input bytes, #833)
    can share the exact layout/validation rules; ``ArtifactStore.open``
    delegates here.
    """
    if not _HASH_RE.match(hash):
        raise ArtifactNotFoundError(f"malformed artifact hash: {hash!r}")
    path = resolve_managed_path(
        root,
        f"{hash[:2]}/{hash}",
        allow_missing=True,
        record_id=hash,
        root_kind="artifacts",
    )
    if not path.is_file():
        raise ArtifactNotFoundError(hash)
    return path


class ArtifactStore:
    """Content-addressed blob store; the connect source accepts the JobQueries
    facade or a bare DSN string (BOUNDARY-DATA-001, #187)."""

    def __init__(
        self, root: Path, db_path: ConnectSource, gc_grace_seconds: float = GC_GRACE_SECONDS
    ) -> None:
        self.root = root
        self._connect_source = db_path
        self.gc_grace_seconds = gc_grace_seconds
        (self.root / ".staging").mkdir(parents=True, exist_ok=True)
        (self.root / ".trash").mkdir(parents=True, exist_ok=True)

    @property
    def connect_source(self) -> ConnectSource:
        """The store's connection source (#187): hand it straight to the
        connection helpers — the retired ``db_path`` name lied about holding
        a path while carrying the facade."""
        return self._connect_source

    def put(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        final = self.root / digest[:2] / digest
        with artifact_cas_hash_lock(self.root, digest):
            if not final.exists():
                staging = self.root / ".staging" / str(uuid.uuid4())
                try:
                    staging.write_bytes(data)
                    with staging.open("rb") as fh:
                        os.fsync(fh.fileno())
                    final.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(staging, final)  # 原子发布，崩溃不留半成品
                finally:
                    staging.unlink(missing_ok=True)
            # Reassertion also restarts grace: an old catalog row whose blob was
            # lost must not be reclaimed before the caller can add its new ref.
            with write_transaction(self._connect_source) as conn:
                conn.execute(
                    "insert into artifacts(hash, size) values (%s, %s)"
                    " on conflict(hash) do update set created_at=current_timestamp",
                    (digest, len(data)),
                )
        return digest

    def open(self, hash: str) -> Path:
        return open_blob(self.root, hash)

    def add_ref(self, job_id: str, node_key: str, name: str, hash: str) -> None:
        with (
            artifact_cas_hash_lock(self.root, hash),
            write_transaction(self._connect_source) as conn,
        ):
            conn.execute(
                "insert into artifact_refs(job_id, node_key, name, hash) values (%s, %s, %s, %s)"
                " on conflict(job_id, node_key, name) do update set hash=excluded.hash",
                (job_id, node_key, name, hash),
            )

    def refs_for_job(self, job_id: str) -> list[dict]:
        with read_connection(self._connect_source) as conn:
            rows = conn.execute(
                "select job_id, node_key, name, hash from artifact_refs where job_id = %s"
                " order by node_key, name",
                (job_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def delete_refs_for_job(self, job_id: str) -> list[str]:
        # 单事务内“先删后查孤儿”：返回删除后不再被任何 job 引用的 hash。
        # 只作用于「已删除」的 job 实例（#1248）：删除提交后同一 id 可能已被
        # 同源重建占用，此时 artifact_refs 行归新 job 所有，按裸 id 删除会误删
        # 新 job 的引用。存在性条件与删除放进同一条 DELETE（单语句快照；refs
        # 经 FK 只能在 jobs 行提交后写入），不靠先查后删的两步。
        with write_transaction(self._connect_source) as conn:
            hashes = [
                row["hash"]
                for row in conn.execute(
                    "select hash from artifact_refs where job_id = %s", (job_id,)
                )
            ]
            conn.execute(
                "delete from artifact_refs where job_id = %s"
                " and not exists (select 1 from jobs where id = %s)",
                (job_id, job_id),
            )
            orphaned = [
                h
                for h in hashes
                if (
                    conn.execute(
                        "select count(*) as cnt from artifact_refs where hash = %s", (h,)
                    ).fetchone()
                    or {"cnt": 0}
                )["cnt"]
                == 0
            ]
        return orphaned

    def delete_unreferenced(self, hashes: list[str], now: datetime | None = None) -> int:
        """Serialize each decision with same-hash publication and ref creation.

        A writer before the lock is rechecked; a writer after quarantine gets a
        fresh live path while the old GC unlinks only its private inode. A crash
        before quarantine leaves an unreferenced live-path orphan; a crash after
        it leaves private trash recovered by the next pass.
        """
        cutoff = (now or datetime.now(UTC)) - timedelta(seconds=self.gc_grace_seconds)
        recover_quarantined_artifacts(self.root)
        reclaimed = 0
        for h in hashes:
            if not _HASH_RE.match(h):
                continue
            with artifact_cas_hash_lock(self.root, h):
                with write_transaction(self._connect_source) as conn:
                    refs_row = conn.execute(
                        "select count(*) as cnt from artifact_refs where hash = %s", (h,)
                    ).fetchone()
                    refs = int(refs_row["cnt"]) if refs_row is not None else 0
                    if refs:
                        continue
                    created_row = conn.execute(
                        "select created_at from artifacts where hash = %s", (h,)
                    ).fetchone()
                    if created_row is None:
                        continue
                    created_at = _as_utc(created_row["created_at"])
                    if created_at is None or created_at > cutoff:
                        continue
                    conn.execute("delete from artifacts where hash = %s", (h,))
                quarantined = quarantine_artifact_blob(self.root, h)
            reclaimed += 1
            if quarantined is not None:
                purge_quarantined_artifact(quarantined)
        return reclaimed

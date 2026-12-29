"""Immutable source-to-target copies for exact memo hits.

The source refs pin stored size and uncompressed SHA-256. Raw objects use that
hash directly; gzip objects are streamed once to prove both their uncompressed
identity and the stored-byte identity required by the verified copier.
"""

from __future__ import annotations

import hashlib
import logging
from contextlib import closing
from dataclasses import dataclass
from io import RawIOBase
from typing import Any, BinaryIO, cast
from uuid import uuid4

from server.app.services.job_artifact_gzip import GZIP_SUFFIX, GunzipStream
from server.app.services.job_artifact_versions import artifact_version_key
from server.app.services.verified_object_copy import ObjectCopySpec, copy_objects_verified
from server.app.storage import ObjectStorage

logger = logging.getLogger(__name__)
_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class MemoCopyResult:
    rows: tuple[dict[str, Any], ...] = ()
    target_keys: tuple[str, ...] = ()
    target_etags: tuple[str, ...] = ()
    failure: str = ""

    @property
    def ok(self) -> bool:
        return not self.failure


class _HashingReader(RawIOBase):
    def __init__(self, raw: BinaryIO) -> None:
        self._raw = raw
        self._digest = hashlib.sha256()
        self.size_bytes = 0

    def read(self, size: int = -1) -> bytes:
        chunk = self._raw.read(size)
        self.size_bytes += len(chunk)
        self._digest.update(chunk)
        return chunk

    @property
    def hexdigest(self) -> str:
        return self._digest.hexdigest()

    def close(self) -> None:
        self._raw.close()


def _gzip_stored_hash(storage: ObjectStorage, obj: dict[str, Any], etag: str) -> str:
    raw = _HashingReader(storage.open_stream(str(obj["storage_key"]), if_match=etag))
    content_hash = hashlib.sha256()
    with closing(GunzipStream(cast("BinaryIO", raw))) as stream:
        while chunk := stream.read(_CHUNK):
            content_hash.update(chunk)
    if raw.size_bytes != int(obj["size_bytes"]):
        raise ValueError("memo gzip source size mismatch")
    if content_hash.hexdigest() != str(obj["content_hash"]):
        raise ValueError("memo gzip source content hash mismatch")
    return raw.hexdigest


def copy_memo_objects(
    storage: ObjectStorage,
    *,
    workspace_id: str,
    target_job_id: str,
    node_key: str,
    objects: list[dict[str, Any]],
) -> MemoCopyResult:
    """Copy one candidate batch; any unknown or failed result is unpublishable."""
    specs: list[ObjectCopySpec] = []
    rows: list[dict[str, Any]] = []
    try:
        for obj in objects:
            source_key = str(obj["storage_key"])
            head = storage.head_object(source_key)
            if head is None:
                return MemoCopyResult(failure="source_missing")
            if not head.etag:
                return MemoCopyResult(failure="source_etag_missing")
            if head.size_bytes != int(obj["size_bytes"]):
                return MemoCopyResult(failure="source_size_mismatch")
            stored_hash = (
                _gzip_stored_hash(storage, obj, head.etag)
                if source_key.endswith(GZIP_SUFFIX)
                else str(obj["content_hash"])
            )
            target_key = artifact_version_key(
                workspace_id, target_job_id, uuid4().hex, str(obj["name"])
            ) + (GZIP_SUFFIX if source_key.endswith(GZIP_SUFFIX) else "")
            specs.append(
                ObjectCopySpec(
                    source_key=source_key,
                    destination_key=target_key,
                    source_etag=head.etag,
                    expected_size_bytes=int(obj["size_bytes"]),
                    expected_sha256=stored_hash,
                )
            )
            rows.append(
                {
                    "job_id": target_job_id,
                    "node_key": node_key,
                    "name": str(obj["name"]),
                    "storage_key": target_key,
                    "size_bytes": int(obj["size_bytes"]),
                    "content_hash": str(obj["content_hash"]),
                }
            )
    except Exception:
        # #204 broad-except audit: HEAD/GET, decompression and stream protocol
        # failures all make source authority indeterminate. No copy has started
        # at this boundary; the caller defers without execution or cache writes.
        logger.warning("node memo source verification unavailable", exc_info=True)
        return MemoCopyResult(failure="source_verification_failed")

    copied = copy_objects_verified(storage, specs)
    if copied.failure is not None:
        return MemoCopyResult(failure=copied.failure.code)
    if len(copied.copies) != len(specs):
        discard_memo_copied_objects(storage, tuple(spec.destination_key for spec in specs))
        return MemoCopyResult(failure="copy_result_incomplete")
    return MemoCopyResult(
        rows=tuple(rows),
        target_keys=tuple(spec.destination_key for spec in specs),
        target_etags=tuple(copy.object_etag for copy in copied.copies),
    )


def discard_memo_copied_objects(storage: ObjectStorage, target_keys: tuple[str, ...]) -> None:
    """Compensate only this attempt's fresh target keys after rejected publication."""
    for key in reversed(target_keys):
        try:
            storage.delete_object(key)
        except Exception:
            # #204 broad-except audit: publication has already rolled back, so
            # cleanup is best-effort for the mixed S3/test-fake failure surface.
            # The unreferenced fresh key never becomes target authority.
            logger.warning("node memo target compensation failed for %s", key, exc_info=True)

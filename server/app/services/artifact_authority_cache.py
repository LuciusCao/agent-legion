"""Manifest authentication for local job-cache files.

The caller holds the per-job ownership/manifest guard for final revalidation.
A changed digest, size, inode or mtime rejects the candidate; an identical new
inode remains a valid cache copy and may be reclaimed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from server.app.services.job_artifact_gzip import file_sha256, is_gzip_key, size_certified


def manifest_authenticated_cache_file(
    path: Path, manifest_rows: list[dict[str, Any]]
) -> tuple[float, int] | None:
    entries = [
        (
            int(row["size_bytes"]),
            str(row.get("content_hash") or ""),
            is_gzip_key(str(row["storage_key"])),
        )
        for row in manifest_rows
    ]
    if not entries:
        return None
    before = path.stat()
    if not size_certified(entries, before.st_size):
        return None
    hashes = {hash_ for _size, hash_, _gz in entries if hash_}
    if hashes and file_sha256(path) not in hashes:
        return None
    after = path.stat()
    identity_before = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    identity_after = (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
    if identity_before != identity_after:
        return None
    return after.st_mtime, after.st_size

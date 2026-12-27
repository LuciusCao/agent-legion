"""Cross-process local-CAS publication locks and single-use GC quarantine.

A live hash path is never unlinked by GC. After the catalog deletion commits,
the hash-sharded lock carries the old inode into a uniquely named quarantine
entry; only that entry is unlinked after the lock is released. A same-hash
``put`` can therefore publish a new inode without becoming the old GC's target.
A bounded set of lock files is retained so waiters cannot split the lock domain
and GC does not leave one metadata inode per reclaimed blob.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import uuid
from pathlib import Path

from filelock import FileLock

logger = logging.getLogger(__name__)

_QUARANTINE_NAME = re.compile(r"^[0-9a-f]{64}\.[0-9a-f]{32}$")


def artifact_cas_hash_lock(root: Path, digest: str) -> FileLock:
    lock_dir = root / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_name = hashlib.sha256(digest.encode("utf-8")).hexdigest()[:2]
    return FileLock(str(lock_dir / f"{lock_name}.lock"))


def quarantine_artifact_blob(root: Path, digest: str) -> Path | None:
    """Move the current inode aside; failure leaves only an unreferenced orphan."""
    live = root / digest[:2] / digest
    quarantined = root / ".trash" / f"{digest}.{uuid.uuid4().hex}"
    try:
        os.replace(live, quarantined)
    except FileNotFoundError:
        return None
    except OSError:
        logger.warning("Failed to quarantine artifact blob %s", live, exc_info=True)
        return None
    return quarantined


def purge_quarantined_artifact(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Failed to unlink quarantined artifact blob %s", path, exc_info=True)


def recover_quarantined_artifacts(root: Path) -> None:
    """Finish interrupted private-inode deletions without touching live paths."""
    trash = root / ".trash"
    try:
        entries = list(trash.iterdir())
    except OSError:
        logger.warning("Failed to scan artifact quarantine %s", trash, exc_info=True)
        return
    for entry in entries:
        if _QUARANTINE_NAME.fullmatch(entry.name):
            purge_quarantined_artifact(entry)

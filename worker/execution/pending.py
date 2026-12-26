"""Pending-upload marker ownership for Worker execution preparation (#203).

The two prepare paths (``worker.execution.prepare`` agent path and
``worker.code_runner`` code path) both stage a claimed execution into
``work_root/<execution_id>`` and must clear any leftover dir first — except
when the dir holds an ``upload_pending.json`` marker owned by *this* claim's
lease: that result is queued for delivery and the dir belongs to the upload
queue (same exemption as ``cleanup.py`` / ``stale_sweep.py``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NoReturn

from worker.execution.pending_v2 import validate_v2_takeover
from worker.upload.queue import PENDING_FILENAME, PendingUploadExists


def _refuse(execution_dir: Path, reason: str) -> NoReturn:
    raise PendingUploadExists(
        f"execution dir {execution_dir} holds an undelivered {PENDING_FILENAME}: {reason}"
    )


def refuse_if_pending_upload(execution_dir: Path, claim: dict[str, Any]) -> None:
    """Fail closed unless a new Host claim proves stale-marker takeover safe.

    Marker v1 keeps its legacy lease-only compatibility. Marker v2 must match
    the complete execution identity and artifact specs; its generation may
    precede the incoming claim but may never be newer. The same lease always
    means the UploadQueue still owns the directory and refuses preparation.
    """
    marker = execution_dir / PENDING_FILENAME
    if not marker.is_file():
        return
    try:
        payload = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _refuse(execution_dir, f"marker cannot be revalidated ({type(exc).__name__})")
    if not isinstance(payload, dict):
        _refuse(execution_dir, "marker is not an object")
    try:
        version = int(payload.get("version", 1))
    except (TypeError, ValueError):
        _refuse(execution_dir, "marker version is invalid")
    owned = str(payload.get("lease_id") or "")
    current = str(claim.get("lease_id") or "")
    if owned and owned == current:
        _refuse(execution_dir, "owned by the same lease")
    if version == 2:
        validate_v2_takeover(execution_dir, payload, claim)
    elif version != 1:
        _refuse(execution_dir, f"unsupported marker version {version}")

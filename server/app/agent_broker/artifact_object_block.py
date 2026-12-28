"""Claim-manifest injection of the object-storage artifact channel (#160 D12).

Split out of ``agent_artifacts.py`` for the file-size budget: that module
owns the legacy CAS staging, this one owns the presigned-URL overlay both
dispatch paths (agent enqueue, code claim rebuild) apply on top of it. The
per-artifact mechanics (presign TTL policy, presign loops, staging streams)
live in ``remote_artifact_support.py``; this module stays the orchestrator.

#338: the claiming Worker's protocol version gates the gzip object form —
v4+ Workers get ``.gz``-suffixed upload specs and ``content_encoding:
"gzip"`` input refs; older Workers get bare staging keys and never see a
``.gz`` input upgrade.
"""

from __future__ import annotations

import logging
from typing import Any

from server.app.agent_broker.agent_material import inject_agent_material_claim
from server.app.agent_broker.remote_artifact_support import (
    build_artifact_uploads,
    upgrade_input_artifacts,
)
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from shared.protocol import ARTIFACT_GZIP_PROTOCOL_VERSION

logger = logging.getLogger(__name__)


def inject_artifact_object_block(
    object_store: JobArtifactObjectStore | None,
    manifest: dict[str, Any],
    *,
    worker_protocol_version: int = 1,
    lease_id: str = "",
) -> None:
    """Add the object-storage artifact channel to a claim manifest (#160 D12).

    When object storage is configured the Worker uploads declared outputs
    straight to S3 (``artifact_uploads``: name → presigned PUT on a
    per-lease staging key) and downloads upstream artifacts straight from
    S3 (``input_artifacts`` value → ``{"url": presigned_get, "sha256":
    content_hash}``). Workers that see no ``artifact_uploads`` fall back to
    the legacy per-file POST channel. Presign TTLs derive from the node's
    resolved ``timeout_seconds`` so long-timeout nodes never hit an expired
    URL mid-run. ``worker_protocol_version`` (#338) selects the stored form:
    v4+ Workers compress (``.gz`` keys), older Workers stay raw. ``lease_id``
    is the already validated claim lease, never a manifest/result-supplied id.

    Degradation is limited to artifact object-channel storage errors: they
    leave the manifest on the legacy per-file POST channel (all-or-nothing —
    the new keys are built in locals and assigned once). Declared Agent
    material injection is outside this fallback and rejects the claim on old
    Worker protocols, missing materials, identity drift, or materialization
    errors.
    """
    inject_agent_material_claim(
        object_store, manifest, worker_protocol_version=worker_protocol_version
    )
    if object_store is None or not object_store.enabled:
        return
    if not str(manifest.get("execution_id") or "") or not lease_id:
        # New specs are lease-bound. Without the validated claim lease, retain
        # the legacy CAS channel instead of issuing a shared execution key.
        return
    gzip_capable = worker_protocol_version >= ARTIFACT_GZIP_PROTOCOL_VERSION
    try:
        uploads = build_artifact_uploads(
            object_store, manifest, lease_id=lease_id, gzip_uploads=gzip_capable
        )
        inputs = upgrade_input_artifacts(object_store, manifest, gzip_capable=gzip_capable)
    except Exception:
        # #204 broad-except audit: deliberate degradation, verified against
        # the channel contract. The try covers two presign loops whose
        # outcome space is the storage driver surface (botocore ClientError
        # et al., not a business family) plus DB reads of manifest rows.
        # All-or-nothing assignment means either the whole object channel is
        # injected or none of it — a partial manifest key set is impossible
        # by construction. The Worker seeing no ``artifact_uploads`` uses the
        # legacy per-file POST channel, so an outage degrades throughput,
        # never correctness. The traceback is logged so the outage is
        # diagnosable.
        logger.warning(
            "artifact object-block injection failed for job %s; "
            "the Worker falls back to the legacy artifact channel",
            manifest.get("job_id") or "",
            exc_info=True,
        )
        return
    manifest["artifact_uploads"] = uploads
    manifest["input_artifacts"] = inputs

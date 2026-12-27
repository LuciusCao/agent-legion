"""Worker-remote artifact key derivation and staging verification (#1695).

Current claims issue lease-private keys. Execution keys remain readable only for
rolling-upgrade drain and require full digest verification plus an
ETag-conditioned authority copy.
"""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from server.app.services.job_artifact_gzip import GZIP_SUFFIX
from server.app.storage import ObjectStorage

if TYPE_CHECKING:
    from server.app.services.job_artifact_objects import JobArtifactObjectStore

STAGING_KEY_PREFIX = "jobs-staging"


def artifact_staging_key(workspace_id: str, job_id: str, execution_id: str, name: str) -> str:
    return f"{STAGING_KEY_PREFIX}/{workspace_id}/{job_id}/{execution_id}/{name}"


def artifact_lease_staging_key(workspace_id: str, job_id: str, lease_id: str, name: str) -> str:
    """Worker upload key bound to one lease; ``worker`` avoids local attempt keys."""
    if not lease_id:
        raise ValueError("lease id is required for Worker artifact staging")
    return artifact_staging_key(workspace_id, job_id, f"{lease_id}/worker", name)


def verify_remote_object(
    storage: ObjectStorage | None,
    *,
    workspace_id: str,
    job_id: str,
    name: str,
    storage_key: str,
    size_bytes: int,
    execution_id: str | None,
    lease_id: str,
    max_size_bytes: int | None,
) -> str:
    """HEAD-verify layout and stored size; return the verified source ETag."""
    if storage is None:
        raise ValueError("object storage is not configured")
    if not execution_id:
        raise ValueError(
            "execution id is required; legacy fixed authority keys are no longer accepted"
        )
    if max_size_bytes is not None and size_bytes > max_size_bytes:
        raise ValueError(
            f"uploaded object size {size_bytes} exceeds the artifact size "
            f"limit {max_size_bytes} for {name!r}"
        )
    expected_keys: set[str] = set()
    if lease_id:
        lease_key = artifact_lease_staging_key(workspace_id, job_id, lease_id, name)
        expected_keys.update((lease_key, lease_key + GZIP_SUFFIX))
    legacy_key = artifact_staging_key(workspace_id, job_id, execution_id, name)
    expected_keys.update((legacy_key, legacy_key + GZIP_SUFFIX))
    if storage_key not in expected_keys:
        raise ValueError(f"unexpected artifact storage key: {storage_key!r}")
    head = storage.head_object(storage_key)
    if head is None:
        raise ValueError(f"uploaded object is missing: {name!r}")
    if head.size_bytes != size_bytes:
        raise ValueError(
            f"uploaded object size {head.size_bytes} does not match "
            f"the declared size {size_bytes} for {name!r}"
        )
    return head.etag


def verify_remote_batch(
    object_store: JobArtifactObjectStore,
    *,
    workspace_id: str,
    job_id: str,
    execution_id: str,
    lease_id: str,
    remote: dict[str, Any],
    max_size_bytes: int | None,
) -> tuple[dict[str, str], set[str]]:
    """Verify every ref before apply and identify rolling-drain source keys."""
    if not execution_id or not lease_id:
        raise ValueError("Agent Worker result is missing its execution or lease id")
    source_etags: dict[str, str] = {}
    legacy_names: set[str] = set()
    for name, ref in remote.items():
        if PurePosixPath(name).as_posix() != name:
            raise ValueError(f"non-canonical artifact name: {name!r}")
        storage_key = str(ref["storage_key"])
        legacy_key = artifact_staging_key(workspace_id, job_id, execution_id, name)
        if storage_key in {legacy_key, legacy_key + GZIP_SUFFIX}:
            legacy_names.add(name)
        source_etags[name] = object_store.verify_remote(
            workspace_id=workspace_id,
            job_id=job_id,
            name=name,
            storage_key=storage_key,
            size_bytes=int(ref["size_bytes"]),
            execution_id=execution_id,
            lease_id=lease_id,
            max_size_bytes=max_size_bytes,
        )
    return source_etags, legacy_names


def legacy_spot_checks(
    remote: dict[str, Any], legacy_names: set[str], percent: int
) -> dict[str, int]:
    """Legacy shared keys always stream; lease-isolated keys keep sampling."""
    return {name: 100 if name in legacy_names else percent for name in remote}


def copy_source_etags(
    remote: dict[str, Any],
    legacy_staging_names: set[str] | None,
    source_etags: dict[str, str] | None,
) -> dict[str, str]:
    """Require verified ETags for legacy sources; current lease keys need none."""
    legacy_names = legacy_staging_names or set()
    etags = source_etags or {}
    if missing := sorted(name for name in legacy_names if not etags.get(name)):
        raise ValueError(f"legacy artifact staging is missing verified ETags: {missing}")
    return {name: etags.get(name, "") if name in legacy_names else "" for name in remote}

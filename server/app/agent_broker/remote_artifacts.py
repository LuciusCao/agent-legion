"""Apply Worker-direct S3 artifact refs on the result-commit path (#160 D12).

Split out of ``agent_completion.py`` for the file-size budget (mirrors the
``result_unpack.py`` split): the completion handler stays the orchestrator,
this module owns the untrusted-ref verify-then-apply flow (the apply-phase
mechanics live in ``remote_artifact_promote.py``).

Workers upload to a per-lease staging key (``jobs-staging/...``); the Host
verifies EVERY ref first (layout bound to the current lease, size ceiling,
HEAD size/ETag), downloads declared outputs into a staging dir next to
the job dir and hash-checks them (cancelled runs skip the download but still
digest-verify the bytes), and only then applies: server-side copy onto the
authority key, atomic promote into the job dir, manifest rows in ONE
transaction. Staging objects are never deleted inside this window — the
completion tail deletes them only AFTER the finish commits (concurrent
/result retries still read them in between, #774 对抗复审 P1); residue of
every other outcome belongs to the bucket lifecycle / ``s3_jobs_gc``.
Any earlier failure applies nothing — no half-applied outputs.

#338: refs are dual-form — a ``.gz``-suffixed staging key holds gzip bytes
(HEAD verifies the compressed size the Worker reports; downloads decode
transparently, so the job-dir copy and every digest stay uncompressed), a
bare key holds raw bytes (older Workers). The authority key keeps the
staging ref's suffix. Pre-lease execution keys are accepted only for rolling
result drain and their authority copy is pinned to the verified source ETag.
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any

from server.app.agent_broker.remote_artifact_errors import RemoteArtifactUnavailable
from server.app.agent_broker.remote_artifact_promote import promote_all
from server.app.agent_broker.remote_artifact_storage import remote_result_store
from server.app.agent_broker.remote_artifact_support import (
    DEFAULT_SPOT_CHECK_PERCENT,
    download_remote_artifact,
    verify_remote_digest,
)
from server.app.executors.models import ExecutionResult
from server.app.services.job_artifact_names import is_downloadable_artifact_name
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.services.job_artifact_remote import legacy_spot_checks, verify_remote_batch

logger = logging.getLogger(__name__)


def apply_worker_artifact_refs(
    object_store: JobArtifactObjectStore | None,
    *,
    runner: str,
    **kwargs: Any,
) -> tuple[set[str], ExecutionResult | None]:
    """``apply_remote_artifact_refs`` + failure ExecutionResult (one call site).

    Keeps the completion handler's finish() a single orchestration line per
    concern; the mechanics stay in ``apply_remote_artifact_refs`` below.
    """
    names, error = apply_remote_artifact_refs(object_store, **kwargs)
    if error is None:
        return names, None
    return names, ExecutionResult(status="failed", exit_code=1, error_message=error, runner=runner)


def apply_remote_artifact_refs(
    object_store: JobArtifactObjectStore | None,
    *,
    workspace_id: str,
    job_id: str,
    node_key: str,
    job_dir: Path,
    expected: tuple[str, ...],
    output_artifacts: dict[str, Any],
    download: bool,
    execution_id: str,
    lease_id: str,
    max_size_bytes: int | None = None,
    spot_check_percent: int | None = None,
    landed_hashes: dict[str, str] | None = None,
) -> tuple[set[str], str | None]:
    """Verify + apply the dict-form (staging-key) refs in output_artifacts.

    Returns ``(remote_names, error)``: names carried as object-storage refs
    (empty for a legacy-only result) and the failure message for the whole
    result, if any. ``download`` is False for cancelled runs — partial outputs
    are promoted/registered but never land in the job dir, mirroring the tar
    path; their staging bytes are still digest-verified, so the registered
    hash always comes from Host-verified content. ``max_size_bytes`` applies
    the instance artifact size ceiling (``agent_workers.max_archive_bytes``).
    ``lease_id`` feeds the EXEC-GENERATION-001 promote write gate (#645
    P2-a): a gate rejection surfaces as the same "lease is no longer active"
    failure the finish CAS would have produced. ``landed_hashes`` (optional
    out-param) receives name -> verified digest of every output that landed
    in the job dir, once the apply succeeds — the completion tail's
    pre-validation snapshot for the #867 read-only check, so it never
    re-reads the bytes this phase already streamed (codex #913 P2).
    """
    remote = {name: ref for name, ref in output_artifacts.items() if isinstance(ref, dict)}
    if not remote:
        return set(), None
    # Worker-reported names are untrusted (#759 review P2): a name whose
    # segments carry a dot-prefix (e.g. ".rollback/out.json") would collide
    # with the promote primitive's rollback-key namespace inside the staging
    # layout — the backup copy could overwrite the Worker staging object and
    # leave the manifest row pointing at hash-mismatched bytes. Reject with
    # the #631 serve-side whitelist (nested declared names stay welcome).
    if bad := next((n for n in sorted(remote) if not is_downloadable_artifact_name(n)), None):
        return set(remote), f"Agent Worker reported invalid artifact name: {bad!r}"
    if object_store is None or not object_store.enabled:
        return set(remote), (
            "Agent Worker reported object-storage artifacts "
            "but object storage is not configured on this Host"
        )
    percent = DEFAULT_SPOT_CHECK_PERCENT if spot_check_percent is None else spot_check_percent
    object_store = remote_result_store(object_store)
    try:
        # Phase 1: verify EVERY ref before anything is copied, downloaded, or
        # registered. The batch helper binds the current lease and marks only
        # the explicit execution-key rolling-drain form for ETag-conditioned copy.
        source_etags, legacy_staging_names = verify_remote_batch(
            object_store,
            workspace_id=workspace_id,
            job_id=job_id,
            execution_id=execution_id,
            lease_id=lease_id,
            remote=remote,
            max_size_bytes=max_size_bytes,
        )
        pct = legacy_spot_checks(remote, legacy_staging_names, percent)
        # Phase 2: download every declared output into a same-filesystem
        # staging dir and hash-check it; the temp dir self-cleans on failure.
        staged: dict[str, Path] = {}
        # name -> hash to register: verified equal to the streamed bytes; an
        # empty Worker report registers the Host-computed digest (the same
        # semantics as the cancelled path below).
        content_hashes: dict[str, str] = {}
        if download:
            with tempfile.TemporaryDirectory(prefix=".artifact-staging-", dir=job_dir) as stage:
                for name, ref in remote.items():
                    if name in expected:
                        staged[name], content_hashes[name] = download_remote_artifact(
                            object_store, Path(stage), name, ref, max_size_bytes
                        )
                    else:
                        # Undeclared names never land in the job dir. Lease-
                        # isolated refs keep #356 sampling; legacy shared keys
                        # always stream, and an empty hash always needs a
                        # Host-computed digest.
                        content_hashes[name] = verify_remote_digest(
                            object_store, name, ref, max_size_bytes, spot_check_percent=pct[name]
                        )
                # Phase 3: all verified — promote copies, files, and rows.
                if not promote_all(
                    object_store,
                    workspace_id,
                    job_id,
                    node_key,
                    job_dir,
                    remote,
                    staged,
                    content_hashes,
                    execution_id,
                    lease_id,
                    source_etags=source_etags,
                    legacy_staging_names=legacy_staging_names,
                ):
                    return set(remote), "execution lease is no longer active"
                if landed_hashes is not None:
                    landed_hashes.update({name: content_hashes[name] for name in staged})
                return set(remote), None
        # Cancelled path: no download. Lease-isolated refs keep #356 sampling;
        # legacy shared keys and empty hashes always stream (never persisted).
        for name, ref in remote.items():
            content_hashes[name] = verify_remote_digest(
                object_store, name, ref, max_size_bytes, spot_check_percent=pct[name]
            )
        if not promote_all(
            object_store,
            workspace_id,
            job_id,
            node_key,
            job_dir,
            remote,
            staged,
            content_hashes,
            execution_id,
            lease_id,
            source_etags=source_etags,
            legacy_staging_names=legacy_staging_names,
        ):
            return set(remote), "execution lease is no longer active"
    except RemoteArtifactUnavailable:
        # Only the per-call storage proxy raises this class. DB commit, lease,
        # manifest and local-file failures never cross that classification boundary.
        raise
    except Exception as exc:
        # #204 broad-except audit: deliberate whole-batch containment. The
        # outcome space mixes Worker-report validation, DB/promote/local and
        # programming errors, all of which keep the existing failed-result
        # semantics. verify-then-apply and promote_all rollback prevent
        # partial state; remote storage unavailability is handled above.
        return set(remote), f"failed to apply Worker artifact uploads: {exc}"
    return set(remote), None

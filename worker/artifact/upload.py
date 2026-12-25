"""Direct-to-S3 artifact upload for the Worker (#160 D12).

When the claim manifest carries ``artifact_uploads`` (name → presigned PUT
URL), produced artifacts stream straight to object storage instead of the
legacy per-file ``POST /api/artifacts`` + result.tar.gz embed. The result
metadata then reports the object-storage ref form
``{"storage_key", "size_bytes", "content_hash"}``; the Host HEAD-verifies
every ref before applying it (server/app/agent_control/completion.py).

The URL arrives over the authenticated claim channel, so no SSRF guard
applies (same rule as the material download in ``worker.material_fetch``).
Retry and fallback semantics are table-driven in ``upload_errors``: connection
failures/timeouts and 502/503/504 are unavailable after bounded retries;
500/408/425/429 only receive those bounded retries; deterministic 4xx and
malformed specs fail fast. Only the unavailable class may switch to legacy CAS.

#338: a ``.gz``-suffixed spec asks for gzip-compressed PUT bytes (helpers in
``worker.artifact.gzip``); the reported ``content_hash`` stays the sha256 of
the uncompressed bytes.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, BinaryIO

import requests

from worker._retry import StopSignal, run_with_retry
from worker.artifact.download import describe_transfer_error
from worker.artifact.gzip import open_payload, prepare_upload
from worker.artifact.inputs import sha256_file
from worker.artifact.upload_errors import (
    NETWORK_UNAVAILABLE_ERRORS,
    DirectUploadError,
    DirectUploadUnavailable,
    is_unavailable_status,
    should_retry_status,
)

_PUT_TIMEOUT_SECONDS = 120
_RETRY_BASE_SECONDS = 1.0
_RETRY_MAX_ATTEMPTS = 3
_TRANSIENT_ERRORS = NETWORK_UNAVAILABLE_ERRORS


class _TransientUploadError(RuntimeError):
    """Internal carrier retaining one attempt's structured failure class."""

    def __init__(self, message: str, *, unavailable: bool, status_code: int | None = None) -> None:
        super().__init__(message)
        self.unavailable = unavailable
        self.status_code = status_code


def _put_stream(url: str, stream: BinaryIO, size_bytes: int) -> int:
    """PUT one open stream to the presigned URL; returns the status code.

    Module-level seam: tests monkeypatch this instead of touching the
    network. The stream is re-opened by the caller on every retry.
    """
    response = requests.put(url, data=stream, timeout=_PUT_TIMEOUT_SECONDS)
    response.close()
    return response.status_code


def upload_artifact_direct(
    path: Path, spec: Mapping[str, Any], *, stop: StopSignal | None = None
) -> dict[str, Any] | None:
    """Stream one artifact to its presigned PUT URL; returns the result ref.

    ``spec`` is the manifest's ``artifact_uploads[name]`` block
    (``storage_key`` + ``url``). The returned dict is the new-form
    ``output_artifacts`` value. None = stopped mid-retry (the pending marker
    stays and the next startup falls back to the legacy channel, since the
    presigned spec is never persisted). A ``.gz`` spec (#338) PUTs compressed
    bytes and reports the compressed ``size_bytes``.
    """
    if not isinstance(spec, Mapping):
        # Host bug / 协议错配是确定性拒绝，不换轨写 CAS。
        raise DirectUploadError(
            f"artifact upload spec has unexpected type {type(spec).__name__} for {path.name!r}"
        )
    url = str(spec.get("url") or "")
    storage_key = str(spec.get("storage_key") or "")
    if not url or not storage_key:
        raise DirectUploadError(f"artifact upload spec is incomplete for {path.name!r}")
    if stop is not None and stop.is_set():
        return None
    content_hash = sha256_file(path)
    payload, size_bytes = prepare_upload(path, storage_key)

    def attempt() -> bool:
        if stop is not None and stop.is_set():
            return False
        try:
            with open_payload(path, payload) as stream:
                status = _put_stream(url, stream, size_bytes)
        except _TRANSIENT_ERRORS as exc:
            # str(exc) 含完整签名 URL；只保留类型名，防止经 error_message 落库泄漏。
            raise _TransientUploadError(describe_transfer_error(exc), unavailable=True) from exc
        except requests.RequestException as exc:
            raise DirectUploadError(
                f"artifact upload failed: {describe_transfer_error(exc)}"
            ) from exc
        if should_retry_status(status):
            raise _TransientUploadError(
                f"HTTP {status}",
                unavailable=is_unavailable_status(status),
                status_code=status,
            )
        if status >= 400:
            raise DirectUploadError(f"artifact upload failed: HTTP {status}")
        if status not in (200, 201, 204):
            raise _TransientUploadError(f"HTTP {status}", unavailable=False, status_code=status)
        return True

    try:
        result = run_with_retry(
            attempt,
            retriable=(_TransientUploadError,),
            terminal=(DirectUploadError,),
            base_seconds=_RETRY_BASE_SECONDS,
            max_attempts=_RETRY_MAX_ATTEMPTS,
            stop=stop,
        )
    except _TransientUploadError as exc:
        error_type = DirectUploadUnavailable if exc.unavailable else DirectUploadError
        raise error_type(f"artifact upload failed: {exc}") from exc
    if result is None and stop is not None and stop.is_set():
        return None
    if result is False and stop is not None and stop.is_set():
        return None
    return {
        "storage_key": storage_key,
        "size_bytes": size_bytes,
        "content_hash": content_hash,
    }

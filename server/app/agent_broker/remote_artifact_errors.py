"""Structured object-storage failures at the Worker-result boundary (#1695).

The unavailable whitelist mirrors the Worker presigned-PUT policy: connection
failures, connection/read/write timeouts and HTTP 502/503/504. HTTP 500,
408/425/429, auth/argument errors, integrity failures and local filesystem
errors stay on the existing failed-result path. Classification uses exception
types and structured S3 response fields, never rendered error strings, and is
invoked only by ``remote_artifact_storage`` around actual storage operations.
``ResponseStreamingError`` is included specifically for botocore StreamingBody
read failures; broader HTTPClientError and ClientError families stay rejected.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import urllib3
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ReadTimeoutError,
    ResponseStreamingError,
)
from botocore.exceptions import ConnectionError as BotoConnectionError

_UNAVAILABLE_HTTP_STATUSES = frozenset({502, 503, 504})
_UNAVAILABLE_ERROR_CODES = {
    "BadGateway": 502,
    "ServiceUnavailable": 503,
    "GatewayTimeout": 504,
}
_CONNECTION_FAILURES = (
    BotoConnectionError,
    ReadTimeoutError,
    ResponseStreamingError,
    ConnectionClosedError,
    urllib3.exceptions.TimeoutError,
    urllib3.exceptions.ProtocolError,
    ConnectionError,
    TimeoutError,
)


class RemoteArtifactUnavailable(RuntimeError):
    """Retryable object-storage outage; the result commit must not finish the lease."""

    def __init__(self, *, status_code: int | None = None) -> None:
        self.status_code = status_code
        reason = f"HTTP {status_code}" if status_code is not None else "connection/timeout"
        super().__init__(f"Worker artifact storage is temporarily unavailable: {reason}")


def _client_error_status(exc: ClientError) -> int | None:
    response: Any = exc.response
    if not isinstance(response, Mapping):
        return None
    metadata = response.get("ResponseMetadata")
    if isinstance(metadata, Mapping):
        try:
            return int(metadata["HTTPStatusCode"])
        except (KeyError, TypeError, ValueError):
            pass
    error = response.get("Error")
    if not isinstance(error, Mapping):
        return None
    code = str(error.get("Code") or "")
    if code in _UNAVAILABLE_ERROR_CODES:
        return _UNAVAILABLE_ERROR_CODES[code]
    try:
        return int(code)
    except ValueError:
        return None


def classify_remote_artifact_error(exc: Exception) -> RemoteArtifactUnavailable | None:
    """Return a retryable failure for the whitelist, otherwise ``None``."""
    if isinstance(exc, ClientError):
        status = _client_error_status(exc)
        if status in _UNAVAILABLE_HTTP_STATUSES:
            return RemoteArtifactUnavailable(status_code=status)
        return None
    if isinstance(exc, _CONNECTION_FAILURES):
        return RemoteArtifactUnavailable()
    return None

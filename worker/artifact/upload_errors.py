"""Structured failure classes and retry policy for presigned artifact PUTs.

Only connection failures, connection/read/write timeouts (including requests'
``ChunkedEncodingError`` for truncated response bodies) and HTTP 502/503/504
are storage-unavailable failures eligible for the existing legacy-channel
fallback. HTTP 500, 408, 425 and 429 receive the same bounded attempts but are
terminal on exhaustion. Deterministic 4xx and malformed specs are terminal
immediately. Local filesystem errors never enter this classification.
"""

from __future__ import annotations

import requests
from requests.exceptions import ChunkedEncodingError

UNAVAILABLE_HTTP_STATUSES = frozenset({502, 503, 504})
SHORT_RETRY_HTTP_STATUSES = frozenset({408, 425, 429})
NETWORK_UNAVAILABLE_ERRORS = (
    requests.ConnectionError,
    ChunkedEncodingError,
    requests.Timeout,
    TimeoutError,
    ConnectionError,
)


class DirectUploadError(RuntimeError):
    """Rejected upload or exhausted failure outside the unavailable whitelist."""


class DirectUploadUnavailable(DirectUploadError):
    """Exhausted storage outage eligible for the existing legacy-channel fallback."""


def should_retry_status(status: int) -> bool:
    return status >= 500 or status in SHORT_RETRY_HTTP_STATUSES


def is_unavailable_status(status: int) -> bool:
    return status in UNAVAILABLE_HTTP_STATUSES

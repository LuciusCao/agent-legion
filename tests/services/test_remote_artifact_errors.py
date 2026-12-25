"""Host object-storage failure classification for Worker-direct artifacts (#1695)."""

from __future__ import annotations

import errno

import pytest
import urllib3
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)

from server.app.agent_broker.remote_artifact_errors import classify_remote_artifact_error

pytestmark = pytest.mark.no_db


def _http_error(status: int, code: str = "") -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code or str(status), "Message": "injected"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "HeadObject",
    )


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (EndpointConnectionError(endpoint_url="https://s3.test"), None),
        (ConnectTimeoutError(endpoint_url="https://s3.test"), None),
        (ReadTimeoutError(endpoint_url="https://s3.test"), None),
        (ConnectionClosedError(endpoint_url="https://s3.test"), None),
        (ConnectionError("connection reset"), None),
        (TimeoutError("write timed out"), None),
        (urllib3.exceptions.ProtocolError("connection aborted"), None),
        (urllib3.exceptions.ReadTimeoutError(None, "/", "read timed out"), None),
        (_http_error(502), 502),
        (_http_error(503, "ServiceUnavailable"), 503),
        (_http_error(504), 504),
    ],
)
def test_unavailable_matrix(error: Exception, status: int | None) -> None:
    classified = classify_remote_artifact_error(error)

    assert classified is not None
    assert classified.status_code == status


def test_structured_s3_error_code_is_accepted_without_http_metadata() -> None:
    error = ClientError({"Error": {"Code": "ServiceUnavailable"}}, "HeadObject")

    classified = classify_remote_artifact_error(error)

    assert classified is not None
    assert classified.status_code == 503


@pytest.mark.parametrize("status", [500, 408, 425, 429, 400, 401, 403, 404, 412, 413, 416])
def test_non_whitelist_http_failures_stay_rejected(status: int) -> None:
    assert classify_remote_artifact_error(_http_error(status)) is None


@pytest.mark.parametrize(
    "error",
    [
        ValueError("artifact content hash mismatch"),
        OSError(errno.ENOSPC, "local disk full"),
        PermissionError("local permission denied"),
        ClientError({"Error": {"Code": "NoSuchBucket"}}, "HeadObject"),
    ],
)
def test_validation_and_local_filesystem_failures_are_not_storage_outages(
    error: Exception,
) -> None:
    assert classify_remote_artifact_error(error) is None

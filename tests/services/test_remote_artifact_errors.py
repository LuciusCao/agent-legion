"""Host object-storage failure classification for Worker-direct artifacts (#1695)."""

from __future__ import annotations

import errno
import hashlib
import io

import pytest
import urllib3
from botocore.exceptions import (
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
    ResponseStreamingError,
)
from botocore.response import StreamingBody

from server.app.agent_broker.remote_artifact_errors import classify_remote_artifact_error
from server.app.agent_broker.remote_artifact_storage import remote_result_store
from server.app.agent_broker.remote_artifact_support import verify_remote_digest
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.fakes.storage import FakeObjectStorage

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


def test_streaming_body_protocol_error_is_unavailable() -> None:
    class ProtocolErrorStream(io.BytesIO):
        def read(self, amt: int | None = None) -> bytes:
            raise urllib3.exceptions.ProtocolError("injected mid-stream reset")

    stream = StreamingBody(ProtocolErrorStream(b"x"), content_length=1)
    with pytest.raises(ResponseStreamingError) as excinfo:
        stream.read(1)

    classified = classify_remote_artifact_error(excinfo.value)
    assert classified is not None
    assert classified.status_code is None


def test_remote_storage_proxy_preserves_legacy_call_signatures() -> None:
    payload = b"legacy-positional-storage"

    class LegacyCallShapeStorage(FakeObjectStorage):
        def open_stream(self, storage_key: str) -> io.BytesIO:
            return io.BytesIO(self.objects[storage_key])

        def copy_object(self, source_key: str, destination_key: str) -> None:
            self.objects[destination_key] = self.objects[source_key]

    storage = LegacyCallShapeStorage(objects={"staging": payload})
    object_store = remote_result_store(JobArtifactObjectStore(None, storage))  # type: ignore[arg-type]
    ref = {"storage_key": "staging", "size_bytes": len(payload), "content_hash": ""}

    digest = verify_remote_digest(object_store, "out.json", ref, None, spot_check_percent=100)
    assert object_store.storage is not None
    object_store.storage.copy_object("staging", "authority")

    assert digest == hashlib.sha256(payload).hexdigest()
    assert storage.objects["authority"] == payload

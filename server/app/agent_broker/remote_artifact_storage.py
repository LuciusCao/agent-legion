"""Per-call object-storage boundary for Worker-result artifact handling.

Only HEAD, GET (including streaming reads) and CopyObject failures can become
``RemoteArtifactUnavailable``. The cloned store shares its database DSN but
not this proxy, so PostgreSQL, manifest, lease and local-filesystem failures
keep their original types and never pass through the remote classifier.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, BinaryIO, TypeVar, cast

from botocore.exceptions import ClientError

from server.app.agent_broker.remote_artifact_errors import (
    RemoteArtifactUnavailable,
    classify_remote_artifact_error,
)
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from server.app.storage import ObjectHead, ObjectStorage, is_precondition_failed

T = TypeVar("T")


class _RemoteStream:
    def __init__(self, raw: BinaryIO, call: Callable[[Callable[[], Any]], Any]) -> None:
        self._raw = raw
        self._call = call

    def read(self, size: int = -1) -> bytes:
        return cast(bytes, self._call(lambda: self._raw.read(size)))

    def close(self) -> None:
        self._raw.close()

    def __enter__(self) -> _RemoteStream:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._raw, name)


class RemoteArtifactStorage:
    def __init__(self, storage: ObjectStorage) -> None:
        self._storage = storage

    def _call(self, operation: Callable[[], T]) -> T:
        try:
            return operation()
        except Exception as exc:
            # #204 broad-except audit: this wrapper surrounds exactly one
            # object-storage operation, never a DB transaction or local file
            # operation. Non-whitelist failures keep their original type for
            # the existing rejected-result path; the cause is preserved.
            if (unavailable := classify_remote_artifact_error(exc)) is not None:
                raise unavailable from exc
            raise

    def head_object(self, storage_key: str) -> ObjectHead | None:
        return self._call(lambda: self._storage.head_object(storage_key))

    def open_stream(self, storage_key: str, *, if_match: str | None = None) -> BinaryIO:
        if if_match is None:
            raw = self._call(lambda: self._storage.open_stream(storage_key))
        else:
            raw = self._call(lambda: self._storage.open_stream(storage_key, if_match=if_match))
        return cast(BinaryIO, _RemoteStream(raw, self._call))

    def open_range(self, storage_key: str, start: int, end: int) -> BinaryIO:
        raw = self._call(lambda: self._storage.open_range(storage_key, start, end))
        return cast(BinaryIO, _RemoteStream(raw, self._call))

    def copy_object(
        self, source_key: str, destination_key: str, *, source_etag: str | None = None
    ) -> None:
        try:
            if source_etag is None:
                self._call(lambda: self._storage.copy_object(source_key, destination_key))
                return
            self._call(
                lambda: self._storage.copy_object(
                    source_key, destination_key, source_etag=source_etag
                )
            )
        except ClientError as exc:
            # Only this CopyObject seam turns a source-version race into the
            # retryable 503 barrier; digest/validation 412s stay terminal.
            if is_precondition_failed(exc):
                raise RemoteArtifactUnavailable(status_code=412) from exc
            raise

    def delete_object(self, storage_key: str) -> None:
        self._storage.delete_object(storage_key)


def remote_result_store(object_store: JobArtifactObjectStore) -> JobArtifactObjectStore:
    storage = object_store.storage
    assert storage is not None
    return JobArtifactObjectStore(
        object_store.database_dsn, cast(ObjectStorage, RemoteArtifactStorage(storage))
    )

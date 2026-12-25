"""Local-file boundary for direct artifact uploads.

Hashing, stat/read_bytes, payload open and file-stream reads convert local
``OSError`` failures into sanitized ``DirectUploadError`` rejections. The PUT
itself stays outside this boundary, so socket/remote errors cannot be mistaken
for local EACCES/ENOSPC failures.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, BinaryIO, cast

from worker.artifact.gzip import open_payload, prepare_upload
from worker.artifact.inputs import sha256_file
from worker.artifact.upload_errors import DirectUploadError


def _local_error(path: Path, exc: OSError) -> DirectUploadError:
    return DirectUploadError(f"local artifact I/O failed: {type(exc).__name__} for {path.name!r}")


class _LocalReadStream:
    def __init__(self, stream: BinaryIO, path: Path) -> None:
        self._stream = stream
        self._path = path

    def read(self, size: int = -1) -> bytes:
        try:
            return self._stream.read(size)
        except OSError as exc:
            raise _local_error(self._path, exc) from exc

    def __getattr__(self, name: str) -> Any:
        return getattr(self._stream, name)


def prepare_local_upload(path: Path, storage_key: str) -> tuple[str, bytes | None, int]:
    try:
        content_hash = sha256_file(path)
        payload, size_bytes = prepare_upload(path, storage_key)
    except OSError as exc:
        raise _local_error(path, exc) from exc
    return content_hash, payload, size_bytes


@contextmanager
def open_local_payload(path: Path, payload: bytes | None) -> Iterator[BinaryIO]:
    with ExitStack() as stack:
        try:
            stream = stack.enter_context(open_payload(path, payload))
        except OSError as exc:
            raise _local_error(path, exc) from exc
        yield cast(BinaryIO, _LocalReadStream(stream, path))

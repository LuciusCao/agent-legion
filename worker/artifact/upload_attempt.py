"""Single presigned PUT attempt (kept as a test seam)."""

from __future__ import annotations

from typing import BinaryIO

import requests

_PUT_TIMEOUT_SECONDS = 120


def put_stream(url: str, stream: BinaryIO, size_bytes: int) -> int:
    response = requests.put(url, data=stream, timeout=_PUT_TIMEOUT_SECONDS)
    response.close()
    return response.status_code

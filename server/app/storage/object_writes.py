"""Small object-write primitives shared by maintenance tools and isolated acceptance."""

from __future__ import annotations

from typing import Any


def put_object_create_only(client: Any, *, bucket: str, key: str, payload: bytes) -> None:
    client.put_object(Bucket=bucket, Key=key, Body=payload, IfNoneMatch="*")

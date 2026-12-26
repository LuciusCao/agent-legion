"""Prove that maintenance master and S3 endpoints publish from the same container."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

from scripts.remote.seaweedfs_endpoint_addresses import (
    assert_publication_covers,
    resolve_connection_addresses,
)
from server.app.storage.seaweedfs_vacuum import ShellResult
from server.app.storage.seaweedfs_volume import VacuumError

Runner = Callable[[list[str], str | None, float], ShellResult]


def validate_published_endpoint(
    runner: Runner,
    container: str,
    container_port: int,
    endpoint_url: str,
    timeout: float,
) -> None:
    try:
        parts = urlsplit(endpoint_url)
        port = parts.port
    except ValueError:
        raise VacuumError("invalid maintenance endpoint") from None
    if (
        parts.scheme != "http"
        or not parts.hostname
        or port is None
        or parts.username is not None
        or parts.password is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise VacuumError("maintenance endpoints must use loopback HTTP")
    connection_addresses = resolve_connection_addresses(parts.hostname, port)
    result = runner(["docker", "port", container, f"{container_port}/tcp"], None, timeout)
    if result.returncode != 0:
        raise VacuumError("container endpoint binding read failed")
    assert_publication_covers(connection_addresses, port, result.stdout)

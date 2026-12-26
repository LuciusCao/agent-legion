"""Prove that maintenance master and S3 endpoints publish from the same container."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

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
        or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
        or port is None
        or parts.username is not None
        or parts.password is not None
        or parts.path not in {"", "/"}
        or parts.query
        or parts.fragment
    ):
        raise VacuumError("maintenance endpoints must use loopback HTTP")
    result = runner(["docker", "port", container, f"{container_port}/tcp"], None, timeout)
    if result.returncode != 0:
        raise VacuumError("container endpoint binding read failed")
    for line in result.stdout.splitlines():
        host, separator, published_port = line.strip().rpartition(":")
        if (
            separator
            and host.removeprefix("[").removesuffix("]") in {"127.0.0.1", "::1"}
            and published_port == str(port)
        ):
            return
    raise VacuumError("endpoint is not published by the target container")

"""Resolve and compare maintenance connection addresses with Docker publications."""

from __future__ import annotations

import ipaddress
import socket

from server.app.storage.seaweedfs_volume import VacuumError


def resolve_connection_addresses(hostname: str, port: int) -> set[str]:
    if hostname != "localhost":
        return {_loopback_literal(hostname)}
    try:
        records = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError:
        raise VacuumError(
            "localhost resolution failed; use the literal published 127.0.0.1 or [::1] address"
        ) from None
    if not records:
        raise VacuumError(
            "localhost resolution returned no address; use a literal loopback address"
        )
    return {_loopback_literal(record[4][0]) for record in records}


def assert_publication_covers(
    connection_addresses: set[str], port: int, published_text: str
) -> None:
    published: set[str] = set()
    for line in published_text.splitlines():
        host, separator, published_port = line.strip().rpartition(":")
        if not separator or not published_port.isdecimal():
            raise VacuumError("invalid container endpoint binding evidence")
        if int(published_port) != port:
            continue
        if ":" in host and not (host.startswith("[") and host.endswith("]")):
            raise VacuumError("invalid container endpoint binding evidence")
        raw_host = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        published.add(_loopback_literal(raw_host, publication=True))
    if not connection_addresses:
        raise VacuumError("endpoint resolution returned no connection address")
    if not connection_addresses.issubset(published):
        raise VacuumError(
            "endpoint/publication mismatch or localhost dual-stack ambiguity; "
            "use the exact published 127.0.0.1 or [::1] address"
        )


def _loopback_literal(value: str, *, publication: bool = False) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise VacuumError("maintenance endpoints must use loopback HTTP") from None
    if address.is_unspecified:
        if publication:
            raise VacuumError(
                "wildcard publication is unsafe; bind master/S3 to an explicit loopback address"
            )
        raise VacuumError("maintenance endpoints must use loopback HTTP")
    if not address.is_loopback:
        raise VacuumError("maintenance endpoints must use loopback HTTP")
    return str(address)

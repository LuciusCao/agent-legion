"""Read-only SeaweedFS master status collection with a sanitized public projection."""

from __future__ import annotations

import http.client
import json
import urllib.request
from collections import defaultdict
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import SplitResult, urlsplit, urlunsplit

MASTER_URL_ENV = "AGENT_LEGION_SEAWEEDFS_MASTER_URL"
HTTP_TIMEOUT_SECONDS = 3.0
MAX_STATUS_BYTES = 4 * 1024 * 1024
_LOCAL_S3_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "seaweedfs", "rustfs"})

FetchJson = Callable[[str], Any]


class SeaweedCollectionError(ValueError):
    pass


def is_local_object_storage(endpoint_url: str, env: Mapping[str, str]) -> bool:
    if env.get("AGENT_LEGION_LOCAL_S3", "auto").strip() == "never" or not endpoint_url:
        return False
    parts = _endpoint_parts(endpoint_url)
    return parts is not None and (parts.hostname or "").lower() in _LOCAL_S3_HOSTS


def resolve_master_url(endpoint_url: str, env: Mapping[str, str]) -> str | None:
    explicit = env.get(MASTER_URL_ENV, "").strip()
    if explicit:
        return normalize_master_url(explicit)
    if env.get("AGENT_LEGION_LOCAL_S3_BACKEND", "seaweedfs").strip() not in ("", "seaweedfs"):
        return None
    parts = _endpoint_parts(endpoint_url)
    if (
        parts is None
        or (parts.hostname or "").lower() not in _LOCAL_S3_HOSTS - {"rustfs"}
        or parts.port != 8333
    ):
        return None
    host = f"[{parts.hostname}]" if ":" in (parts.hostname or "") else parts.hostname
    return urlunsplit((parts.scheme, f"{host}:9333", "", "", ""))


def collect_seaweedfs_volumes(
    master_url: str,
    collection: str,
    *,
    fetch: FetchJson = lambda url: fetch_master_json(url),
) -> list[dict[str, int]]:
    try:
        status = fetch(f"{normalize_master_url(master_url)}/vol/status")
        volumes_node = _optional_mapping(_mapping(status, "status").get("Volumes"), "Volumes")
        data_centers = _optional_mapping(
            _mapping(volumes_node, "Volumes").get("DataCenters"), "DataCenters"
        )
        volumes: list[dict[str, int]] = []
        replicas: defaultdict[int, int] = defaultdict(int)
        for racks in _mapping(data_centers, "DataCenters").values():
            for nodes in _optional_mapping(racks, "rack").values():
                for volume_list in _optional_mapping(nodes, "node").values():
                    if not isinstance(volume_list, list) and volume_list is not None:
                        raise SeaweedCollectionError("invalid SeaweedFS volume list")
                    for volume in () if volume_list is None else volume_list:
                        item = _mapping(volume, "volume")
                        if item.get("Collection") != collection:
                            continue
                        volume_id = _nonnegative_int(item.get("Id"))
                        replica = replicas[volume_id]
                        replicas[volume_id] += 1
                        volumes.append(
                            {
                                "volume_id": volume_id,
                                "replica": replica,
                                "size_bytes": _nonnegative_int(item.get("Size")),
                                "deleted_bytes": _nonnegative_int(item.get("DeletedByteCount")),
                                "compact_revision": _nonnegative_int(item.get("CompactRevision")),
                            }
                        )
        return volumes
    except SeaweedCollectionError:
        raise
    except (OSError, ValueError, TypeError, http.client.HTTPException):
        raise SeaweedCollectionError("SeaweedFS status read failed") from None


def fetch_master_json(url: str) -> Any:
    try:
        with urllib.request.urlopen(url, timeout=HTTP_TIMEOUT_SECONDS) as response:
            payload = response.read(MAX_STATUS_BYTES + 1)
        if len(payload) > MAX_STATUS_BYTES:
            raise SeaweedCollectionError("SeaweedFS status is too large")
        return json.loads(payload)
    except SeaweedCollectionError:
        raise
    except (OSError, ValueError, http.client.HTTPException):
        raise SeaweedCollectionError("SeaweedFS status read failed") from None


def _endpoint_parts(value: str) -> SplitResult | None:
    try:
        parts = urlsplit(value)
        if (
            parts.scheme not in {"http", "https"}
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
        ):
            return None
        _ = parts.port
        return parts
    except ValueError:
        return None


def normalize_master_url(value: str) -> str:
    parts = _endpoint_parts(value)
    if parts is None or parts[2] not in {"", "/"}:
        raise SeaweedCollectionError("invalid SeaweedFS master URL")
    return urlunsplit((parts.scheme, parts.netloc, "", "", ""))


def _optional_mapping(value: Any, name: str) -> Mapping[str, Any]:
    if value is None:
        return {}
    return _mapping(value, name)


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise SeaweedCollectionError(f"invalid SeaweedFS {name}")
    return value


def _nonnegative_int(value: Any) -> int:
    if type(value) is not int or value < 0:
        raise SeaweedCollectionError("invalid SeaweedFS volume metric")
    return value

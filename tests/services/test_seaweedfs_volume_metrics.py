from __future__ import annotations

import pytest

from server.app.services.seaweedfs_collection import (
    SeaweedCollectionError,
    collect_seaweedfs_volumes,
    is_local_object_storage,
    resolve_master_url,
)

pytestmark = pytest.mark.no_db


def _status(*, malformed: bool = False) -> dict:
    target = {
        "Id": 7,
        "Collection": "bucket",
        "Size": "bad" if malformed else 1000,
        "DeletedByteCount": 250,
        "CompactRevision": 3,
    }
    replica = {
        "Id": 7,
        "Collection": "bucket",
        "Size": 1008,
        "DeletedByteCount": 240,
        "CompactRevision": 3,
    }
    return {
        "Volumes": {
            "DataCenters": {
                "dc-private-name": {
                    "rack-private-name": {
                        "node-private-name": [
                            target,
                            {"Id": 1, "Collection": ""},
                            {"Id": 2, "Collection": "other"},
                        ],
                        "other-node": [replica],
                    }
                }
            }
        }
    }


def test_local_seaweed_resolution_and_external_s3_matrix() -> None:
    assert resolve_master_url("http://seaweedfs:8333", {}) == "http://seaweedfs:9333"
    assert resolve_master_url("http://127.0.0.1:8333", {}) == "http://127.0.0.1:9333"
    assert resolve_master_url("https://objects.example.com:8333", {}) is None
    assert resolve_master_url("http://rustfs:9000", {}) is None
    assert is_local_object_storage("http://seaweedfs:8333", {})
    assert not is_local_object_storage("https://objects.example.com", {})
    assert not is_local_object_storage("", {})
    assert not is_local_object_storage("http://seaweedfs:8333", {"AGENT_LEGION_LOCAL_S3": "never"})


def test_explicit_master_is_validated_without_echoing_credentials() -> None:
    env = {"AGENT_LEGION_SEAWEEDFS_MASTER_URL": "https://master.example.com:9333/"}
    assert (
        resolve_master_url("https://objects.example.com", env) == "https://master.example.com:9333"
    )
    for value in (
        "https://user:password@master.example.com:9333",
        "https://master.example.com:9333/?X-Amz-Signature=secret",
        "https://master.example.com:9333/private/path",
    ):
        with pytest.raises(SeaweedCollectionError) as error:
            resolve_master_url("", {"AGENT_LEGION_SEAWEEDFS_MASTER_URL": value})
        assert "password" not in str(error.value)
        assert "X-Amz-Signature" not in str(error.value)
        assert "/private/path" not in str(error.value)


def test_volume_projection_keeps_replicas_but_drops_topology_and_collection() -> None:
    requested = []

    def fetch(url: str) -> dict:
        requested.append(url)
        return _status()

    volumes = collect_seaweedfs_volumes("http://seaweedfs:9333", "bucket", fetch=fetch)
    assert requested == ["http://seaweedfs:9333/vol/status"]
    assert volumes == [
        {
            "volume_id": 7,
            "replica": 0,
            "size_bytes": 1000,
            "deleted_bytes": 250,
            "compact_revision": 3,
        },
        {
            "volume_id": 7,
            "replica": 1,
            "size_bytes": 1008,
            "deleted_bytes": 240,
            "compact_revision": 3,
        },
    ]
    assert "private" not in str(volumes)
    assert "collection" not in str(volumes)


@pytest.mark.parametrize(
    "status",
    [
        {"Volumes": {}},
        {"Volumes": None},
        {"Volumes": {"DataCenters": None}},
        {"Volumes": {"DataCenters": {"dc": None}}},
        {"Volumes": {"DataCenters": {"dc": {"rack": None}}}},
        {"Volumes": {"DataCenters": {"dc": {"rack": {"node": []}}}}},
    ],
)
def test_empty_topology_is_a_healthy_empty_sample(status: dict) -> None:
    assert (
        collect_seaweedfs_volumes("http://seaweedfs:9333", "bucket", fetch=lambda _: status) == []
    )


@pytest.mark.parametrize(
    "status",
    [
        {"Volumes": False},
        {"Volumes": []},
        {"Volumes": {"DataCenters": False}},
        {"Volumes": {"DataCenters": []}},
        {"Volumes": {"DataCenters": {"dc": False}}},
        {"Volumes": {"DataCenters": {"dc": []}}},
        {"Volumes": {"DataCenters": {"dc": {"rack": False}}}},
        {"Volumes": {"DataCenters": {"dc": {"rack": []}}}},
    ],
)
def test_invalid_falsy_topology_is_not_a_healthy_empty_sample(status: dict) -> None:
    with pytest.raises(SeaweedCollectionError):
        collect_seaweedfs_volumes("http://seaweedfs:9333", "bucket", fetch=lambda _: status)


def test_malformed_target_volume_fails_whole_sample() -> None:
    with pytest.raises(SeaweedCollectionError):
        collect_seaweedfs_volumes(
            "http://seaweedfs:9333", "bucket", fetch=lambda _: _status(malformed=True)
        )


def test_read_failure_is_sanitized() -> None:
    def fail(_):
        raise OSError("https://master.example.com/?X-Amz-Signature=secret")

    with pytest.raises(SeaweedCollectionError) as error:
        collect_seaweedfs_volumes("http://seaweedfs:9333", "bucket", fetch=fail)
    assert str(error.value) == "SeaweedFS status read failed"

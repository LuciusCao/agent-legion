from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.e2e.docker_desktop_reclaim import (
    RECLAIM_DIGEST,
    ApplyConfirmations,
    DockerReclaimEvidence,
    FileIdentity,
    GarbageEvidence,
    IsolationEvidence,
    ReclaimError,
    SpaceSample,
    Thresholds,
)
from scripts.e2e.docker_reclaim_operations import DockerReclaimOperations

pytestmark = pytest.mark.no_db


class AnchorClient:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def get_object(self, **kwargs: object) -> dict[str, Any]:
        return {"Body": io.BytesIO(self._payload)}


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.keys: list[str] = []

    def put_object(self, **kwargs: object) -> None:
        assert kwargs["IfNoneMatch"] == "*"
        key = str(kwargs["Key"])
        self.calls.append("put")
        self.keys.append(key)
        self.objects[key] = bytes(kwargs["Body"])

    def get_object(self, **kwargs: object) -> dict[str, Any]:
        key = str(kwargs["Key"])
        self.calls.append("get")
        return {"Body": io.BytesIO(self.objects.get(key, b"partial"))}

    def delete_object(self, **kwargs: object) -> None:
        key = str(kwargs["Key"])
        self.calls.append("delete")
        self.objects.pop(key, None)


def _real_operations(tmp_path: Path, *, anchor: bytes | None = None) -> DockerReclaimOperations:
    operations = DockerReclaimOperations(
        context="isolated-desktop",
        disk_image=tmp_path / "Docker.raw",
        protected_socket=None,
        protected_disk_image=None,
        dedicated_host=True,
        work_root=tmp_path,
        inflight_growth_bytes=20,
        safety_reserve_bytes=30,
        timeout_seconds=10,
    )
    operations._reclaim_attempted = True
    operations._bucket = "reclaim-e2e-canary"
    operations._settings = SimpleNamespace(
        bucket=operations._bucket,
        region="us-east-1",
        endpoint_url="http://127.0.0.1:8333",
        access_key="isolated-e2e",
        secret_key="isolated-e2e",
    )
    operations._client = AnchorClient(operations._anchor if anchor is None else anchor)
    return operations


def _thresholds() -> Thresholds:
    return Thresholds(
        garbage_bytes=100,
        min_raw_growth_bytes=50,
        min_raw_reclaimed_bytes=100,
        min_host_used_decrease_bytes=20,
        min_host_available_increase_bytes=10,
        setup_allowance_bytes=50,
        inflight_growth_bytes=20,
        safety_reserve_bytes=30,
    )


def _isolation() -> IsolationEvidence:
    return IsolationEvidence(
        context="isolated-desktop",
        socket=FileIdentity(10, 101),
        protected_socket=FileIdentity(10, 102),
        raw=FileIdentity(20, 201),
        protected_raw=FileIdentity(20, 202),
        reclaim_digest=RECLAIM_DIGEST,
        reclaim_platforms=(("linux", "amd64"),),
    )


def _sample(allocated: int = 1000, used: int = 9000, available: int = 1000) -> SpaceSample:
    return SpaceSample(_isolation().raw, allocated, used, available)


class FakeOperations:
    def __init__(self) -> None:
        self.samples = [
            _sample(),
            _sample(),
            _sample(allocated=1200),
            _sample(allocated=1100),
            _sample(allocated=1100),
            _sample(allocated=800, used=8900, available=1100),
        ]

    def preflight(self) -> IsolationEvidence:
        return _isolation()

    def revalidate(self, expected: IsolationEvidence) -> IsolationEvidence:
        return expected

    def sample_space(self) -> SpaceSample:
        return self.samples.pop(0)

    def setup(self) -> None:
        return

    def write_garbage(self, byte_count: int) -> GarbageEvidence:
        return GarbageEvidence(("garbage/000000",), byte_count)

    def delete_garbage(self, garbage: GarbageEvidence) -> tuple[str, ...]:
        return garbage.keys

    def vacuum(self) -> dict[str, Any]:
        return {
            "ok": True,
            "mode": "apply",
            "immediately_before": {"target": {"compact_revision": 2}},
            "after": {"target": {"compact_revision": 3}},
            "host_apfs_reclaimed": "not_evaluated",
        }

    def prepare_reclaim(self) -> None:
        return

    def reclaim(self) -> None:
        return

    def close(self) -> None:
        return


def _full_chain_report(fake: FakeOperations, adapter: DockerReclaimOperations) -> dict[str, Any]:
    fake.post_reclaim_canary = adapter.post_reclaim_canary  # type: ignore[attr-defined]
    confirmations = ApplyConfirmations("isolated-desktop", "20:201", "20:202", "10:101")
    runner = DockerReclaimEvidence(fake, _thresholds(), confirmations)
    return runner.apply()


def test_real_lazy_canary_proves_fresh_put_get_delete_and_full_chain_success(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    adapter = _real_operations(tmp_path)
    client = FakeS3()
    settings: list[object] = []

    def new_client(value: object) -> FakeS3:
        settings.append(value)
        return client

    monkeypatch.setattr(
        "scripts.e2e.docker_reclaim_evidence_adapters._new_canary_client", new_client
    )
    report = _full_chain_report(FakeOperations(), adapter)

    assert report["ok"] is True, report["errors"]
    assert report["host_apfs_reclaimed"] == "verified"
    assert client.calls == ["put", "get", "delete"]
    assert client.objects == {}
    assert "/post-reclaim-" in client.keys[0]
    assert settings == [adapter._settings]
    assert adapter._client is not client


def test_lazy_canary_no_op_fails_real_adapter_and_full_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    instances: list[NoOpCanary] = []

    class NoOpCanary:
        def __init__(self, settings: object) -> None:
            self._client: object | None = None
            self.phase = ""
            instances.append(self)

        def __call__(self, phase: str) -> None:
            self.phase = phase

    client = FakeS3()
    monkeypatch.setattr("scripts.e2e.docker_reclaim_evidence_adapters._LazyCanary", NoOpCanary)
    monkeypatch.setattr(
        "scripts.e2e.docker_reclaim_evidence_adapters._new_canary_client", lambda _: client
    )
    adapter = _real_operations(tmp_path)

    with pytest.raises(ReclaimError, match="canary failed"):
        adapter.post_reclaim_canary()
    report = _full_chain_report(FakeOperations(), adapter)

    assert report["ok"] is False
    assert report["host_apfs_reclaimed"] == "failed"
    assert "independent post-reclaim S3 PUT/GET/DELETE canary failed" in report["errors"]
    assert client.calls == []
    assert [instance.phase for instance in instances] == ["post-reclaim", "post-reclaim"]


@pytest.mark.parametrize(
    "operations",
    [("put", "get"), ("put", "delete"), ("get", "delete")],
)
def test_lazy_canary_missing_each_required_operation_fails_adapter_and_full_chain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, operations: tuple[str, ...]
) -> None:
    class PartialCanary:
        def __init__(self, settings: object) -> None:
            self._client: Any = None

        def __call__(self, phase: str) -> None:
            for operation in operations:
                if operation == "put":
                    self._client.put_object(
                        Bucket="reclaim-e2e-canary",
                        Key="partial",
                        Body=b"partial",
                        IfNoneMatch="*",
                    )
                elif operation == "get":
                    self._client.get_object(Bucket="reclaim-e2e-canary", Key="partial")
                else:
                    self._client.delete_object(Bucket="reclaim-e2e-canary", Key="partial")

    client = FakeS3()
    monkeypatch.setattr("scripts.e2e.docker_reclaim_evidence_adapters._LazyCanary", PartialCanary)
    monkeypatch.setattr(
        "scripts.e2e.docker_reclaim_evidence_adapters._new_canary_client", lambda _: client
    )
    adapter = _real_operations(tmp_path)

    with pytest.raises(ReclaimError, match="canary failed"):
        adapter.post_reclaim_canary()
    report = _full_chain_report(FakeOperations(), adapter)

    assert report["ok"] is False
    assert report["host_apfs_reclaimed"] == "failed"
    assert client.calls == [*operations, *operations]


def test_anchor_mismatch_fails_before_canary_and_full_chain_cannot_verify(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    canary_calls: list[str] = []

    class ForbiddenCanary:
        def __init__(self, settings: object) -> None:
            canary_calls.append("init")

    monkeypatch.setattr("scripts.e2e.docker_reclaim_evidence_adapters._LazyCanary", ForbiddenCanary)
    monkeypatch.setattr(
        "scripts.e2e.docker_reclaim_evidence_adapters._new_canary_client",
        lambda _: (_ for _ in ()).throw(AssertionError("client must not be created")),
    )
    adapter = _real_operations(tmp_path, anchor=b"wrong-anchor")

    with pytest.raises(ReclaimError, match="canary failed"):
        adapter.post_reclaim_canary()
    report = _full_chain_report(FakeOperations(), adapter)

    assert report["ok"] is False
    assert report["host_apfs_reclaimed"] == "failed"
    assert canary_calls == []

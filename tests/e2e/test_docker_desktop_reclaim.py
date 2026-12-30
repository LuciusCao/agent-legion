from __future__ import annotations

import json
import stat
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.e2e.docker_desktop_reclaim import (
    CONFIRM_CONTEXT,
    CONFIRM_DEDICATED_HOST,
    CONFIRM_PROTECTED_RAW,
    CONFIRM_RAW,
    CONFIRM_SOCKET,
    RECLAIM_DIGEST,
    RECLAIM_ENTRYPOINT,
    RECLAIM_IMAGE,
    STAGES,
    ApplyConfirmations,
    CanaryEvidence,
    DockerReclaimEvidence,
    FileIdentity,
    GarbageEvidence,
    IsolationEvidence,
    ReclaimError,
    SpaceSample,
    Thresholds,
)
from scripts.e2e.docker_reclaim_operations import (
    _RUN_ID_LABEL,
    _SEAWEED_IMAGE,
    DockerReclaimOperations,
    _manifest_platforms,
    _validate_reclaim_image,
    read_space_sample,
)

pytestmark = pytest.mark.no_db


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


def _sample(
    allocated: int = 1000,
    used: int = 9000,
    available: int = 1000,
    raw: FileIdentity | None = None,
) -> SpaceSample:
    return SpaceSample(raw or _isolation().raw, allocated, used, available)


def _vacuum_report() -> dict[str, Any]:
    return {
        "ok": True,
        "mode": "apply",
        "immediately_before": {"target": {"compact_revision": 2}},
        "after": {"target": {"compact_revision": 3}},
        "host_apfs_reclaimed": "not_evaluated",
    }


def _confirmations() -> ApplyConfirmations:
    return ApplyConfirmations("isolated-desktop", "20:201", "20:202", "10:101")


class FakeOperations:
    def __init__(self) -> None:
        self.evidence = _isolation()
        self.samples = [
            _sample(),
            _sample(),
            _sample(allocated=1200),
            _sample(allocated=1100),
            _sample(allocated=1100),
            _sample(allocated=800, used=8900, available=1100),
        ]
        self.events: list[str] = []
        self.revalidations = 0
        self.reclaim_calls = 0
        self.canary_calls = 0
        self.reclaim_error = False
        self.canary_evidence = CanaryEvidence("post-reclaim", ("put", "get", "delete"))

    def preflight(self) -> IsolationEvidence:
        self.events.append("preflight")
        return self.evidence

    def revalidate(self, expected: IsolationEvidence) -> IsolationEvidence:
        self.revalidations += 1
        return self.evidence

    def sample_space(self) -> SpaceSample:
        self.events.append("sample")
        return self.samples.pop(0)

    def setup(self) -> None:
        self.events.append("setup")

    def write_garbage(self, byte_count: int) -> GarbageEvidence:
        self.events.append("write")
        return GarbageEvidence(("garbage/000000", "garbage/000001"), byte_count)

    def delete_garbage(self, garbage: GarbageEvidence) -> tuple[str, ...]:
        self.events.append("delete")
        return garbage.keys

    def vacuum(self) -> dict[str, Any]:
        self.events.append("vacuum")
        return _vacuum_report()

    def prepare_reclaim(self) -> None:
        self.events.append("prepare-reclaim")

    def reclaim(self) -> None:
        self.events.append("reclaim")
        self.reclaim_calls += 1
        if self.reclaim_error:
            raise ReclaimError("reclaim failed")

    def post_reclaim_canary(self) -> CanaryEvidence:
        self.events.append("canary")
        self.canary_calls += 1
        return self.canary_evidence

    def close(self) -> None:
        self.events.append("close")


def _runner(operations: FakeOperations) -> DockerReclaimEvidence:
    return DockerReclaimEvidence(operations, _thresholds(), _confirmations())


def test_default_preflight_is_zero_write_and_emits_exact_apply_confirmations() -> None:
    operations = FakeOperations()
    report = DockerReclaimEvidence(operations, _thresholds()).preflight()

    assert report["ok"] is True
    assert report["mode"] == "preflight"
    assert report["writes"] is False
    assert report["host_apfs_reclaimed"] == "not_evaluated"
    assert report["required_initial_available_bytes"] == 200
    assert report["confirmation_environment"] == {
        CONFIRM_CONTEXT: "isolated-desktop",
        CONFIRM_RAW: "20:201",
        CONFIRM_PROTECTED_RAW: "20:202",
        CONFIRM_SOCKET: "10:101",
        CONFIRM_DEDICATED_HOST: None,
    }
    assert operations.events == ["preflight", "sample"]


def test_dedicated_mac_mode_requires_its_explicit_confirmation() -> None:
    operations = FakeOperations()
    operations.evidence = replace(
        operations.evidence,
        protected_socket=None,
        protected_raw=None,
        dedicated_host=True,
    )
    confirmations = ApplyConfirmations("isolated-desktop", "20:201", None, "10:101", "isolated-mac")
    report = DockerReclaimEvidence(operations, _thresholds(), confirmations).apply()
    assert report["ok"] is True
    assert report["stages_attempted"] == list(STAGES)


def test_apply_runs_full_evidence_chain_in_order_and_marks_host_reclaimed() -> None:
    operations = FakeOperations()
    report = _runner(operations).apply()

    assert report["ok"] is True, report["errors"]
    assert report["host_apfs_reclaimed"] == "verified"
    assert report["stages_attempted"] == list(STAGES)
    assert report["deltas"] == {
        "raw_allocated_decrease_bytes": 300,
        "host_used_decrease_bytes": 100,
        "host_available_increase_bytes": 100,
    }
    assert report["vacuum"]["host_apfs_reclaimed"] == "not_evaluated"
    writes = [event for event in operations.events if event != "sample"]
    assert writes == [
        "preflight",
        "setup",
        "write",
        "delete",
        "vacuum",
        "prepare-reclaim",
        "reclaim",
        "canary",
    ]
    assert operations.revalidations == 5
    assert operations.reclaim_calls == 1
    assert operations.canary_calls == 1


@pytest.mark.parametrize(
    "confirmations",
    [
        None,
        ApplyConfirmations("desktop-linux", "20:201", "20:202", "10:101"),
        ApplyConfirmations("isolated-desktop", "20:999", "20:202", "10:101"),
        ApplyConfirmations("isolated-desktop", "20:201", "20:999", "10:101"),
        ApplyConfirmations("isolated-desktop", "20:201", "20:202", "10:999"),
    ],
)
def test_apply_confirmation_mutation_precedes_every_write(
    confirmations: ApplyConfirmations | None,
) -> None:
    operations = FakeOperations()
    runner = DockerReclaimEvidence(operations, _thresholds(), confirmations)
    with pytest.raises(ReclaimError, match="confirmations"):
        runner.apply()
    assert "setup" not in operations.events
    assert "write" not in operations.events
    assert "reclaim" not in operations.events


def test_same_candidate_and_protected_raw_identity_is_rejected_before_writes() -> None:
    operations = FakeOperations()
    operations.evidence = replace(operations.evidence, protected_raw=operations.evidence.raw)
    with pytest.raises(ReclaimError, match="not isolated"):
        _runner(operations).apply()
    assert operations.events == ["preflight"]


def test_raw_identity_swap_on_revalidation_precedes_setup() -> None:
    operations = FakeOperations()

    def swapped(expected: IsolationEvidence) -> IsolationEvidence:
        return replace(expected, raw=FileIdentity(99, 999))

    operations.revalidate = swapped  # type: ignore[method-assign]
    with pytest.raises(ReclaimError, match="identity changed"):
        _runner(operations).apply()
    assert "setup" not in operations.events


def test_insufficient_initial_capacity_precedes_setup_or_s3_writes() -> None:
    operations = FakeOperations()
    operations.samples[0] = _sample(available=199)
    with pytest.raises(ReclaimError, match="insufficient host space"):
        _runner(operations).apply()
    assert operations.events == ["preflight", "sample"]


def test_reclaim_image_capacity_shortage_precedes_pull_and_reclaim() -> None:
    operations = FakeOperations()
    operations.samples[3] = _sample(available=79)
    with pytest.raises(ReclaimError, match="insufficient host space"):
        _runner(operations).apply()
    assert "vacuum" in operations.events
    assert "prepare-reclaim" not in operations.events
    assert "reclaim" not in operations.events


def test_raw_growth_below_threshold_stops_before_delete_or_vacuum() -> None:
    operations = FakeOperations()
    operations.samples[2] = _sample(allocated=1049)
    with pytest.raises(ReclaimError, match="did not grow"):
        _runner(operations).apply()
    assert "delete" not in operations.events
    assert "vacuum" not in operations.events
    assert "reclaim" not in operations.events


def test_missing_physical_allocation_metric_stops_before_delete() -> None:
    operations = FakeOperations()
    operations.samples[2] = SpaceSample(_isolation().raw, None, 9000, 1000)  # type: ignore[arg-type]
    with pytest.raises(ReclaimError, match="incomplete"):
        _runner(operations).apply()
    assert "delete" not in operations.events
    assert "reclaim" not in operations.events


def test_p4_revision_mutation_stops_before_reclaim() -> None:
    operations = FakeOperations()
    report = _vacuum_report()
    report["after"]["target"]["compact_revision"] = 4
    operations.vacuum = lambda: report  # type: ignore[method-assign]
    with pytest.raises(ReclaimError, match="exactly one revision"):
        _runner(operations).apply()
    assert operations.reclaim_calls == 0


def test_reclaim_failure_is_not_retried_and_post_canary_still_runs() -> None:
    operations = FakeOperations()
    operations.reclaim_error = True
    report = _runner(operations).apply()

    assert report["ok"] is False
    assert report["host_apfs_reclaimed"] == "failed"
    assert "pinned reclaim command failed" in report["errors"]
    assert operations.reclaim_calls == 1
    assert operations.canary_calls == 1


@pytest.mark.parametrize(
    ("allocated", "used", "available", "message"),
    [
        (1100, 8900, 1100, "st_blocks"),
        (800, 9000, 1100, "used"),
        (800, 8900, 1000, "available"),
    ],
)
def test_space_threshold_mutation_cannot_claim_verified(
    allocated: int, used: int, available: int, message: str
) -> None:
    operations = FakeOperations()
    operations.samples[5] = _sample(allocated=allocated, used=used, available=available)
    report = _runner(operations).apply()

    assert report["ok"] is False
    assert report["host_apfs_reclaimed"] == "failed"
    assert any(message in error for error in report["errors"])
    assert operations.canary_calls == 1


def test_post_reclaim_canary_without_put_get_delete_evidence_fails() -> None:
    operations = FakeOperations()
    operations.canary_evidence = CanaryEvidence("post-reclaim", ("put", "get"))
    report = _runner(operations).apply()

    assert report["ok"] is False
    assert "post-reclaim-canary" not in report["stages_attempted"]
    assert "independent post-reclaim S3 PUT/GET/DELETE canary failed" in report["errors"]


def test_raw_swap_after_reclaim_invalidates_t3_even_with_large_numeric_drop() -> None:
    operations = FakeOperations()
    operations.samples[5] = _sample(
        allocated=100,
        used=1000,
        available=9000,
        raw=FileIdentity(77, 777),
    )
    report = _runner(operations).apply()

    assert report["ok"] is False
    assert report["host_apfs_reclaimed"] == "failed"
    assert "T3 physical host evidence is unavailable or invalid" in report["errors"]
    assert report["deltas"] == {}


def test_reclaim_before_vacuum_order_mutation_is_rejected() -> None:
    operations = FakeOperations()
    runner = _runner(operations)
    original_vacuum = operations.vacuum

    def inverted_order() -> dict[str, Any]:
        runner._mark("reclaim")
        return original_vacuum()

    operations.vacuum = inverted_order  # type: ignore[method-assign]
    with pytest.raises(ReclaimError, match="order violation"):
        runner.apply()
    assert operations.reclaim_calls == 0
    assert "canary" not in operations.events


def test_non_darwin_platform_fails_before_any_docker_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands: list[list[str]] = []

    def forbidden(*args: object, **kwargs: object) -> None:
        commands.append(list(args))

    monkeypatch.setattr("scripts.e2e.docker_reclaim_operations.subprocess.run", forbidden)
    operations = DockerReclaimOperations(
        context="isolated-desktop",
        disk_image=tmp_path / "Docker.raw",
        protected_socket=tmp_path / "protected.sock",
        protected_disk_image=tmp_path / "protected" / "Docker.raw",
        work_root=tmp_path,
        inflight_growth_bytes=20,
        safety_reserve_bytes=30,
        timeout_seconds=10,
        platform_system="linux",
    )
    with pytest.raises(ReclaimError, match="requires macOS"):
        operations.preflight()
    assert commands == []


def test_docker_json_command_cannot_fall_back_to_default_context(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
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
    commands: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> SimpleNamespace:
        commands.append(command)
        return SimpleNamespace(returncode=0, stdout='{"OSType":"linux"}', stderr="")

    monkeypatch.setattr("scripts.e2e.docker_reclaim_operations.subprocess.run", run)
    assert operations._docker_json("info", "--format", "{{json .}}") == {"OSType": "linux"}
    assert commands == [
        ["docker", "--context", "isolated-desktop", "info", "--format", "{{json .}}"]
    ]


def _host_stat() -> SimpleNamespace:
    return SimpleNamespace(f_frsize=512, f_blocks=1000, f_bfree=400, f_bavail=350)


def test_space_reader_requires_st_blocks_and_uses_physical_allocation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    path = tmp_path / "Docker.raw"
    metadata = SimpleNamespace(
        st_mode=stat.S_IFREG,
        st_dev=20,
        st_ino=201,
        st_blocks=7,
        st_size=10**9,
    )
    monkeypatch.setattr("scripts.e2e.docker_reclaim_operations.os.lstat", lambda _: metadata)
    monkeypatch.setattr("scripts.e2e.docker_reclaim_operations.os.statvfs", lambda _: _host_stat())
    sample = read_space_sample(path)
    assert sample.raw_allocated_bytes == 7 * 512
    assert sample.raw_allocated_bytes != metadata.st_size
    assert sample.host_used_bytes == (1000 - 400) * 512
    assert sample.host_available_bytes == 350 * 512

    del metadata.st_blocks
    with pytest.raises(ReclaimError, match="st_blocks"):
        read_space_sample(path)


def _valid_manifest() -> dict[str, Any]:
    return {
        "manifests": [
            {"platform": {"os": "linux", "architecture": "amd64"}},
        ]
    }


def _valid_image() -> dict[str, Any]:
    return {
        "RepoDigests": [RECLAIM_IMAGE],
        "Os": "linux",
        "Architecture": "amd64",
        "Config": {"Entrypoint": list(RECLAIM_ENTRYPOINT)},
    }


def test_reclaim_image_is_fixed_to_digest_platform_and_entrypoint() -> None:
    assert "latest" not in RECLAIM_IMAGE
    assert _manifest_platforms(_valid_manifest()) == (("linux", "amd64"),)
    _validate_reclaim_image(_valid_image())


def _real_operations(tmp_path: Path) -> DockerReclaimOperations:
    return DockerReclaimOperations(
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


def _ownership_document(
    operations: DockerReclaimOperations,
    container_id: str,
    *,
    name: str | None = None,
    token: str | None = None,
) -> str:
    return json.dumps(
        {
            "Id": container_id,
            "Name": name or f"/{operations._container}",
            "Config": {"Labels": {_RUN_ID_LABEL: token or operations._run_token}},
        }
    )


def test_seaweed_setup_keeps_volume_bytes_inside_candidate_docker_storage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    operations = _real_operations(tmp_path)
    calls: list[tuple[str, ...]] = []
    container_id = "a" * 64

    def docker(*args: str) -> str:
        calls.append(args)
        if args[0] == "run":
            return container_id
        if args[0] == "port":
            return "127.0.0.1:12345"
        if args[:2] == ("container", "inspect"):
            return _ownership_document(operations, container_id)
        return ""

    operations._docker = docker  # type: ignore[method-assign]
    monkeypatch.setattr("scripts.e2e.docker_reclaim_operations._wait_master", lambda _: None)
    monkeypatch.setattr("scripts.e2e.docker_reclaim_operations._create_bucket", lambda *_: None)
    monkeypatch.setattr(
        "scripts.e2e.docker_reclaim_operations.put_object_create_only", lambda *_, **__: None
    )
    monkeypatch.setattr("boto3.client", lambda *_, **__: SimpleNamespace())

    operations.setup()
    try:
        run_call = calls[0]
        assert run_call[0] == "run"
        assert "--volume" not in run_call
        assert str(tmp_path) not in run_call
        assert "-volume.max=32" in run_call
        assert run_call[run_call.index(_SEAWEED_IMAGE) + 1 :][:2] == ("server", "-dir=/data")
        assert f"{_RUN_ID_LABEL}={operations._run_token}" in run_call
    finally:
        operations.close()
    assert calls[-1] == ("stop", "--time", "5", container_id)


def test_run_failure_or_same_prefix_collision_never_stops_an_unowned_container(
    tmp_path: Path,
) -> None:
    operations = _real_operations(tmp_path)
    calls: list[tuple[str, ...]] = []

    def docker(*args: str) -> str:
        calls.append(args)
        raise ReclaimError("name collision before create")

    operations._docker = docker  # type: ignore[method-assign]
    with pytest.raises(ReclaimError, match="setup failed"):
        operations.setup()
    operations.close()
    assert [call[0] for call in calls] == ["run"]
    assert not any(call[0] == "stop" for call in calls)


@pytest.mark.parametrize(
    "outcome", ["invalid_id", "inspect_error", "wrong_id", "wrong_name", "wrong_label"]
)
def test_run_success_without_exact_ownership_proof_never_stops(
    tmp_path: Path, outcome: str
) -> None:
    operations = _real_operations(tmp_path)
    calls: list[tuple[str, ...]] = []
    container_id = "b" * 64

    def docker(*args: str) -> str:
        calls.append(args)
        if args[0] == "run":
            return "not-an-id" if outcome == "invalid_id" else container_id
        if args[:2] == ("container", "inspect"):
            if outcome == "inspect_error":
                raise ReclaimError("create outcome remains unknown")
            if outcome == "wrong_id":
                document = json.loads(_ownership_document(operations, container_id))
                document["Id"] = "c" * 64
                return json.dumps(document)
            return _ownership_document(
                operations,
                container_id,
                name=("/agent-legion-reclaim-e2e-collision" if outcome == "wrong_name" else None),
                token="different-run" if outcome == "wrong_label" else None,
            )
        raise AssertionError(f"unexpected Docker command after failed ownership proof: {args}")

    operations._docker = docker  # type: ignore[method-assign]
    with pytest.raises(ReclaimError, match="setup failed"):
        operations.setup()
    operations.close()
    assert not any(call[0] == "stop" for call in calls)
    assert not any(call[0] == "port" for call in calls)


def test_close_revalidates_id_name_and_run_label_before_stop(tmp_path: Path) -> None:
    operations = _real_operations(tmp_path)
    container_id = "d" * 64
    operations._owned_container_id = container_id
    operations._container = "agent-legion-reclaim-e2e-owned"
    operations._run_token = "owned-run"
    calls: list[tuple[str, ...]] = []

    def docker(*args: str) -> str:
        calls.append(args)
        if args[:2] == ("container", "inspect"):
            return _ownership_document(operations, container_id, token="different-run")
        return ""

    operations._docker = docker  # type: ignore[method-assign]
    with pytest.raises(ReclaimError, match="cleanup ownership"):
        operations.close()
    assert [call[:2] for call in calls] == [("container", "inspect")]
    assert not any(call[0] == "stop" for call in calls)


def test_reclaim_adapter_pulls_before_t2_and_reinspects_before_single_run(
    tmp_path: Path,
) -> None:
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
    operations._vacuum_succeeded = True
    calls: list[tuple[str, ...]] = []

    def docker(*args: str, contextual: bool = True) -> str:
        calls.append(args)
        return ""

    def docker_json(*args: str, contextual: bool = False) -> dict[str, Any]:
        calls.append(args)
        return _valid_image()

    operations._docker = docker  # type: ignore[method-assign]
    operations._docker_json = docker_json  # type: ignore[method-assign]
    operations.prepare_reclaim()
    operations.reclaim()

    assert sum(call[0] == "pull" for call in calls) == 1
    assert sum(call[:2] == ("image", "inspect") for call in calls) == 2
    assert sum(call[0] == "run" for call in calls) == 1
    assert calls[-1] == (
        "run",
        "--rm",
        "--privileged",
        "--pid=host",
        "--platform",
        "linux/amd64",
        RECLAIM_IMAGE,
    )


@pytest.mark.parametrize(
    "platforms",
    [
        [],
        [{"os": "linux", "architecture": "arm64"}],
        [
            {"os": "linux", "architecture": "amd64"},
            {"os": "linux", "architecture": "arm64"},
        ],
    ],
)
def test_unsupported_reclaim_platform_mutation_fails(
    platforms: list[dict[str, str]],
) -> None:
    manifest = {"manifests": [{"platform": item} for item in platforms]}
    with pytest.raises(ReclaimError, match="platform"):
        _manifest_platforms(manifest)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda image: image.update(RepoDigests=["docker/desktop-reclaim-space:latest"]),
        lambda image: image.update(Architecture="arm64"),
        lambda image: image.update(Os="darwin"),
        lambda image: image["Config"].update(Entrypoint=["/bin/sh"]),
        lambda image: image["Config"].update(Entrypoint=None),
    ],
)
def test_local_reclaim_image_identity_mutation_fails(mutation: Any) -> None:
    image = _valid_image()
    mutation(image)
    with pytest.raises(ReclaimError, match="digest/platform/entrypoint"):
        _validate_reclaim_image(image)


def test_socket_swap_and_raw_swap_both_break_revalidation() -> None:
    for field in ("socket", "raw"):
        operations = FakeOperations()
        original = operations.evidence

        def swapped(expected: object, field: str = field, original: object = original) -> object:
            identity = FileIdentity(88, 888)
            return replace(original, **{field: identity})

        operations.revalidate = swapped  # type: ignore[method-assign]
        with pytest.raises(ReclaimError, match="identity changed"):
            _runner(operations).apply()
        assert "setup" not in operations.events

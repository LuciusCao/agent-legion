from __future__ import annotations

from dataclasses import replace

import pytest

from server.app.storage.seaweedfs_vacuum import ShellResult, VolumeVacuum
from server.app.storage.seaweedfs_volume import VacuumError, VolumeFileState, VolumeTarget

pytestmark = pytest.mark.no_db


def _target() -> VolumeTarget:
    return VolumeTarget(
        collection="bucket",
        volume_id=7,
        node="node-a:8080",
        disk_type="hdd",
        disk_id=0,
        size_bytes=1000,
        deleted_bytes=400,
        compact_revision=3,
        read_only=False,
        remote_tiered=False,
    )


def _files() -> VolumeFileState:
    return VolumeFileState(1000, 40, 100_000)


class FakeVacuum:
    def __init__(self) -> None:
        self.target = _target()
        self.files = _files()
        self.host = 100_000
        self.canary_calls: list[str] = []
        self.shell_calls = 0
        self.shell_result = ShellResult(0)
        self.shell_error = False
        self.post_canary_error = False
        self.target_read_error_after_shell = False

    def target_reader(self) -> VolumeTarget:
        if self.shell_calls and self.target_read_error_after_shell:
            raise VacuumError("master unavailable")
        return self.target

    def file_reader(self) -> VolumeFileState:
        return self.files

    def host_reader(self) -> int:
        return self.host

    def canary(self, phase: str) -> None:
        self.canary_calls.append(phase)
        if phase == "after" and self.post_canary_error:
            raise VacuumError("canary failed")

    def shell(self) -> ShellResult:
        self.shell_calls += 1
        if self.shell_error:
            raise VacuumError("timeout")
        self.target = replace(
            self.target,
            compact_revision=self.target.compact_revision + 1,
            size_bytes=self.target.size_bytes + 75,
            deleted_bytes=25,
        )
        self.files = VolumeFileState(900, 30, 100_100)
        return self.shell_result

    def operation(self) -> VolumeVacuum:
        return VolumeVacuum(
            target_reader=self.target_reader,
            file_reader=self.file_reader,
            host_available_reader=self.host_reader,
            inflight_growth_allowance_bytes=100,
            safety_reserve_bytes=1000,
            canary=self.canary,
            vacuum_command=self.shell,
        )


def test_success_rechecks_revision_and_preserves_concurrent_write_evidence() -> None:
    fake = FakeVacuum()
    report = fake.operation().apply()

    assert report.ok, report.errors
    assert fake.shell_calls == 1
    assert fake.canary_calls == ["before", "after"]
    assert report.before.target.compact_revision == 3
    assert report.after_target is not None
    assert report.after_target.compact_revision == 4
    assert report.after_target.size_bytes == 1075
    assert report.after_target.deleted_bytes == 25
    assert report.after_files is not None
    assert report.after_files.actual_dat_bytes == 900
    assert report.to_dict()["host_apfs_reclaimed"] == "not_evaluated"


def test_concurrent_growth_before_lock_is_rebudgeted_without_resetting_metrics() -> None:
    fake = FakeVacuum()
    target_reads = 0
    file_reads = 0

    def growing_target() -> VolumeTarget:
        nonlocal target_reads
        target_reads += 1
        if target_reads == 2:
            fake.target = replace(fake.target, size_bytes=1100, deleted_bytes=350)
        return fake.target_reader()

    def growing_files() -> VolumeFileState:
        nonlocal file_reads
        file_reads += 1
        if file_reads == 2:
            return VolumeFileState(1100, 45, 100_000)
        return fake.file_reader()

    operation = VolumeVacuum(
        target_reader=growing_target,
        file_reader=growing_files,
        host_available_reader=fake.host_reader,
        inflight_growth_allowance_bytes=100,
        safety_reserve_bytes=1000,
        canary=fake.canary,
        vacuum_command=fake.shell,
    )
    report = operation.apply()

    assert report.ok, report.errors
    assert report.before.target.size_bytes == 1000
    assert report.immediately_before.target.size_bytes == 1100
    assert report.immediately_before.required_free_bytes == 1100 + 45 + 100 + 1000
    assert report.after_target is not None
    assert report.after_target.size_bytes == 1175


def test_host_shortage_has_zero_canary_and_shell_side_effects() -> None:
    fake = FakeVacuum()
    fake.host = 1
    with pytest.raises(VacuumError, match="host APFS"):
        fake.operation().apply()
    assert fake.canary_calls == []
    assert fake.shell_calls == 0


def test_existing_vacuum_before_shell_aborts_after_only_the_pre_canary() -> None:
    fake = FakeVacuum()
    file_reads = 0

    def files() -> VolumeFileState:
        nonlocal file_reads
        file_reads += 1
        if file_reads == 2:
            return replace(fake.files, temporary_files=(".cpx",))
        return fake.file_reader()

    operation = VolumeVacuum(
        target_reader=fake.target_reader,
        file_reader=files,
        host_available_reader=fake.host_reader,
        inflight_growth_allowance_bytes=100,
        safety_reserve_bytes=1000,
        canary=fake.canary,
        vacuum_command=fake.shell,
    )
    with pytest.raises(VacuumError, match="temporary state"):
        operation.apply()
    assert fake.canary_calls == ["before"]
    assert fake.shell_calls == 0


@pytest.mark.parametrize(
    "shell_result",
    [
        ShellResult(1),
        ShellResult(0, stderr="error: vacuum failed"),
        ShellResult(0, stdout="unknown command: volume.vacuum"),
    ],
)
def test_single_volume_shell_failure_is_not_success(shell_result: ShellResult) -> None:
    fake = FakeVacuum()
    fake.shell_result = shell_result
    report = fake.operation().apply()
    assert not report.ok
    assert "weed shell" in report.errors[0]
    assert fake.canary_calls == ["before", "after"]


def test_zero_exit_without_compact_revision_increase_is_failure() -> None:
    fake = FakeVacuum()

    def no_op_shell() -> ShellResult:
        fake.shell_calls += 1
        return ShellResult(0)

    operation = VolumeVacuum(
        target_reader=fake.target_reader,
        file_reader=fake.file_reader,
        host_available_reader=fake.host_reader,
        inflight_growth_allowance_bytes=100,
        safety_reserve_bytes=1000,
        canary=fake.canary,
        vacuum_command=no_op_shell,
    )
    report = operation.apply()
    assert not report.ok
    assert "CompactRevision did not increase exactly once" in report.errors
    assert fake.canary_calls == ["before", "after"]


@pytest.mark.parametrize("field", ["post_revalidation_timeout_seconds", "poll_interval_seconds"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_core_rejects_nonfinite_timing_before_any_action(field: str, value: float) -> None:
    fake = FakeVacuum()
    with pytest.raises(VacuumError, match="timing"):
        VolumeVacuum(
            target_reader=fake.target_reader,
            file_reader=fake.file_reader,
            host_available_reader=fake.host_reader,
            inflight_growth_allowance_bytes=100,
            safety_reserve_bytes=1000,
            canary=fake.canary,
            vacuum_command=fake.shell,
            **{field: value},
        )
    assert fake.canary_calls == []
    assert fake.shell_calls == 0


def test_revision_increase_of_two_is_failure() -> None:
    fake = FakeVacuum()

    def double_vacuum() -> ShellResult:
        fake.shell_calls += 1
        fake.target = replace(fake.target, compact_revision=fake.target.compact_revision + 2)
        fake.files = VolumeFileState(900, 30, 100_100)
        return ShellResult(0)

    fake.shell = double_vacuum  # type: ignore[method-assign]
    report = fake.operation().apply()
    assert not report.ok
    assert "CompactRevision did not increase exactly once" in report.errors
    assert fake.canary_calls == ["before", "after"]


def test_post_vacuum_identity_change_is_failure() -> None:
    fake = FakeVacuum()
    original_shell = fake.shell

    def moved_shell() -> ShellResult:
        result = original_shell()
        fake.target = replace(fake.target, node="node-b:8080")
        return result

    fake.shell = moved_shell  # type: ignore[method-assign]
    report = fake.operation().apply()
    assert not report.ok
    assert "post-vacuum target identity changed" in report.errors
    assert fake.canary_calls == ["before", "after"]


def test_post_vacuum_temporary_file_residue_is_failure() -> None:
    fake = FakeVacuum()
    original_shell = fake.shell

    def residue_shell() -> ShellResult:
        result = original_shell()
        fake.files = replace(fake.files, temporary_files=(".cpc",))
        return result

    fake.shell = residue_shell  # type: ignore[method-assign]
    report = fake.operation().apply()
    assert not report.ok
    assert "vacuum temporary files remain after the shell finished" in report.errors
    assert fake.canary_calls == ["before", "after"]


def test_target_change_after_canary_prevents_shell() -> None:
    fake = FakeVacuum()
    calls = 0

    def changing_target() -> VolumeTarget:
        nonlocal calls
        calls += 1
        if calls == 2:
            return replace(fake.target, node="node-b:8080")
        return fake.target_reader()

    operation = VolumeVacuum(
        target_reader=changing_target,
        file_reader=fake.file_reader,
        host_available_reader=fake.host_reader,
        inflight_growth_allowance_bytes=100,
        safety_reserve_bytes=1000,
        canary=fake.canary,
        vacuum_command=fake.shell,
    )
    with pytest.raises(VacuumError, match="changed before vacuum"):
        operation.apply()
    assert fake.shell_calls == 0
    assert fake.canary_calls == ["before"]


def test_post_revalidation_waits_for_master_heartbeat_signal() -> None:
    fake = FakeVacuum()
    clock = [0.0]
    stale_read_pending = True

    def delayed_target() -> VolumeTarget:
        nonlocal stale_read_pending
        if fake.shell_calls and stale_read_pending:
            stale_read_pending = False
            return replace(fake.target, compact_revision=3)
        return fake.target_reader()

    def sleep(seconds: float) -> None:
        clock[0] += seconds

    operation = VolumeVacuum(
        target_reader=delayed_target,
        file_reader=fake.file_reader,
        host_available_reader=fake.host_reader,
        inflight_growth_allowance_bytes=100,
        safety_reserve_bytes=1000,
        canary=fake.canary,
        vacuum_command=fake.shell,
        post_revalidation_timeout_seconds=1,
        monotonic=lambda: clock[0],
        sleep=sleep,
    )
    report = operation.apply()
    assert report.ok, report.errors
    assert clock[0] > 0
    assert fake.canary_calls == ["before", "after"]


def test_post_checks_and_canary_run_even_when_master_read_fails() -> None:
    fake = FakeVacuum()
    fake.target_read_error_after_shell = True
    fake.post_canary_error = True
    report = fake.operation().apply()

    assert not report.ok
    assert "post-vacuum target revalidation failed" in report.errors
    assert "post-vacuum S3 canary failed" in report.errors
    assert report.after_files is not None
    assert report.after_host_available_bytes == 100_000
    assert fake.canary_calls == ["before", "after"]


def test_shell_exception_still_collects_post_evidence() -> None:
    fake = FakeVacuum()
    fake.shell_error = True
    report = fake.operation().apply()
    assert not report.ok
    assert fake.shell_calls == 1
    assert report.shell_exit_code is None
    assert "CompactRevision did not increase exactly once" in report.errors
    assert fake.canary_calls == ["before", "after"]

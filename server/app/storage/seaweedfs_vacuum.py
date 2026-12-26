"""Fail-closed single-volume vacuum state machine; no host-reclamation inference."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from server.app.storage.seaweedfs_volume import (
    AvailableBytesReader,
    FileReader,
    PreflightReport,
    TargetReader,
    VacuumError,
    VolumeFileState,
    VolumeTarget,
    build_preflight,
)


@dataclass(frozen=True)
class ShellResult:
    returncode: int
    stdout: str = ""
    stderr: str = ""


Canary = Callable[[str], None]
VacuumCommand = Callable[[], ShellResult]


@dataclass(frozen=True)
class ApplyReport:
    before: PreflightReport
    immediately_before: PreflightReport
    after_target: VolumeTarget | None
    after_files: VolumeFileState | None
    after_host_available_bytes: int | None
    shell_exit_code: int | None
    errors: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict[str, Any]:
        after: dict[str, Any] = {
            "target": self.after_target.to_dict() if self.after_target is not None else None,
            "host_apfs_available_bytes": self.after_host_available_bytes,
        }
        if self.after_files is not None:
            after.update(
                {
                    "actual_dat_bytes": self.after_files.actual_dat_bytes,
                    "actual_idx_bytes": self.after_files.actual_idx_bytes,
                    "vm_data_available_bytes": self.after_files.vm_available_bytes,
                    "temporary_files": list(self.after_files.temporary_files),
                }
            )
        return {
            "ok": self.ok,
            "mode": "apply",
            "before": self.before.to_dict(),
            "immediately_before": self.immediately_before.to_dict(),
            "after": after,
            "shell_exit_code": self.shell_exit_code,
            "host_apfs_reclaimed": "not_evaluated",
            "errors": list(self.errors),
        }


class VolumeVacuum:
    def __init__(
        self,
        *,
        target_reader: TargetReader,
        file_reader: FileReader,
        host_available_reader: AvailableBytesReader,
        inflight_growth_allowance_bytes: int,
        safety_reserve_bytes: int,
        canary: Canary,
        vacuum_command: VacuumCommand,
        post_revalidation_timeout_seconds: float = 0.0,
        poll_interval_seconds: float = 0.2,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._target_reader = target_reader
        self._file_reader = file_reader
        self._host_available_reader = host_available_reader
        self._growth = inflight_growth_allowance_bytes
        self._reserve = safety_reserve_bytes
        if post_revalidation_timeout_seconds < 0 or poll_interval_seconds <= 0:
            raise VacuumError("post-revalidation timing is invalid")
        self._canary = canary
        self._vacuum_command = vacuum_command
        self._post_timeout = post_revalidation_timeout_seconds
        self._poll_interval = poll_interval_seconds
        self._monotonic = monotonic
        self._sleep = sleep

    def preflight(self) -> PreflightReport:
        return build_preflight(
            target_reader=self._target_reader,
            file_reader=self._file_reader,
            host_available_reader=self._host_available_reader,
            inflight_growth_allowance_bytes=self._growth,
            safety_reserve_bytes=self._reserve,
        )

    def apply(self) -> ApplyReport:
        before = self.preflight()
        self._canary("before")
        immediately_before = self.preflight()
        if (
            immediately_before.target.identity != before.target.identity
            or immediately_before.target.compact_revision != before.target.compact_revision
        ):
            raise VacuumError("target identity or CompactRevision changed before vacuum")

        errors: list[str] = []
        shell_result: ShellResult | None = None
        try:
            shell_result = self._vacuum_command()
        except VacuumError:
            errors.append("weed shell invocation failed")
        if shell_result is not None and not _shell_succeeded(shell_result):
            errors.append("weed shell did not prove a clean lock/vacuum/unlock sequence")

        after_target = self._read_after_target(immediately_before.target, errors)
        after_files = self._read_after_files(errors)
        after_host = self._read_after_host(errors)
        try:
            self._canary("after")
        except VacuumError:
            errors.append("post-vacuum S3 canary failed")
        return ApplyReport(
            before=before,
            immediately_before=immediately_before,
            after_target=after_target,
            after_files=after_files,
            after_host_available_bytes=after_host,
            shell_exit_code=shell_result.returncode if shell_result is not None else None,
            errors=tuple(errors),
        )

    def _read_after_target(self, before: VolumeTarget, errors: list[str]) -> VolumeTarget | None:
        deadline = self._monotonic() + self._post_timeout
        last_target: VolumeTarget | None = None
        while True:
            try:
                target = self._target_reader()
            except VacuumError:
                target = None
            if target is not None:
                last_target = target
                if target.identity != before.identity:
                    errors.append("post-vacuum target identity changed")
                    return target
                if target.compact_revision == before.compact_revision + 1:
                    return target
                if target.compact_revision != before.compact_revision:
                    errors.append("CompactRevision did not increase exactly once")
                    return target
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                if last_target is None:
                    errors.append("post-vacuum target revalidation failed")
                else:
                    errors.append("CompactRevision did not increase exactly once")
                return last_target
            self._sleep(min(self._poll_interval, remaining))

    def _read_after_files(self, errors: list[str]) -> VolumeFileState | None:
        try:
            files = self._file_reader()
        except VacuumError:
            errors.append("post-vacuum file-state revalidation failed")
            return None
        if files.temporary_files:
            errors.append("vacuum temporary files remain after the shell finished")
        return files

    def _read_after_host(self, errors: list[str]) -> int | None:
        try:
            available = self._host_available_reader()
        except VacuumError:
            errors.append("post-vacuum host capacity read failed")
            return None
        if type(available) is not int or available < 0:
            errors.append("post-vacuum host capacity read failed")
            return None
        return available


def _shell_succeeded(result: ShellResult) -> bool:
    output = f"{result.stdout}\n{result.stderr}".lower()
    return (
        result.returncode == 0
        and "error:" not in output
        and "unknown command" not in output
        and "need to run" not in output
    )

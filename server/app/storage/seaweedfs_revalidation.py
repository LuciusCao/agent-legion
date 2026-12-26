"""Bounded post-vacuum master heartbeat revalidation."""

from __future__ import annotations

from collections.abc import Callable

from server.app.storage.seaweedfs_volume import TargetReader, VacuumError, VolumeTarget


def revalidate_target(
    before: VolumeTarget,
    errors: list[str],
    *,
    target_reader: TargetReader,
    timeout_seconds: float,
    poll_interval_seconds: float,
    monotonic: Callable[[], float],
    sleep: Callable[[float], None],
) -> VolumeTarget | None:
    deadline = monotonic() + timeout_seconds
    last_target: VolumeTarget | None = None
    while True:
        try:
            target = target_reader()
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
        remaining = deadline - monotonic()
        if remaining <= 0:
            if last_target is None:
                errors.append("post-vacuum target revalidation failed")
            else:
                errors.append("CompactRevision did not increase exactly once")
            return last_target
        sleep(min(poll_interval_seconds, remaining))

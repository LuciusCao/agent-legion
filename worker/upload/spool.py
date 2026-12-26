"""Retained-byte accounting and disk watermarks for Worker result spools."""

from __future__ import annotations

import json
import shutil
import threading
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from worker.upload.constants import PENDING_FILENAME

if TYPE_CHECKING:
    from worker.upload.task import UploadTask

DEFAULT_ARTIFACT_BYTES = 64 * 1024 * 1024
DEFAULT_ARTIFACT_SPOOL_MAX_BYTES = 4 * DEFAULT_ARTIFACT_BYTES
DEFAULT_ARTIFACT_SPOOL_MIN_FREE_BYTES = DEFAULT_ARTIFACT_BYTES


def byte_budget(value: object, key: str, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= 1 << 60:
        raise ValueError(f"{key} 必须是 {minimum} 到 {1 << 60} 的整数")
    return value


def task_bytes(task: UploadTask) -> int:
    if not (task.execution_dir / PENDING_FILENAME).is_file():
        return 0
    total = 0
    for name in task.expected_outputs:
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        try:
            total += (task.execution_dir / "job" / relative).stat().st_size
        except OSError:
            continue
    return total


def rebuild_bytes(work_root: Path) -> dict[str, int]:
    retained: dict[str, int] = {}
    try:
        children = list(work_root.iterdir())
    except OSError:
        return retained
    for child in children:
        marker = child / PENDING_FILENAME
        try:
            if not marker.is_file():
                continue
            payload = json.loads(marker.read_text(encoding="utf-8"))
            outputs = payload.get("expected_outputs", [])
            if not isinstance(outputs, list):
                continue
            total = 0
            for value in outputs:
                relative = PurePosixPath(str(value))
                if relative.is_absolute() or ".." in relative.parts:
                    continue
                try:
                    total += (child / "job" / relative).stat().st_size
                except OSError:
                    continue
            retained[child.name] = total
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return retained


def backpressure_reason(
    work_root: Path, retained_bytes: int, *, max_bytes: int, min_free_bytes: int
) -> str:
    if retained_bytes >= max_bytes:
        return f"retained bytes {retained_bytes} reached local ceiling {max_bytes}"
    free = shutil.disk_usage(work_root).free
    if min_free_bytes > 0 and free <= min_free_bytes:
        return f"free bytes {free} reached low-water mark {min_free_bytes}"
    return ""


class SpoolAccounting:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._retained: dict[str, int] = {}
        self._last_reason: str | None = None

    def rebuild(self, work_root: Path) -> None:
        retained = rebuild_bytes(work_root)
        with self._lock:
            self._retained = retained

    def update(self, task: UploadTask) -> None:
        try:
            retained = task_bytes(task)
        except OSError:
            # 目录权限漂移时保留旧账，不把「无法证明已清理」当成零字节。
            return
        with self._lock:
            if retained:
                self._retained[task.execution_id] = retained
            else:
                self._retained.pop(task.execution_id, None)

    @property
    def total(self) -> int:
        with self._lock:
            return sum(self._retained.values())

    def blocked(self, work_root: Path, *, max_bytes: int, min_free_bytes: int) -> bool:
        reason = backpressure_reason(
            work_root, self.total, max_bytes=max_bytes, min_free_bytes=min_free_bytes
        )
        if reason != self._last_reason:
            if reason:
                print(f"artifact spool backpressure: {reason}; new claims paused", flush=True)
            elif self._last_reason:
                print("artifact spool backpressure cleared; new claims resumed", flush=True)
            self._last_reason = reason or None
        return bool(reason)

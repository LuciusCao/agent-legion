"""Fail-closed retained-byte accounting for Worker artifact spools."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import TYPE_CHECKING

from worker.upload.spool import backpressure_reason, rebuild_bytes, task_bytes

if TYPE_CHECKING:
    from worker.upload.task import UploadTask


class SpoolAccounting:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._retained: dict[str, int] = {}
        self._uncertain: set[str] = set()
        self._last_reason: str | None = None

    def rebuild(self, work_root: Path) -> None:
        retained, uncertain = rebuild_bytes(work_root)
        with self._lock:
            if "*" in uncertain:
                retained = dict(self._retained)
            for execution_id in uncertain:
                if execution_id in self._retained:
                    retained[execution_id] = self._retained[execution_id]
            self._retained = retained
            self._uncertain = set(uncertain)

    def update(self, task: UploadTask) -> None:
        try:
            retained = task_bytes(task)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            with self._lock:
                self._uncertain.add(task.execution_id)
            print(
                f"artifact spool stat failed for {task.execution_id}: {type(exc).__name__};"
                " retaining previous account",
                flush=True,
            )
            return
        with self._lock:
            self._uncertain.discard(task.execution_id)
            if retained:
                self._retained[task.execution_id] = retained
            else:
                self._retained.pop(task.execution_id, None)

    @property
    def total(self) -> int:
        with self._lock:
            return sum(self._retained.values())

    def blocked(self, work_root: Path, *, max_bytes: int, min_free_bytes: int) -> bool:
        with self._lock:
            uncertain = set(self._uncertain)
        reason = backpressure_reason(
            work_root, self.total, max_bytes=max_bytes, min_free_bytes=min_free_bytes
        )
        if uncertain:
            reason = f"retained byte accounting unavailable for {len(uncertain)} execution(s)"
        if reason != self._last_reason:
            if reason:
                print(f"artifact spool backpressure: {reason}; new claims paused", flush=True)
            elif self._last_reason:
                print("artifact spool backpressure cleared; new claims resumed", flush=True)
            self._last_reason = reason or None
        return bool(reason)

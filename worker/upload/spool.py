"""Retained-byte accounting and disk watermarks for Worker result spools."""

from __future__ import annotations

import json
import shutil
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
        if not isinstance(name, str) or not name:
            raise ValueError("invalid artifact output name in spool marker")
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("unsafe artifact output path in spool marker")
        try:
            total += (task.execution_dir / "job" / relative).stat().st_size
        except FileNotFoundError:
            continue
    return total


def rebuild_bytes(work_root: Path) -> tuple[dict[str, int], set[str]]:
    retained: dict[str, int] = {}
    uncertain: set[str] = set()
    try:
        children = list(work_root.iterdir())
    except FileNotFoundError:
        return retained, uncertain
    except OSError as exc:
        print(f"artifact spool rebuild failed: {type(exc).__name__}", flush=True)
        return retained, {"*"}
    for child in children:
        marker = child / PENDING_FILENAME
        try:
            if not marker.is_file():
                continue
            payload = json.loads(marker.read_text(encoding="utf-8"))
            outputs = payload.get("expected_outputs")
            if not isinstance(outputs, list):
                uncertain.add(child.name)
                continue
            total = 0
            for value in outputs:
                if not isinstance(value, str) or not value:
                    uncertain.add(child.name)
                    break
                relative = PurePosixPath(value)
                if relative.is_absolute() or ".." in relative.parts:
                    uncertain.add(child.name)
                    break
                try:
                    total += (child / "job" / relative).stat().st_size
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    print(
                        f"artifact spool stat failed for {child.name}: {type(exc).__name__}",
                        flush=True,
                    )
                    uncertain.add(child.name)
                    break
            else:
                retained[child.name] = total
        except FileNotFoundError:
            continue
        except OSError as exc:
            print(
                f"artifact spool marker read failed for {child.name}: {type(exc).__name__}",
                flush=True,
            )
            uncertain.add(child.name)
        except (ValueError, TypeError, AttributeError):
            uncertain.add(child.name)
    return retained, uncertain


def backpressure_reason(
    work_root: Path, retained_bytes: int, *, max_bytes: int, min_free_bytes: int
) -> str:
    if retained_bytes >= max_bytes:
        return f"retained bytes {retained_bytes} reached local ceiling {max_bytes}"
    free = shutil.disk_usage(work_root).free
    if min_free_bytes > 0 and free <= min_free_bytes:
        return f"free bytes {free} reached low-water mark {min_free_bytes}"
    return ""

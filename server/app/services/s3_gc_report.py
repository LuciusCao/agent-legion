"""Bounded GC summaries and opt-in atomic JSONL object evidence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import TracebackType
from typing import Any, TextIO

LANES = ("authority", "staging", "material", "release_package", "shared_resource")
SCAN_REASONS = (
    "candidate",
    "referenced",
    "within_grace",
    "legacy_key",
    "rollback_protected",
    "material_age_floor",
    "unsupported_key",
    "protected_prefix",
)
APPLY_REASONS = (
    "deleted",
    "referenced",
    "delete_error",
    "revalidate_error",
    "guard_error",
    "guard_deferred",
    "unsupported_key",
    "cutoff_recheck",
)
REASONS = {"scan": frozenset(SCAN_REASONS), "apply": frozenset(APPLY_REASONS)}


@dataclass(frozen=True)
class ObjectEntry:
    key: str
    last_modified: datetime
    size_bytes: int


def key_fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


@dataclass
class GcTotals:
    objects: int = 0
    size_bytes: int = 0
    samples: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "objects": self.objects,
            "size_bytes": self.size_bytes,
            "sample_key_sha256_16": list(self.samples),
        }


class GcSummary:
    def __init__(self, mode: str, *, sample_limit: int = 8) -> None:
        self.mode = mode
        self.sample_limit = sample_limit
        self.scanned_objects = 0
        self.scanned_bytes = 0
        self._stats: dict[str, dict[str, dict[str, GcTotals]]] = {
            "scan": {},
            "apply": {},
        }

    def stat(self, lane: str, reason: str, *, phase: str = "scan") -> GcTotals:
        return self._stats[phase].get(lane, {}).get(reason, GcTotals())

    def record(self, phase: str, lane: str, reason: str, entry: ObjectEntry) -> None:
        if lane not in LANES or reason not in REASONS[phase]:
            raise ValueError(f"unregistered GC summary cell: {phase}/{lane}/{reason}")
        totals = self._stats[phase].setdefault(lane, {}).setdefault(reason, GcTotals())
        totals.objects += 1
        totals.size_bytes += entry.size_bytes
        if len(totals.samples) < self.sample_limit:
            totals.samples.append(key_fingerprint(entry.key))
        if phase == "scan":
            self.scanned_objects += 1
            self.scanned_bytes += entry.size_bytes

    @property
    def error_count(self) -> int:
        return sum(
            self.stat(lane, reason, phase="apply").objects
            for lane in LANES
            for reason in ("delete_error", "revalidate_error", "guard_error")
        )

    def cells(self, phase: str):
        for lane in LANES:
            for reason, totals in self._stats[phase].get(lane, {}).items():
                yield lane, reason, totals

    def as_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "scanned": {"objects": self.scanned_objects, "size_bytes": self.scanned_bytes},
            "phases": {
                phase: {
                    lane: {reason: totals.as_dict() for reason, totals in reasons.items()}
                    for lane, reasons in self._stats[phase].items()
                }
                for phase in ("scan", "apply")
            },
        }


def _safe_code(value: object) -> str:
    code = re.sub(r"[^A-Za-z0-9_.:-]+", "_", str(value or "UnknownError"))
    return code[:80]


def _safe_message(value: object) -> str:
    text = re.sub(r"https?://\S+", "<redacted-url>", str(value or ""))
    text = re.sub(
        r"(?i)(x-amz-signature|signature|credential|token|secretaccesskey|awsaccesskeyid)=[^\s&]+",
        r"\1=<redacted>",
        text,
    )
    return text[:500]


def error_evidence(code: object, message: object = "") -> dict[str, str]:
    evidence = {"code": _safe_code(code)}
    safe_message = _safe_message(message)
    if safe_message:
        evidence["message"] = safe_message
    return evidence


class AtomicJsonlReport:
    """Write key-bearing evidence privately and publish only a complete report."""

    def __init__(self, destination: str | Path) -> None:
        self.destination = Path(destination)
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        handle: Any = tempfile.NamedTemporaryFile(  # noqa: SIM115 - report-scoped lifetime
            mode="w",
            encoding="utf-8",
            dir=self.destination.parent,
            prefix=f".{self.destination.name}.",
            suffix=".tmp",
            delete=False,
        )
        self._handle: TextIO | None = handle
        self._temporary = Path(handle.name)
        self._finished = False

    def __enter__(self) -> AtomicJsonlReport:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if exc_type is not None or not self._finished:
            self.abort()
        if exc_type is None and not self._finished:
            raise RuntimeError("JSONL report finished without a summary")

    def _write(self, record: dict[str, Any]) -> None:
        if self._handle is None or self._finished:
            raise RuntimeError("JSONL report is closed")
        self._handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def emit(
        self,
        phase: str,
        lane: str,
        reason: str,
        entry: ObjectEntry,
        *,
        error: dict[str, str] | None = None,
    ) -> None:
        record: dict[str, Any] = {
            "type": "object",
            "phase": phase,
            "lane": lane,
            "reason": reason,
            "key": entry.key,
            "key_sha256_16": key_fingerprint(entry.key),
            "last_modified": entry.last_modified.isoformat(),
            "size_bytes": entry.size_bytes,
        }
        if error is not None:
            record["error"] = error
        self._write(record)

    def finish(self, summary: GcSummary) -> None:
        self._write({"type": "summary", **summary.as_dict()})
        assert self._handle is not None
        self._handle.flush()
        os.fsync(self._handle.fileno())
        self._handle.close()
        self._handle = None
        os.replace(self._temporary, self.destination)
        self._finished = True

    def abort(self) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None
        self._temporary.unlink(missing_ok=True)

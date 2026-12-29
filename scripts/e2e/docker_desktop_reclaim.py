#!/usr/bin/env python3
"""Fail-closed Docker.raw reclamation evidence on an explicitly isolated Docker Desktop."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

RECLAIM_DIGEST = "sha256:8b26e45c51632fd78131f3bddca76122bebc1dd8376f16dd26f769c7f33121fd"
RECLAIM_IMAGE = f"docker/desktop-reclaim-space@{RECLAIM_DIGEST}"
RECLAIM_ENTRYPOINT = ("/usr/bin/nsenter1", "/sbin/fstrim", "/var/lib/docker")
STAGES = ("T0", "growth", "delete", "vacuum", "T2", "reclaim", "T3", "post-reclaim-canary")
CONFIRM_CONTEXT = "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_CONTEXT"
CONFIRM_RAW = "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_RAW_IDENTITY"
CONFIRM_PROTECTED_RAW = "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_PROTECTED_RAW_IDENTITY"
CONFIRM_SOCKET = "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_SOCKET_IDENTITY"
CONFIRM_DEDICATED_HOST = "AGENT_LEGION_DOCKER_RECLAIM_CONFIRM_DEDICATED_HOST"
DEDICATED_HOST_CONFIRMATION = "isolated-mac"


class ReclaimError(ValueError):
    pass


@dataclass(frozen=True)
class FileIdentity:
    device: int
    inode: int

    def __post_init__(self) -> None:
        if type(self.device) is not int or type(self.inode) is not int:
            raise ReclaimError("file identity is incomplete")
        if self.device < 0 or self.inode <= 0:
            raise ReclaimError("file identity is invalid")

    def __str__(self) -> str:
        return f"{self.device}:{self.inode}"


@dataclass(frozen=True)
class IsolationEvidence:
    context: str
    socket: FileIdentity
    protected_socket: FileIdentity | None
    raw: FileIdentity
    protected_raw: FileIdentity | None
    reclaim_digest: str
    reclaim_platforms: tuple[tuple[str, str], ...]
    dedicated_host: bool = False


@dataclass(frozen=True)
class SpaceSample:
    raw: FileIdentity
    raw_allocated_bytes: int
    host_used_bytes: int
    host_available_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "raw_identity": str(self.raw),
            "raw_allocated_bytes": self.raw_allocated_bytes,
            "host_used_bytes": self.host_used_bytes,
            "host_available_bytes": self.host_available_bytes,
        }


@dataclass(frozen=True)
class GarbageEvidence:
    keys: tuple[str, ...]
    bytes_written: int


@dataclass(frozen=True)
class CanaryEvidence:
    phase: str
    operations: tuple[str, ...]


@dataclass(frozen=True)
class Thresholds:
    garbage_bytes: int
    min_raw_growth_bytes: int
    min_raw_reclaimed_bytes: int
    min_host_used_decrease_bytes: int
    min_host_available_increase_bytes: int
    setup_allowance_bytes: int
    inflight_growth_bytes: int
    safety_reserve_bytes: int

    def __post_init__(self) -> None:
        for value in vars(self).values():
            if type(value) is not int or value <= 0:
                raise ReclaimError("all reclaim budgets and evidence thresholds must be positive")
        if self.min_raw_growth_bytes > self.garbage_bytes:
            raise ReclaimError("raw growth threshold exceeds the garbage payload")


@dataclass(frozen=True)
class ApplyConfirmations:
    context: str | None
    raw: str | None
    protected_raw: str | None
    socket: str | None
    dedicated_host: str | None = None


class ReclaimOperations(Protocol):
    def preflight(self) -> IsolationEvidence: ...

    def revalidate(self, expected: IsolationEvidence) -> IsolationEvidence: ...

    def sample_space(self) -> SpaceSample: ...

    def setup(self) -> None: ...

    def write_garbage(self, byte_count: int) -> GarbageEvidence: ...

    def delete_garbage(self, garbage: GarbageEvidence) -> tuple[str, ...]: ...

    def vacuum(self) -> dict[str, Any]: ...

    def prepare_reclaim(self) -> None: ...

    def reclaim(self) -> None: ...

    def post_reclaim_canary(self) -> CanaryEvidence: ...

    def close(self) -> None: ...


class DockerReclaimEvidence:
    def __init__(
        self,
        operations: ReclaimOperations,
        thresholds: Thresholds,
        confirmations: ApplyConfirmations | None = None,
    ) -> None:
        self._operations = operations
        self._thresholds = thresholds
        self._confirmations = confirmations
        self._stages: list[str] = []
        self._samples: dict[str, SpaceSample] = {}

    @property
    def stages(self) -> tuple[str, ...]:
        return tuple(self._stages)

    def preflight(self) -> dict[str, Any]:
        isolation, sample = self._read_preflight()
        return {
            "ok": True,
            "mode": "preflight",
            "host_apfs_reclaimed": "not_evaluated",
            "writes": False,
            "reclaim_image": RECLAIM_IMAGE,
            "reclaim_platforms": [list(item) for item in isolation.reclaim_platforms],
            "host_available_bytes": sample.host_available_bytes,
            "required_initial_available_bytes": self._initial_required_bytes(),
            "confirmation_environment": self._confirmation_values(isolation),
        }

    def apply(self) -> dict[str, Any]:
        isolation, initial = self._read_preflight()
        self._check_confirmations(isolation)
        self._revalidate(isolation)
        self._operations.setup()
        t0 = self._sample(isolation.raw)
        self._require_capacity(t0, self._after_setup_required_bytes())
        self._mark("T0")
        self._samples["T0"] = t0

        self._revalidate(isolation)
        garbage = self._operations.write_garbage(self._thresholds.garbage_bytes)
        _validate_garbage(garbage, self._thresholds.garbage_bytes)
        t1 = self._sample(isolation.raw)
        self._samples["T1"] = t1
        if t1.raw_allocated_bytes - t0.raw_allocated_bytes < self._thresholds.min_raw_growth_bytes:
            raise ReclaimError(
                "Docker.raw physical allocation did not grow by the required threshold"
            )
        self._mark("growth")

        deleted = self._operations.delete_garbage(garbage)
        if tuple(deleted) != garbage.keys:
            raise ReclaimError("deleted object evidence does not match the garbage set")
        self._mark("delete")

        self._revalidate(isolation)
        vacuum = self._operations.vacuum()
        _validate_vacuum(vacuum)
        self._mark("vacuum")
        self._revalidate(isolation)
        before_prepare = self._sample(isolation.raw)
        self._require_capacity(
            before_prepare,
            self._thresholds.setup_allowance_bytes + self._thresholds.safety_reserve_bytes,
        )
        self._operations.prepare_reclaim()
        self._revalidate(isolation)
        t2 = self._sample(isolation.raw)
        self._samples["T2"] = t2
        self._mark("T2")

        self._require_capacity(t2, self._thresholds.safety_reserve_bytes)
        errors: list[str] = []
        self._mark("reclaim")
        try:
            self._operations.reclaim()
        except ReclaimError:
            errors.append("pinned reclaim command failed")

        self._mark("T3")
        try:
            t3 = self._sample(isolation.raw)
            self._samples["T3"] = t3
            self._validate_reclaimed_space(t2, t3, errors)
        except ReclaimError:
            errors.append("T3 physical host evidence is unavailable or invalid")

        try:
            canary = self._operations.post_reclaim_canary()
            if canary.phase != "post-reclaim" or canary.operations != ("put", "get", "delete"):
                raise ReclaimError("incomplete post-reclaim canary")
            self._mark("post-reclaim-canary")
        except ReclaimError:
            errors.append("independent post-reclaim S3 PUT/GET/DELETE canary failed")

        return {
            "ok": not errors,
            "mode": "apply",
            "host_apfs_reclaimed": "failed" if errors else "verified",
            "reclaim_image": RECLAIM_IMAGE,
            "stages_attempted": list(self._stages),
            "samples": {name: sample.to_dict() for name, sample in self._samples.items()},
            "deltas": self._deltas(),
            "thresholds": vars(self._thresholds),
            "vacuum": vacuum,
            "initial_host_available_bytes": initial.host_available_bytes,
            "errors": errors,
        }

    def _read_preflight(self) -> tuple[IsolationEvidence, SpaceSample]:
        isolation = _validate_isolation(self._operations.preflight())
        sample = self._sample(isolation.raw)
        self._require_capacity(sample, self._initial_required_bytes())
        return isolation, sample

    def _revalidate(self, expected: IsolationEvidence) -> None:
        if _validate_isolation(self._operations.revalidate(expected)) != expected:
            raise ReclaimError("isolated context, socket, raw or reclaim identity changed")

    def _sample(self, raw: FileIdentity) -> SpaceSample:
        sample = self._operations.sample_space()
        if not isinstance(sample, SpaceSample) or sample.raw != raw:
            raise ReclaimError("Docker.raw identity changed or is unavailable")
        for value in (
            sample.raw_allocated_bytes,
            sample.host_used_bytes,
            sample.host_available_bytes,
        ):
            if type(value) is not int or value < 0:
                raise ReclaimError("physical space sample is incomplete")
        return sample

    def _require_capacity(self, sample: SpaceSample, required: int) -> None:
        if sample.host_available_bytes < required:
            raise ReclaimError("insufficient host space for the isolated reclaim plan")

    def _initial_required_bytes(self) -> int:
        return self._after_setup_required_bytes() + self._thresholds.setup_allowance_bytes

    def _after_setup_required_bytes(self) -> int:
        return (
            self._thresholds.garbage_bytes
            + self._thresholds.inflight_growth_bytes
            + self._thresholds.safety_reserve_bytes
        )

    def _check_confirmations(self, isolation: IsolationEvidence) -> None:
        expected = self._confirmation_values(isolation)
        actual = {
            CONFIRM_CONTEXT: self._confirmations.context if self._confirmations else None,
            CONFIRM_RAW: self._confirmations.raw if self._confirmations else None,
            CONFIRM_PROTECTED_RAW: (
                self._confirmations.protected_raw if self._confirmations else None
            ),
            CONFIRM_SOCKET: self._confirmations.socket if self._confirmations else None,
            CONFIRM_DEDICATED_HOST: (
                self._confirmations.dedicated_host if self._confirmations else None
            ),
        }
        if actual != expected:
            raise ReclaimError("apply requires exact isolated context/raw/socket confirmations")

    def _confirmation_values(self, isolation: IsolationEvidence) -> dict[str, str | None]:
        return {
            CONFIRM_CONTEXT: isolation.context,
            CONFIRM_RAW: str(isolation.raw),
            CONFIRM_PROTECTED_RAW: (
                str(isolation.protected_raw) if isolation.protected_raw is not None else None
            ),
            CONFIRM_SOCKET: str(isolation.socket),
            CONFIRM_DEDICATED_HOST: (
                DEDICATED_HOST_CONFIRMATION if isolation.dedicated_host else None
            ),
        }

    def _mark(self, stage: str) -> None:
        expected = STAGES[len(self._stages)] if len(self._stages) < len(STAGES) else None
        if stage != expected:
            raise ReclaimError("reclaim evidence order violation")
        self._stages.append(stage)

    def _validate_reclaimed_space(
        self, t2: SpaceSample, t3: SpaceSample, errors: list[str]
    ) -> None:
        if (
            t2.raw_allocated_bytes - t3.raw_allocated_bytes
            < self._thresholds.min_raw_reclaimed_bytes
        ):
            errors.append("Docker.raw st_blocks allocation did not decrease enough")
        if t2.host_used_bytes - t3.host_used_bytes < self._thresholds.min_host_used_decrease_bytes:
            errors.append("host df used did not decrease enough")
        if t3.host_available_bytes - t2.host_available_bytes < (
            self._thresholds.min_host_available_increase_bytes
        ):
            errors.append("host df available did not increase enough")

    def _deltas(self) -> dict[str, int]:
        if "T2" not in self._samples or "T3" not in self._samples:
            return {}
        t2, t3 = self._samples["T2"], self._samples["T3"]
        return {
            "raw_allocated_decrease_bytes": t2.raw_allocated_bytes - t3.raw_allocated_bytes,
            "host_used_decrease_bytes": t2.host_used_bytes - t3.host_used_bytes,
            "host_available_increase_bytes": t3.host_available_bytes - t2.host_available_bytes,
        }


def _validate_isolation(evidence: IsolationEvidence) -> IsolationEvidence:
    if not isinstance(evidence, IsolationEvidence) or not evidence.context:
        raise ReclaimError("isolated Docker context evidence is unavailable")
    if evidence.dedicated_host:
        if evidence.protected_raw is not None or evidence.protected_socket is not None:
            raise ReclaimError("dedicated-host and protected identity modes are ambiguous")
    elif (
        evidence.protected_raw is None
        or evidence.protected_socket is None
        or evidence.raw == evidence.protected_raw
        or evidence.socket == evidence.protected_socket
    ):
        raise ReclaimError("candidate and protected Docker identities are not isolated")
    if evidence.reclaim_digest != RECLAIM_DIGEST or set(evidence.reclaim_platforms) != {
        ("linux", "amd64")
    }:
        raise ReclaimError("pinned reclaim digest or linux/amd64 platform proof failed")
    return evidence


def _validate_garbage(garbage: GarbageEvidence, expected_bytes: int) -> None:
    if (
        not isinstance(garbage, GarbageEvidence)
        or garbage.bytes_written != expected_bytes
        or not garbage.keys
        or len(set(garbage.keys)) != len(garbage.keys)
        or any(not key.startswith("garbage/") for key in garbage.keys)
    ):
        raise ReclaimError("garbage payload evidence is incomplete")


def _validate_vacuum(report: dict[str, Any]) -> None:
    try:
        before = report["immediately_before"]["target"]["compact_revision"]
        after = report["after"]["target"]["compact_revision"]
    except (KeyError, TypeError):
        raise ReclaimError("P4 vacuum revision evidence is missing") from None
    if (
        report.get("ok") is not True
        or report.get("mode") != "apply"
        or type(before) is not int
        or type(after) is not int
        or after != before + 1
        or report.get("host_apfs_reclaimed") != "not_evaluated"
    ):
        raise ReclaimError("P4 single-volume vacuum did not prove exactly one revision increment")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--context", required=True)
    parser.add_argument("--docker-disk-image", type=Path, required=True)
    parser.add_argument("--protected-socket", type=Path)
    parser.add_argument("--protected-docker-disk-image", type=Path)
    parser.add_argument("--dedicated-host", action="store_true")
    parser.add_argument("--work-root", type=Path, default=Path("data/e2e"))
    parser.add_argument("--garbage-bytes", type=int, default=256 * 1024 * 1024)
    parser.add_argument("--min-raw-growth-bytes", type=int, default=64 * 1024 * 1024)
    parser.add_argument("--min-raw-reclaimed-bytes", type=int, default=1024 * 1024)
    parser.add_argument("--min-host-used-decrease-bytes", type=int, default=1)
    parser.add_argument("--min-host-available-increase-bytes", type=int, default=1)
    parser.add_argument("--setup-allowance-bytes", type=int, default=2 * 1024**3)
    parser.add_argument("--inflight-growth-bytes", type=int, default=64 * 1024 * 1024)
    parser.add_argument("--safety-reserve-bytes", type=int, default=1024**3)
    parser.add_argument("--command-timeout-seconds", type=float, default=3600.0)
    parser.add_argument("--apply", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if not math.isfinite(args.command_timeout_seconds) or args.command_timeout_seconds <= 0:
        return _error("preflight", "command timeout must be finite and positive")
    try:
        from scripts.e2e.docker_reclaim_operations import DockerReclaimOperations

        thresholds = Thresholds(
            garbage_bytes=args.garbage_bytes,
            min_raw_growth_bytes=args.min_raw_growth_bytes,
            min_raw_reclaimed_bytes=args.min_raw_reclaimed_bytes,
            min_host_used_decrease_bytes=args.min_host_used_decrease_bytes,
            min_host_available_increase_bytes=args.min_host_available_increase_bytes,
            setup_allowance_bytes=args.setup_allowance_bytes,
            inflight_growth_bytes=args.inflight_growth_bytes,
            safety_reserve_bytes=args.safety_reserve_bytes,
        )
        confirmations = ApplyConfirmations(
            context=os.environ.get(CONFIRM_CONTEXT),
            raw=os.environ.get(CONFIRM_RAW),
            protected_raw=os.environ.get(CONFIRM_PROTECTED_RAW),
            socket=os.environ.get(CONFIRM_SOCKET),
            dedicated_host=os.environ.get(CONFIRM_DEDICATED_HOST),
        )
        operations = DockerReclaimOperations(
            context=args.context,
            disk_image=args.docker_disk_image,
            protected_socket=args.protected_socket,
            protected_disk_image=args.protected_docker_disk_image,
            dedicated_host=args.dedicated_host,
            work_root=args.work_root,
            inflight_growth_bytes=args.inflight_growth_bytes,
            safety_reserve_bytes=args.safety_reserve_bytes,
            timeout_seconds=args.command_timeout_seconds,
        )
        runner = DockerReclaimEvidence(operations, thresholds, confirmations)
        try:
            report = runner.apply() if args.apply else runner.preflight()
        finally:
            operations.close()
        print(json.dumps(report, sort_keys=True))
        return 0 if report["ok"] else 1
    except ReclaimError as exc:
        return _error("apply" if args.apply else "preflight", str(exc))
    except (OSError, ValueError):
        return _error("apply" if args.apply else "preflight", "reclaim evidence input failed")


def _error(mode: str, message: str) -> int:
    print(json.dumps({"ok": False, "mode": mode, "error": message}, sort_keys=True))
    return 2 if "confirmations" in message else 1


if __name__ == "__main__":
    raise SystemExit(main())

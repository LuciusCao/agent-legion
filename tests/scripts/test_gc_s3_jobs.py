"""Subprocess contracts for the bounded, dry-run-first S3 GC CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_db

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "gc-s3-jobs.py"
CONFIRM_ENV = "AGENT_LEGION_S3_GC_CONFIRM"
BUCKET = "agent-legion-dev"

_DOTENV_PROBE = """
import os


def load_dotenv(dotenv_path=None, override=False):
    with open(os.environ["STUB_LOG"], "a") as fh:
        fh.write(f"load_dotenv {dotenv_path}\\n")
    if os.environ.get("STUB_DOTENV_CONFIRM") == "1":
        os.environ["AGENT_LEGION_S3_GC_CONFIRM"] = "agent-legion-dev"
    return True
"""

_BOTO3_PROBE = """
import json
import os
from datetime import UTC, datetime


def _stub_objects():
    raw = os.environ.get("STUB_OBJECTS_JSON")
    if not raw:
        return []
    return [
        {"Key": key, "LastModified": datetime.fromtimestamp(epoch, UTC), "Size": size}
        for key, epoch, size in json.loads(raw)
    ]


class _Paginator:
    def paginate(self, Bucket, Prefix=None, PaginationConfig=None):
        size = (PaginationConfig or {}).get("PageSize")
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(f"list_objects {Bucket} prefix={Prefix} page_size={size}\\n")
        objects = [o for o in _stub_objects() if o["Key"].startswith(Prefix or "")]
        for offset in range(0, len(objects), size):
            yield {"Contents": objects[offset:offset + size]}


class _Client:
    def get_paginator(self, op):
        return _Paginator()

    def delete_objects(self, Bucket, Delete):
        errors = json.loads(os.environ.get("STUB_DELETE_ERRORS_JSON", "{}"))
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(f"delete_objects {Bucket} n={len(Delete['Objects'])}\\n")
            for obj in Delete["Objects"]:
                if obj["Key"] not in errors:
                    fh.write(f"deleted_key {obj['Key']}\\n")
        return {
            "Errors": [
                {"Key": obj["Key"], **errors[obj["Key"]]}
                for obj in Delete["Objects"]
                if obj["Key"] in errors
            ]
        }


def client(*args, **kwargs):
    return _Client()
"""

_STORAGE_PROBE_CONFIGURED = """
from types import SimpleNamespace


def load_s3_settings():
    return SimpleNamespace(
        bucket="agent-legion-dev",
        endpoint_url="http://127.0.0.1:9000",
        region="us-east-1",
        access_key="",
        secret_key="",
        public_endpoint_url="",
    )
"""

_STORAGE_PROBE_UNCONFIGURED = """
def load_s3_settings():
    return None
"""

_SETTINGS_PROBE = """
from types import SimpleNamespace


def load_settings(*args, **kwargs):
    return SimpleNamespace(
        database_url="postgresql://stub/stub",
        data_dir=__import__("pathlib").Path("."),
        jobs_dir=__import__("pathlib").Path("jobs"),
    )
"""

_JOBS_QUERIES_PROBE = """
import json
import os
from contextlib import contextmanager


class JobQueries:
    def __init__(self, path, jobs_dir=None):
        self.path = path
        self.jobs_dir = jobs_dir

    def all_object_storage_keys(self):
        raise AssertionError("full root materialization is forbidden")

    def scan_object_storage_keys(self, storage_keys):
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(f"scan n={len(storage_keys)}\\n")
        known = set(json.loads(os.environ.get("STUB_KNOWN_KEYS_JSON", "[]")))
        return {key for key in storage_keys if key in known}

    def existing_object_storage_keys(self, storage_keys):
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(f"revalidate n={len(storage_keys)}\\n")
        raw = os.environ.get("STUB_REVALIDATE_KNOWN_JSON")
        if raw is None:
            return set(storage_keys)
        known = set(json.loads(raw))
        return {key for key in storage_keys if key in known}

    def existing_object_storage_keys_tx(self, conn, storage_keys):
        assert conn is self
        return self.existing_object_storage_keys(storage_keys)

    @contextmanager
    def authority_delete_guard(self, storage_keys):
        raw = os.environ.get("STUB_GUARD_LOCKED_JSON")
        locked = set(storage_keys) if raw is None else set(json.loads(raw))
        with open(os.environ["STUB_LOG"], "a") as fh:
            fh.write(f"authority_guard n={len(storage_keys)} locked={len(locked)}\\n")
        yield self, locked.intersection(storage_keys)
"""


def _make_pystub(tmp_path: Path, storage_probe: str = _STORAGE_PROBE_CONFIGURED) -> Path:
    pystub = tmp_path / "pystub"
    (pystub / "botocore").mkdir(parents=True)
    (pystub / "server/app/storage").mkdir(parents=True)
    (pystub / "server/app/services").mkdir(parents=True)
    (pystub / "server/app/jobs/queries").mkdir(parents=True)
    (pystub / "server/app/settings.py").write_text(_SETTINGS_PROBE)
    (pystub / "server/app/jobs/__init__.py").write_text("")
    (pystub / "server/app/jobs/queries/__init__.py").write_text(_JOBS_QUERIES_PROBE)
    (pystub / "dotenv.py").write_text(_DOTENV_PROBE)
    (pystub / "boto3.py").write_text(_BOTO3_PROBE)
    (pystub / "botocore/__init__.py").write_text("")
    (pystub / "botocore/exceptions.py").write_text("")
    (pystub / "server/__init__.py").write_text("")
    (pystub / "server/app/__init__.py").write_text("")
    (pystub / "server/app/storage/__init__.py").write_text(storage_probe)
    (pystub / "server/app/services/__init__.py").write_text("")
    for name in (
        "s3_job_authority_gc.py",
        "s3_jobs_gc.py",
        "s3_material_gc.py",
        "s3_gc_report.py",
        "s3_gc_runner.py",
    ):
        source = ROOT / "server/app/services" / name
        (pystub / "server/app/services" / name).write_text(source.read_text())
    return pystub


def _run(
    tmp_path: Path,
    pystub: Path,
    *args: str,
    env_extra: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], str]:
    stub_log = tmp_path / "stub.log"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("HOME", ""),
        "PYTHONPATH": str(pystub),
        "STUB_LOG": str(stub_log),
    }
    env.update(env_extra or {})
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=60,
    )
    log = stub_log.read_text() if stub_log.exists() else ""
    return result, log


def _deleted(log: str) -> list[str]:
    return sorted(
        line.split(" ", 1)[1] for line in log.splitlines() if line.startswith("deleted_key ")
    )


def _aged(objects: list[list], hours: float) -> str:
    stamp = time.time() - hours * 3600
    return json.dumps([[key, stamp, size] for key, _, size in objects])


def _version(letter: str, name: str = "a.json") -> str:
    return f"jobs/ws/job/.v/{letter * 32}/{name}"


def _apply_env(objects: list[list], **extra: str) -> dict[str, str]:
    return {
        "STUB_OBJECTS_JSON": _aged(objects, 48),
        "STUB_REVALIDATE_KNOWN_JSON": "[]",
        CONFIRM_ENV: BUCKET,
        **extra,
    }


def test_unconfigured_store_is_a_clean_skip(tmp_path: Path) -> None:
    pystub = _make_pystub(tmp_path, _STORAGE_PROBE_UNCONFIGURED)
    result, log = _run(tmp_path, pystub)
    assert result.returncode == 0, result.stderr
    assert "未配置" in result.stdout
    assert "list_objects" not in log


def test_dry_run_reports_estimates_without_delete_or_revalidate(tmp_path: Path) -> None:
    objects = [[_version("a"), 0, 50], ["jobs-staging/ws/job/exec/b.json", 0, 30]]
    pystub = _make_pystub(tmp_path)
    result, log = _run(tmp_path, pystub, env_extra={"STUB_OBJECTS_JSON": _aged(objects, 48)})

    assert result.returncode == 0, result.stderr
    assert f"load_dotenv {ROOT}/.env" in log
    assert "dry-run" in result.stdout
    assert "authority/candidate: 1 objects, estimated 50 bytes" in result.stdout
    assert "staging/candidate: 1 objects, estimated 30 bytes" in result.stdout
    assert "not host reclaimed space" in result.stdout
    assert "delete_objects" not in log
    assert "revalidate" not in log


@pytest.mark.parametrize("confirmation", [None, "wrong-bucket"])
def test_apply_requires_exact_bucket_environment_confirmation_before_any_scan(
    tmp_path: Path, confirmation: str | None
) -> None:
    pystub = _make_pystub(tmp_path)
    env = {"STUB_OBJECTS_JSON": _aged([[_version("a"), 0, 50]], 48)}
    if confirmation is not None:
        env[CONFIRM_ENV] = confirmation
    result, log = _run(tmp_path, pystub, "--apply", env_extra=env)

    assert result.returncode == 2
    assert CONFIRM_ENV in result.stderr
    assert "list_objects" not in log
    assert "delete_objects" not in log
    assert "scan n=" not in log


def test_dotenv_cannot_supply_persistent_apply_confirmation(tmp_path: Path) -> None:
    pystub = _make_pystub(tmp_path)
    result, log = _run(
        tmp_path,
        pystub,
        "--apply",
        env_extra={
            "STUB_OBJECTS_JSON": _aged([[_version("a"), 0, 50]], 48),
            "STUB_DOTENV_CONFIRM": "1",
        },
    )
    assert result.returncode == 2
    assert "list_objects" not in log
    assert "delete_objects" not in log


def test_apply_deletes_only_still_unreferenced_objects(tmp_path: Path) -> None:
    objects = [[_version("a"), 0, 50], ["jobs-staging/ws/job/exec/b.json", 0, 30]]
    pystub = _make_pystub(tmp_path)
    result, log = _run(tmp_path, pystub, "--apply", env_extra=_apply_env(objects))

    assert result.returncode == 0, result.stderr
    assert "authority/deleted: 1 objects, 50 bytes" in result.stdout
    assert "staging/deleted: 1 objects, 30 bytes" in result.stdout
    assert "revalidate n=" in log
    assert _deleted(log) == sorted([_version("a"), "jobs-staging/ws/job/exec/b.json"])


def test_authority_guard_lock_unavailable_defers_without_deleting(tmp_path: Path) -> None:
    pystub = _make_pystub(tmp_path)
    result, log = _run(
        tmp_path,
        pystub,
        "--apply",
        env_extra=_apply_env([[_version("a"), 0, 50]], STUB_GUARD_LOCKED_JSON="[]"),
    )
    assert result.returncode == 0, result.stderr
    assert "authority/guard_deferred: 1 objects" in result.stdout
    assert "authority_guard n=1 locked=0" in log
    assert _deleted(log) == []


def test_grace_args_and_page_size_reach_streaming_scan(tmp_path: Path) -> None:
    objects = [[_version("a"), 0, 50], ["jobs-staging/ws/job/exec/b.json", 0, 30]]
    pystub = _make_pystub(tmp_path)
    result, log = _run(
        tmp_path,
        pystub,
        "--grace-hours",
        "48",
        "--staging-grace-hours",
        "6",
        "--page-size",
        "7",
        env_extra={"STUB_OBJECTS_JSON": _aged(objects, 30)},
    )
    assert result.returncode == 0, result.stderr
    assert "authority/candidate: 0" not in result.stdout
    assert "staging/candidate: 1 objects" in result.stdout
    assert "page_size=7" in log


def test_page_size_over_one_thousand_is_rejected_before_listing(tmp_path: Path) -> None:
    pystub = _make_pystub(tmp_path)
    result, log = _run(tmp_path, pystub, "--page-size", "1001")
    assert result.returncode == 2
    assert "list_objects" not in log


def test_apply_is_an_independent_scan_not_old_report_authorization(tmp_path: Path) -> None:
    first = _version("a")
    second = _version("b")
    objects = [[first, 0, 50], [second, 0, 30]]
    pystub = _make_pystub(tmp_path)
    report = tmp_path / "dry.jsonl"
    dry, _ = _run(
        tmp_path,
        pystub,
        "--jsonl",
        str(report),
        env_extra={"STUB_OBJECTS_JSON": _aged(objects, 48)},
    )
    assert dry.returncode == 0, dry.stderr
    assert report.exists()

    applied, log = _run(
        tmp_path,
        pystub,
        "--apply",
        env_extra=_apply_env(
            objects,
            STUB_KNOWN_KEYS_JSON=json.dumps([first]),
            STUB_REVALIDATE_KNOWN_JSON=json.dumps([first]),
        ),
    )
    assert applied.returncode == 0, applied.stderr
    assert _deleted(log) == [second]


def test_optional_jsonl_is_complete_and_atomic(tmp_path: Path) -> None:
    pystub = _make_pystub(tmp_path)
    report = tmp_path / "report.jsonl"
    result, log = _run(
        tmp_path,
        pystub,
        "--jsonl",
        str(report),
        env_extra={"STUB_OBJECTS_JSON": _aged([[_version("a"), 0, 50]], 48)},
    )
    assert result.returncode == 0, result.stderr
    records = [json.loads(line) for line in report.read_text().splitlines()]
    assert any(record.get("reason") == "candidate" for record in records)
    assert records[-1]["type"] == "summary"
    assert records[-1]["mode"] == "dry-run"
    assert list(tmp_path.glob("*.tmp")) == []
    assert "delete_objects" not in log


def test_per_key_delete_errors_are_reported_and_exit_nonzero(tmp_path: Path) -> None:
    failed = _version("a")
    deleted = _version("b")
    secret = "https://s3.invalid/?X-Amz-Signature=do-not-log"
    objects = [[failed, 0, 50], [deleted, 0, 30]]
    pystub = _make_pystub(tmp_path)
    result, log = _run(
        tmp_path,
        pystub,
        "--apply",
        env_extra=_apply_env(
            objects,
            STUB_DELETE_ERRORS_JSON=json.dumps({failed: {"Code": "SlowDown", "Message": secret}}),
        ),
    )
    assert result.returncode == 1
    assert _deleted(log) == [deleted]
    assert "authority/delete_error: 1 objects" in result.stdout
    assert failed not in result.stderr
    assert secret not in result.stderr


_MID = "m_" + "a" * 32


def test_material_release_and_collided_lanes_keep_their_delete_gates(tmp_path: Path) -> None:
    old = time.time() - 48 * 3600
    young = time.time() - 0.5 * 3600
    objects = [
        [f"ws1/hash-old/v2g0/{_MID}/superseded.txt", old, 10],
        [f"ws1/hash-race/v2g0/{_MID}/regained.txt", old, 10],
        [f"ws1/hash-new/v2g0/{_MID}/inflight.txt", young, 10],
        ["ws1/hash-old/g0/legacy.txt", old, 10],
        ["jobs/ws1/j1/a.json", old, 10],
        ["jobs-staging/ws1/j1/e1/b.json", old, 10],
        [f"jobs/{'e' * 64}/v2g0/{_MID}/new.txt", old, 10],
        ["release-packages/ws1/1/orphan/raw", old, 10],
        ["shared-resources/r/v/g0/file", old, 10],
    ]
    regained = "ws1/hash-race/v2g0/m_" + "a" * 32 + "/regained.txt"
    pystub = _make_pystub(tmp_path)
    result, log = _run(
        tmp_path,
        pystub,
        "--grace-hours",
        "0",
        "--staging-grace-hours",
        "0",
        "--apply",
        env_extra={
            "STUB_OBJECTS_JSON": json.dumps(objects),
            "STUB_REVALIDATE_KNOWN_JSON": json.dumps([regained]),
            CONFIRM_ENV: BUCKET,
        },
    )

    assert result.returncode == 0, result.stderr
    assert _deleted(log) == sorted(
        [
            f"ws1/hash-old/v2g0/{_MID}/superseded.txt",
            f"jobs/{'e' * 64}/v2g0/{_MID}/new.txt",
            "jobs-staging/ws1/j1/e1/b.json",
            "release-packages/ws1/1/orphan/raw",
        ]
    )
    assert "material/legacy_key: 1 objects" in result.stdout
    assert "material/material_age_floor: 1 objects" in result.stdout
    assert "authority/legacy_key: 1 objects" in result.stdout
    assert "shared_resource/protected_prefix: 1 objects" in result.stdout
    assert "material/referenced: 1 objects" in result.stdout

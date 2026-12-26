from __future__ import annotations

import gc
import json
import weakref
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from server.app.services import s3_gc_runner, s3_jobs_gc, s3_material_gc
from server.app.services.s3_gc_report import AtomicJsonlReport
from server.app.services.s3_gc_runner import run_gc
from server.app.services.s3_jobs_gc import ObjectEntry

pytestmark = pytest.mark.no_db

NOW = datetime(2026, 12, 26, tzinfo=UTC)
MID = "m_" + "e" * 32


def _entry(key: str, *, hours_old: float = 48.0, size: int = 10) -> ObjectEntry:
    return ObjectEntry(key, NOW - timedelta(hours=hours_old), size)


def _version(index: int | str, name: str = "out.json") -> str:
    attempt = f"{index:032x}" if isinstance(index, int) else index * 32
    return f"jobs/ws/job/.v/{attempt}/{name}"


def _lister(entries):
    def list_prefix(prefix: str):
        yield from (entry for entry in entries if entry.key.startswith(prefix))

    return list_prefix


@contextmanager
def _authority_guard(keys: list[str]):
    yield None, set(keys)


def _tx(revalidate):
    return lambda _conn, keys: revalidate(keys)


class _Storage:
    def __init__(self, errors: dict[str, dict[str, str]] | None = None) -> None:
        self.deleted: list[str] = []
        self.batches: list[list[str]] = []
        self.errors = errors or {}

    def delete_objects(self, Bucket, Delete):  # noqa: ANN001, N803 - boto3 shape
        keys = [item["Key"] for item in Delete["Objects"]]
        self.batches.append(keys)
        for key in keys:
            if key not in self.errors:
                self.deleted.append(key)
        return {"Errors": [{"Key": key, **self.errors[key]} for key in keys if key in self.errors]}


def _objects(summary, lane: str, reason: str, *, phase: str = "scan") -> int:
    return summary.stat(lane, reason, phase=phase).objects


def test_dry_run_streams_every_lane_and_never_deletes() -> None:
    live = _version("b")
    active_staging = "jobs-staging/ws/job/active/out.json"
    live_package = "release-packages/ws/1/live/raw"
    collided = f"jobs/{'a' * 64}/v2g0/{MID}/new.txt"
    collided_legacy = f"jobs-staging/{'b' * 64}/g0/dir/.rollback/file.bin"
    entries = [
        _entry(_version("a")),
        _entry(live),
        _entry("jobs/ws/job/legacy.json"),
        _entry("jobs/ws/job/.rollback/old.json"),
        _entry(_version("c"), hours_old=1),
        _entry("jobs-staging/ws/job/exec/out.json"),
        _entry(active_staging),
        _entry("jobs-staging/malformed"),
        _entry(f"ws/hash/v2g0/{MID}/doc.txt"),
        _entry("ws/hash/g0/legacy.txt"),
        _entry(f"ws/hash/v2g0/{MID}/young.txt", hours_old=0.5),
        _entry("release-packages/ws/1/orphan/raw"),
        _entry(live_package),
        _entry("shared-resources/resource/version/g0/file"),
        _entry(collided),
        _entry(collided_legacy),
    ]
    known = {live, active_staging, live_package}
    storage = _Storage()

    summary = run_gc(
        _lister(entries),
        lambda keys: known.intersection(keys),
        grace_hours=24,
        staging_grace_hours=24,
        now=NOW,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: (_ for _ in ()).throw(AssertionError("dry-run revalidate")),
    )

    assert storage.batches == []
    assert _objects(summary, "authority", "candidate") == 1
    assert _objects(summary, "staging", "candidate") == 1
    assert _objects(summary, "material", "candidate") == 2
    assert _objects(summary, "release_package", "candidate") == 1
    assert _objects(summary, "authority", "legacy_key") == 1
    assert _objects(summary, "authority", "rollback_protected") == 1
    assert _objects(summary, "authority", "within_grace") == 1
    assert _objects(summary, "staging", "unsupported_key") == 1
    assert _objects(summary, "material", "legacy_key") == 2
    assert _objects(summary, "material", "within_grace") == 1
    assert _objects(summary, "shared_resource", "protected_prefix") == 1
    assert _objects(summary, "authority", "referenced") == 1
    assert _objects(summary, "staging", "referenced") == 1
    assert _objects(summary, "release_package", "referenced") == 1
    assert summary.error_count == 0


def test_material_age_floor_cannot_be_compressed_by_zero_grace() -> None:
    key = f"ws/hash/v2g0/{MID}/young.txt"
    summary = run_gc(
        _lister([_entry(key, hours_old=0.5)]),
        lambda keys: set(),
        grace_hours=0,
        now=NOW,
    )
    assert _objects(summary, "material", "material_age_floor") == 1
    assert _objects(summary, "material", "candidate") == 0


def test_page_and_delete_batch_bounds_and_validation() -> None:
    entries = [_entry(_version(i)) for i in range(8)]
    scan_batches: list[int] = []
    fresh_batches: list[int] = []
    storage = _Storage()

    summary = run_gc(
        _lister(entries),
        lambda keys: scan_batches.append(len(keys)) or set(),
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: fresh_batches.append(len(keys)) or set(),
        revalidate_tx=_tx(lambda keys: fresh_batches.append(len(keys)) or set()),
        now=NOW,
        page_size=3,
        delete_batch_size=2,
    )

    assert scan_batches == [3, 3, 2]
    assert fresh_batches == [2, 1, 2, 1, 2]
    assert all(len(batch) <= 2 for batch in storage.batches)
    assert summary.error_count == 0
    assert len(storage.deleted) == 8
    with pytest.raises(ValueError, match="page_size"):
        run_gc(_lister([]), lambda keys: set(), page_size=1001)
    with pytest.raises(ValueError, match="delete_batch_size"):
        run_gc(_lister([]), lambda keys: set(), delete_batch_size=1001)


def test_default_page_and_delete_batches_never_exceed_one_thousand() -> None:
    entries = [_entry(_version(i)) for i in range(1001)]
    scan_batches: list[int] = []
    fresh_batches: list[int] = []
    storage = _Storage()

    run_gc(
        _lister(entries),
        lambda keys: scan_batches.append(len(keys)) or set(),
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: fresh_batches.append(len(keys)) or set(),
        revalidate_tx=_tx(lambda keys: fresh_batches.append(len(keys)) or set()),
        now=NOW,
    )

    assert scan_batches == [1000, 1]
    assert fresh_batches == [1000, 1]
    assert [len(batch) for batch in storage.batches] == [1000, 1]


def test_candidate_entries_and_examples_are_memory_bounded() -> None:
    refs: list[weakref.ReferenceType[ObjectEntry]] = []

    def entries():
        for index in range(5000):
            entry = _entry(_version(index))
            refs.append(weakref.ref(entry))
            yield entry

    def lister(prefix: str):
        if prefix == "jobs/":
            yield from entries()

    summary = run_gc(lister, lambda keys: set(), now=NOW, sample_limit=4)

    gc.collect()
    assert all(ref() is None for ref in refs)
    assert _objects(summary, "authority", "candidate") == 5000
    assert len(summary.stat("authority", "candidate").samples) == 4
    assert all(len(sample) == 16 for sample in summary.stat("authority", "candidate").samples)


def test_apply_independently_rescans_instead_of_accepting_a_stale_report() -> None:
    first = _version("a")
    second = _version("b")
    current_entries = [[_entry(first)]]
    known: set[str] = set()
    storage = _Storage()

    dry = run_gc(_lister(current_entries[0]), lambda keys: known.intersection(keys), now=NOW)
    assert _objects(dry, "authority", "candidate") == 1

    current_entries[0] = [_entry(first), _entry(second)]
    known.add(first)
    applied = run_gc(
        _lister(current_entries[0]),
        lambda keys: known.intersection(keys),
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: known.intersection(keys),
        revalidate_tx=_tx(lambda keys: known.intersection(keys)),
        now=NOW,
    )

    assert storage.deleted == [second]
    assert _objects(applied, "authority", "referenced", phase="apply") == 0
    assert _objects(applied, "authority", "deleted", phase="apply") == 1


@pytest.mark.parametrize("lane", ["authority", "staging"])
def test_reference_added_after_scan_is_saved_by_fresh_revalidate(lane: str) -> None:
    kept = _version("a") if lane == "authority" else "jobs-staging/ws/job/exec/out.json"
    orphan = _version("b") if lane == "authority" else "jobs-staging/ws/job/other/out.json"
    known: set[str] = set()
    storage = _Storage()

    def fresh(keys: list[str]) -> set[str]:
        known.add(kept)
        return known.intersection(keys)

    summary = run_gc(
        _lister([_entry(kept), _entry(orphan)]),
        lambda keys: known.intersection(keys),
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=fresh,
        revalidate_tx=_tx(fresh),
        now=NOW,
    )

    assert storage.deleted == [orphan]
    assert _objects(summary, lane, "referenced", phase="apply") == 1
    assert _objects(summary, lane, "deleted", phase="apply") == 1


def test_revalidate_failure_withholds_the_whole_batch_with_redacted_logs(caplog) -> None:
    keys = [_version("a"), _version("b")]
    storage = _Storage()
    secret = "https://s3.invalid/bucket?X-Amz-Signature=do-not-log"

    def fail(_keys: list[str]) -> set[str]:
        raise RuntimeError(secret)

    with caplog.at_level("WARNING"):
        summary = run_gc(
            _lister([_entry(key) for key in keys]),
            lambda candidates: set(),
            apply=True,
            authority_guard=_authority_guard,
            client=storage,
            bucket="bucket",
            revalidate=fail,
            revalidate_tx=_tx(fail),
            now=NOW,
        )

    assert storage.batches == []
    assert _objects(summary, "authority", "revalidate_error", phase="apply") == 2
    assert summary.error_count == 2
    assert secret not in caplog.text
    assert all(key not in caplog.text for key in keys)
    assert "RuntimeError" in caplog.text


def test_authority_guard_is_required_and_partial_lock_defers_unlocked_keys() -> None:
    first = _version("a")
    second = _version("b")
    entries = [_entry(first), _entry(second)]
    storage = _Storage()

    missing = run_gc(
        _lister(entries),
        lambda keys: set(),
        apply=True,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: set(),
        revalidate_tx=_tx(lambda keys: set()),
        now=NOW,
    )
    assert storage.batches == []
    assert _objects(missing, "authority", "guard_error", phase="apply") == 2
    assert missing.error_count == 2

    @contextmanager
    def partial_guard(keys: list[str]):
        yield None, {first}

    storage = _Storage()
    partial = run_gc(
        _lister(entries),
        lambda keys: set(),
        apply=True,
        authority_guard=partial_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: set(),
        revalidate_tx=_tx(lambda keys: set()),
        now=NOW,
    )
    assert storage.deleted == [first]
    assert _objects(partial, "authority", "guard_deferred", phase="apply") == 1
    assert _objects(partial, "authority", "deleted", phase="apply") == 1
    assert partial.error_count == 0


def test_delete_time_rechecks_authority_grammar_and_cutoff(monkeypatch) -> None:
    key = _version("a")
    storage = _Storage()
    original = s3_gc_runner.job_authority_key_single_use
    calls = 0

    def grammar_mutation(candidate: str) -> bool:
        nonlocal calls
        calls += 1
        return original(candidate) if calls == 1 else False

    monkeypatch.setattr(s3_gc_runner, "job_authority_key_single_use", grammar_mutation)
    summary = run_gc(
        _lister([_entry(key)]),
        lambda keys: set(),
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: set(),
        revalidate_tx=_tx(lambda keys: set()),
        now=NOW,
    )

    assert storage.batches == []
    assert _objects(summary, "authority", "unsupported_key", phase="apply") == 1

    monkeypatch.setattr(s3_gc_runner, "job_authority_key_single_use", original)
    storage = _Storage()
    summary = run_gc(
        _lister([_entry(key)]),
        lambda keys: set(),
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: set(),
        revalidate_tx=_tx(lambda keys: set()),
        now=NOW,
        clock=lambda: NOW - timedelta(hours=47),
    )
    assert storage.batches == []
    assert _objects(summary, "authority", "cutoff_recheck", phase="apply") == 1


def test_delete_time_rechecks_material_grammar_and_age_floor(monkeypatch) -> None:
    key = f"ws/hash/v2g0/{MID}/doc.txt"
    storage = _Storage()
    original = s3_material_gc.material_key_single_use
    calls = 0

    def grammar_mutation(candidate: str) -> bool:
        nonlocal calls
        calls += 1
        return original(candidate) if calls == 1 else False

    monkeypatch.setattr(s3_material_gc, "material_key_single_use", grammar_mutation)
    summary = run_gc(
        _lister([_entry(key)]),
        lambda keys: set(),
        grace_hours=0,
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: set(),
        revalidate_tx=_tx(lambda keys: set()),
        now=NOW,
    )

    assert storage.batches == []
    assert _objects(summary, "material", "unsupported_key", phase="apply") == 1

    monkeypatch.setattr(s3_material_gc, "material_key_single_use", original)
    storage = _Storage()
    summary = run_gc(
        _lister([_entry(key)]),
        lambda keys: set(),
        grace_hours=0,
        apply=True,
        authority_guard=_authority_guard,
        client=storage,
        bucket="bucket",
        revalidate=lambda keys: set(),
        revalidate_tx=_tx(lambda keys: set()),
        now=NOW,
        clock=lambda: NOW - timedelta(hours=47.5),
    )
    assert storage.batches == []
    assert _objects(summary, "material", "cutoff_recheck", phase="apply") == 1


def test_per_key_delete_errors_leave_orphans_and_jsonl_is_atomic(tmp_path: Path, caplog) -> None:
    failed = _version("a")
    deleted = _version("b")
    secret = "https://s3.invalid/?X-Amz-Signature=do-not-log"
    storage = _Storage({failed: {"Code": "SlowDown", "Message": secret}})
    destination = tmp_path / "gc-report.jsonl"

    with caplog.at_level("WARNING"), AtomicJsonlReport(destination) as reporter:
        summary = run_gc(
            _lister([_entry(failed), _entry(deleted)]),
            lambda keys: set(),
            apply=True,
            authority_guard=_authority_guard,
            client=storage,
            bucket="bucket",
            revalidate=lambda keys: set(),
            revalidate_tx=_tx(lambda keys: set()),
            now=NOW,
            reporter=reporter,
        )
        reporter.finish(summary)

    assert storage.deleted == [deleted]
    assert _objects(summary, "authority", "delete_error", phase="apply") == 1
    assert _objects(summary, "authority", "deleted", phase="apply") == 1
    assert summary.error_count == 1
    records = [json.loads(line) for line in destination.read_text().splitlines()]
    failure = next(
        record
        for record in records
        if record.get("phase") == "apply" and record.get("reason") == "delete_error"
    )
    assert failure["key"] == failed
    assert failure["error"]["code"] == "SlowDown"
    assert secret not in json.dumps(records)
    assert records[-1]["type"] == "summary"
    assert failed not in caplog.text
    assert secret not in caplog.text
    assert list(tmp_path.iterdir()) == [destination]


def test_jsonl_is_not_published_when_scan_fails(tmp_path: Path) -> None:
    destination = tmp_path / "gc-report.jsonl"

    def broken(prefix: str):
        yield _entry(_version("a"))
        raise OSError("list failed")

    with pytest.raises(OSError, match="list failed"), AtomicJsonlReport(destination) as reporter:
        run_gc(broken, lambda keys: set(), now=NOW, reporter=reporter)

    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []


def test_apply_requires_all_delete_dependencies_before_listing() -> None:
    listed: list[str] = []

    def lister(prefix: str):
        listed.append(prefix)
        yield from ()

    with pytest.raises(ValueError, match="apply requires"):
        run_gc(lister, lambda keys: set(), apply=True, now=NOW)
    assert listed == []


def test_staging_delete_grammar_matches_registered_root_parser() -> None:
    assert s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job/execution/dir/out.json")
    assert not s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job/execution/")
    assert not s3_jobs_gc.job_staging_key_single_use("jobs-staging/ws/job//out.json")
    assert not s3_jobs_gc.job_staging_key_single_use("jobs/ws/job/execution/out.json")
    assert s3_material_gc.release_package_key_owned("release-packages/ws/1/item/raw")

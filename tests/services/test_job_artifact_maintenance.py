"""Job artifact maintenance：reconciler 行新鲜度 + 淘汰 size 防线（#160 P1-2）。

rerun 产出新字节而上传失败时，旧 (job_id,node_key,name) 清单行不得永久
压制重传（reconciler 比对 size+hash 后 upsert 刷新），也不得凭旧行淘汰
本地新文件（eviction 在 ownership guard 内重新认证当前行的 size/hash/inode）。
"""

from __future__ import annotations

import gzip
import hashlib
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from server.app.db.schema import init_db
from server.app.db.transaction import read_connection, write_transaction
from server.app.executors._lease_control import lock_job_mutation_and_read_generation
from server.app.jobs.queries import JobQueries
from server.app.services import job_artifact_maintenance
from server.app.services.job_artifact_maintenance import (
    evict_cache_to_capacity,
    reupload_missing,
)
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.fakes.artifact_keys import manifest_bytes, manifest_key
from tests.fakes.artifact_rows import seed_artifact_row
from tests.fakes.storage import FakeObjectStorage
from tests.postgres_support import TEST_DATABASE_URL

OLD_PAYLOAD = b"old-bytes"
NEW_PAYLOAD = b"new-bytes-longer"

FakeStorage = FakeObjectStorage


@pytest.fixture(autouse=True)
def _schema() -> None:
    init_db(TEST_DATABASE_URL)


def _seed_job(status: str = "completed") -> dict[str, Any]:
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "insert into workspaces(id, name) values ('ws-1', 'ws') on conflict (id) do nothing"
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id,"
            " title, status, storage_dir) values"
            " ('job-1', 'ws-1', 's', 's1', 't', %s, 'jobs/ws/job-1')",
            (status,),
        )
        conn.execute(
            "insert into node_runs(job_id, node_key, status, finished_at)"
            " values ('job-1', 'n1', 'completed', now())"
        )
    return {
        "id": "job-1",
        "workspace_id": "ws-1",
        "workflow_key": "wf",
        "storage_dir": "jobs/ws/job-1",
    }


def _job_db(job: dict[str, Any]) -> Any:
    # The service reads job/manifest rows through the JobQueries read facade
    # (#187); the stub exposes a real read connection to the test database
    # alongside the canned job row. #714: the reconciler's batched reads
    # (recent completed nodes, manifest rows) delegate to a real facade; the
    # job batch read returns the canned row so tests can shape it in memory.
    @contextmanager
    def _read():
        with read_connection(TEST_DATABASE_URL) as conn:
            yield conn

    real = JobQueries(TEST_DATABASE_URL, Path("unused-jobs-dir"))
    return SimpleNamespace(
        dsn_identity=TEST_DATABASE_URL,
        get_job=lambda job_id: dict(job),
        fetch_jobs_by_ids=lambda ids: [dict(job)] if job["id"] in ids else [],
        list_recent_completed_node_keys=real.list_recent_completed_node_keys,
        job_artifact_rows_for_jobs=real.job_artifact_rows_for_jobs,
        job_cache_eviction_guard=real.job_cache_eviction_guard,
        read=_read,
    )


def _settings(tmp_path: Path) -> Any:
    return SimpleNamespace(jobs_dir=tmp_path / "jobs")


def _definition(monkeypatch: pytest.MonkeyPatch) -> None:
    definition = SimpleNamespace(nodes={"n1": SimpleNamespace(outputs=["out.json"])})
    monkeypatch.setattr(
        job_artifact_maintenance, "definition_from_job_snapshot", lambda job: definition
    )


def test_reconciler_reuploads_when_row_is_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rerun 新字节 + 旧行（size 不同）→ 重传并 upsert 刷新清单行。"""
    job = _seed_job()
    _definition(monkeypatch)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    local = job_dir / "out.json"
    local.write_bytes(OLD_PAYLOAD)
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=local
    )
    local.write_bytes(NEW_PAYLOAD)  # rerun 产出新字节，上传失败 → 行过期

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 1

    row = store.row_for_node("job-1", "n1", "out.json")
    assert row is not None
    assert int(row["size_bytes"]) == len(NEW_PAYLOAD)
    assert row["content_hash"] == hashlib.sha256(NEW_PAYLOAD).hexdigest()
    assert manifest_bytes(store, "job-1", "out.json") == NEW_PAYLOAD
    # #853：重传落新版本 key，被取代的旧版本对象在登记提交后删除（不留孤儿）。
    assert [k for k in storage.objects if k.startswith("jobs/")] == [
        manifest_key(store, "job-1", "out.json")
    ]


def test_reconciler_reuploads_on_same_size_hash_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _seed_job()
    _definition(monkeypatch)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    local = job_dir / "out.json"
    local.write_bytes(b"aaaa")
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=local
    )
    local.write_bytes(b"bbbb")  # 同长度新字节：只有 hash 能识别过期

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 1
    assert manifest_bytes(store, "job-1", "out.json") == b"bbbb"


def test_reconciler_skips_fresh_row(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    job = _seed_job()
    _definition(monkeypatch)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    local = job_dir / "out.json"
    local.write_bytes(OLD_PAYLOAD)
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=local
    )

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 0


# --- #338 评审 r1 P2-1：.gz 行的双形态 size 语义 -----------------------------

_GZ_KEY = "jobs/ws-1/job-1/out.json.gz"


def _seed_gz_row(store: JobArtifactObjectStore, storage: FakeStorage, payload: bytes) -> None:
    """登记一条 .gz 形态清单行：size_bytes=压缩后、content_hash=未压缩。"""
    storage.objects[_GZ_KEY] = gzip.compress(payload)
    seed_artifact_row(
        store,
        workspace_id="ws-1",
        job_id="job-1",
        node_key="n1",
        name="out.json",
        storage_key=_GZ_KEY,
        size_bytes=len(storage.objects[_GZ_KEY]),
        content_hash=hashlib.sha256(payload).hexdigest(),
    )


def test_reconciler_does_not_reupload_healthy_gz_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """r1 P2-1 回归：.gz 行的压缩 size 与本地未压缩文件恒不等，但 hash
    相符即健康——reconciler 不得误判 stale 重传回裸形态。"""
    job = _seed_job()
    _definition(monkeypatch)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    (job_dir / "out.json").write_bytes(OLD_PAYLOAD)
    _seed_gz_row(store, storage, OLD_PAYLOAD)

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 0
    # 行保持 .gz 形态（未被重传 upsert 回裸 key）。
    row = store.row_for_node("job-1", "n1", "out.json")
    assert row is not None and row["storage_key"] == _GZ_KEY


def test_reconciler_reuploads_gz_row_when_content_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """.gz 行 + rerun 新字节（hash 不符）→ 仍判定 stale 并重传（host 侧
    reconciler 上传保持裸形态，双形态读不受影响）。"""
    job = _seed_job()
    _definition(monkeypatch)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    local = job_dir / "out.json"
    local.write_bytes(OLD_PAYLOAD)
    _seed_gz_row(store, storage, OLD_PAYLOAD)
    local.write_bytes(NEW_PAYLOAD)

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 1


def test_eviction_certifies_gz_row_by_content_hash(tmp_path: Path) -> None:
    """r1 P2-1 回归：.gz 行的产物凭 content_hash 拿到淘汰认证（压缩 size
    不再阻断缓存预算对其生效）。"""
    job = _complete_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    confirmed = job_dir / "out.json"
    confirmed.write_bytes(OLD_PAYLOAD)
    _seed_gz_row(store, storage, OLD_PAYLOAD)

    assert evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0) == 1
    assert not confirmed.exists()


def test_eviction_skips_gz_row_on_hash_mismatch(tmp_path: Path) -> None:
    """.gz 行 hash 与本地文件不符（rerun 新字节未上传）→ 不得认证淘汰。"""
    job = _complete_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    local = job_dir / "out.json"
    local.write_bytes(OLD_PAYLOAD)
    _seed_gz_row(store, storage, OLD_PAYLOAD)
    local.write_bytes(NEW_PAYLOAD)

    assert evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0) == 0
    assert local.read_bytes() == NEW_PAYLOAD


def _complete_job() -> dict[str, Any]:
    return _seed_job(status="completed")


def test_eviction_skips_files_whose_size_no_longer_matches(tmp_path: Path) -> None:
    """行在但 size 不符（rerun 新字节未上传）→ 不视为已确认，不淘汰。"""
    job = _complete_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    fresh = job_dir / "out.json"
    fresh.write_bytes(OLD_PAYLOAD)
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=fresh
    )
    stale = job_dir / "stale.json"
    stale.write_bytes(b"old")
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="stale.json", local_path=stale
    )
    stale.write_bytes(b"new-longer")  # 行 size=3，本地 size=10 → 不确认

    evicted = evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0)

    assert evicted == 1  # 只有 size 相符的 out.json 被淘汰
    assert not fresh.exists()
    assert stale.is_file()


def test_eviction_removes_confirmed_files(tmp_path: Path) -> None:
    """行有 hash 且本地文件匹配 → 正常淘汰（upload 始终记录 content_hash）。"""
    job = _complete_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    confirmed = job_dir / "out.json"
    confirmed.write_bytes(OLD_PAYLOAD)
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=confirmed
    )

    assert evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0) == 1
    assert not confirmed.exists()
    assert evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0) == 0


def test_eviction_skips_same_size_hash_mismatch_when_reupload_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """核心回归：rerun 同长度新字节 + reconciler 重传再失败 → 旧行的 size
    相符不得认证新字节，淘汰必须跳过，否则新字节永久丢失。"""
    job = _complete_job()
    _definition(monkeypatch)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    local = job_dir / "out.json"
    local.write_bytes(b"aaaa")
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=local
    )
    local.write_bytes(b"bbbb")  # 同长度新字节，行 size 仍相符但 hash 不符

    def _fail_upload(**kwargs: Any) -> None:
        raise RuntimeError("storage down")

    monkeypatch.setattr(store, "upload", _fail_upload)
    reupload_missing(store, _job_db(job), _settings(tmp_path))  # 重传失败被吞
    evicted = evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0)

    assert evicted == 0
    assert local.read_bytes() == b"bbbb"


def _add_active_lease() -> None:
    with write_transaction(TEST_DATABASE_URL) as conn:
        run_id = conn.execute("select id from node_runs where job_id='job-1'").fetchone()["id"]
        conn.execute(
            "insert into executor_leases("
            " id, execution_id, executor_id, workspace_id, job_id,"
            " node_key, node_run_id, status, acquired_at, heartbeat_at, expires_at)"
            " values ('lease-1', 'exec-1', 'code', 'ws-1', 'job-1', 'n1', %s,"
            " 'active', now(), now(), now() + make_interval(hours => 1))",
            (run_id,),
        )


def _confirmed_cache_file(tmp_path: Path) -> tuple[JobArtifactObjectStore, Path]:
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    confirmed = job_dir / "out.json"
    confirmed.write_bytes(OLD_PAYLOAD)
    store.upload(
        workspace_id="ws-1", job_id="job-1", node_key="n1", name="out.json", local_path=confirmed
    )
    return store, confirmed


def test_eviction_skips_job_with_active_lease(tmp_path: Path) -> None:
    """job 持有 active lease（可能正在 rerun 写新产物）→ 不淘汰。"""
    job = _complete_job()
    _add_active_lease()
    store, confirmed = _confirmed_cache_file(tmp_path)

    evicted = evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0)

    assert evicted == 0
    assert confirmed.is_file()


def test_eviction_skips_non_completed_job(tmp_path: Path) -> None:
    """非 completed 的 job（queued/running 可能重跑节点）→ 不淘汰。"""
    job = _seed_job(status="queued")
    store, confirmed = _confirmed_cache_file(tmp_path)

    evicted = evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0)

    assert evicted == 0
    assert confirmed.is_file()


def test_eviction_rechecks_precondition_before_every_unlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """unlink 间隙前提失效（job 被 rerun 置回 queued）→ 同 job 的后续文件
    不得再删（逐文件重查，不按 job 缓存结论）。"""
    job = _complete_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    for name in ("a.json", "b.json"):
        local = job_dir / name
        local.write_bytes(OLD_PAYLOAD)
        store.upload(
            workspace_id="ws-1", job_id="job-1", node_key="n1", name=name, local_path=local
        )

    calls = 0

    def _flip(job_db: Any, job_id: str) -> bool:
        nonlocal calls
        calls += 1
        return calls == 1  # 仅第一次重查成立，之后前提失效

    monkeypatch.setattr(job_artifact_maintenance, "_job_still_evictable", _flip)

    evicted = evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0)

    assert evicted == 1  # 前提失效后同 job 的第二个文件被跳过
    assert calls == 2
    remaining = [path for path in job_dir.iterdir() if path.is_file()]
    assert len(remaining) == 1


@pytest.mark.parametrize("drift", ["manifest", "content"])
def test_eviction_revalidates_current_manifest_and_content_after_recheck(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drift: str
) -> None:
    job = _complete_job()
    store, confirmed = _confirmed_cache_file(tmp_path)
    original_recheck = job_artifact_maintenance._job_still_evictable

    def drift_then_recheck(job_db, job_id):
        if drift == "manifest":
            with write_transaction(TEST_DATABASE_URL) as conn:
                conn.execute("delete from job_artifacts where job_id='job-1'")
        else:
            confirmed.write_bytes(b"new-bytes")
        return original_recheck(job_db, job_id)

    monkeypatch.setattr(job_artifact_maintenance, "_job_still_evictable", drift_then_recheck)
    assert evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0) == 0
    expected = OLD_PAYLOAD if drift == "manifest" else b"new-bytes"
    assert confirmed.read_bytes() == expected


def test_eviction_lock_failure_is_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _complete_job()
    store, confirmed = _confirmed_cache_file(tmp_path)
    job_db = _job_db(job)

    def fail_guard(job_id, name):
        raise RuntimeError("simulated eviction lock failure")

    monkeypatch.setattr(job_db, "job_cache_eviction_guard", fail_guard)
    with pytest.raises(RuntimeError, match="simulated eviction lock failure"):
        evict_cache_to_capacity(store, job_db, _settings(tmp_path), max_bytes=0)
    assert confirmed.read_bytes() == OLD_PAYLOAD


def test_eviction_final_probe_failure_is_fail_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = _complete_job()
    store, confirmed = _confirmed_cache_file(tmp_path)
    original_probe = job_artifact_maintenance.manifest_authenticated_cache_file
    calls = 0

    def fail_final_probe(path, rows):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated final probe failure")
        return original_probe(path, rows)

    monkeypatch.setattr(
        job_artifact_maintenance, "manifest_authenticated_cache_file", fail_final_probe
    )
    assert evict_cache_to_capacity(store, _job_db(job), _settings(tmp_path), max_bytes=0) == 0
    assert confirmed.read_bytes() == OLD_PAYLOAD


@pytest.mark.parametrize(
    "rerun_payload",
    [b"new-bytes", OLD_PAYLOAD],
    ids=["changed-hash-new-inode", "same-hash-new-inode"],
)
def test_eviction_unlink_serializes_with_claim_and_rerun_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rerun_payload: bytes
) -> None:
    job = _complete_job()
    store, confirmed = _confirmed_cache_file(tmp_path)
    job_db = _job_db(job)
    unlink_entered = threading.Event()
    allow_unlink = threading.Event()
    writer_first_attempt_done = threading.Event()
    real_unlink = Path.unlink

    def gated_unlink(path, *args, **kwargs):
        if path == confirmed and not unlink_entered.is_set():
            unlink_entered.set()
            if not allow_unlink.wait(timeout=15):
                raise TimeoutError("timed out waiting to resume cache unlink")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", gated_unlink)
    results = []
    errors = []

    def run_eviction():
        try:
            results.append(evict_cache_to_capacity(store, job_db, _settings(tmp_path), max_bytes=0))
        except Exception as exc:
            errors.append(exc)

    def claim_and_replace(conn) -> None:
        run_id = conn.execute("select id from node_runs where job_id='job-1'").fetchone()["id"]
        conn.execute("update jobs set status='running' where id='job-1'")
        conn.execute(
            "insert into executor_leases("
            " id, execution_id, executor_id, workspace_id, job_id,"
            " node_key, node_run_id, status, acquired_at, heartbeat_at, expires_at)"
            " values ('lease-race', 'exec-race', 'code', 'ws-1', 'job-1', 'n1', %s,"
            " 'active', now(), now(), now() + make_interval(hours => 1))",
            (run_id,),
        )
        staging = confirmed.with_name("rerun.staging")
        staging.write_bytes(rerun_payload)
        os.replace(staging, confirmed)

    def run_claim_and_write():
        acquired = False
        try:
            with write_transaction(TEST_DATABASE_URL) as conn:
                row = conn.execute(
                    "select pg_try_advisory_xact_lock(hashtext(%s)) as acquired",
                    ("job-mutation:job-1",),
                ).fetchone()
                acquired = bool(row["acquired"])
                if acquired:
                    claim_and_replace(conn)
        except Exception as exc:
            errors.append(exc)
            writer_first_attempt_done.set()
            return
        writer_first_attempt_done.set()
        try:
            if not allow_unlink.wait(timeout=15):
                raise TimeoutError("timed out waiting to finish claim write")
            if not acquired:
                with write_transaction(TEST_DATABASE_URL) as conn:
                    lock_job_mutation_and_read_generation(conn, "job-1")
                    claim_and_replace(conn)
        except Exception as exc:
            errors.append(exc)

    eviction_thread = threading.Thread(target=run_eviction)
    writer_thread: threading.Thread | None = None
    eviction_thread.start()
    try:
        assert unlink_entered.wait(timeout=15)
        writer_thread = threading.Thread(target=run_claim_and_write)
        writer_thread.start()
        assert writer_first_attempt_done.wait(timeout=15)
    finally:
        allow_unlink.set()
    eviction_thread.join(timeout=15)
    if writer_thread is not None:
        writer_thread.join(timeout=15)
        assert not writer_thread.is_alive()
    assert not eviction_thread.is_alive()
    assert not errors
    assert results == [1]
    assert confirmed.read_bytes() == rerun_payload

    assert evict_cache_to_capacity(store, job_db, _settings(tmp_path), max_bytes=0) == 0
    assert confirmed.read_bytes() == rerun_payload


def test_reconciler_skips_job_without_active_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#204 窄化：workspace 无 active revision（NotFoundError）→ 跳过该 job、
    pass 继续（返回 0 而不是上抛）。"""
    job = _seed_job()
    # 无快照 + 无 active revision → require_workspace_active_definition 抛 NotFoundError
    monkeypatch.setattr(job_artifact_maintenance, "definition_from_job_snapshot", lambda job: None)

    job_db = _job_db(job)
    job_db.get_active_workflow_revision = lambda ws, key: None

    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    assert reupload_missing(store, job_db, _settings(tmp_path)) == 0


def test_reconciler_skips_job_with_unmappable_storage_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#204 窄化：storage_dir 无法映射进 data 根（ManagedPathError）→ 跳过。"""
    job = _seed_job()
    _definition(monkeypatch)
    job["storage_dir"] = "/etc/passwd"  # 绝对路径无法回基到 data 根内
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 0


def test_reconciler_propagates_programming_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#204 窄化：定义解析抛出非预期编程错误（TypeError）→ 上抛给线程保命网，
    不再被静默吞成「本 pass 零上传」。"""
    job = _seed_job()

    def _boom(job: dict[str, Any]) -> Any:
        raise TypeError("parser bug")

    monkeypatch.setattr(job_artifact_maintenance, "definition_from_job_snapshot", _boom)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    with pytest.raises(TypeError, match="parser bug"):
        reupload_missing(store, _job_db(job), _settings(tmp_path))


def test_reconciler_survives_upload_failure_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#204 保留补强：单产物上传失败（存储异常）→ warning 日志、其余产物
    继续上传，pass 不中断（reconciler 即重试机制）。"""
    job = _seed_job()
    definition = SimpleNamespace(nodes={"n1": SimpleNamespace(outputs=["a.json", "b.json"])})
    monkeypatch.setattr(
        job_artifact_maintenance, "definition_from_job_snapshot", lambda job: definition
    )
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    job_dir = tmp_path / "jobs" / "ws" / "job-1"
    job_dir.mkdir(parents=True)
    (job_dir / "a.json").write_bytes(OLD_PAYLOAD)
    (job_dir / "b.json").write_bytes(OLD_PAYLOAD)
    real_upload = store.upload

    def _flaky_upload(**kwargs: Any) -> Any:
        if kwargs["name"] == "a.json":
            raise RuntimeError("storage outage")
        return real_upload(**kwargs)

    monkeypatch.setattr(store, "upload", _flaky_upload)

    with caplog.at_level("WARNING", logger="server.app.services.job_artifact_maintenance"):
        assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 1

    # b.json 上传成功；a.json 的失败被 warning 记录（含 job 上下文）
    assert manifest_bytes(store, "job-1", "b.json") == OLD_PAYLOAD
    assert store.lookup("job-1", "a.json") is None
    assert not [k for k in storage.objects if k.endswith("/a.json")]
    assert any("reconciler re-upload failed" in record.message for record in caplog.records)


def test_reconciler_skips_job_with_corrupt_active_revision_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex review on PR #251: an active revision whose definition_json is
    corrupt (JSONDecodeError / WorkflowDefinitionError — the #243 family) must
    skip that job, not abort the reconciler pass (which would also stall
    eviction for every other job)."""

    class _CorruptRevision(dict):
        pass

    job = _seed_job()
    monkeypatch.setattr(job_artifact_maintenance, "definition_from_job_snapshot", lambda job: None)
    job_db = _job_db(job)
    # definition_json 不是合法 JSON → json.loads 抛 JSONDecodeError
    job_db.get_active_workflow_revision = lambda ws, key: {"definition_json": "{not valid json"}

    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    assert reupload_missing(store, job_db, _settings(tmp_path)) == 0


def test_reconciler_skips_job_with_non_mapping_revision_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex round-2 on PR #251: a revision whose definition_json parses as
    valid JSON but a non-mapping top level ([], null) used to escape the
    narrow catch as AttributeError (payload.get) and abort the whole pass —
    now the shape guard in snapshot_shape converts it to
    WorkflowDefinitionError and the job is skipped."""
    job = _seed_job()
    monkeypatch.setattr(job_artifact_maintenance, "definition_from_job_snapshot", lambda job: None)
    job_db = _job_db(job)
    job_db.get_active_workflow_revision = lambda ws, key: {"definition_json": "[]"}

    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    assert reupload_missing(store, job_db, _settings(tmp_path)) == 0


def test_reconciler_propagates_parser_valueerror_not_swallowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex round-3 on PR #251: a plain ValueError from a definition-parser
    bug must propagate (the job's artifacts must not be silently stranded),
    unlike the #243-family JSON corruption which skips per-job."""
    job = _seed_job()
    monkeypatch.setattr(job_artifact_maintenance, "definition_from_job_snapshot", lambda job: None)

    def _boom(job_db, workspace_id, workflow_key):
        raise ValueError("parser implementation bug")

    monkeypatch.setattr(job_artifact_maintenance, "require_workspace_active_definition", _boom)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    with pytest.raises(ValueError, match="parser implementation bug"):
        reupload_missing(store, _job_db(job), _settings(tmp_path))


def test_reconciler_skips_job_on_os_resolve_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #251 review P2-2: _PATH_FAILURES (OSError/RuntimeError from
    resolve_job_dir — permissions, symlink loops) must skip just that job;
    narrowing it back to ManagedPathError alone would turn red here."""
    job = _seed_job()
    _definition(monkeypatch)

    def _boom(job, jobs_dir):
        raise RuntimeError("symlink loop detected")

    monkeypatch.setattr(job_artifact_maintenance, "resolve_job_dir", _boom)
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    assert reupload_missing(store, _job_db(job), _settings(tmp_path)) == 0

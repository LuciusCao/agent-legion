"""Claim manifest 的对象存储产物通道注入（#160 D12）。

inject_artifact_object_block：enabled 时下发 artifact_uploads（presigned
PUT）并把有 job_artifacts 行的 input_artifacts 升级为 {"url", "sha256"}
dict 形态；S3 异常时整体降级、不注入（Worker 走旧 CAS 通道）。

#338：注入按 claiming worker 的协议版本分流——v4+ 拿 .gz 上传 spec 与
content_encoding=gzip 输入 ref；旧 worker 上传 spec 保持裸 key，.gz 输入
行不升级（保留 dispatch 时 staging 的 CAS 形态），混合舰队不错配。

#876 codex P1：行是「当下」job_artifacts 状态，dispatch 冻结的 input 身
份是 CAS ref 的 digest——行 content_hash 与冻结 digest 不一致（并行生
产者重写）时不升级、保留 CAS 形态，Worker 与 Host 校验读同一份冻结字
节。比对口径：行 content_hash 恒为未压缩内容 sha256（gzip 行同，#338），
与 stage_agent_inputs 的 CAS digest 同基准。
"""

from __future__ import annotations

import gzip
import hashlib
from pathlib import Path

from server.app.agent_broker.artifact_object_block import inject_artifact_object_block
from server.app.agent_broker.code_manifest import resolve_code_runtime_context
from server.app.db.schema import init_db
from server.app.db.transaction import write_transaction
from server.app.services.job_artifact_objects import JobArtifactObjectStore
from tests.fakes.artifact_keys import manifest_key
from tests.fakes.artifact_rows import seed_artifact_row
from tests.fakes.storage import FakeObjectStorage
from tests.postgres_support import TEST_DATABASE_URL

PAYLOAD = b"upstream-artifact"
HASH = hashlib.sha256(PAYLOAD).hexdigest()

FakeStorage = FakeObjectStorage


class RaisingStorage(FakeStorage):
    """presign_put 抛错：模拟 S3 不可达（注入整体降级路径）。"""

    def presign_put(self, storage_key: str, size_bytes: int, expires_seconds: int = 3600) -> str:
        raise RuntimeError("s3 unreachable")


def _make_job(job_id: str = "job-1", workspace_id: str = "ws-1") -> None:
    init_db(TEST_DATABASE_URL)
    with write_transaction(TEST_DATABASE_URL) as conn:
        conn.execute(
            "insert into workspaces(id, name) values (%s, 'ws') on conflict (id) do nothing",
            (workspace_id,),
        )
        conn.execute(
            "insert into jobs(id, workspace_id, source_type, source_id, "
            " title, status, storage_dir) values (%s, %s, 's', 's1', 't', 'pending', 'd')",
            (job_id, workspace_id),
        )


def _manifest() -> dict:
    return {
        "job_id": "job-1",
        "workspace_id": "ws-1",
        "execution_id": "exec-1",
        "expected_outputs": ["out.json"],
        "input_artifacts": {"q.json": f"sha256:{HASH}"},
    }


def test_inject_adds_uploads_and_upgrades_staged_inputs(tmp_path: Path) -> None:
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(PAYLOAD)
    # 上游节点已产出的 artifact：有 job_artifacts 行 → 升级为 presigned GET。
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    uploads = manifest["artifact_uploads"]
    assert uploads["out.json"]["storage_key"] == "jobs-staging/ws-1/job-1/lease-1/worker/out.json"
    assert (
        uploads["out.json"]["url"].endswith("jobs-staging/ws-1/job-1/lease-1/worker/out.json")
        and "sig=" not in uploads["out.json"]["url"]
        and uploads["out.json"]["url"].startswith("https://s3.test/upload/")
    )
    ref = manifest["input_artifacts"]["q.json"]
    assert ref["sha256"] == HASH
    assert ref["url"] == f"https://s3.test/download/{manifest_key(store, 'job-1', 'q.json')}"
    assert ref["url"].startswith("https://s3.test/download/")
    assert "storage_key" not in ref  # storage_key 不下发


def test_inject_is_idempotent_for_dict_form_inputs(tmp_path: Path) -> None:
    """重复注入（或 input 已是 dict 形态）不嵌套、不报错，URL 重新签发。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(PAYLOAD)
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, lease_id="lease-1")
    first = dict(manifest["input_artifacts"]["q.json"])
    inject_artifact_object_block(store, manifest, lease_id="lease-1")
    second = manifest["input_artifacts"]["q.json"]

    assert second == first
    assert second["sha256"] == HASH
    assert "storage_key" not in second


def test_inject_keeps_cas_form_for_inputs_without_row() -> None:
    _make_job()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, FakeStorage())
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert manifest["artifact_uploads"]["out.json"]["storage_key"] == (
        "jobs-staging/ws-1/job-1/lease-1/worker/out.json"
    )
    # 没有 job_artifacts 行（legacy job）→ 保留旧 CAS 形态。
    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}


def test_inject_degrades_to_legacy_channel_on_storage_error() -> None:
    _make_job()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, RaisingStorage())
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert "artifact_uploads" not in manifest  # 不注入，Worker 走旧通道
    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}


def test_inject_noop_without_object_storage() -> None:
    manifest = _manifest()
    inject_artifact_object_block(None, manifest)
    inject_artifact_object_block(JobArtifactObjectStore(TEST_DATABASE_URL, None), manifest)
    assert "artifact_uploads" not in manifest
    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}


def test_inject_without_validated_lease_never_issues_shared_execution_key() -> None:
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    manifest = _manifest()

    inject_artifact_object_block(store, manifest)

    assert "artifact_uploads" not in manifest
    assert storage.presigned == []


def test_code_claim_rebuild_injects_object_block() -> None:
    """code claim 路径：resolve_code_runtime_context 内存态注入（不落库）。"""
    _make_job()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, FakeStorage())
    manifest = {
        "job_id": "job-1",
        "workspace_id": "ws-1",
        "execution_id": "exec-1",
        "expected_outputs": ["out.json"],
        "input_artifacts": {"q.json": f"sha256:{HASH}"},
        "runtime_context": {"job_id": "job-1", "workspace_id": "ws-1"},
    }

    resolved = resolve_code_runtime_context(
        manifest, TEST_DATABASE_URL, {}, store, lease_id="lease-1"
    )

    assert resolved["artifact_uploads"]["out.json"]["storage_key"] == (
        "jobs-staging/ws-1/job-1/lease-1/worker/out.json"
    )
    # 持久化的原 manifest 不被改写（内存态 copy）。
    assert "artifact_uploads" not in manifest


def test_inject_v4_worker_gets_gzip_upload_spec(tmp_path: Path) -> None:
    """#338：v4 worker 的上传 spec staging key 带 .gz 后缀（压缩标记即后缀）。"""
    _make_job()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, FakeStorage())
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, worker_protocol_version=4, lease_id="lease-1")

    uploads = manifest["artifact_uploads"]
    assert (
        uploads["out.json"]["storage_key"] == "jobs-staging/ws-1/job-1/lease-1/worker/out.json.gz"
    )
    assert uploads["out.json"]["url"].endswith("jobs-staging/ws-1/job-1/lease-1/worker/out.json.gz")


def _seed_gz_input_row(store: JobArtifactObjectStore, storage: FakeStorage) -> None:
    """登记一个 .gz 形态的上游产物行（content_hash 按未压缩字节）。"""
    compressed = gzip.compress(PAYLOAD)
    storage.objects["jobs/ws-1/job-1/q.json.gz"] = compressed
    seed_artifact_row(
        store,
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        storage_key="jobs/ws-1/job-1/q.json.gz",
        size_bytes=len(compressed),
        content_hash=HASH,
    )


def test_inject_v4_worker_gz_input_upgrades_with_encoding_marker() -> None:
    """#338：v4 worker 的 .gz 输入行升级为 presigned GET + content_encoding
    标记；sha256 仍是未压缩字节哈希。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    _seed_gz_input_row(store, storage)
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, worker_protocol_version=4, lease_id="lease-1")

    ref = manifest["input_artifacts"]["q.json"]
    assert ref["url"].endswith("jobs/ws-1/job-1/q.json.gz")
    assert ref["sha256"] == HASH
    assert ref["content_encoding"] == "gzip"
    assert "storage_key" not in ref


def test_inject_v4_worker_bare_input_upgrades_without_marker(tmp_path: Path) -> None:
    """#338 混合数据：v4 worker 读存量裸对象行，升级形态与现状一致（无标记）。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(PAYLOAD)
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, worker_protocol_version=4, lease_id="lease-1")

    ref = manifest["input_artifacts"]["q.json"]
    assert ref["url"] == f"https://s3.test/download/{manifest_key(store, 'job-1', 'q.json')}"
    assert ref["sha256"] == HASH
    assert "content_encoding" not in ref


def test_inject_legacy_worker_keeps_cas_form_for_gz_input() -> None:
    """#338 混合舰队：旧协议 worker（默认 v1）的 .gz 输入行不升级——保留
    dispatch 时 staging 的 CAS 形态（本地未压缩副本），不会把压缩字节当
    产物字节下发导致 digest mismatch。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    _seed_gz_input_row(store, storage)
    manifest = _manifest()

    inject_artifact_object_block(
        store, manifest, lease_id="lease-1"
    )  # 默认 worker_protocol_version=1

    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}
    # 上传 spec 同样保持裸 key（旧 worker 裸传，host 按后缀判定照收）。
    assert manifest["artifact_uploads"]["out.json"]["storage_key"] == (
        "jobs-staging/ws-1/job-1/lease-1/worker/out.json"
    )
    assert storage.presigned_gets == []  # 未为 .gz 行签发 GET


REWROTE = b"rewritten-by-parallel-producer"
REWROTE_HASH = hashlib.sha256(REWROTE).hexdigest()


def test_inject_keeps_cas_form_when_row_was_rewritten_after_dispatch(tmp_path: Path) -> None:
    """#876 codex P1 主回归：行被并行生产者重写（content_hash 不再等于
    dispatch 冻结 digest）后升级会让 Worker 跑新字节、Host 校旧字节——
    不升级，保留 CAS 形态，Worker 经 /api/artifacts 拿 dispatch 冻结字节。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(REWROTE)  # 行是重写后的新字节
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()  # ref 仍是 dispatch 冻结的 sha256:{HASH}

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}
    assert storage.presigned_gets == []


def test_inject_v4_worker_keeps_cas_form_for_rewritten_gz_row() -> None:
    """#876 P1 的 gzip 面：.gz 行 content_hash 与冻结 digest 同为未压缩
    口径（直接可比），行被重写后 v4 worker 同样不升级；匹配升级的另
    一态由 test_inject_v4_worker_gz_input_upgrades_with_encoding_marker
    钉住。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    compressed = gzip.compress(REWROTE)
    storage.objects["jobs/ws-1/job-1/q.json.gz"] = compressed
    seed_artifact_row(
        store,
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        storage_key="jobs/ws-1/job-1/q.json.gz",
        size_bytes=len(compressed),
        content_hash=REWROTE_HASH,  # 未压缩口径，但不等于冻结 digest
    )
    manifest = _manifest()

    inject_artifact_object_block(store, manifest, worker_protocol_version=4, lease_id="lease-1")

    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}
    assert storage.presigned_gets == []


def test_inject_dict_ref_with_rewritten_row_downgrades_to_cas(tmp_path: Path) -> None:
    """F1（#876 B 员 P2-latent）：同对象二次注入的 dict ref 同样走身份守卫
    ——dict 的 sha256 在签发时等于 dispatch 冻结 digest，行被重写后与行
    hash 失配：不拿当下行改写身份，降级为 CAS 串形态（stage_agent_inputs
    的 ref 方案）下发，digest 不变。行一致的幂等重签由
    test_inject_is_idempotent_for_dict_form_inputs 钉住（零适配）。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(REWROTE)  # 行是重写后的新字节
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()
    manifest["input_artifacts"] = {
        "q.json": {"url": "https://s3.test/download/stale?sig=old", "sha256": HASH}
    }

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert manifest["input_artifacts"] == {"q.json": f"sha256:{HASH}"}
    assert storage.presigned_gets == []


def test_inject_decides_upgrade_per_input_identity(tmp_path: Path) -> None:
    """形态混杂：fresh.json 行未动（升级 presigned）、stale.json 行被重
    写（保留 CAS）——按名各自判定，互不牵连。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    fresh = tmp_path / "fresh.json"
    fresh.write_bytes(PAYLOAD)
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="up",
        name="fresh.json",
        local_path=fresh,
    )
    stale = tmp_path / "stale.json"
    stale.write_bytes(REWROTE)
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="up",
        name="stale.json",
        local_path=stale,
    )
    manifest = _manifest()
    # 两个 input dispatch 时冻结的都是 HASH；stale.json 的行此后被重写。
    manifest["input_artifacts"] = {
        "fresh.json": f"sha256:{HASH}",
        "stale.json": f"sha256:{HASH}",
    }

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert manifest["input_artifacts"]["fresh.json"]["sha256"] == HASH
    assert manifest["input_artifacts"]["stale.json"] == f"sha256:{HASH}"


def test_code_claim_rebuild_forwards_worker_protocol_version() -> None:
    """code claim 路径：worker 协议版本经 resolve_code_runtime_context 透传
    到注入（v4 → .gz spec；默认 → 裸 key）。"""
    _make_job()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, FakeStorage())
    manifest = {
        "job_id": "job-1",
        "workspace_id": "ws-1",
        "execution_id": "exec-1",
        "expected_outputs": ["out.json"],
        "input_artifacts": {},
        "runtime_context": {"job_id": "job-1", "workspace_id": "ws-1"},
    }

    resolved = resolve_code_runtime_context(
        manifest,
        TEST_DATABASE_URL,
        {},
        store,
        worker_protocol_version=4,
        lease_id="lease-1",
    )
    assert resolved["artifact_uploads"]["out.json"]["storage_key"] == (
        "jobs-staging/ws-1/job-1/lease-1/worker/out.json.gz"
    )

    resolved = resolve_code_runtime_context(
        manifest, TEST_DATABASE_URL, {}, store, lease_id="lease-1"
    )
    assert resolved["artifact_uploads"]["out.json"]["storage_key"] == (
        "jobs-staging/ws-1/job-1/lease-1/worker/out.json"
    )


def test_inject_presign_expiry_follows_code_node_timeout(tmp_path: Path) -> None:
    """长超时节点：presign TTL = max(3600, timeout + 900)，PUT/GET 同值。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(PAYLOAD)
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()
    manifest["timeout_seconds"] = 7200  # kind='code' manifest 顶层键

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert storage.put_expiries == [8100]
    assert storage.get_expiries == [8100]


def test_inject_presign_expiry_follows_agent_execution_timeout(tmp_path: Path) -> None:
    """agent manifest 的 timeout 嵌在 execution 块下。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)
    source = tmp_path / "q.json"
    source.write_bytes(PAYLOAD)
    store.upload(
        workspace_id="ws-1",
        job_id="job-1",
        node_key="upstream",
        name="q.json",
        local_path=source,
    )
    manifest = _manifest()
    manifest["execution"] = {"provider": "p", "model": "m", "timeout_seconds": 10000}

    inject_artifact_object_block(store, manifest, lease_id="lease-1")

    assert storage.put_expiries == [10900]
    assert storage.get_expiries == [10900]


def test_inject_presign_expiry_defaults_to_one_hour() -> None:
    """manifest 无 timeout：TTL 落回 3600 下限（短 timeout 也被下限兜住）。"""
    _make_job()
    storage = FakeStorage()
    store = JobArtifactObjectStore(TEST_DATABASE_URL, storage)

    inject_artifact_object_block(store, _manifest(), lease_id="lease-1")
    assert storage.put_expiries == [3600]

    short = _manifest()
    short["timeout_seconds"] = 60
    inject_artifact_object_block(store, short, lease_id="lease-1")
    assert storage.put_expiries == [3600, 3600]

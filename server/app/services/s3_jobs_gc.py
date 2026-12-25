"""S3 ``jobs/`` 与 ``jobs-staging/`` 前缀的孤儿对象扫描与回收（#340）。

job 删除路径（``job_deletion`` → ``job_artifact_objects.delete_objects``）按
删除前快照与 fresh 引用根驱动清理，失败不重试；``promote_all`` 在
行写入失败时会留下已拷贝的 authority 对象；Worker 直传 staging 后结果
报告丢失则 staging 对象永久滞留。这些对象对应用不可见，只能按前缀列举
对照回收：

- ``jobs/{ws}/{job_id}/{name}``：key 不在全部注册引用根中且 LastModified
  超过宽限窗 → 孤儿；
- ``jobs-staging/{ws}/{job_id}/{exec_id}/{name}``：非活跃 request/lease 且
  超宽限窗才是回收候选（Worker 直传的 staging 源只在 finish 提交后由完成方
  删除——失败/冲突/闸拒/进程崩溃的残留走本工具；bucket lifecycle 不得替代
  活跃根与 rollback 豁免）。``/.rollback/`` 段的
  promote 回滚备份例外豁免（仅 jobs/ 与 jobs-staging/ 前缀的 key，
  #1285——材料文件名可含合法 .rollback 段，材料根前缀 key 不适用；
  #1295——撞名前缀下的材料形态 key 同样不适用，豁免判定叠加材料形态
  排除，见 ``_rollback_backup_exempt``）：
  恢复最终失败时它是旧字节的最后恢复源
  （codex #774 P1 族），正常结局的备份由 promote 自身清理、不经过本
  工具。

设计约束：
- 判定核心（``scan_orphans``）只依赖注入的列举器与 key 存在性函数，
  单测不碰 boto3 / DB；
- 永久/临时引用根统一注册在 ``queries.object_reference_roots``，扫描按页
  定向反查，不再物化全量根集合；
- 删除分批（每批 ``DELETE_BATCH`` 个），每批强制新鲜反查，幂等可重跑。

材料根前缀（及撞名前缀里的材料形态 key）的扫描与删除门禁在
``s3_material_gc``（#1314）；本模块的 ``apply_gc`` 不删材料形态 key。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Protocol

from server.app.jobs.queries import JobQueries
from server.app.services.s3_job_authority_gc import (
    JOBS_PREFIX,
    STAGING_PREFIX,
    _rollback_backup_exempt,
    job_authority_key_single_use,
    material_shaped_key,
)
from server.app.services.s3_job_authority_gc import (
    material_key_single_use as material_key_single_use,
)

logger = logging.getLogger(__name__)

DEFAULT_GRACE_HOURS = 24.0
DEFAULT_STAGING_GRACE_HOURS = 24.0
KEY_PAGE_SIZE = 1000
DELETE_BATCH = 1000


@dataclass(frozen=True)
class ObjectEntry:
    """列举器产出的最小对象事实（boto3 ListObjectsV2 Contents 的投影）。"""

    key: str
    last_modified: datetime
    size_bytes: int


@dataclass
class OrphanReport:
    """dry-run 与 --apply 共用的扫描结果。

    staging_orphans 里可能混有撞名前缀的材料形态 key——它们按材料宽限窗
    （而非 staging 宽限窗）判定（#1322），由
    ``s3_material_gc.collect_gc_report`` 从车道分流进材料候选；
    ``apply_gc`` 不删材料形态 key（只经 s3_material_gc 的门禁删除）。
    """

    authority_orphans: list[ObjectEntry]
    staging_orphans: list[ObjectEntry]

    @property
    def count(self) -> int:
        return len(self.authority_orphans) + len(self.staging_orphans)

    @property
    def total_bytes(self) -> int:
        entries = (*self.authority_orphans, *self.staging_orphans)
        return sum(o.size_bytes for o in entries)


# 注入面：列举器产出按 key 升序的对象流（S3 ListObjectsV2 本身有序）。
Lister = Callable[[str], Iterator[ObjectEntry]]
# 注入面：DB 侧批量 key 存在性判定（返回入参中存在于任一注册根的子集）。
KeyExistence = Callable[[list[str]], set[str]]


def _past_grace(entry: ObjectEntry, cutoff: datetime) -> bool:
    modified = entry.last_modified
    if modified.tzinfo is None:
        modified = modified.replace(tzinfo=UTC)
    return modified < cutoff


def scan_orphans(
    lister: Lister,
    key_exists: KeyExistence,
    *,
    grace_hours: float = DEFAULT_GRACE_HOURS,
    staging_grace_hours: float = DEFAULT_STAGING_GRACE_HOURS,
    now: datetime | None = None,
) -> OrphanReport:
    """全前缀扫描并返回孤儿对象（纯判定，不删除）。

    两个前缀都经 ``key_exists`` 对照（系统性评审 P1，#344）：materials
    的 key 以 workspace id 起手（``{workspace_id}/{hash|id}/v2g{代次}/
    m_{material_id}/{filename}``，#1279 前的在役形态第 3 段为 g{代次}），
    workspace id 允许叫
    ``jobs`` / ``jobs-staging``（无保留名约束），那样的材料 key 会落进
    这两个前缀——staging 不能只看宽限窗无条件回收，否则撞名 workspace
    的材料会被整批误删。撞名 ``jobs-staging/`` 前缀下的材料形态 key 按
    材料宽限窗（``grace_hours`` 截止点，与材料根前缀扫描同源）判定
    （#1322）——staging 宽限窗只约束真正的 staging 对象，staging 窗比
    材料窗更长时窗内的撞名材料孤儿不再被 staging 截止点吞掉（延迟回
    收）；它们随 staging_orphans 返回，由 s3_material_gc.collect_gc_report
    分流进材料候选。authority 侧按页攒批只是有界化每次传给
    ``key_exists`` 的 key 列表；两个前缀在 ListObjectsV2 上互不重叠
    （第 6 个字符 ``/`` vs ``-``）。
    """
    now = now or datetime.now(UTC)
    report = OrphanReport([], [])
    # 材料形态 key 在 staging 道按材料宽限窗判定（#1322）；与 authority
    # 道/材料根前缀扫描同一截止点。
    staging_page = partial(_staging_orphans_in, material_cutoff=now - timedelta(hours=grace_hours))
    lanes = (
        (STAGING_PREFIX, staging_grace_hours, staging_page, report.staging_orphans),
        (JOBS_PREFIX, grace_hours, orphans_in_page, report.authority_orphans),
    )
    for prefix, grace, page_orphans, sink in lanes:
        cutoff = now - timedelta(hours=grace)
        pending: list[ObjectEntry] = []
        for entry in lister(prefix):
            pending.append(entry)
            if len(pending) >= KEY_PAGE_SIZE:
                sink.extend(page_orphans(pending, key_exists, cutoff))
                pending = []
        if pending:
            sink.extend(page_orphans(pending, key_exists, cutoff))
    return report


def orphans_in_page(
    entries: list[ObjectEntry], key_exists: KeyExistence, cutoff: datetime
) -> list[ObjectEntry]:
    """DB 无注册根且超宽限窗：窗内的未知 key 保留（上传在途/行未写场景）。

    页内判定的共享实现：jobs/ 前缀的 authority 页与材料根前缀页
    （scripts/gc-s3-jobs.py 的 scan_material_root_orphans，#1287）同一
    判定；staging 页另有带 ``/.rollback/`` 豁免的变体
    （``_staging_orphans_in``）。
    """
    known = key_exists([e.key for e in entries])
    return [e for e in entries if e.key not in known and _past_grace(e, cutoff)]


def _staging_orphans_in(
    entries: list[ObjectEntry],
    key_exists: KeyExistence,
    cutoff: datetime,
    material_cutoff: datetime,
) -> list[ObjectEntry]:
    """超宽限窗且 DB 无根：staging 对照同时救活跃 request/lease 与撞名
    workspace 的 materials；宽限窗保护已终态但仍在收尾的对象。
    材料形态 key 按 ``material_cutoff``（材料宽限窗截止点，与材料根前缀
    扫描同一 ``--grace-hours`` 窗口）判定，真正的 staging 对象按
    ``cutoff``（staging 宽限窗截止点）判定（#1322，#1318 codex r1 P2）：
    staging 窗比材料窗更长时，窗内的撞名材料孤儿不再被 staging 截止点
    吞掉而延迟回收；未满材料宽限窗的材料形态 key 与根前缀扫描同样不进
    候选（窗内保留）。``/.rollback/`` 段的回滚备份按
    ``_rollback_backup_exempt`` 豁免
    （codex #774 P1 族）：promote 恢复最终失败时被刻意保留的备份是幸存
    清单行所指向旧字节的最后恢复源，其生命周期归运维处置（ERROR 日志带
    key）；代价是崩溃残留的 `.rollback` 孤儿不再被本 GC 回收（备份只在
    authority 已存在时创建、崩溃窗口毫秒级，量可忽略）。豁免判定叠加材
    料形态排除（#1295）：撞名 workspace 的材料 key 文件名可含合法
    .rollback 段，不豁免——进孤儿报告由 collect_gc_report 分流到材料
    候选，避免被豁免吞掉后永久不可见。bucket lifecycle
    的子串不可豁免性见 docs/materials-storage-deployment.md。"""
    known = key_exists([e.key for e in entries])
    return [
        entry
        for entry in entries
        if entry.key not in known
        and not _rollback_backup_exempt(entry.key)
        and _past_grace(entry, material_cutoff if material_shaped_key(entry.key) else cutoff)
    ]


def make_db_key_existence(queries: JobQueries) -> KeyExistence:
    """Probe only each candidate page through the registered roots.

    Old injected facades without the targeted interface keep their legacy
    full-snapshot behavior; production ``JobQueries`` always takes the bounded arm.
    """
    targeted = getattr(queries, "scan_object_storage_keys", None)
    if targeted is not None:
        return lambda keys: set(targeted(keys))
    all_keys: set[str] | None = None

    def exists(keys: list[str]) -> set[str]:
        nonlocal all_keys
        if all_keys is None:
            all_keys = queries.all_object_storage_keys()
        return {key for key in keys if key in all_keys}

    return exists


# 注入面：删除客户端只暴露 boto3 delete_objects 批删接口的形状。
class BatchDeleter(Protocol):
    def delete_objects(self, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]: ...


def _delete_batch(client: BatchDeleter, bucket: str, batch: list[ObjectEntry]) -> int:
    response = client.delete_objects(
        Bucket=bucket,
        Delete={"Objects": [{"Key": e.key} for e in batch], "Quiet": True},
    )
    errors = response.get("Errors", [])
    if errors:
        logger.warning(
            "s3 jobs GC: %d/%d 对象删除失败（下一轮扫描会重试）",
            len(errors),
            len(batch),
        )
    return len(batch) - len(errors)


@dataclass
class ApplyResult:
    """``apply_gc`` 的结果：删除数、反查救下数与缺少反查扣下数。"""

    deleted: int
    skipped_revalidated: int = 0
    withheld: int = 0


def apply_gc(
    client: BatchDeleter,
    bucket: str,
    report: OrphanReport,
    revalidate: KeyExistence | None = None,
) -> ApplyResult:
    """执行 dry-run 报告的删除；返回删除数与被反查救下的对象数。
    幂等：重跑只删剩余孤儿。

    TOCTOU 防护（#344 评审 P1）：每个删除批（authority 与 staging 都校验）
    必须在删除前用**新鲜** DB 反查过滤；缺少 ``revalidate`` 时全部扣下——扫描与
    删除之间并发 promote 可能重建同名 key 并建行，按扫描阶段缓存的孤儿
    判定删会把新权威对象删掉，DB 清单从此指向缺失内容。被过滤掉的 key
    计入 ``skipped_revalidated``，CLI 会如实报告，运维才能区分「删完了」
    与「跳过了仍被引用的对象」。

    #1309：legacy 固定 authority key 只留在报告中，不进入反查或删除批；
    一次性版本 key 的准入判定钉在删除动作上，手工构造报告也不能绕过。
    """
    deleted = 0
    skipped = 0
    # 纵深防御（#774 对抗复审）：回滚备份在任何路径都不可删——正常报告来
    # 自 scan 层的豁免，但手工构造的 OrphanReport 会绕过它；把「GC 永不删
    # 恢复备份」钉在删除动作本身上。豁免按 _rollback_backup_exempt 收窄到
    # jobs/ 与 jobs-staging/ 前缀（#1285）且排除材料形态 key（#1295）：材
    # 料 key 的文件名可含合法 .rollback 段（dir/.rollback/file.bin），材料
    # 删除批（#1314）里不得继承本豁免被永久跳过。材料形态 key 一律不在
    # 本函数删除（#1314）：它们只经 s3_material_gc 的门禁（单次使用文法 +
    # 年龄下限 + 强制反查）删除，手工构造的报告也绕不过。
    # #1309：legacy 固定 authority key 只报告不删除。门禁必须先于新鲜反查，
    # 使 scan 绕过、手工报告及反查后的同名重建都无法进入删除批；staging
    # 仍沿用原有回收语义。
    authority_orphans = [
        e
        for e in report.authority_orphans
        if _jobs_lane_deletable(e.key) and _authority_key_deletable(e.key)
    ]
    staging_orphans = [e for e in report.staging_orphans if _jobs_lane_deletable(e.key)]
    eligible_count = len(authority_orphans) + len(staging_orphans)
    if revalidate is None:
        return ApplyResult(deleted=0, withheld=eligible_count)
    for entries in (authority_orphans, staging_orphans):
        for batch in _batches(entries):
            known = revalidate([e.key for e in batch])
            still_orphans = [e for e in batch if e.key not in known]
            skipped += len(batch) - len(still_orphans)
            if still_orphans:
                deleted += _delete_batch(client, bucket, still_orphans)
    return ApplyResult(deleted=deleted, skipped_revalidated=skipped)


def _jobs_lane_deletable(key: str) -> bool:
    return not _rollback_backup_exempt(key) and not material_shaped_key(key)


def _authority_key_deletable(key: str) -> bool:
    return not key.startswith(JOBS_PREFIX) or job_authority_key_single_use(key)


def _batches(entries: list[ObjectEntry]) -> Iterator[list[ObjectEntry]]:
    for i in range(0, len(entries), DELETE_BATCH):
        yield entries[i : i + DELETE_BATCH]

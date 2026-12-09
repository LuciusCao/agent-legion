"""Newest versioned schema migrations (v102+), spliced after
``migration_chain_recent.RECENT_MIGRATIONS`` (second file-budget split, M47:
the recent file's allowance band is full). Append new versions here;
migration_chain asserts the combined registry stays sorted."""

from server.app.db.migration_entry import SchemaMigration
from server.app.db.migrations import studio_agent_action_requests as ar
from server.app.db.migrations import workspace_default_entity_retirement as wde
from server.app.db.migrations.approval_batch import migrate_approval_batch
from server.app.db.migrations.job_batch_operations import (
    migrate_job_batch_operations_archive,
)
from server.app.db.migrations.job_node_needs_capacity import migrate_job_node_needs_capacity
from server.app.db.migrations.package_shares import migrate_package_shares
from server.app.db.migrations.release_manifest import migrate_release_manifest
from server.app.db.migrations.release_packages import migrate_release_packages
from server.app.db.migrations.run_expansion import migrate_run_expansion
from server.app.db.migrations.shared_resources import migrate_shared_resources
from server.app.db.migrations.workflow_execution_defaults_retirement import (
    migrate_workflow_execution_defaults_retirement as migrate_105,
)
from server.app.db.migrations.workflow_runtime_config_versions import (
    migrate_workflow_runtime_config_versions,
)

LATEST_MIGRATIONS: list[SchemaMigration] = [
    # v102 (M47): workflow_runtime_config_versions — runtime 通道（agent 节点
    # provider/model/thinking/prompt/prompt_mode/tools/requires_labels + 顶层
    # execution 同类默认键）每次保存的追加式不可变版本表，审计与回滚来源；
    # dispatch 仍解析 active revision 的 definition_json，本表不参与解析链。
    # Born as this branch's v99, renumbered twice (#434 collision protocol:
    # the later merge renumbers): v99→v100 when main took v99 for run_batches,
    # v100→v102 when main took v100 (run_batches_archive) and v101
    # (job_batch_operations).
    # DDL-only, table created by its migration module (schema file at its
    # raw-line ceiling; v96 precedent).
    SchemaMigration(
        102, "workflow_runtime_config_versions", migrate_workflow_runtime_config_versions
    ),
    # v103 (M61): job_batch_operations.archived_at — 任务中心批量操作卡片的
    # 归档位（手动归档置位；自动归档为查询口径，不落列；90 天归档 retention
    # 走 run_batches 同一 sweeper 路径）。与 v100 同形同语义，迁移函数与
    # v101 共用模块（v99/v100 先例）。DDL-only, same guarded-ALTER home rule
    # as v87.
    SchemaMigration(103, "job_batch_operations_archive", migrate_job_batch_operations_archive),
    # v104 (#1363): approval decision payload + batch audit context, and the
    # approve/reject job-batch operation kinds.
    SchemaMigration(104, "approval_batch", migrate_approval_batch),
    # v105 (#805): retire stored workflow-level execution defaults. #402 also
    # reserved v105 on its branch; the later merge must renumber that entry.
    SchemaMigration(105, "workflow_execution_defaults_retirement", migrate_105),
    # v106 (#402): static job-node capacity metadata + approval-park index.
    SchemaMigration(106, "job_node_needs_capacity", migrate_job_node_needs_capacity),
    # v107 (#1553): immutable shared resources, grants, explicit selections and pins.
    SchemaMigration(107, "shared_resources", migrate_shared_resources),
    # v108 (#120): append-only release manifests with a one-time legacy-scope backfill.
    SchemaMigration(108, "release_manifest", migrate_release_manifest),
    # v109 (#120): immutable release-package intents, frozen jobs and raw item identities.
    SchemaMigration(109, "release_packages", migrate_release_packages),
    # v110 (#1548): copy ready packages into ordinary target materials with receipts.
    SchemaMigration(110, "package_shares", migrate_package_shares),
    # v111 (#1565): internal expansion planning on run_batches plus immutable lineage.
    SchemaMigration(111, "run_expansion", migrate_run_expansion),
    # v112 (#1569): scoped intents plus full-session confirmation leases.
    SchemaMigration(112, "studio_agent_action_requests", ar.migrate_studio_agent_action_requests),
    # v113 (#1613): drop the workspace default intake entity after the v62
    # legacy chain has copied it; frozen queue/replay payloads stay untouched.
    SchemaMigration(113, "workspace_default_entity_retirement", wde.migrate_113),
]

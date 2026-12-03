import type { RunBatchListItem } from '../../api/runBatchesApi'
import type { TaskCardModel, TaskCardStatus } from './taskCardModel'
import { runExpansionCardMeta } from './taskCardStatus'

export function shortRunRef(runId: string): string {
  return runId.startsWith('run-') ? runId : `run-${runId.slice(-8)}`
}

export function runBatchToCard(item: RunBatchListItem): TaskCardModel {
  const chunkErrors = item.chunk_errors?.length ?? 0
  const expansion = runExpansionCardMeta(item.status)
  const statusMap: Record<string, TaskCardStatus> = {
    pending: 'queued',
    running: 'running',
    paused: 'paused',
    failed: 'failed',
    cancelled: 'cancelled',
  }
  const status: TaskCardStatus =
    expansion?.status ??
    (item.status === 'completed'
      ? chunkErrors > 0
        ? 'partial'
        : 'done'
      : (statusMap[item.status] ?? 'queued'))
  const firstError = chunkErrors > 0 ? item.chunk_errors[0] : null
  const errorMessage =
    item.error_message || String(firstError?.error ?? firstError ?? '')
  const failedCount = item.failed_item_count ?? 0
  return {
    kind: 'run-batch',
    id: item.run_id,
    icon: 'add_task',
    title: expansion?.title ?? '批量创建',
    subtitle: expansion?.subtitle ?? '添加条目',
    status,
    refLabel: '运行',
    refId: shortRunRef(item.run_id),
    startedAt: item.created_at,
    finishedAt: item.finished_at,
    processed: item.processed_count,
    total: item.items_total,
    okCount: item.jobs_created,
    okLabel: '新建',
    skippedCount: Math.max(
      0,
      item.processed_count - item.jobs_created - failedCount
    ),
    skipNote: '已有任务',
    failedCount,
    failedLowerBound: item.failed_item_count_lower_bound ?? false,
    reasons: [],
    downloadUrl: null,
    controllable: true,
    errorMessage,
    createdBy: item.created_by,
    archivedAt: item.archived_at,
    archiveSource: item.archive_source ?? null,
    feedingGated: item.feeding_gated ?? false,
    workspaceBacklog: item.workspace_backlog ?? null,
    watermark: item.watermark ?? null,
  }
}

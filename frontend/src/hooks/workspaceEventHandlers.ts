import type { QueryClient } from '@tanstack/react-query'
import { useJobStore } from '../stores/jobStore'
import type { JobSummary } from '../types'
import { mergeWorkspaceEventStats } from './workspaceEventRefresh'
import { queryKeys } from '../lib/queryKeys'

export { loadWorkspaceJobsSnapshot } from './loadWorkspaceJobsSnapshot'

export interface BaseEventPayload {
  type: string
  workspace_id: string
  stats?: Record<string, number>
}
export interface JobPatchBatchPayload {
  type: 'job_patch_batch'
  workspace_id: string
  revision: number
  stats?: Record<string, number>
  jobs: JobSummary[]
  deleted_job_ids: string[]
}

export function handleWorkspaceEvent(
  queryClient: QueryClient,
  event: MessageEvent,
  workspaceId: string,
  statsOnly: boolean,
  scheduleJobRefresh: () => void,
  loadSnapshot: () => void,
  refreshStats: () => void,
  refreshCatalog?: () => void,
  scheduleCatalogRefresh?: () => void
): void {
  if (!event.data || event.data.startsWith(':heartbeat')) return
  try {
    const payload = JSON.parse(event.data) as BaseEventPayload
    if (payload.workspace_id !== workspaceId) return
    if (payload.stats) {
      mergeWorkspaceEventStats(queryClient, workspaceId, payload.stats)
    }
    if (payload.type === 'job_patch_batch') {
      if (statsOnly) return
      const patch = JSON.parse(event.data) as JobPatchBatchPayload
      useJobStore
        .getState()
        .applyJobPatchBatch(
          workspaceId,
          patch.revision,
          patch.jobs,
          patch.deleted_job_ids || []
        )
      scheduleJobRefresh()
      return
    }
    if (payload.type === 'job_label_catalog_changed') {
      if (scheduleCatalogRefresh) {
        scheduleCatalogRefresh()
      } else {
        void queryClient.invalidateQueries({
          queryKey: queryKeys.jobLabels(workspaceId),
        })
        scheduleJobRefresh()
      }
      return
    }
    if (payload.type === 'resync_required') {
      refreshCatalog?.()
      if (statsOnly) {
        refreshStats()
      } else {
        loadSnapshot()
      }
      return
    }
    if (payload.type === 'job_updated') {
      scheduleJobRefresh()
    }
  } catch {
    // ignore invalid payloads
  }
}

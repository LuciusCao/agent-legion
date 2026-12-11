import { batchPauseJobs, batchResumeJobs } from '../../../api/jobBatchPauseApi'
import { isJobBatchAccepted } from '../../../api/jobBatchOperationsApi'
import { useUiStore } from '../../uiStore'
import { notifyJobBatchAccepted } from '../../taskCenterStore'
import { applyMutationResults } from './mutationResults'
import {
  refreshAfterBatchOperation,
  resolveBatchTarget,
  runBatchApproval,
} from './selectionModeState'
import type { JobState, JobStoreSet } from '../state'

type ApprovalKind = 'approve' | 'reject'

export function pauseActions(set: JobStoreSet, get: () => JobState) {
  return {
    async batchPause(workspaceId: string, reason?: string) {
      const target = resolveBatchTarget(get())
      if (!target) return { results: [] }
      set({ batchPauseLoading: true })
      try {
        const data = await batchPauseJobs(workspaceId, target, reason)
        if (isJobBatchAccepted(data)) {
          notifyJobBatchAccepted(workspaceId, data.operation)
          return data
        }
        const results = data.results ?? []
        applyMutationResults(set, results, '暂停')
        await refreshAfterBatchOperation(get, workspaceId)
        return data
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Batch pause failed'
        useUiStore.getState().showToast(message, 'error')
        throw err
      } finally {
        set({ batchPauseLoading: false })
      }
    },

    async batchResume(workspaceId: string) {
      const target = resolveBatchTarget(get())
      if (!target) return { results: [] }
      set({ batchResumeLoading: true })
      try {
        const data = await batchResumeJobs(workspaceId, target)
        if (isJobBatchAccepted(data)) {
          notifyJobBatchAccepted(workspaceId, data.operation)
          return data
        }
        const results = data.results ?? []
        applyMutationResults(set, results, '恢复')
        await refreshAfterBatchOperation(get, workspaceId)
        return data
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Batch resume failed'
        useUiStore.getState().showToast(message, 'error')
        throw err
      } finally {
        set({ batchResumeLoading: false })
      }
    },

    async batchApproval(workspaceId: string, kind: ApprovalKind, note = '') {
      set({ batchApprovalLoading: true })
      try {
        return await runBatchApproval(set, get, workspaceId, kind, note)
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Batch approval failed'
        useUiStore.getState().showToast(message, 'error')
        throw err
      } finally {
        set({ batchApprovalLoading: false })
      }
    },
  }
}

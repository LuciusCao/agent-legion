import { rerunJobsByFailure } from '../../../api/failureApi'
import { isJobBatchAccepted } from '../../../api/jobBatchOperationsApi'
import { targetBody } from '../../../api/batchTarget'
import type {
  JobRerunByFailureRequest,
  RerunByFailureInput,
} from '../../../types/failureTypes'
import { useUiStore } from '../../uiStore'
import { notifyJobBatchAccepted } from '../../taskCenterStore'
import { applyMutationResults } from './mutationResults'
import {
  refreshAfterBatchOperation,
  resolveOpTarget,
} from './selectionModeState'
import type { JobState, JobStoreSet } from '../state'

export function rerunByFailureActions(set: JobStoreSet, get: () => JobState) {
  return {
    async rerunByFailureCategory(
      workspaceId: string,
      input: RerunByFailureInput
    ) {
      const target = resolveOpTarget(get(), input.jobIds)
      if (!target) return { results: [] }
      set({ batchRerunLoading: true })
      try {
        const body: JobRerunByFailureRequest = {
          category: input.category,
          strategy: 'auto',
          ...targetBody(target),
        }
        if (input.fromNodeKey) body.from_node_key = input.fromNodeKey
        if (input.forceRecompute) body.force_recompute = true
        const data = await rerunJobsByFailure(workspaceId, body)
        // 大选择 202 受理（#946）：进度由任务中心卡片承载，跳过一次性 toast。
        if (isJobBatchAccepted(data)) {
          notifyJobBatchAccepted(workspaceId, data.operation)
          return data
        }
        const results = data.results ?? []
        // rerun_nodes 在本端点是「实际重跑的节点 key 列表」（string[]）；
        // upgrade-workflow 的数量统计走 kept_node_count / rerun_node_count。
        const hasUpstreamRerun = results.some(
          (r) =>
            r.node_key != null &&
            (r.rerun_nodes ?? []).some((node) => node !== r.node_key)
        )
        applyMutationResults(
          set,
          results,
          '重跑',
          hasUpstreamRerun ? '，含上游节点重跑' : ''
        )
        await refreshAfterBatchOperation(get, workspaceId)
        return data
      } catch (err) {
        const message =
          err instanceof Error ? err.message : 'Rerun by failure failed'
        useUiStore.getState().showToast(message, 'error')
        throw err
      } finally {
        set({ batchRerunLoading: false })
      }
    },
  }
}

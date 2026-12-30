import { useQuery, useQueryClient } from '@tanstack/react-query'
import { previewBatchRerunJobs } from '../../api/jobRerunPreviewApi'
import type { BatchRerunPreviewResult } from '../../types/jobTypes'
import { hasFreshMemoizationEligibility } from './memoizationPreviewEligibility'
import type { FailureCategoryState } from './useFailureCategories'
import type { JobSummary } from '../../types'

export function useJobRerunMemoizationPreview({
  workspaceId,
  open,
  failedMode,
  effectiveNodeKey,
  failure,
  jobs,
  allowFailedNodeMode,
  runnableJobs,
  failedJobs,
}: {
  workspaceId: string | undefined
  open: boolean
  failedMode: boolean
  effectiveNodeKey: string | null
  failure: FailureCategoryState
  jobs: JobSummary[]
  allowFailedNodeMode: boolean
  runnableJobs: JobSummary[]
  failedJobs: JobSummary[]
}) {
  const queryClient = useQueryClient()
  const legacyAllFailures = failedMode && failure.selection === 'all'
  const nodeRerunJobs = allowFailedNodeMode ? runnableJobs : jobs
  const jobIds = (failedMode ? failedJobs : nodeRerunJobs).map((job) => job.id)
  const enabled =
    open &&
    !!workspaceId &&
    !legacyAllFailures &&
    jobIds.length > 0 &&
    (failedMode || !!effectiveNodeKey)
  const mode = failedMode
    ? {
        failureCategory: failure.selection,
        fromNodeKey: failure.fromNodeKey ?? undefined,
      }
    : { nodeKey: effectiveNodeKey ?? '' }
  const queryKey = ['job-rerun-memoization-preview', workspaceId, jobIds, mode]
  const query = useQuery({
    queryKey,
    queryFn: () => previewBatchRerunJobs(workspaceId!, { jobIds }, mode),
    enabled,
    staleTime: 0,
  })
  const canSubmitForceRecompute = () => {
    if (!enabled) return false
    const current = queryClient.getQueryState<BatchRerunPreviewResult>(queryKey)
    return hasFreshMemoizationEligibility({
      data: current?.data,
      status: current?.status ?? 'pending',
      fetchStatus: current?.fetchStatus ?? 'fetching',
      isPlaceholderData: query.isPlaceholderData,
    })
  }
  return {
    memoizationAvailable: enabled && hasFreshMemoizationEligibility(query),
    canSubmitForceRecompute,
    legacyAllFailures,
  }
}

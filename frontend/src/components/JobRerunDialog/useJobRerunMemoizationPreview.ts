import { useQuery } from '@tanstack/react-query'
import { previewBatchRerunJobs } from '../../api/jobRerunPreviewApi'
import type { FailureCategoryState } from './useFailureCategories'
import type { JobSummary } from '../../types'

export function useJobRerunMemoizationPreview({
  workspaceId,
  open,
  failedMode,
  effectiveNodeKey,
  failure,
  runnableJobs,
  failedJobs,
}: {
  workspaceId: string | undefined
  open: boolean
  failedMode: boolean
  effectiveNodeKey: string | null
  failure: FailureCategoryState
  runnableJobs: JobSummary[]
  failedJobs: JobSummary[]
}) {
  const legacyAllFailures = failedMode && failure.selection === 'all'
  const jobIds = (failedMode ? failedJobs : runnableJobs).map((job) => job.id)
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
  const query = useQuery({
    queryKey: ['job-rerun-memoization-preview', workspaceId, jobIds, mode],
    queryFn: () => previewBatchRerunJobs(workspaceId!, { jobIds }, mode),
    enabled,
    staleTime: 0,
  })
  const memoizationAvailable = Boolean(
    (query.data?.plans ?? []).some(
      (plan) => (plan.memoize_eligible_node_keys?.length ?? 0) > 0
    )
  )
  return { memoizationAvailable, legacyAllFailures }
}

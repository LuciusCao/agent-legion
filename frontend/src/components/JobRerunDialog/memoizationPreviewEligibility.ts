import type { UseQueryResult } from '@tanstack/react-query'
import type { BatchRerunPreviewResult } from '../../types/jobTypes'

export function hasFreshMemoizationEligibility(
  query: Pick<
    UseQueryResult<BatchRerunPreviewResult>,
    'data' | 'status' | 'fetchStatus' | 'isPlaceholderData'
  >
) {
  return (
    query.status === 'success' &&
    query.fetchStatus === 'idle' &&
    !query.isPlaceholderData &&
    (query.data?.plans ?? []).some(
      (plan) => (plan.memoize_eligible_node_keys?.length ?? 0) > 0
    )
  )
}

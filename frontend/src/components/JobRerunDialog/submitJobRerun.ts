import type { JobSummary } from '../../types'
import type { JobRerunConfirmArgs } from './rerunConfirmOptions'
import {
  forceRecomputeOptions,
  nodeRerunConfirmArgs,
} from './rerunConfirmOptions'
import type { FailureCategoryState } from './useFailureCategories'

export async function submitJobRerun({
  onConfirm,
  failedMode,
  effectiveNodeKey,
  allowFailedNodeMode,
  runnableJobs,
  failure,
  memoizationAvailable,
  forceRecompute,
}: {
  onConfirm: (...args: JobRerunConfirmArgs) => void | Promise<void>
  failedMode: boolean
  effectiveNodeKey: string
  allowFailedNodeMode: boolean
  runnableJobs: JobSummary[]
  failure: FailureCategoryState
  memoizationAvailable: boolean
  forceRecompute: boolean
}) {
  const options = forceRecomputeOptions(memoizationAvailable, forceRecompute)
  if (failedMode) {
    await onConfirm(...failure.confirmArgs(options))
    return
  }
  await onConfirm(
    ...nodeRerunConfirmArgs(
      allowFailedNodeMode,
      effectiveNodeKey,
      runnableJobs,
      options
    )
  )
}

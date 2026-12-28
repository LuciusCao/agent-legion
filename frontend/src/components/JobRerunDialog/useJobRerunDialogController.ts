import type { JobSummary } from '../../types'
import type { NodeCatalog } from '../../lib/nodeCatalog'
import type { WorkflowNodesByKey } from '../../lib/workflowNodes'
import type { FailureCategoryContext } from './useFailureCategories'
import { useFailureCategories } from './useFailureCategories'
import { useJobRerunDialog } from './useJobRerunDialog'
import { useJobRerunDialogSafety } from './useJobRerunDialogSafety'
import { useJobRerunMemoizationPreview } from './useJobRerunMemoizationPreview'

export function useJobRerunDialogController({
  open,
  jobs,
  workspaceId,
  workflowDefinition,
  workflowNodesByKey,
  failureContext,
}: {
  open: boolean
  jobs: JobSummary[]
  workspaceId?: string
  workflowDefinition?: NodeCatalog | null
  workflowNodesByKey?: WorkflowNodesByKey | null
  failureContext?: FailureCategoryContext
}) {
  const dialog = useJobRerunDialog({
    jobs,
    workflowDefinition,
    workflowNodesByKey,
  })
  const failure = useFailureCategories(
    dialog.failedMode,
    failureContext,
    dialog.failedJobs
  )
  const safety = useJobRerunDialogSafety(open)
  const { memoizationAvailable, canSubmitForceRecompute } =
    useJobRerunMemoizationPreview({
      workspaceId:
        workspaceId ?? failureContext?.workspaceId ?? workflowDefinition?.key,
      open,
      failedMode: dialog.failedMode,
      effectiveNodeKey: dialog.effectiveNodeKey,
      failure,
      runnableJobs: dialog.runnableJobs,
      failedJobs: dialog.failedJobs,
    })
  return {
    ...dialog,
    ...safety,
    failure,
    memoizationAvailable,
    canSubmitForceRecompute,
  }
}

import { useState } from 'react'
import { Dialog } from '@mui/material'
import type { JobSummary } from '../../types'
import type { NodeCatalog } from '../../lib/nodeCatalog'
import { type WorkflowNodesByKey } from '../../lib/workflowNodes'
import { useJobRerunDialogController } from './useJobRerunDialogController'
import type {
  FailureCategoryContext,
  JobRerunConfirmArgs,
  JobRerunRequestOptions,
} from './useFailureCategories'
import { JobRerunDialogContent } from './JobRerunDialogContent'
import { submitJobRerun } from './submitJobRerun'

export type { JobRerunConfirmArgs, JobRerunRequestOptions, WorkflowNodesByKey }

export type JobRerunDialogProps = {
  open: boolean
  jobs: JobSummary[]
  workspaceId?: string
  workflowDefinition?: NodeCatalog | null
  workflowNodesByKey?: WorkflowNodesByKey | null
  itemLabel?: string
  allowFailedNodeMode?: boolean
  failureContext?: FailureCategoryContext
  onConfirm: (...args: JobRerunConfirmArgs) => void | Promise<void>
  onClose: () => void
}

export function JobRerunDialog({
  open,
  jobs,
  workspaceId,
  workflowDefinition,
  workflowNodesByKey,
  itemLabel = '任务',
  allowFailedNodeMode = false,
  failureContext,
  onConfirm,
  onClose,
}: JobRerunDialogProps) {
  const controller = useJobRerunDialogController({
    open,
    jobs,
    workspaceId,
    workflowDefinition,
    workflowNodesByKey,
    failureContext,
    allowFailedNodeMode,
  })
  const {
    failedMode,
    effectiveNodeKey,
    failure,
    runnableJobs,
    fullScreen,
    canSubmitForceRecompute,
  } = controller

  const [loading, setLoading] = useState(false)

  if (!open) return null

  const handleConfirm = async () => {
    if (!failedMode && !effectiveNodeKey) return
    setLoading(true)
    try {
      await submitJobRerun({
        onConfirm,
        failedMode,
        effectiveNodeKey: effectiveNodeKey!,
        allowFailedNodeMode,
        runnableJobs,
        failure,
        canSubmitForceRecompute,
        forceRecompute: controller.forceRecompute,
      })
    } catch {
      // Keep the dialog open on failure; the store already surfaced a toast.
      return
    } finally {
      setLoading(false)
    }
    onClose()
  }

  const canConfirm = failedMode
    ? failure.canConfirm
    : !!effectiveNodeKey && (!allowFailedNodeMode || runnableJobs.length > 0)

  return (
    <Dialog
      open
      onClose={onClose}
      fullScreen={fullScreen}
      aria-labelledby="job-rerun-dialog-title"
      TransitionProps={{
        onEntered: () => {
          document.getElementById('job-rerun-dialog-title')?.focus()
        },
      }}
      PaperProps={{
        sx: {
          minWidth: 0,
          maxWidth: '760px',
          width: 'min(760px, 92vw)',
        },
      }}
    >
      <JobRerunDialogContent
        {...controller}
        jobs={jobs}
        workflowDefinition={workflowDefinition}
        workflowNodesByKey={workflowNodesByKey}
        itemLabel={itemLabel}
        allowFailedNodeMode={allowFailedNodeMode}
        canConfirm={canConfirm}
        loading={loading}
        forceRecompute={
          controller.memoizationAvailable && controller.forceRecompute
        }
        onConfirm={handleConfirm}
        onClose={onClose}
      />
    </Dialog>
  )
}

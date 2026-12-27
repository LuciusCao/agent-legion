import { useState } from 'react'
import { Dialog } from '@mui/material'
import type { JobSummary } from '../../types'
import type { NodeCatalog } from '../../lib/nodeCatalog'
import { type WorkflowNodesByKey } from '../../lib/workflowNodes'
import { useJobRerunDialog } from './useJobRerunDialog'
import { useFailureCategories } from './useFailureCategories'
import type {
  FailureCategoryContext,
  JobRerunConfirmArgs,
  JobRerunRequestOptions,
} from './useFailureCategories'
import { JobRerunDialogContent } from './JobRerunDialogContent'
import { useJobRerunDialogSafety } from './useJobRerunDialogSafety'
import { withRerunOptions } from './rerunConfirmOptions'

export type { JobRerunConfirmArgs, JobRerunRequestOptions, WorkflowNodesByKey }

export type JobRerunDialogProps = {
  open: boolean
  jobs: JobSummary[]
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
  workflowDefinition,
  workflowNodesByKey,
  itemLabel = '任务',
  allowFailedNodeMode = false,
  failureContext,
  onConfirm,
  onClose,
}: JobRerunDialogProps) {
  const {
    setSelectedNodeKey,
    failedMode,
    setFailedMode,
    effectiveNodeKey,
    failedJobs,
    nonFailedJobs,
    excluded,
    runnableJobs,
    notStartedJobs,
    runningJobs,
  } = useJobRerunDialog({ jobs, workflowDefinition, workflowNodesByKey })
  const failure = useFailureCategories(failedMode, failureContext, failedJobs)

  const [loading, setLoading] = useState(false)
  const { forceRecompute, setForceRecompute, fullScreen } =
    useJobRerunDialogSafety(open)
  const memoizationAvailable = jobs.some((job) =>
    job.node_summaries?.some((node) => node.memoize === true)
  )

  if (!open) return null

  const handleConfirm = async () => {
    if (!failedMode && !effectiveNodeKey) return
    const options =
      memoizationAvailable && forceRecompute
        ? { forceRecompute: true }
        : undefined
    setLoading(true)
    try {
      if (failedMode) {
        await onConfirm(...failure.confirmArgs(options))
      } else {
        const args: JobRerunConfirmArgs = allowFailedNodeMode
          ? [effectiveNodeKey, false, runnableJobs.map((job) => job.id)]
          : [effectiveNodeKey, false]
        await onConfirm(...withRerunOptions(args, options))
      }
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
        jobs={jobs}
        workflowDefinition={workflowDefinition}
        workflowNodesByKey={workflowNodesByKey}
        itemLabel={itemLabel}
        allowFailedNodeMode={allowFailedNodeMode}
        failedMode={failedMode}
        setFailedMode={setFailedMode}
        effectiveNodeKey={effectiveNodeKey}
        setSelectedNodeKey={setSelectedNodeKey}
        failedJobs={failedJobs}
        nonFailedJobs={nonFailedJobs}
        excluded={excluded}
        runnableJobs={runnableJobs}
        notStartedJobs={notStartedJobs}
        runningJobs={runningJobs}
        failure={failure}
        canConfirm={canConfirm}
        loading={loading}
        memoizationAvailable={memoizationAvailable}
        forceRecompute={memoizationAvailable && forceRecompute}
        setForceRecompute={setForceRecompute}
        onConfirm={handleConfirm}
        onClose={onClose}
      />
    </Dialog>
  )
}

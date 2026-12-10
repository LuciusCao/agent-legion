import type { JobSummary, UpgradeMode } from '../../types'
import { BatchUpgradeDialog } from '../BatchUpgradeDialog'
import { JobAllMatchingUpgradeDialog } from './JobAllMatchingUpgradeDialog'

export type JobUpgradeWorkflowDialogsProps = {
  open: boolean
  allMatching: boolean
  count: number
  countKnown: boolean
  confirmDisabled: boolean
  jobs: JobSummary[]
  itemLabel?: string
  loading?: boolean
  onClose: () => void
  onUpgradeWorkflow?: (
    jobIds?: string[],
    mode?: UpgradeMode
  ) => void | Promise<void>
}

export function JobUpgradeWorkflowDialogs({
  open,
  allMatching,
  count,
  countKnown,
  confirmDisabled,
  jobs,
  itemLabel = '任务',
  loading = false,
  onClose,
  onUpgradeWorkflow,
}: JobUpgradeWorkflowDialogsProps) {
  if (!onUpgradeWorkflow) return null
  if (allMatching) {
    return (
      <JobAllMatchingUpgradeDialog
        open={open}
        count={count}
        countKnown={countKnown}
        confirmDisabled={confirmDisabled}
        onClose={onClose}
        onConfirm={(mode) => onUpgradeWorkflow(undefined, mode)}
      />
    )
  }
  return (
    <BatchUpgradeDialog
      open={open}
      jobs={jobs.map((job) => ({
        id: job.id,
        name: job.title || job.source_id || job.id,
        status: job.status,
        isWorkflowOutdated: job.is_workflow_outdated ?? false,
      }))}
      itemLabel={itemLabel}
      loading={loading}
      onClose={onClose}
      onConfirm={async (jobIds, mode) => {
        await onUpgradeWorkflow(jobIds, mode)
        onClose()
      }}
    />
  )
}

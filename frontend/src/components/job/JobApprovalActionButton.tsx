import { Button, Tooltip } from '@mui/material'
import { canApproveJob } from '../jobActionEligibility'
import { LabeledIconButton } from '../LabeledIconButton'
import type { JobActionBarProps } from './JobActionBar'
import styles from './JobActionBarBatch.module.css'

type Props = { reason: string; onOpen: () => void }
type SingleProps = Pick<JobActionBarProps, 'jobs' | 'loading'> & {
  onOpenApproval?: () => void
}

export function JobApprovalActionButton({
  jobs,
  loading,
  onOpenApproval,
}: SingleProps) {
  if (!onOpenApproval || !jobs.some((job) => canApproveJob(job))) return null
  return (
    <LabeledIconButton
      icon="pending_actions"
      label="审批"
      color="secondary"
      disabled={loading}
      onClick={onOpenApproval}
    />
  )
}

export function JobBatchApprovalButton({ reason, onOpen }: Props) {
  return (
    <Tooltip title={reason} describeChild>
      <span
        role="group"
        aria-label="批量审批操作"
        tabIndex={reason ? 0 : -1}
        className={styles.approvalAction}
      >
        <Button
          variant="outlined"
          disabled={reason !== ''}
          onClick={onOpen}
          fullWidth
        >
          批量审批
        </Button>
      </span>
    </Tooltip>
  )
}

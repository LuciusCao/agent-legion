import { Button, Tooltip } from '@mui/material'
import { canApproveJob } from '../jobActionEligibility'
import { LabeledIconButton } from '../LabeledIconButton'
import type { JobActionBarProps } from './JobActionBar'

type Props = Pick<JobActionBarProps, 'onApproval'> & { reason: string }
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

export function JobBatchApprovalButtons({ reason, onApproval }: Props) {
  return (
    <Tooltip title={reason} describeChild>
      <span
        role="group"
        aria-label="批量审批操作"
        tabIndex={reason ? 0 : -1}
        style={{ display: 'flex', gap: 8 }}
      >
        {(['approve', 'reject'] as const).map((kind) => (
          <Button
            key={kind}
            variant="outlined"
            color={kind === 'reject' ? 'error' : 'primary'}
            disabled={reason !== ''}
            onClick={() => onApproval?.(kind)}
          >
            {kind === 'approve' ? '通过' : '终止'}
          </Button>
        ))}
      </span>
    </Tooltip>
  )
}

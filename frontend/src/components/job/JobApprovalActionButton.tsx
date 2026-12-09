import type { JobSummary } from '../../types'
import { Button, Tooltip } from '@mui/material'
import { canApproveJob } from '../jobActionEligibility'
import { LabeledIconButton } from '../LabeledIconButton'
import type { ApprovalBatchKind } from '../../api/jobApprovalApi'

type Props = {
  reason: string
  onOpenApproval: (kind: ApprovalBatchKind) => void
}

export function JobApprovalActionButton({
  jobs,
  loading,
  onOpenApproval,
}: {
  jobs: JobSummary[]
  loading: boolean
  onOpenApproval?: () => void
}) {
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

export function JobBatchApprovalButtons({ reason, onOpenApproval }: Props) {
  return (
    <Tooltip title={reason}>
      <span style={{ display: 'flex', gap: 8 }}>
        {(['approve', 'reject'] as const).map((kind) => (
          <Button
            key={kind}
            variant="outlined"
            color={kind === 'reject' ? 'error' : 'primary'}
            disabled={reason !== ''}
            onClick={() => onOpenApproval(kind)}
          >
            {kind === 'approve' ? '通过' : '终止'}
          </Button>
        ))}
      </span>
    </Tooltip>
  )
}

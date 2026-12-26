import { Button } from '@mui/material'
import type { JobActionBarProps } from './JobActionBar'
import type { JobActionDisabled } from '../jobActionEligibility'
import { canContinueJob } from '../jobActionEligibility'

type JobActionBarSingleActionsProps = Pick<
  JobActionBarProps,
  'jobs' | 'onContinue' | 'onPackage' | 'onClearPacked' | 'onDelete'
> & {
  disabled: JobActionDisabled
  onRunToOpen: () => void
}

export function JobActionBarSingleActions({
  jobs,
  disabled,
  onRunToOpen,
  onContinue,
  onPackage,
  onClearPacked,
  onDelete,
}: JobActionBarSingleActionsProps) {
  return (
    <>
      <Button
        variant="outlined"
        onClick={onRunToOpen}
        disabled={disabled.runTo}
      >
        运行到
      </Button>
      {jobs.some((job) => canContinueJob(job)) && (
        <Button
          variant="outlined"
          onClick={onContinue}
          disabled={disabled.continue}
        >
          继续完整流程
        </Button>
      )}
      <Button
        variant="outlined"
        onClick={() => void onPackage()}
        disabled={disabled.package}
      >
        打包
      </Button>
      {onClearPacked && (
        <Button
          variant="outlined"
          onClick={onClearPacked}
          disabled={disabled.clearPacked}
        >
          清空打包状态
        </Button>
      )}
      <Button
        variant="outlined"
        color="error"
        onClick={onDelete}
        disabled={disabled.delete}
      >
        删除
      </Button>
    </>
  )
}

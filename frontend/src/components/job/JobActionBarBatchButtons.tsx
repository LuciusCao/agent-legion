import { useState } from 'react'
import { Button, Tooltip } from '@mui/material'
import type { JobActionBarProps } from './JobActionBar'
import { JobActionBarUpgrade } from './JobActionBarUpgrade'
import { JobAllMatchingUpgradeDialog } from './JobAllMatchingUpgradeDialog'

type RunToProps = {
  disabled: boolean
  allMatching: boolean
  onOpen: () => void
}

export function JobRunToAction({ disabled, allMatching, onOpen }: RunToProps) {
  return (
    <Tooltip title={allMatching ? '全量选择模式下不可用' : ''}>
      <span>
        <Button variant="outlined" onClick={onOpen} disabled={disabled}>
          运行到
        </Button>
      </span>
    </Tooltip>
  )
}

export interface JobActionBarBatchButtonsProps {
  allMatching: boolean
  allMatchingCount: number
  jobs: JobActionBarProps['jobs']
  itemLabel: string
  loading: boolean
  onUpgradeWorkflow?: JobActionBarProps['onUpgradeWorkflow']
  onPause?: () => void | Promise<void>
  onResume?: () => void | Promise<void>
}

/** Batch-mode leading actions: workflow upgrade plus execution pause/resume. */
export function JobActionBarBatchButtons({
  allMatching,
  allMatchingCount,
  jobs,
  itemLabel,
  loading,
  onUpgradeWorkflow,
  onPause,
  onResume,
}: JobActionBarBatchButtonsProps) {
  const [upgradeOpen, setUpgradeOpen] = useState(false)
  const pauseDisabled =
    loading || (allMatching ? allMatchingCount : jobs.length) === 0
  return (
    <>
      {allMatching ? (
        <Button
          variant="outlined"
          onClick={() => setUpgradeOpen(true)}
          disabled={loading || allMatchingCount === 0 || !onUpgradeWorkflow}
        >
          升级 workflow
        </Button>
      ) : (
        <JobActionBarUpgrade
          jobs={jobs}
          itemLabel={itemLabel}
          loading={loading}
          onUpgradeWorkflow={onUpgradeWorkflow}
        />
      )}
      {onPause && (
        <Button variant="outlined" onClick={onPause} disabled={pauseDisabled}>
          暂停
        </Button>
      )}
      {onResume && (
        <Button variant="outlined" onClick={onResume} disabled={pauseDisabled}>
          恢复
        </Button>
      )}
      {allMatching && (
        <JobAllMatchingUpgradeDialog
          open={upgradeOpen}
          count={allMatchingCount}
          onClose={() => setUpgradeOpen(false)}
          onConfirm={(mode) => onUpgradeWorkflow?.(undefined, mode)}
        />
      )}
    </>
  )
}

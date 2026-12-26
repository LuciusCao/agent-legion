import { useState } from 'react'
import { Button, Divider, ListItemText, Menu, MenuItem } from '@mui/material'
import { ArrowDropDown, MoreVert } from '@mui/icons-material'
import type { JobActionBarProps } from './JobActionBar'
import type { JobActionDisabled } from '../jobActionEligibility'
import { canUpgradeJob } from '../canUpgradeJob'
import { JobUpgradeWorkflowDialogs } from './JobActionBarUpgrade'
import { useCreateReleasePackageDialog } from '../packages/useCreateReleasePackageDialog'
import styles from './JobActionBarBatch.module.css'

type JobActionBarMoreMenuProps = {
  jobs: JobActionBarProps['jobs']
  itemLabel: string
  loading: boolean
  allMatching: boolean
  allMatchingCount: number
  allMatchingCountKnown: boolean | null | undefined
  allMatchingJobsLoaded: boolean | null | undefined
  selectedCount: number
  disabled: JobActionDisabled
  onRunToOpen: () => void
  onPackage: JobActionBarProps['onPackage']
  onClearPacked: JobActionBarProps['onClearPacked']
  onDelete: JobActionBarProps['onDelete']
  onUpgradeWorkflow: JobActionBarProps['onUpgradeWorkflow']
}

export function JobActionBarMoreMenu({
  jobs,
  itemLabel,
  loading,
  allMatching,
  allMatchingCount,
  allMatchingCountKnown,
  allMatchingJobsLoaded,
  selectedCount,
  disabled,
  onRunToOpen,
  onPackage,
  onClearPacked,
  onDelete,
  onUpgradeWorkflow,
}: JobActionBarMoreMenuProps) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  const [upgradeOpen, setUpgradeOpen] = useState(false)
  const packageCreation = useCreateReleasePackageDialog({
    count: allMatching ? allMatchingCount : selectedCount,
    onPackage,
  })
  const open = anchor !== null
  const close = () => setAnchor(null)
  const empty = allMatching
    ? allMatchingJobsLoaded === true && allMatchingCount === 0
    : selectedCount === 0
  const unknownEmpty =
    allMatching && allMatchingCountKnown === false && allMatchingCount === 0
  const upgradeDisabled = allMatching
    ? loading || empty || unknownEmpty || !onUpgradeWorkflow
    : loading ||
      empty ||
      !onUpgradeWorkflow ||
      !jobs.some((job) => canUpgradeJob(job))

  return (
    <>
      <Button
        variant="outlined"
        className={styles.mainAction}
        startIcon={<MoreVert />}
        endIcon={<ArrowDropDown />}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? 'job-batch-more-menu' : undefined}
        disabled={empty}
        onClick={(event) => setAnchor(event.currentTarget)}
      >
        更多
      </Button>
      <Menu
        id="job-batch-more-menu"
        anchorEl={anchor}
        open={open}
        onClose={close}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
        transformOrigin={{ vertical: 'top', horizontal: 'right' }}
      >
        <MenuItem
          disabled={upgradeDisabled}
          onClick={() => {
            close()
            setUpgradeOpen(true)
          }}
        >
          <ListItemText primary="升级 workflow" />
        </MenuItem>
        <MenuItem
          disabled={disabled.runTo}
          onClick={() => {
            close()
            onRunToOpen()
          }}
        >
          <ListItemText
            primary="运行到"
            secondary={
              allMatching ? '跨页筛选时不可用；请改为逐项选择' : undefined
            }
          />
        </MenuItem>
        <MenuItem
          disabled={disabled.package}
          onClick={() => {
            close()
            packageCreation.open()
          }}
        >
          <ListItemText primary="打包" />
        </MenuItem>
        {onClearPacked && (
          <MenuItem
            disabled={disabled.clearPacked}
            onClick={() => {
              close()
              void onClearPacked()
            }}
          >
            <ListItemText primary="清空打包状态" />
          </MenuItem>
        )}
        <Divider />
        <MenuItem
          disabled={disabled.delete}
          sx={{ color: 'error.main' }}
          onClick={() => {
            close()
            void onDelete()
          }}
        >
          <ListItemText
            primary="删除"
            secondary="删除任务及本地处理产物，需再次确认"
          />
        </MenuItem>
      </Menu>
      {packageCreation.element}
      <JobUpgradeWorkflowDialogs
        open={upgradeOpen}
        allMatching={allMatching}
        count={allMatchingCount}
        countKnown={allMatchingCountKnown !== false}
        confirmDisabled={unknownEmpty}
        jobs={jobs}
        itemLabel={itemLabel}
        loading={loading}
        onClose={() => setUpgradeOpen(false)}
        onUpgradeWorkflow={onUpgradeWorkflow}
      />
    </>
  )
}

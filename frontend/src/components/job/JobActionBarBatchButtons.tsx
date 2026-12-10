import { useState } from 'react'
import { Button, ButtonGroup } from '@mui/material'
import { ArrowDropDown } from '@mui/icons-material'
import type { BatchExecutionModel } from './jobBatchExecutionModel'
import { JobBatchExecutionMenu } from './JobBatchExecutionMenu'
import styles from './JobActionBarBatch.module.css'

export interface JobActionBarBatchButtonsProps {
  model: BatchExecutionModel
  onPause?: () => void | Promise<void>
  onResume?: () => void | Promise<void>
}

export function JobActionBarBatchButtons({
  model,
  onPause,
  onResume,
}: JobActionBarBatchButtonsProps) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null)
  if (!onPause && !onResume) return null
  const open = anchor !== null
  const mainHandler = model.mainKind === 'pause' ? onPause : onResume

  return (
    <>
      <ButtonGroup
        variant="outlined"
        className={`${styles.splitButton} ${model.split ? '' : styles.singleExecution}`}
        aria-label="暂停或恢复"
      >
        <Button
          onClick={mainHandler}
          disabled={model.disabled || !mainHandler}
          aria-describedby="job-batch-action-hint"
        >
          {model.label}
        </Button>
        {model.split && (
          <Button
            size="small"
            aria-label="展开暂停或恢复选项"
            aria-haspopup="menu"
            aria-expanded={open}
            aria-controls={open ? 'batch-execution-menu' : undefined}
            disabled={model.disabled}
            onClick={(event) => setAnchor(event.currentTarget)}
          >
            <ArrowDropDown />
          </Button>
        )}
      </ButtonGroup>
      <JobBatchExecutionMenu
        anchor={anchor}
        model={model}
        onClose={() => setAnchor(null)}
        onPause={onPause}
        onResume={onResume}
      />
    </>
  )
}

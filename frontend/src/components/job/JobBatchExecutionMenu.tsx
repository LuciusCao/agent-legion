import { ListItemText, Menu, MenuItem } from '@mui/material'
import type { BatchExecutionModel } from './jobBatchExecutionModel'
import styles from './JobActionBarBatch.module.css'

type JobBatchExecutionMenuProps = {
  anchor: HTMLElement | null
  model: BatchExecutionModel
  onClose: () => void
  onPause?: () => void | Promise<void>
  onResume?: () => void | Promise<void>
}

export function JobBatchExecutionMenu({
  anchor,
  model,
  onClose,
  onPause,
  onResume,
}: JobBatchExecutionMenuProps) {
  const pauseCount = model.eligibilityKnown
    ? `${model.pauseCount} 项`
    : '服务端判定'
  const resumeCount = model.eligibilityKnown
    ? `${model.resumeCount} 项`
    : '服务端判定'
  return (
    <Menu
      id="batch-execution-menu"
      anchorEl={anchor}
      open={anchor !== null}
      onClose={onClose}
      anchorOrigin={{ vertical: 'bottom', horizontal: 'right' }}
      transformOrigin={{ vertical: 'top', horizontal: 'right' }}
    >
      <MenuItem
        disabled={
          model.disabled ||
          !onPause ||
          (model.eligibilityKnown && model.pauseCount === 0)
        }
        onClick={() => {
          onClose()
          void onPause?.()
        }}
      >
        <ListItemText
          primary={
            <span className={styles.menuTitle}>
              <span>暂停可暂停项</span>
              <span>{pauseCount}</span>
            </span>
          }
          secondary="其余任务由服务端逐项跳过并记录原因"
        />
      </MenuItem>
      <MenuItem
        disabled={
          model.disabled ||
          !onResume ||
          (model.eligibilityKnown && model.resumeCount === 0)
        }
        onClick={() => {
          onClose()
          void onResume?.()
        }}
      >
        <ListItemText
          primary={
            <span className={styles.menuTitle}>
              <span>恢复已暂停项</span>
              <span>{resumeCount}</span>
            </span>
          }
          secondary="状态已变化或需继续完整流程的任务不会被强行恢复"
        />
      </MenuItem>
    </Menu>
  )
}

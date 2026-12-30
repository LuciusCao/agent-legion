import { Button, DialogActions } from '@mui/material'
import type { FailureCategoryState } from './useFailureCategories'

export type JobRerunDialogActionsProps = {
  failedMode: boolean
  failure: FailureCategoryState
  allowFailedNodeMode: boolean
  runnableCount: number
  itemLabel: string
  canConfirm: boolean
  loading: boolean
  forceRecompute: boolean
  onConfirm: () => void | Promise<void>
  onClose: () => void
}

/** 重跑对话框底部按钮行：取消 + 确认（文案随选择模式变化）。 */
export function JobRerunDialogActions({
  failedMode,
  failure,
  allowFailedNodeMode,
  runnableCount,
  itemLabel,
  canConfirm,
  loading,
  forceRecompute,
  onConfirm,
  onClose,
}: JobRerunDialogActionsProps) {
  const defaultLabel = failedMode
    ? failure.confirmLabel
    : allowFailedNodeMode
      ? `重跑 ${runnableCount} 个${itemLabel}`
      : '确认重跑'
  const confirmLabel = forceRecompute
    ? `重新计算 · ${defaultLabel}`
    : defaultLabel
  return (
    <DialogActions
      sx={{
        px: { xs: 2, sm: 1 },
        py: { xs: 1.5, sm: 1 },
        flexDirection: { xs: 'column-reverse', sm: 'row' },
        alignItems: { xs: 'stretch', sm: 'center' },
        gap: 1,
        '& > :not(style) ~ :not(style)': {
          ml: { xs: 0, sm: 1 },
        },
        '& .MuiButton-root': {
          minHeight: 44,
          whiteSpace: 'normal',
        },
      }}
    >
      <Button variant="text" type="button" onClick={onClose} disabled={loading}>
        取消
      </Button>
      <Button
        variant="contained"
        onClick={onConfirm}
        disabled={!canConfirm || loading}
      >
        {confirmLabel}
      </Button>
    </DialogActions>
  )
}

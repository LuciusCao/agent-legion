import type { ReactNode } from 'react'
import { Dialog, DialogContent, DialogTitle } from '@mui/material'
import { ConfirmDialogActions } from './ConfirmDialogActions'
import { useConfirmDialogSubmit } from './useConfirmDialogSubmit'

export interface ConfirmDialogProps {
  open: boolean
  title: string
  children: ReactNode
  confirmLabel?: string
  confirmColor?: 'primary' | 'error'
  /** 提交在途时确认按钮的文案（默认「删除中...」）。 */
  busyLabel?: string
  busy?: boolean
  confirmDisabled?: boolean
  cancelLabel?: string
  onClose: () => void
  onConfirm: () => void | Promise<void>
  onExited?: () => void
}

/**
 * Shared action confirm dialog (MUI), replacing native window.confirm;
 * mirrors BatchDeleteDialog's busy-state handling.
 */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel = '删除',
  confirmColor = 'error',
  busyLabel = '删除中...',
  busy = false,
  confirmDisabled = false,
  cancelLabel = '取消',
  onClose,
  onConfirm,
  onExited,
}: ConfirmDialogProps) {
  const { resolving, handleClose, handleConfirm } = useConfirmDialogSubmit({
    busy,
    confirmDisabled,
    onClose,
    onConfirm,
  })

  return (
    <Dialog
      open={open}
      onClose={handleClose}
      disableEscapeKeyDown={resolving}
      TransitionProps={{ onExited }}
      fullWidth
      maxWidth="sm"
      aria-labelledby="confirm-dialog-title"
    >
      <DialogTitle id="confirm-dialog-title" sx={{ overflowWrap: 'anywhere' }}>
        {title}
      </DialogTitle>
      <DialogContent sx={{ overflowWrap: 'anywhere' }}>
        {children}
      </DialogContent>
      <ConfirmDialogActions
        busy={resolving}
        cancelLabel={cancelLabel}
        confirmColor={confirmColor}
        confirmDisabled={confirmDisabled}
        confirmLabel={resolving ? busyLabel : confirmLabel}
        onClose={handleClose}
        onConfirm={() => void handleConfirm()}
      />
    </Dialog>
  )
}

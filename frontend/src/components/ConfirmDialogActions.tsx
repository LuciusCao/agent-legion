import { Button, DialogActions } from '@mui/material'

export function ConfirmDialogActions({
  busy,
  cancelLabel,
  confirmColor,
  confirmDisabled,
  confirmLabel,
  onClose,
  onConfirm,
}: {
  busy: boolean
  cancelLabel: string
  confirmColor: 'primary' | 'error'
  confirmDisabled: boolean
  confirmLabel: string
  onClose: () => void
  onConfirm: () => void
}) {
  return (
    <DialogActions
      sx={{
        flexWrap: 'wrap',
        gap: 1,
        px: { xs: 2, sm: 3 },
        pb: { xs: 2, sm: 2.5 },
        '& .MuiButton-root': {
          minHeight: { xs: 44, sm: 36 },
          flex: { xs: '1 1 0', sm: '0 0 auto' },
          whiteSpace: 'normal',
        },
      }}
    >
      <Button variant="outlined" onClick={onClose} disabled={busy}>
        {cancelLabel}
      </Button>
      <Button
        variant="contained"
        color={confirmColor}
        onClick={onConfirm}
        disabled={busy || confirmDisabled}
        autoFocus={!busy && !confirmDisabled}
        disableFocusRipple
      >
        {confirmLabel}
      </Button>
    </DialogActions>
  )
}

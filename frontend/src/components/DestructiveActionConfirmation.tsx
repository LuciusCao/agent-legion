import { useState } from 'react'
import { DialogContentText, FormControlLabel, Checkbox } from '@mui/material'
import { ConfirmDialog } from './ConfirmDialog'

export function DestructiveActionConfirmation({
  open,
  title,
  description,
  acknowledgement,
  confirmLabel,
  busy = false,
  onClose,
  onConfirm,
}: {
  open: boolean
  title: string
  description: string
  acknowledgement: string
  confirmLabel: string
  busy?: boolean
  onClose: () => void
  onConfirm: () => void | Promise<void>
}) {
  const [acknowledged, setAcknowledged] = useState(false)

  function close() {
    setAcknowledged(false)
    onClose()
  }

  return (
    <ConfirmDialog
      open={open}
      title={title}
      confirmLabel={confirmLabel}
      busyLabel="正在处理…"
      confirmColor="error"
      busy={busy}
      confirmDisabled={!acknowledged}
      onClose={close}
      onConfirm={async () => {
        await onConfirm()
        setAcknowledged(false)
      }}
    >
      <DialogContentText>{description}</DialogContentText>
      <FormControlLabel
        sx={{ mt: 2, alignItems: 'flex-start' }}
        control={
          <Checkbox
            checked={acknowledged}
            disabled={busy}
            onChange={(event) => setAcknowledged(event.target.checked)}
            sx={{ py: 0 }}
          />
        }
        label={acknowledgement}
      />
    </ConfirmDialog>
  )
}

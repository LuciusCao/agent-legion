import { useState } from 'react'
import { MenuItem } from '@mui/material'
import { DestructiveActionConfirmation } from '../../../components/DestructiveActionConfirmation'

export function useWorkflowRevisionReset(
  onReset: (() => void) | undefined,
  onCloseMenu: () => void
) {
  const [open, setOpen] = useState(false)
  return {
    resetMenuItem: (
      <MenuItem
        onClick={() => {
          onCloseMenu()
          setOpen(true)
        }}
      >
        重置为已发布版本
      </MenuItem>
    ),
    resetDialog: (
      <DestructiveActionConfirmation
        open={open}
        title="重置未发布草稿"
        description="将丢弃当前草稿的未发布修改并恢复已发布内容；历史版本会保留。"
        acknowledgement="我确认丢弃当前未发布修改，并恢复已发布内容。"
        confirmLabel="重置草稿"
        onClose={() => setOpen(false)}
        onConfirm={() => {
          onReset?.()
          setOpen(false)
        }}
      />
    ),
  }
}

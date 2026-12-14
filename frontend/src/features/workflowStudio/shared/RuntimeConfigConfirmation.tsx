import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'

export function RuntimeConfigConfirmation({
  open,
  busy,
  onClose,
  onConfirm,
}: {
  open: boolean
  busy: boolean
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  return (
    <ConfirmDialog
      open={open}
      title="保存运行配置"
      confirmLabel="保存并生效"
      busyLabel="保存中…"
      confirmColor="primary"
      busy={busy}
      onClose={onClose}
      onConfirm={onConfirm}
    >
      <DialogContentText>
        保存后，之后的新执行会立即使用这份配置并留下配置记录；不会创建 Workflow
        新版本，正在运行的任务不受影响。
      </DialogContentText>
    </ConfirmDialog>
  )
}

import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'

export function RuntimeConfigConfirmation({
  open,
  busy,
  stale = false,
  onClose,
  onConfirm,
}: {
  open: boolean
  busy: boolean
  stale?: boolean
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
      confirmDisabled={stale}
      onClose={onClose}
      onConfirm={onConfirm}
    >
      <DialogContentText>
        保存后，之后的新执行会立即使用这份配置并留下配置记录；不会创建 Workflow
        新版本，正在运行的任务不受影响。
      </DialogContentText>
      {stale && (
        <DialogContentText color="warning.main" role="alert" sx={{ mt: 1.5 }}>
          建议或当前内容已更新，本次确认已失效。请关闭后重新审阅。
        </DialogContentText>
      )}
    </ConfirmDialog>
  )
}

import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'

export function NodeCodeConfirmationDialog({
  action,
  nodeKey,
  open,
  busy,
  confirmDisabled,
  codePreview,
  latest,
  onClose,
  onConfirm,
}: {
  action: 'save' | 'publish'
  nodeKey: string
  open: boolean
  busy: boolean
  confirmDisabled?: boolean
  codePreview?: string | null
  latest?: boolean
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  const publishing = action === 'publish'
  return (
    <ConfirmDialog
      open={open}
      title={publishing ? '发布节点代码' : '保存代码草稿'}
      confirmLabel={publishing ? '发布代码' : '保存草稿'}
      busyLabel={publishing ? '发布中…' : '保存中…'}
      confirmColor="primary"
      busy={busy}
      confirmDisabled={confirmDisabled}
      onClose={onClose}
      onConfirm={onConfirm}
    >
      <DialogContentText>
        {publishing
          ? `将发布「${nodeKey}」的当前代码草稿，之后的新执行会立即使用；不会发布 Workflow 或其他节点。`
          : `将把「${nodeKey}」的当前代码保存为未发布草稿；已发布代码和运行任务都不会改变。`}
      </DialogContentText>
      {latest && (
        <DialogContentText color="warning.main" sx={{ mt: 1.5 }}>
          这份草稿刚被其他会话或编辑器更新。请核对下方最新内容，再决定是否发布。
        </DialogContentText>
      )}
      {codePreview != null && (
        <pre
          aria-label={latest ? '最新代码草稿' : '待发布代码草稿'}
          style={{
            maxHeight: 240,
            margin: '16px 0 0',
            padding: 12,
            overflow: 'auto',
            borderRadius: 6,
            background: '#f5f5f5',
            whiteSpace: 'pre-wrap',
            overflowWrap: 'anywhere',
          }}
        >
          {codePreview}
        </pre>
      )}
    </ConfirmDialog>
  )
}

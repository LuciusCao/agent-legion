import { useState } from 'react'
import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'
import styles from './StudioChatPanel.module.css'

export function WorkflowDraftSaveButton({ onApply }: { onApply: () => void }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        className={`${styles.draftButton} ${styles.draftPrimary}`}
        onClick={() => setOpen(true)}
      >
        保存 Workflow 草稿
      </button>
      <ConfirmDialog
        open={open}
        title="保存 Workflow 草稿"
        confirmLabel="保存草稿"
        busyLabel="保存中…"
        confirmColor="primary"
        onClose={() => setOpen(false)}
        onConfirm={async () => {
          onApply()
          setOpen(false)
        }}
      >
        <DialogContentText>
          将把 Agent 建议保存为当前 Workspace 的未发布 Workflow
          草稿，对应的未发布内容会按本次建议更新；不会改变已发布版本，也不会运行。
        </DialogContentText>
      </ConfirmDialog>
    </>
  )
}

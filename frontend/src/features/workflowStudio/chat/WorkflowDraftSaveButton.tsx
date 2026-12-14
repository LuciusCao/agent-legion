import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'
import { useFrozenActionConfirmation } from '../shared/useFrozenActionConfirmation'
import styles from './StudioChatPanel.module.css'

export function WorkflowDraftSaveButton({
  onApply,
  identity,
}: {
  onApply: () => void
  identity: string
}) {
  const { open, stale, openConfirmation, closeConfirmation, confirm } =
    useFrozenActionConfirmation<() => void>(identity)
  return (
    <>
      <button
        type="button"
        className={`${styles.draftButton} ${styles.draftPrimary}`}
        onClick={() => openConfirmation(onApply)}
      >
        保存 Workflow 草稿
      </button>
      <ConfirmDialog
        open={open}
        title="保存 Workflow 草稿"
        confirmLabel="保存草稿"
        busyLabel="保存中…"
        confirmColor="primary"
        confirmDisabled={stale}
        onClose={closeConfirmation}
        onConfirm={async () => {
          await confirm((apply) => apply())
        }}
      >
        <DialogContentText>
          将把 Agent 建议保存为当前 Workspace 的未发布 Workflow
          草稿，对应的未发布内容会按本次建议更新；不会改变已发布版本，也不会运行。
        </DialogContentText>
        {stale && (
          <DialogContentText color="warning.main" role="alert" sx={{ mt: 1.5 }}>
            建议或当前内容已更新，本次确认已失效。请关闭后重新审阅。
          </DialogContentText>
        )}
      </ConfirmDialog>
    </>
  )
}

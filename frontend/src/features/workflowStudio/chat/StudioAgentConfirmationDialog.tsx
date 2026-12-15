import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  actionConfirmationLabel,
  actionKindLabel,
} from './studioAgentActionRequests'
import { actionSummary } from './studioAgentActionPresentation'
import { StudioAgentActionRequestDetails } from './StudioAgentActionRequestDetails'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'

export function StudioAgentConfirmationDialog({
  request,
  homeWorkspaceId,
  open,
  busy,
  onClose,
  onConfirm,
  onRestoreFocus,
  stale = false,
  confirmationNote = null,
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
  open: boolean
  busy: boolean
  onClose: () => void
  onConfirm: () => void
  onRestoreFocus: () => void
  stale?: boolean
  confirmationNote?: string | null
}) {
  const access = useStudioWorkspaceAccess()
  const sourceId =
    request.action.kind === 'package_share_create'
      ? request.action.source_workspace_id
      : homeWorkspaceId
  return (
    <ConfirmDialog
      open={open}
      title={actionKindLabel(request)}
      confirmLabel={actionConfirmationLabel(request)}
      busyLabel="正在处理…"
      confirmColor="primary"
      busy={busy}
      confirmDisabled={stale}
      onClose={onClose}
      onConfirm={onConfirm}
      onExited={onRestoreFocus}
    >
      <DialogContentText>
        {actionSummary(
          request,
          access.nameFor(sourceId),
          access.nameFor(request.target_workspace_id)
        )}
      </DialogContentText>
      {confirmationNote && (
        <DialogContentText sx={{ mt: 1.5 }}>
          {confirmationNote}
        </DialogContentText>
      )}
      <DialogContentText sx={{ mt: 1.5 }}>
        只有你能在当前登录会话中确认；Agent 不能代替你执行。
      </DialogContentText>
      {stale && (
        <DialogContentText color="warning.main" role="alert" sx={{ mt: 1.5 }}>
          建议或操作状态已更新，本次确认已失效。请关闭后重新读取并审阅。
        </DialogContentText>
      )}
      <StudioAgentActionRequestDetails
        request={request}
        homeWorkspaceId={homeWorkspaceId}
      />
    </ConfirmDialog>
  )
}

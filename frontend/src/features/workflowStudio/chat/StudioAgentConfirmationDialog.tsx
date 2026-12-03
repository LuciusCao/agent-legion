import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
} from '@mui/material'
import LockOutlinedIcon from '@mui/icons-material/LockOutlined'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { useAuthStore } from '../../../stores/authStore'
import { actionKindLabel } from './studioAgentActionRequests'
import { StudioAgentActionRequestDetails } from './StudioAgentActionRequestDetails'
import styles from './StudioAgentActionRequest.module.css'

export function StudioAgentConfirmationDialog({
  request,
  homeWorkspaceId,
  open,
  busy,
  confirmationKey,
  onClose,
  onConfirm,
  onRestoreFocus,
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
  open: boolean
  busy: boolean
  confirmationKey?: string
  onClose: () => void
  onConfirm: () => void
  onRestoreFocus: () => void
}) {
  const user = useAuthStore((state) => state.user)
  const duplicate = request.status === 'confirmed'
  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!busy) onClose()
      }}
      disableEscapeKeyDown={busy}
      TransitionProps={{ onExited: onRestoreFocus }}
      fullWidth
      maxWidth="sm"
      aria-labelledby="studio-action-confirm-title"
      aria-describedby="studio-action-confirm-description"
    >
      <DialogTitle id="studio-action-confirm-title">
        {duplicate ? '幂等重复确认' : actionKindLabel(request)}
      </DialogTitle>
      <DialogContent>
        <DialogContentText id="studio-action-confirm-description">
          当前完整登录会话：{user?.display_name || user?.username || '当前用户'}
          。
          {duplicate
            ? ' 本次只重放同一确认幂等键并核对原结果，不创建第二份业务效果。'
            : ' 确认前会按此用户重新检查源/目标权限、payload hash 和请求版本。'}
        </DialogContentText>
        <div className={styles.dialogIdentity}>
          <LockOutlinedIcon fontSize="small" />
          Agent token 不能确认或取消；此操作只接受当前 full-session human RBAC。
        </div>
        <StudioAgentActionRequestDetails
          request={request}
          homeWorkspaceId={homeWorkspaceId}
          includeConfirmationKey
          confirmationKey={confirmationKey}
        />
      </DialogContent>
      <DialogActions className={styles.dialogActions}>
        <Button onClick={onClose} disabled={busy} variant="outlined">
          返回
        </Button>
        <Button
          onClick={onConfirm}
          disabled={busy}
          variant="contained"
          autoFocus
          startIcon={<LockOutlinedIcon />}
        >
          {busy
            ? '确认中…'
            : duplicate
              ? '再次确认（幂等）'
              : request.action.kind === 'run_create'
                ? '确认并生成计划'
                : request.action.kind === 'run_expansion_resume'
                  ? '确认并继续运行'
                  : '完整会话确认'}
        </Button>
      </DialogActions>
    </Dialog>
  )
}

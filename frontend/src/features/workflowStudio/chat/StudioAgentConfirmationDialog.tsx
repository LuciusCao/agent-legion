import { DialogContentText } from '@mui/material'
import { ConfirmDialog } from '../../../components/ConfirmDialog'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import {
  actionConfirmationLabel,
  actionKindLabel,
} from './studioAgentActionRequests'
import { StudioAgentActionRequestDetails } from './StudioAgentActionRequestDetails'
import { useStudioWorkspaceAccess } from './studioWorkspaceAccess'

function actionSummary(
  request: StudioActionRequest,
  sourceName: string,
  targetName: string
): string {
  const action = request.action
  switch (action.kind) {
    case 'package_share_create':
      return `将把「${sourceName}」的发布包 #${action.source_package_id} 分享到「${targetName}」。接收后可查看其中的任务和文件；不会修改源发布包。`
    case 'run_create':
      return `将在「${targetName}」为 ${action.items.length} 个输入条目创建运行计划。确认后先准备计划，不会直接启动这些任务。`
    case 'run_expansion_resume':
      return `将按当前预览的 ${action.items_total} 个条目继续「${targetName}」的运行；确认前会再次核对预览内容。`
    case 'release_manifest_update':
      return `将把 Agent 建议的 ${action.artifact_names.length} 个发布输出完整保存到「${targetName}」，供之后发布使用；不会直接发布 Workflow 或代码。`
    case 'release_package_create':
      return `将按当前发布清单在「${targetName}」创建不可变发布包；不会改动历史任务产物。`
    default:
      return `将把 Agent 建议的创作草稿保存到「${targetName}」；不会直接发布或运行。`
  }
}

export function StudioAgentConfirmationDialog({
  request,
  homeWorkspaceId,
  open,
  busy,
  onClose,
  onConfirm,
  onRestoreFocus,
}: {
  request: StudioActionRequest
  homeWorkspaceId: string
  open: boolean
  busy: boolean
  onClose: () => void
  onConfirm: () => void
  onRestoreFocus: () => void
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
      <DialogContentText sx={{ mt: 1.5 }}>
        只有你能在当前登录会话中确认；Agent 不能代替你执行。
      </DialogContentText>
      <StudioAgentActionRequestDetails
        request={request}
        homeWorkspaceId={homeWorkspaceId}
      />
    </ConfirmDialog>
  )
}

import type { StudioChat } from './useStudioChat'
import type { useStudioChatSessionManage } from './useStudioChatSessionManage'
import { StudioChatView } from './StudioChatView'
import { useOptionalStudioWorkspaceAccess } from './studioWorkspaceAccess'
import styles from './StudioChatWorkspace.module.css'

export function StudioChatWorkspaceView({
  chat,
  manage,
  workspaceId,
  selectedAgentId,
  onSelectAgent,
  onApplyWorkflowDraft,
  onSelectNode,
  memberMode = false,
  readOnly = false,
}: {
  chat: StudioChat
  manage: ReturnType<typeof useStudioChatSessionManage>
  workspaceId: string
  selectedAgentId: string
  onSelectAgent: (agentId: string) => void
  onApplyWorkflowDraft: (yaml: string) => void
  onSelectNode?: (nodeKey: string) => void
  memberMode?: boolean
  readOnly?: boolean
}) {
  const access = useOptionalStudioWorkspaceAccess()
  const inputLocked = access?.interactionLocked ?? false
  const chatMode = memberMode ? (readOnly ? 'viewer' : 'editor') : 'admin'
  return (
    <div className={styles.root}>
      <div className={styles.body}>
        <StudioChatView
          chat={chat}
          manage={manage}
          workspaceId={workspaceId}
          selectedAgentId={selectedAgentId}
          onSelectAgent={onSelectAgent}
          onApplyWorkflowDraft={onApplyWorkflowDraft}
          onSelectNode={onSelectNode}
          chatMode={chatMode}
          inputLocked={inputLocked}
          inputLockReason={
            access?.error
              ? 'Workspace 权限读取失败，重新加载成功后才能发送'
              : access?.switchingWorkspaceId
                ? 'Home Workspace 切换完成后即可发送'
                : access && !access.isLoading && !access.homeWorkspace
                  ? '当前创作 Workspace 无访问权限，请切换到有权限的 Workspace'
                  : 'Workspace 权限正在刷新，完成后即可发送'
          }
          newChatDisabled={
            readOnly || inputLocked || (memberMode && !access?.canChat)
          }
          onWorkspaceView={access?.enableDiscovery}
        />
      </div>
    </div>
  )
}

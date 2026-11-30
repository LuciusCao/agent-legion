import { useState } from 'react'
import { Drawer } from '@mui/material'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import type { StudioChat } from './useStudioChat'
import type { useStudioChatSessionManage } from './useStudioChatSessionManage'
import { StudioChatView } from './StudioChatView'
import { StudioWorkspaceDiscovery } from './StudioWorkspaceDiscovery'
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
  const [discoveryOpen, setDiscoveryOpen] = useState(false)
  const access = useOptionalStudioWorkspaceAccess()
  const inputLocked = access?.interactionLocked ?? false
  const chatMode = memberMode ? (readOnly ? 'viewer' : 'editor') : 'admin'
  return (
    <div className={styles.root}>
      {access && (
        <div
          className={
            memberMode
              ? `${styles.discoveryToggle} ${styles.memberToggle}`
              : styles.discoveryToggle
          }
        >
          <button
            type="button"
            aria-label="打开 Workspace 发现"
            onClick={() => {
              access.enableDiscovery()
              setDiscoveryOpen(true)
            }}
            disabled={access.activeConfirmationId !== null}
          >
            <WorkspacesOutlinedIcon fontSize="inherit" />
            Workspace
          </button>
        </div>
      )}
      <div className={styles.body}>
        {access && memberMode && (
          <div className={styles.inlineDiscovery}>
            <StudioWorkspaceDiscovery workspaceId={workspaceId} />
          </div>
        )}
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
              ? 'Workspace 发现失败，重新加载成功后才能发送'
              : 'Workspace 权限正在刷新，完成后即可发送'
          }
          newChatDisabled={
            readOnly || inputLocked || (memberMode && !access?.canChat)
          }
        />
      </div>
      {access && (
        <Drawer
          anchor="left"
          open={discoveryOpen}
          onClose={() => setDiscoveryOpen(false)}
          aria-label="Workspace 发现抽屉"
        >
          <StudioWorkspaceDiscovery
            workspaceId={workspaceId}
            variant="drawer"
            onClose={() => setDiscoveryOpen(false)}
          />
        </Drawer>
      )}
    </div>
  )
}

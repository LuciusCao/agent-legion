import { useId, useMemo, useState } from 'react'
import { Drawer } from '@mui/material'
import WorkspacesOutlinedIcon from '@mui/icons-material/WorkspacesOutlined'
import type { StudioChat } from './useStudioChat'
import type { useStudioChatSessionManage } from './useStudioChatSessionManage'
import { AgentChatPanel } from './AgentChatPanel'
import { StudioChatSessionBar } from './StudioChatSessionBar'
import { StudioChatBackgroundTasks } from './StudioChatBackgroundTasks'
import {
  StudioChatViewTabs,
  type StudioChatView as StudioChatViewKey,
} from './StudioChatViewTabs'
import { deriveStudioBackgroundTaskViews } from './studioBackgroundTaskModel'
import { StudioWorkspaceDiscovery } from './StudioWorkspaceDiscovery'
import { useOptionalStudioWorkspaceAccess } from './studioWorkspaceAccess'
import shellStyles from './AgentChatPanel.module.css'
import styles from './StudioChatView.module.css'
import workspaceStyles from './StudioChatWorkspace.module.css'

export function StudioChatView({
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
  const [view, setView] = useState<StudioChatViewKey>('chat')
  const [discoveryOpen, setDiscoveryOpen] = useState(false)
  const access = useOptionalStudioWorkspaceAccess()
  const baseId = useId()
  const background = useMemo(
    () => deriveStudioBackgroundTaskViews(chat.messages),
    [chat.messages]
  )
  const timelineChat = useMemo(
    () => ({ ...chat, messages: background.timelineMessages }),
    [chat, background.timelineMessages]
  )
  const inputLocked = access?.interactionLocked ?? false
  const newChatDisabled =
    !selectedAgentId ||
    chat.starting ||
    readOnly ||
    inputLocked ||
    (memberMode && !access?.canChat)

  function startChat() {
    if (!newChatDisabled && selectedAgentId)
      void chat.startSession(selectedAgentId)
  }

  return (
    <div className={workspaceStyles.root}>
      {access && (
        <div
          className={
            memberMode
              ? `${workspaceStyles.discoveryToggle} ${workspaceStyles.memberToggle}`
              : workspaceStyles.discoveryToggle
          }
        >
          <button
            type="button"
            aria-label="打开 Workspace 发现"
            onClick={() => setDiscoveryOpen(true)}
            disabled={access.activeConfirmationId !== null}
          >
            <WorkspacesOutlinedIcon fontSize="inherit" />
            Workspace
          </button>
        </div>
      )}
      <div className={workspaceStyles.body}>
        {access && memberMode && (
          <div className={workspaceStyles.inlineDiscovery}>
            <StudioWorkspaceDiscovery workspaceId={workspaceId} />
          </div>
        )}
        <div className={shellStyles.chatPanel}>
          <StudioChatSessionBar
            agents={chat.agents}
            sessions={chat.sessions}
            selectedAgentId={selectedAgentId}
            activeSessionId={chat.activeSessionId}
            onSelectAgent={onSelectAgent}
            onSelectSession={(sessionId) => void chat.selectSession(sessionId)}
            onNewChat={startChat}
            newChatDisabled={newChatDisabled}
            onRenameSession={readOnly ? undefined : manage.rename}
            onDeleteSession={readOnly ? undefined : manage.remove}
            archivedSessions={readOnly ? undefined : manage.archivedSessions}
            onArchiveSession={readOnly ? undefined : manage.archive}
            onUnarchiveSession={readOnly ? undefined : manage.unarchive}
            retentionDays={manage.retentionDays}
          />
          <StudioChatViewTabs
            value={view}
            taskCount={background.tasks.length}
            baseId={baseId}
            onChange={setView}
          />
          <div
            id={`${baseId}-chat-panel`}
            className={styles.conversation}
            role="tabpanel"
            aria-labelledby={`${baseId}-chat-tab`}
            hidden={view !== 'chat'}
          >
            <AgentChatPanel
              chat={timelineChat}
              workspaceId={workspaceId}
              className={styles.conversationPanel}
              showAgentConfig
              configReadOnly={memberMode}
              allowAuthoring={!memberMode}
              allowPermissionApprovals={!memberMode}
              readOnly={readOnly}
              inputLocked={inputLocked}
              inputLockReason={
                access?.error
                  ? 'Workspace 发现失败，重新加载成功后才能发送'
                  : 'Workspace 权限正在刷新，完成后即可发送'
              }
              emptyState="选择 Agent，点「＋ 新对话」开始"
              noSessionReason="先选择会话或新建对话"
              closedReason="会话已关闭或中断，点「继续对话」恢复"
              onApplyWorkflowDraft={onApplyWorkflowDraft}
              onSelectNode={onSelectNode}
            />
          </div>
          <StudioChatBackgroundTasks
            id={`${baseId}-tasks-panel`}
            labelledBy={`${baseId}-tasks-tab`}
            tasks={background.tasks}
            hidden={view !== 'tasks'}
            sessionId={chat.activeSessionId}
            hasMoreHistory={chat.hasMoreHistory && chat.messages.length > 0}
            onLoadOlderHistory={chat.loadOlderHistory}
          />
        </div>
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
            onClose={() => setDiscoveryOpen(false)}
          />
        </Drawer>
      )}
    </div>
  )
}

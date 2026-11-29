import { useState } from 'react'
import { useSettingStore } from '../../../stores/settingStore'
import { useStudioChat } from './useStudioChat'
import { useStudioContextSync } from './useStudioContextSync'
import { useStudioDraftSync } from './useStudioDraftSync'
import { useStudioChatSessionManage } from './useStudioChatSessionManage'
import { StudioChatWorkspaceView } from './StudioChatWorkspaceView'
import {
  StudioWorkspaceAccessProvider,
  useStudioWorkspaceAccess,
} from './studioWorkspaceAccess'
import shellStyles from './AgentChatPanel.module.css'

type Props = {
  onApplyWorkflowDraft: (yaml: string) => void
  onSelectNode?: (nodeKey: string) => void
  selectedNodeKey?: string | null
  definitionYaml?: string | null
  memberMode?: boolean
}

export function StudioChatPanel(props: Props) {
  const workspaceId = useSettingStore((s) => s.workspaceId) ?? undefined
  if (!workspaceId) {
    return <div className={shellStyles.emptyState}>未选择 workspace</div>
  }
  return (
    <StudioWorkspaceAccessProvider
      workspaceId={workspaceId}
      defer={!props.memberMode}
    >
      <StudioChatPanelBody {...props} workspaceId={workspaceId} />
    </StudioWorkspaceAccessProvider>
  )
}

function StudioChatPanelBody(props: Props & { workspaceId: string }) {
  const { workspaceId } = props
  const access = useStudioWorkspaceAccess()
  const chat = useStudioChat(workspaceId)
  const manage = useStudioChatSessionManage(workspaceId, chat.selectSession)
  const sessionId = chat.activeSessionId
  useStudioContextSync(
    props.memberMode ? undefined : workspaceId,
    sessionId,
    props.selectedNodeKey ?? null
  )
  useStudioDraftSync(
    props.memberMode ? undefined : workspaceId,
    sessionId,
    props.definitionYaml ?? null
  )
  const [chosenAgentId, setChosenAgentId] = useState('')
  const selectedAgentId =
    chosenAgentId !== '' &&
    chat.agents.some((agent) => agent.id === chosenAgentId)
      ? chosenAgentId
      : (chat.agents[0]?.id ?? '')
  const readOnly = props.memberMode && access.homeRole === 'viewer'

  if (chat.agentsError) {
    return (
      <div className={shellStyles.emptyState}>
        Agent 列表加载失败，请稍后重试
      </div>
    )
  }
  if (!chat.agentsLoading && chat.agents.length === 0) {
    return (
      <div className={shellStyles.emptyState}>
        未检测到可用的 ACP agent，请联系管理员配置
      </div>
    )
  }

  return (
    <StudioChatWorkspaceView
      chat={chat}
      manage={manage}
      workspaceId={workspaceId}
      selectedAgentId={selectedAgentId}
      onSelectAgent={setChosenAgentId}
      onApplyWorkflowDraft={props.onApplyWorkflowDraft}
      onSelectNode={props.onSelectNode}
      memberMode={props.memberMode}
      readOnly={readOnly}
    />
  )
}

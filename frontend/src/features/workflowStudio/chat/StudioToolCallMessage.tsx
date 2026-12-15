import type { ToolCallView } from './studioChatMessages'
import type {
  MergedNodeCodeDraft,
  MergedWorkflowDraft,
} from './studioChatDraftEvents'
import { StudioChatToolCallCard } from './StudioChatToolCallCard'
import { WorkflowProposalCards } from './RuntimeConfigCard'
import { NodeCodeDraftCard } from './StudioChatDraftCards'
import { actionRequestFromToolCall } from './studioAgentActionRequests'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import styles from './StudioChatPanel.module.css'

export function StudioToolCallMessage({
  toolCall,
  draftAnchorId,
  workflowDraft,
  nodeDrafts,
  allowAuthoring,
  workspaceId,
  sessionId,
  onApplyWorkflowDraft,
  onSelectNode,
}: {
  toolCall: ToolCallView
  draftAnchorId: string | null
  workflowDraft: MergedWorkflowDraft | null
  nodeDrafts: MergedNodeCodeDraft[]
  allowAuthoring: boolean
  workspaceId: string
  sessionId: string
  onApplyWorkflowDraft: (yaml: string) => void
  onSelectNode?: (nodeKey: string) => void
}) {
  const actionRequest = actionRequestFromToolCall(toolCall)
  return (
    <div className={styles.toolCallGroup}>
      {!actionRequest && <StudioChatToolCallCard call={toolCall} />}
      {actionRequest && (
        <StudioAgentActionRequestCard
          key={actionRequest.id}
          initialRequest={actionRequest}
          homeWorkspaceId={workspaceId}
          sessionId={sessionId}
        />
      )}
      {allowAuthoring &&
        workflowDraft &&
        draftAnchorId === toolCall.toolCallId && (
          <WorkflowProposalCards
            draft={workflowDraft}
            workspaceId={workspaceId}
            sessionId={sessionId}
            onApply={onApplyWorkflowDraft}
          />
        )}
      {allowAuthoring &&
        nodeDrafts
          .filter((draft) => draft.toolCallId === toolCall.toolCallId)
          .map((draft) => (
            <NodeCodeDraftCard
              key={draft.toolCallId}
              draft={draft}
              workspaceId={workspaceId}
              onSelectNode={onSelectNode}
            />
          ))}
    </div>
  )
}

import { useMemo } from 'react'
import {
  statusEvent,
  type ChatMessage,
  type ToolCallView,
} from './studioChatMessages'
import type {
  MergedNodeCodeDraft,
  MergedWorkflowDraft,
} from './studioChatDraftEvents'

export function useVisibleStudioMessages({
  messages,
  toolCallByFirstMessage,
  workflowDraft,
  nodeDrafts,
}: {
  messages: ChatMessage[]
  toolCallByFirstMessage: Map<string, ToolCallView>
  workflowDraft: MergedWorkflowDraft | null
  nodeDrafts: MergedNodeCodeDraft[]
}) {
  const draftMessageAnchors = useMemo(() => {
    const ids = new Set<string>()
    if (workflowDraft?.anchorMessageId) ids.add(workflowDraft.anchorMessageId)
    for (const draft of nodeDrafts) {
      if (draft.anchorMessageId) ids.add(draft.anchorMessageId)
    }
    return ids
  }, [workflowDraft, nodeDrafts])
  return useMemo(
    () =>
      messages.filter(
        (message) =>
          (message.kind !== 'tool_call' ||
            toolCallByFirstMessage.has(message.id)) &&
          (message.kind !== 'draft' || draftMessageAnchors.has(message.id)) &&
          !(
            message.kind === 'status' &&
            statusEvent(message).event === 'turn_end'
          )
      ),
    [messages, toolCallByFirstMessage, draftMessageAnchors]
  )
}

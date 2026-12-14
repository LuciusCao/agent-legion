import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { StudioToolCallMessage } from './StudioToolCallMessage'
import { makeStudioActionRequest } from '../../../testing/studioAgentWorkspaceFixtures'
import type { ToolCallView } from './studioChatMessages'

vi.mock('./StudioAgentActionRequestCard', () => ({
  StudioAgentActionRequestCard: () => <div>业务操作卡</div>,
}))

function actionToolCall(): ToolCallView {
  const request = makeStudioActionRequest()
  return {
    toolCallId: 'call-action',
    title: 'request_package_share',
    status: 'completed',
    rawInput: { target_workspace_id: request.target_workspace_id },
    outputText: JSON.stringify({ request }),
  }
}

describe('StudioToolCallMessage action requests', () => {
  it('renders only the business action card without raw request metadata', () => {
    render(
      <StudioToolCallMessage
        toolCall={actionToolCall()}
        draftAnchorId={null}
        workflowDraft={null}
        nodeDrafts={[]}
        allowAuthoring
        workspaceId="home"
        sessionId="s1"
        onApplyWorkflowDraft={vi.fn()}
      />
    )

    expect(screen.getByText('业务操作卡')).toBeInTheDocument()
    expect(screen.queryByText('request_package_share')).toBeNull()
    expect(screen.queryByText(/request-1|payload_hash/)).toBeNull()
    expect(screen.queryByRole('button', { name: /request/ })).toBeNull()
  })

  it('keeps the existing tool card for non-action calls', () => {
    render(
      <StudioToolCallMessage
        toolCall={{
          ...actionToolCall(),
          title: 'validate_workflow',
          outputText: 'ok',
        }}
        draftAnchorId={null}
        workflowDraft={null}
        nodeDrafts={[]}
        allowAuthoring
        workspaceId="home"
        sessionId="s1"
        onApplyWorkflowDraft={vi.fn()}
      />
    )

    expect(screen.getByText('validate_workflow')).toBeInTheDocument()
    expect(screen.queryByText('业务操作卡')).toBeNull()
  })
})

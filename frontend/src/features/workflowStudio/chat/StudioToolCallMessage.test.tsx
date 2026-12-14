import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { StudioToolCallMessage } from './StudioToolCallMessage'
import { makeStudioActionRequest } from '../../../testing/studioAgentWorkspaceFixtures'
import type { ToolCallView } from './studioChatMessages'

vi.mock('./StudioAgentActionRequestCard', () => ({
  StudioAgentActionRequestCard: () => <div>业务操作卡</div>,
}))

function actionToolCall(
  request = makeStudioActionRequest(),
  title = 'request_package_share',
  status = 'completed'
): ToolCallView {
  return {
    toolCallId: 'call-action',
    title,
    status,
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

  it('promotes target-authoring MCP receipts into the same business card stream', () => {
    const request = makeStudioActionRequest(
      {},
      {
        kind: 'workflow_draft_save',
        definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
        expected_base_generation: 0,
      }
    )
    render(
      <StudioToolCallMessage
        toolCall={actionToolCall(request, 'request_workflow_draft_save')}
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
    expect(screen.queryByText('request_workflow_draft_save')).toBeNull()
    expect(
      screen.queryByText(/payload_hash|expected_base_generation/)
    ).toBeNull()
  })

  it.each([
    ['failed', 'request_workflow_draft_save'],
    ['completed', 'request_node_code_draft_save'],
  ])(
    'keeps %s or mismatched receipts on the generic tool card',
    (status, title) => {
      const request = makeStudioActionRequest(
        {},
        {
          kind: 'workflow_draft_save',
          definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
          expected_base_generation: 0,
        }
      )
      render(
        <StudioToolCallMessage
          toolCall={actionToolCall(request, title, status)}
          draftAnchorId={null}
          workflowDraft={null}
          nodeDrafts={[]}
          allowAuthoring
          workspaceId="home"
          sessionId="s1"
          onApplyWorkflowDraft={vi.fn()}
        />
      )

      expect(screen.getByText(title)).toBeInTheDocument()
      expect(screen.queryByText('业务操作卡')).toBeNull()
    }
  )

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

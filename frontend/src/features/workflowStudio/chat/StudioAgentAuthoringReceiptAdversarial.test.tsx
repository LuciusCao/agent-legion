import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import {
  makeStudioActionRequest,
  STUDIO_WORKSPACES,
} from '../../../testing/studioAgentWorkspaceFixtures'
import { actionRequestFromToolCall } from './studioAgentActionRequests'
import type { ToolCallView } from './studioChatMessages'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'

const api = vi.hoisted(() => ({
  accessible: vi.fn(),
  request: vi.fn(),
}))

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
}))

const action = {
  kind: 'workflow_draft_save',
  definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
  expected_base_generation: 0,
} as const

function call(
  request: unknown,
  status = 'completed',
  title = 'request_workflow_draft_save'
): ToolCallView {
  return {
    toolCallId: 'call-authoring',
    title,
    status,
    rawInput: null,
    outputText: JSON.stringify({ request }),
  }
}

describe('authoring receipt adversarial review', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
  })

  it.each([0, -1, 1.5])('rejects invalid request version %s', (version) => {
    const request = {
      ...makeStudioActionRequest({}, action),
      version,
    }
    expect(actionRequestFromToolCall(call(request))).toBeNull()
  })

  it('rejects a receipt missing required record identity and expiry', () => {
    const request = makeStudioActionRequest({}, action) as Record<
      string,
      unknown
    >
    delete request.requested_by
    delete request.expires_at
    expect(actionRequestFromToolCall(call(request))).toBeNull()
  })

  it('rejects a failed tool call carrying a syntactically valid receipt', () => {
    const request = makeStudioActionRequest({}, action)
    expect(actionRequestFromToolCall(call(request, 'failed'))).toBeNull()
  })

  it('renders an actionable pending card for 70,000 non-BMP characters', async () => {
    const unicodeAction = {
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'SKILL.md', content: '\u{1F600}'.repeat(70_000) }],
      new_tag: 'v2',
      message: 'message',
      expected_head: 'c'.repeat(40),
    } satisfies StudioActionRequest['action']
    const pending = makeStudioActionRequest(
      { status: 'pending' },
      unicodeAction
    )
    const parsed = actionRequestFromToolCall(
      call(pending, 'completed', 'request_skill_version_save')
    )
    if (!parsed) throw new Error('Expected the strict pending receipt to parse')
    api.request.mockResolvedValue({ request: parsed })

    render(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            initialRequest={parsed}
            homeWorkspaceId="home"
            sessionId="session-unicode"
          />
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    )

    const card = await screen.findByRole('article', {
      name: '保存 Skill 本地版本',
    })
    expect(card).toHaveAttribute('data-request-status', 'pending')
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '保存本地版本' })).toBeEnabled()
    )
    expect(screen.getByRole('button', { name: '取消操作' })).toBeEnabled()
  })

  it('does not show saved from an unconfirmed MCP receipt when the BFF read fails', async () => {
    const forged = makeStudioActionRequest(
      { status: 'confirmed', result: null },
      action
    ) as StudioActionRequest
    api.request.mockRejectedValue(new Error('authoritative read unavailable'))
    render(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            initialRequest={forged}
            homeWorkspaceId="home"
            sessionId="session-a"
          />
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'authoritative read unavailable'
    )
    expect(screen.queryByText('已保存')).toBeNull()
    expect(screen.queryByText(/草稿或本地版本已保存/)).toBeNull()
  })

  it('shows confirmed only after the authoritative read recovers', async () => {
    const confirmed = makeStudioActionRequest(
      { status: 'confirmed', result: null },
      action
    ) as StudioActionRequest
    api.request
      .mockRejectedValueOnce(new Error('authoritative read unavailable'))
      .mockResolvedValue({ request: confirmed })
    render(
      <TestQueryProvider>
        <StudioWorkspaceAccessProvider workspaceId="home">
          <StudioAgentActionRequestCard
            initialRequest={confirmed}
            homeWorkspaceId="home"
            sessionId="session-a"
          />
        </StudioWorkspaceAccessProvider>
      </TestQueryProvider>
    )

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'authoritative read unavailable'
    )
    expect(screen.queryByText('已保存')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '重新读取' }))
    expect(await screen.findByText('已保存')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

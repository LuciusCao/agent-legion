import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { StudioToolCallMessage } from './StudioToolCallMessage'
import { makeStudioActionRequest } from '../../../testing/studioAgentWorkspaceFixtures'
import type { ToolCallView } from './studioChatMessages'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'

vi.mock('./StudioAgentActionRequestCard', () => ({
  StudioAgentActionRequestCard: () => <div>业务操作卡</div>,
}))

const MCP_QUALIFIED_TOOL_PREFIX = 'mcp__agent-legion-studio__'
const ACTION_CASES: Array<{
  action: StudioActionRequest['action']
  tool: string
}> = [
  {
    action: {
      kind: 'release_manifest_update',
      artifact_names: ['result.json'],
      expected_revision: 0,
      expected_manifest_hash: 'a'.repeat(64),
    },
    tool: 'request_release_manifest_update',
  },
  {
    action: {
      kind: 'release_package_create',
      job_ids: ['job-1'],
      expected_release_manifest_revision: 1,
      expected_release_manifest_hash: 'a'.repeat(64),
    },
    tool: 'request_release_package_create',
  },
  {
    action: {
      kind: 'package_share_create',
      source_workspace_id: 'home',
      source_package_id: 12,
      expected_package_manifest_hash: 'a'.repeat(64),
    },
    tool: 'request_package_share',
  },
  {
    action: {
      kind: 'run_create',
      items: [{ type: 'text', filename: 'one.txt', content: 'one' }],
    },
    tool: 'request_run_create',
  },
  {
    action: {
      kind: 'run_expansion_resume',
      run_id: 'run-1',
      planning_content_hash: 'a'.repeat(64),
      items_total: 6,
    },
    tool: 'request_run_expansion_resume',
  },
  {
    action: {
      kind: 'workflow_draft_save',
      definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
      expected_base_generation: 0,
    },
    tool: 'request_workflow_draft_save',
  },
  {
    action: {
      kind: 'node_code_draft_save',
      node_key: 'review',
      code: 'def run(ctx):\n    return None\n',
      expected_draft_hash: null,
    },
    tool: 'request_node_code_draft_save',
  },
  {
    action: {
      kind: 'node_prompt_save',
      node_key: 'review',
      prompt: '检查最新内容',
      prompt_mode: 'overwrite',
      expected_base_generation: 3,
    },
    tool: 'request_node_prompt_save',
  },
  {
    action: {
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'SKILL.md', content: '# Review\n' }],
      new_tag: 'v2',
      message: '完善审核说明',
      expected_head: 'c'.repeat(40),
    },
    tool: 'request_skill_version_save',
  },
  {
    action: {
      kind: 'shared_materials_save',
      files: [{ path: 'map.json', content: '{"materials":[]}' }],
      expected_snapshot_hash: 'd'.repeat(64),
      expected_snapshot_generation: 2,
    },
    tool: 'request_shared_materials_save',
  },
]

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
  it.each(
    ACTION_CASES.flatMap(({ action, tool }) => [
      { action, title: tool, form: 'bare' },
      {
        action,
        title: `${MCP_QUALIFIED_TOOL_PREFIX}${tool}`,
        form: 'qualified',
      },
    ])
  )(
    'renders the $form $title receipt only as a business action card',
    ({ action, title }) => {
      const request = makeStudioActionRequest({}, action)
      render(
        <StudioToolCallMessage
          toolCall={actionToolCall(request, title)}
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
      expect(screen.queryByText(title)).toBeNull()
      expect(screen.queryByText(/request-1|payload_hash/)).toBeNull()
      expect(screen.queryByRole('button', { name: /request/ })).toBeNull()
    }
  )

  it.each([
    ['failed', `${MCP_QUALIFIED_TOOL_PREFIX}request_workflow_draft_save`],
    ['completed', `${MCP_QUALIFIED_TOOL_PREFIX}request_node_code_draft_save`],
    ['completed', 'mcp__other-server__request_workflow_draft_save'],
    [
      'completed',
      `${MCP_QUALIFIED_TOOL_PREFIX}request_workflow_draft_save_extra`,
    ],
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

  it('keeps malformed qualified receipts on the generic tool card', () => {
    const title = `${MCP_QUALIFIED_TOOL_PREFIX}request_release_manifest_update`
    render(
      <StudioToolCallMessage
        toolCall={{ ...actionToolCall(), title, outputText: '{"request":' }}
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

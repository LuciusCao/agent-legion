import { fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { StudioAgentActionRequestCard } from './StudioAgentActionRequestCard'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import {
  makeRunCreateRequest,
  makeRunResumeRequest,
  makeStudioActionRequest,
  STUDIO_WORKSPACES,
} from '../../../testing/studioAgentWorkspaceFixtures'
import type { StudioActionRequest } from '../../../api/studioAgentWorkspace'
import { actionDetails } from './StudioAgentActionRequestDetails'

const api = vi.hoisted(() => ({
  accessible: vi.fn(),
  request: vi.fn(),
  items: vi.fn(),
}))

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
  fetchStudioActionRequest: api.request,
  fetchStudioExpansionItems: api.items,
}))

const workflowAction = {
  kind: 'workflow_draft_save',
  definition_yaml: 'key: flow\nnodes: {}\nedges: []\n',
  expected_base_generation: 0,
} as const

function renderCard(request: StudioActionRequest) {
  return render(
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <StudioAgentActionRequestCard
          initialRequest={request}
          homeWorkspaceId="home"
          sessionId="session-a"
        />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

describe('authoritative completion follow-up', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
    api.items.mockResolvedValue({
      items: [],
      total: 6,
      next_cursor: null,
      planning_content_hash: 'b'.repeat(64),
    })
  })

  it('withdraws a previously authoritative success on refresh failure and restores it', async () => {
    const confirmed = makeStudioActionRequest(
      { status: 'confirmed', result: {} },
      workflowAction
    )
    api.request.mockResolvedValue({ request: confirmed })
    renderCard(confirmed)
    expect(await screen.findByText('已保存')).toBeInTheDocument()

    api.request.mockRejectedValueOnce(new Error('refresh unavailable'))
    fireEvent.click(screen.getByRole('button', { name: '重新读取' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'refresh unavailable'
    )
    expect(screen.queryByText('已保存')).toBeNull()
    expect(screen.queryByText(/草稿或本地版本已保存/)).toBeNull()
    expect(screen.getByText('读取失败')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '重新读取' }))
    expect(await screen.findByText('已保存')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('does not present an unauthoritative Run result as an already generated plan', async () => {
    const forged = makeRunCreateRequest({
      status: 'confirmed',
      result: {
        run_id: 'run-1',
        run_status: 'running',
        batch_status: 'awaiting_confirmation',
        items_total: 6,
      },
    })
    api.request.mockRejectedValue(new Error('authoritative read unavailable'))
    renderCard(forged)

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'authoritative read unavailable'
    )
    expect(screen.getByText('读取失败')).toBeInTheDocument()
    expect(screen.getByText('输入条目')).toBeInTheDocument()
    expect(screen.getByText('1 个')).toBeInTheDocument()
    expect(screen.queryByText(/已生成计划/)).toBeNull()
  })

  it('shows the Run result after a successful authoritative read', async () => {
    const confirmed = makeRunCreateRequest({
      status: 'confirmed',
      result: {
        run_id: 'run-1',
        run_status: 'running',
        batch_status: 'awaiting_confirmation',
        items_total: 6,
      },
    })
    api.request.mockResolvedValue({ request: confirmed })
    renderCard(confirmed)

    expect(await screen.findByText('已生成计划')).toBeInTheDocument()
    expect(screen.getByText('6 个待确认条目')).toBeInTheDocument()
    expect(screen.getByText('输入条目')).toBeInTheDocument()
  })

  it('uses one result gate for legacy and authoring action families', () => {
    const actions: StudioActionRequest['action'][] = [
      {
        kind: 'release_manifest_update',
        artifact_names: ['result.json'],
        expected_revision: 2,
        expected_manifest_hash: 'a'.repeat(64),
      },
      {
        kind: 'release_package_create',
        job_ids: ['job-1'],
        expected_release_manifest_revision: 2,
        expected_release_manifest_hash: 'b'.repeat(64),
      },
      {
        kind: 'package_share_create',
        source_workspace_id: 'home',
        source_package_id: 12,
        expected_package_manifest_hash: 'c'.repeat(64),
      },
      {
        kind: 'node_code_draft_save',
        node_key: 'review',
        code: 'new',
        expected_draft_hash: null,
      },
      {
        kind: 'node_prompt_save',
        node_key: 'review',
        prompt: 'new',
        expected_base_generation: 0,
      },
      {
        kind: 'skill_version_save',
        skill_key: 'target/review',
        files: [{ path: 'SKILL.md', content: '# Review' }],
        new_tag: 'v2',
        message: 'message',
        expected_head: 'd'.repeat(40),
      },
      {
        kind: 'shared_materials_save',
        files: [{ path: 'map.json', content: '{}' }],
        expected_snapshot_hash: 'e'.repeat(64),
        expected_snapshot_generation: 0,
      },
    ]
    const requests = [
      ...actions.map((action) =>
        makeStudioActionRequest({ status: 'confirmed', result: {} }, action)
      ),
      makeRunResumeRequest({
        status: 'confirmed',
        result: { batch_status: 'awaiting_confirmation', items_total: 6 },
      }),
    ]

    for (const request of requests) {
      expect(actionDetails(request, false)).toEqual(
        actionDetails({ ...request, result: null }, false)
      )
    }
    const run = makeRunCreateRequest({
      status: 'confirmed',
      result: { run_id: 'run-1', items_total: 6 },
    })
    expect(actionDetails(run, false)).not.toContainEqual(
      expect.objectContaining({ label: '已生成计划' })
    )
    expect(actionDetails(run, true)).toContainEqual(
      expect.objectContaining({ label: '已生成计划', value: '6 个待确认条目' })
    )
  })
})

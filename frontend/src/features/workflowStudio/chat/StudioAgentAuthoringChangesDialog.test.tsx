import { useRef, useState } from 'react'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { StudioAgentAuthoringChangesDialog } from './StudioAgentAuthoringChangesDialog'
import { StudioWorkspaceAccessProvider } from './studioWorkspaceAccess'
import { TestQueryProvider } from '../../../testing/testQueryClient'
import {
  makeStudioActionRequest,
  STUDIO_WORKSPACES,
} from '../../../testing/studioAgentWorkspaceFixtures'
import {
  isStudioAuthoringRequest,
  type StudioAuthoringAction,
} from './studioAgentAuthoringChanges'

const api = vi.hoisted(() => ({ accessible: vi.fn(), snapshot: vi.fn() }))

vi.mock('../../../api/studioAgentWorkspace', async (importOriginal) => ({
  ...(await importOriginal()),
  fetchStudioAccessibleWorkspaces: api.accessible,
}))

vi.mock('../../../api/studioAgentAuthoring', () => ({
  fetchStudioTargetAuthoringSnapshot: api.snapshot,
}))

const WORKFLOW = `schema_version: 2
key: demo
nodes:
  review:
    type: agent
    execution:
      runtime: velites
      prompt: 当前提示词
edges: []
`

function authoring(action: StudioAuthoringAction) {
  const value = makeStudioActionRequest({}, action)
  if (!isStudioAuthoringRequest(value)) throw new Error('not authoring')
  return value
}

function Harness({ action }: { action: StudioAuthoringAction }) {
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  return (
    <>
      <button ref={trigger} onClick={() => setOpen(true)}>
        查看变更
      </button>
      <StudioAgentAuthoringChangesDialog
        request={authoring(action)}
        homeWorkspaceId="home"
        sessionId="session-a"
        open={open}
        onClose={() => setOpen(false)}
        onRestoreFocus={() => trigger.current?.focus()}
      />
    </>
  )
}

function renderDialog(action: StudioAuthoringAction) {
  return render(
    <TestQueryProvider>
      <StudioWorkspaceAccessProvider workspaceId="home">
        <Harness action={action} />
      </StudioWorkspaceAccessProvider>
    </TestQueryProvider>
  )
}

function workflowSnapshot(generation: number, content: string) {
  return {
    kind: 'workflow_draft_save',
    draft: { definition_yaml: content, generation },
    active: { state: 'empty', definition_yaml: null },
  }
}

describe('StudioAgentAuthoringChangesDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    api.accessible.mockResolvedValue(STUDIO_WORKSPACES)
    api.snapshot.mockResolvedValue(workflowSnapshot(7, WORKFLOW))
  })

  it('keeps long content readable and restores focus after Escape', async () => {
    const user = userEvent.setup()
    const long = '长内容'.repeat(2000)
    api.snapshot.mockResolvedValue(
      workflowSnapshot(7, WORKFLOW.replace('当前提示词', long))
    )
    renderDialog({
      kind: 'workflow_draft_save',
      definition_yaml: WORKFLOW.replace('当前提示词', `${long}建议`),
      expected_base_generation: 7,
    })
    const trigger = screen.getByRole('button', { name: '查看变更' })
    await user.click(trigger)

    const diff = await screen.findByLabelText('Workflow 定义逐行差异')
    expect(diff).toHaveTextContent(long)
    expect(diff).toHaveTextContent(`${long}建议`)
    await user.keyboard('{Escape}')
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    await waitFor(() => expect(trigger).toHaveFocus())
  })

  it('refetches and renders the latest content with a new-content warning', async () => {
    const user = userEvent.setup()
    api.snapshot
      .mockResolvedValueOnce(workflowSnapshot(7, WORKFLOW))
      .mockResolvedValueOnce(
        workflowSnapshot(8, WORKFLOW.replace('当前提示词', '最新权威提示词'))
      )
    renderDialog({
      kind: 'workflow_draft_save',
      definition_yaml: WORKFLOW.replace('当前提示词', '原建议提示词'),
      expected_base_generation: 7,
    })
    await user.click(screen.getByRole('button', { name: '查看变更' }))
    expect(await screen.findByText(/当前提示词/)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: '重新读取' }))
    const dialog = screen.getByRole('dialog')
    expect(
      await within(dialog).findByText(/最新权威提示词/)
    ).toBeInTheDocument()
    expect(dialog).toHaveTextContent('原建议提示词')
    expect(dialog).toHaveTextContent('目标内容已更新')
    expect(dialog).not.toHaveTextContent(
      /expected_base_generation|payload_hash/
    )
  })

  it('renders full-snapshot shared deletions rather than implying an incremental save', async () => {
    const user = userEvent.setup()
    api.snapshot.mockResolvedValue({
      kind: 'shared_materials_save',
      shared: {
        workspace_id: 'target',
        files: [
          { path: 'map.json', size: 20, content: '{"materials":[]}' },
          { path: 'references/old.md', size: 8, content: '将被删除' },
        ],
        snapshot_hash: 'd'.repeat(64),
        snapshot_generation: 2,
      },
    })
    renderDialog({
      kind: 'shared_materials_save',
      files: [{ path: 'map.json', content: '{"materials":[]}' }],
      expected_snapshot_hash: 'd'.repeat(64),
      expected_snapshot_generation: 2,
    })
    await user.click(screen.getByRole('button', { name: '查看变更' }))

    const change = await screen.findByLabelText('references/old.md变更')
    expect(change).toHaveTextContent('删除')
    expect(change).toHaveTextContent('将被删除')
    expect(screen.getByRole('dialog')).toHaveTextContent(
      '未包含的现有文件会删除'
    )
  })

  it('shows an inaccessible result and no write action after target revocation', async () => {
    const user = userEvent.setup()
    api.accessible.mockResolvedValueOnce(STUDIO_WORKSPACES).mockResolvedValue({
      ...STUDIO_WORKSPACES,
      workspaces: [STUDIO_WORKSPACES.workspaces[0]],
    })
    api.snapshot.mockRejectedValue(
      Object.assign(new Error('not found'), { status: 404 })
    )
    renderDialog({
      kind: 'workflow_draft_save',
      definition_yaml: WORKFLOW,
      expected_base_generation: 7,
    })
    await user.click(screen.getByRole('button', { name: '查看变更' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      /目标 Workspace 已无法访问或不存在/
    )
    expect(screen.queryByRole('button', { name: /保存|发布|运行/ })).toBeNull()
    await waitFor(() => expect(api.accessible).toHaveBeenCalledTimes(2))
  })

  it('shows shared sync planning failures without claiming unchanged files', async () => {
    const user = userEvent.setup()
    api.snapshot.mockRejectedValue(
      Object.assign(new Error('Invalid shared materials map'), { status: 422 })
    )
    renderDialog({
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'SKILL.md', content: '# 新说明\n' }],
      new_tag: 'v2',
      message: '更新说明',
      expected_head: 'c'.repeat(40),
    })
    await user.click(screen.getByRole('button', { name: '查看变更' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Invalid shared materials map'
    )
    expect(screen.queryByLabelText('SKILL.md变更')).toBeNull()
    expect(screen.queryByText(/其他未列出的 Skill 文件保持不变/)).toBeNull()
    expect(screen.queryByText('本次未列出的 Skill 文件保持不变。')).toBeNull()
  })

  it('does not claim a truncated Skill file is unchanged', async () => {
    const user = userEvent.setup()
    api.snapshot.mockResolvedValue({
      kind: 'skill_version_save',
      skill: {
        key: 'target/review',
        ref: 'HEAD',
        commit: 'c'.repeat(40),
        available: true,
        files: [
          {
            path: 'SKILL.md',
            size: 999,
            content: '# 只读到前缀\n',
            truncated: true,
          },
        ],
      },
      effective_files: [{ path: 'SKILL.md', content: '# 只读到前缀\n' }],
      synced_paths: [],
    })
    renderDialog({
      kind: 'skill_version_save',
      skill_key: 'target/review',
      files: [{ path: 'SKILL.md', content: '# 只读到前缀\n' }],
      new_tag: 'v2',
      message: '更新说明',
      expected_head: 'c'.repeat(40),
    })
    await user.click(screen.getByRole('button', { name: '查看变更' }))

    const change = await screen.findByLabelText('SKILL.md变更')
    expect(change).toHaveTextContent('当前内容不完整')
    expect(change).toHaveTextContent('不能据此判断完整差异')
    expect(change).not.toHaveTextContent('内容不变')
    expect(screen.getByRole('dialog')).toHaveTextContent('跟随最新版本')
  })
})

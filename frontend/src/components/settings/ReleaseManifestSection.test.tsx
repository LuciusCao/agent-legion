import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ReleaseManifestSection } from './ReleaseManifestSection'
import {
  fetchWorkspaceDag,
  fetchWorkspaceReleaseManifest,
  updateWorkspaceReleaseManifest,
} from '../../api/workspaceReleaseManifest'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import type { WorkflowDefinitionRecord } from '../../types'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeReleaseManifest } from '../../testing/releaseManifestFixtures'
import { useUiStore } from '../../stores/uiStore'

vi.mock('../../api/workspaceReleaseManifest', async (importOriginal) => ({
  ...(await importOriginal<
    typeof import('../../api/workspaceReleaseManifest')
  >()),
  fetchWorkspaceDag: vi.fn(),
  fetchWorkspaceReleaseManifest: vi.fn(),
  updateWorkspaceReleaseManifest: vi.fn(),
}))

vi.mock('../../features/sharedResources/useWorkspaceAccess', () => ({
  useWorkspaceAccess: vi.fn(),
}))

const mockDag = vi.mocked(fetchWorkspaceDag)
const mockFetch = vi.mocked(fetchWorkspaceReleaseManifest)
const mockUpdate = vi.mocked(updateWorkspaceReleaseManifest)
const mockAccess = vi.mocked(useWorkspaceAccess)

const workflowDefinition: WorkflowDefinitionRecord = {
  key: 'ws1',
  label: 'Workflow',
  intake: { modes: [] },
  edges: [],
  nodes: [
    {
      key: 'build',
      label: '构建',
      capability: '',
      after: [],
      inputs: [],
      outputs: ['a.json', 'b.json', 'c.json'],
    },
    {
      key: 'review',
      label: '复核',
      capability: '',
      after: ['build'],
      inputs: [],
      outputs: ['d.json'],
    },
  ],
}

function renderSection() {
  return render(
    <TestQueryProvider>
      <ReleaseManifestSection
        workspaceId="ws1"
        workflowDefinition={workflowDefinition}
      />
    </TestQueryProvider>
  )
}

function saveManifest() {
  fireEvent.click(screen.getByRole('button', { name: '保存发布清单' }))
  fireEvent.click(screen.getByRole('button', { name: '保存清单' }))
}

beforeEach(() => {
  vi.clearAllMocks()
  useUiStore.setState({ toast: null })
  mockAccess.mockReturnValue({
    isAdmin: true,
    canEdit: true,
    isViewer: false,
    isLoading: false,
    error: null,
  })
  mockDag.mockReturnValue(new Promise(() => {}))
  mockFetch.mockResolvedValue(makeReleaseManifest())
  mockUpdate.mockImplementation(async (_workspaceId, input) =>
    makeReleaseManifest({
      revision: input.expected_revision + 1,
      artifact_names: input.artifact_names,
    })
  )
})

describe('ReleaseManifestSection', () => {
  it('shows a loading state and then groups multiple artifacts from one node', async () => {
    mockFetch.mockResolvedValueOnce(
      makeReleaseManifest({
        artifact_names: ['a.json', 'b.json', 'legacy.json'],
      })
    )
    renderSection()
    expect(screen.getByText('正在加载发布清单…')).toBeInTheDocument()
    expect(
      await screen.findByTestId('release-manifest-artifact-a.json')
    ).toBeInTheDocument()
    expect(screen.getByText('2 个 artifacts')).toBeInTheDocument()
    expect(screen.getByText('未在当前工作流声明')).toBeInTheDocument()
    expect(screen.getByText('legacy.json')).toBeInTheDocument()
  })

  it('renders an empty manifest as a valid zero-output state', async () => {
    mockFetch.mockResolvedValue(
      makeReleaseManifest({ revision: 0, artifact_names: [] })
    )
    renderSection()
    expect(
      await screen.findByTestId('release-manifest-empty')
    ).toBeInTheDocument()
    expect(
      screen.getByText('零个发布输出也是有效清单；可新增一个或多个 artifacts。')
    ).toBeInTheDocument()
    expect(screen.getByText('当前为空清单')).toBeInTheDocument()
    expect(screen.queryByText('将保存空清单')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '保存发布清单' })).toBeDisabled()
  })

  it('selects a node when the workflow definition arrives after the dialog opens', async () => {
    mockFetch.mockResolvedValue(
      makeReleaseManifest({ revision: 0, artifact_names: [] })
    )
    const { rerender } = render(
      <TestQueryProvider>
        <ReleaseManifestSection workspaceId="ws1" workflowDefinition={null} />
      </TestQueryProvider>
    )
    await screen.findByTestId('release-manifest-empty')
    fireEvent.click(screen.getAllByRole('button', { name: '新增发布输出' })[0])
    expect(screen.getByText('当前工作流尚未加载节点信息。')).toBeInTheDocument()

    rerender(
      <TestQueryProvider>
        <ReleaseManifestSection
          workspaceId="ws1"
          workflowDefinition={workflowDefinition}
        />
      </TestQueryProvider>
    )
    expect(screen.getByRole('combobox', { name: '节点' })).toHaveValue('build')
    expect(
      screen.getByRole('checkbox', { name: '选择 artifact a.json' })
    ).toBeInTheDocument()
  })

  it('loads node outputs through the member-readable DAG fallback', async () => {
    mockDag.mockResolvedValue({
      workflow: { key: 'ws1', label: 'Workflow' },
      nodes: [
        {
          key: '_start',
          label: 'Start',
          capability: '',
          after: [],
          inputs: [],
          outputs: [],
        },
        {
          key: 'build',
          label: '构建',
          capability: '',
          after: [],
          inputs: [],
          outputs: ['a.json', 'b.json'],
        },
      ],
    })
    mockFetch.mockResolvedValue(
      makeReleaseManifest({ revision: 0, artifact_names: [] })
    )
    render(
      <TestQueryProvider>
        <ReleaseManifestSection workspaceId="ws1" workflowDefinition={null} />
      </TestQueryProvider>
    )
    await screen.findByTestId('release-manifest-empty')
    fireEvent.click(screen.getAllByRole('button', { name: '新增发布输出' })[0])
    expect(
      await screen.findByRole('checkbox', { name: '选择 artifact a.json' })
    ).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: '节点' })).toHaveValue('build')
    expect(mockDag).toHaveBeenCalledWith('ws1', expect.any(AbortSignal))
  })

  it('adds multiple outputs from one node and saves the full manifest', async () => {
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '新增发布输出' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('构建')
    fireEvent.click(
      screen.getByRole('checkbox', { name: '选择 artifact b.json' })
    )
    fireEvent.click(
      screen.getByRole('checkbox', { name: '选择 artifact c.json' })
    )
    fireEvent.click(screen.getByRole('button', { name: '加入清单（2）' }))
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    expect(
      screen.getByTestId('release-manifest-artifact-b.json')
    ).toBeInTheDocument()
    expect(
      screen.getByTestId('release-manifest-artifact-c.json')
    ).toBeInTheDocument()
    saveManifest()
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    expect(mockUpdate).toHaveBeenCalledWith('ws1', {
      artifact_names: ['a.json', 'b.json', 'c.json'],
      expected_revision: 1,
    })
    expect(await screen.findByText('revision 2')).toBeInTheDocument()
    expect(useUiStore.getState().toast).toEqual({
      message: '发布清单已保存',
      type: 'success',
    })
  })

  it('adds exactly one output from a node', async () => {
    mockFetch.mockResolvedValue(
      makeReleaseManifest({ revision: 0, artifact_names: [] })
    )
    renderSection()
    await screen.findByTestId('release-manifest-empty')
    fireEvent.click(screen.getAllByRole('button', { name: '新增发布输出' })[0])
    fireEvent.click(
      screen.getByRole('checkbox', { name: '选择 artifact b.json' })
    )
    fireEvent.click(screen.getByRole('button', { name: '加入清单（1）' }))
    saveManifest()
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    expect(mockUpdate).toHaveBeenCalledWith('ws1', {
      artifact_names: ['b.json'],
      expected_revision: 0,
    })
  })

  it('adds one undeclared artifact without introducing domain-specific concepts', async () => {
    mockFetch.mockResolvedValue(
      makeReleaseManifest({ revision: 0, artifact_names: [] })
    )
    renderSection()
    await screen.findByTestId('release-manifest-empty')
    fireEvent.click(screen.getAllByRole('button', { name: '新增发布输出' })[0])
    fireEvent.change(screen.getByLabelText('其他 artifact 名称'), {
      target: { value: 'reports/generic.json' },
    })
    fireEvent.click(screen.getByRole('button', { name: '加入清单（1）' }))
    saveManifest()
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    expect(mockUpdate).toHaveBeenCalledWith('ws1', {
      artifact_names: ['reports/generic.json'],
      expected_revision: 0,
    })
  })

  it('deletes the only output and saves an empty manifest', async () => {
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(
      screen.getByRole('button', { name: '从发布清单删除 a.json' })
    )
    expect(
      await screen.findByTestId('release-manifest-empty')
    ).toBeInTheDocument()
    expect(screen.getByText('将保存空清单')).toBeInTheDocument()
    expect(screen.queryByText('当前为空清单')).not.toBeInTheDocument()
    saveManifest()
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    expect(mockUpdate).toHaveBeenCalledWith('ws1', {
      artifact_names: [],
      expected_revision: 1,
    })
    expect(await screen.findByText('revision 2')).toBeInTheDocument()
    expect(screen.getByText('当前为空清单')).toBeInTheDocument()
    expect(screen.queryByText('将保存空清单')).not.toBeInTheDocument()
  })

  it('surfaces load errors and retries the real query', async () => {
    mockFetch
      .mockRejectedValueOnce(new Error('load failed'))
      .mockResolvedValueOnce(makeReleaseManifest())
    renderSection()
    expect(await screen.findByRole('alert')).toHaveTextContent('load failed')
    fireEvent.click(screen.getByRole('button', { name: '重试' }))
    expect(
      await screen.findByTestId('release-manifest-artifact-a.json')
    ).toBeInTheDocument()
    expect(mockFetch).toHaveBeenCalledTimes(2)
  })

  it('surfaces save errors without closing the edited manifest', async () => {
    mockUpdate.mockRejectedValue(new Error('save failed'))
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    saveManifest()
    expect(await screen.findByRole('alert')).toHaveTextContent('save failed')
    expect(screen.getByTestId('release-manifest-empty')).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('Escape cancels without writing and preserves the edited manifest', async () => {
    const user = userEvent.setup()
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    fireEvent.click(screen.getByRole('button', { name: '保存发布清单' }))
    expect(mockUpdate).not.toHaveBeenCalled()
    expect(screen.getByRole('dialog', { name: '保存发布清单' })).toBeVisible()

    await user.keyboard('{Escape}')

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(mockUpdate).not.toHaveBeenCalled()
    expect(screen.getByTestId('release-manifest-empty')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '保存发布清单' })).toBeEnabled()
  })

  it('makes a viewer read-only on the first loaded view', async () => {
    mockAccess.mockReturnValue({
      isAdmin: false,
      canEdit: false,
      isViewer: true,
      isLoading: false,
      error: null,
    })
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    expect(screen.getByTestId('release-manifest-readonly')).toHaveTextContent(
      '只读成员'
    )
    expect(
      screen.queryByRole('button', { name: '新增发布输出' })
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '保存发布清单' })
    ).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '从发布清单删除 a.json' })
    ).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '刷新' })).toBeEnabled()
    expect(mockUpdate).not.toHaveBeenCalled()
  })

  it('describes an already empty manifest as current for viewers', async () => {
    mockAccess.mockReturnValue({
      isAdmin: false,
      canEdit: false,
      isViewer: true,
      isLoading: false,
      error: null,
    })
    mockFetch.mockResolvedValue(
      makeReleaseManifest({ revision: 0, artifact_names: [] })
    )
    renderSection()
    expect(
      await screen.findByTestId('release-manifest-empty')
    ).toBeInTheDocument()
    expect(screen.getByText('当前为空清单')).toBeInTheDocument()
    expect(screen.queryByText('将保存空清单')).not.toBeInTheDocument()
    expect(
      screen.queryByRole('button', { name: '保存发布清单' })
    ).not.toBeInTheDocument()
  })
})

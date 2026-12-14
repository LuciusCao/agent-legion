import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ReleaseManifestSection } from './ReleaseManifestSection'
import {
  fetchWorkspaceReleaseManifest,
  updateWorkspaceReleaseManifest,
  type WorkspaceReleaseManifest,
} from '../../api/workspaceReleaseManifest'
import { useWorkspaceAccess } from '../../features/sharedResources/useWorkspaceAccess'
import type { WorkflowDefinitionRecord } from '../../types'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeReleaseManifest } from '../../testing/releaseManifestFixtures'

vi.mock('../../api/workspaceReleaseManifest', async (importOriginal) => ({
  ...(await importOriginal<
    typeof import('../../api/workspaceReleaseManifest')
  >()),
  fetchWorkspaceReleaseManifest: vi.fn(),
  updateWorkspaceReleaseManifest: vi.fn(),
}))

vi.mock('../../features/sharedResources/useWorkspaceAccess', () => ({
  useWorkspaceAccess: vi.fn(),
}))

const mockFetch = vi.mocked(fetchWorkspaceReleaseManifest)
const mockUpdate = vi.mocked(updateWorkspaceReleaseManifest)
const mockAccess = vi.mocked(useWorkspaceAccess)

const workflowDefinition = {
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
      outputs: ['a.json', 'b.json', 'other.json', 'server.json'],
    },
  ],
} as WorkflowDefinitionRecord

function deferred<T>() {
  let resolve: (value: T) => void = () => {}
  const promise = new Promise<T>((done) => {
    resolve = done
  })
  return { promise, resolve }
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
  mockAccess.mockReturnValue({
    isAdmin: true,
    canEdit: true,
    isViewer: false,
    isLoading: false,
    error: null,
  })
  mockFetch.mockResolvedValue(makeReleaseManifest())
  mockUpdate.mockImplementation(async (_workspaceId, input) =>
    makeReleaseManifest({
      revision: input.expected_revision + 1,
      artifact_names: input.artifact_names,
    })
  )
})

describe('ReleaseManifestSection concurrency', () => {
  it('adopts the 409 current manifest and advances the next save revision', async () => {
    const concurrent = makeReleaseManifest({
      revision: 2,
      artifact_names: ['other.json'],
    })
    mockUpdate.mockRejectedValueOnce(
      Object.assign(new Error('Release manifest revision conflict'), {
        status: 409,
        detail: {
          message: 'Release manifest revision conflict',
          expected_revision: 1,
          current_manifest: concurrent,
        },
      })
    )
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    saveManifest()

    const dialog = await screen.findByRole('dialog', {
      name: '发布清单已被其他修改更新',
    })
    expect(dialog).toHaveTextContent('发布清单已被其他修改更新')
    expect(dialog).toHaveTextContent('第 2 版')
    expect(dialog).toHaveTextContent('other.json')
    expect(mockUpdate).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: '采用最新清单' }))
    expect(
      await screen.findByTestId('release-manifest-artifact-other.json')
    ).toBeInTheDocument()
    expect(
      screen.queryByTestId('release-manifest-empty')
    ).not.toBeInTheDocument()
    await waitFor(() =>
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    )
    expect(screen.getByRole('button', { name: '保存发布清单' })).toBeDisabled()

    fireEvent.click(
      screen.getByRole('button', { name: '从发布清单删除 other.json' })
    )
    saveManifest()
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(2))
    expect(mockUpdate).toHaveBeenLastCalledWith('ws1', {
      artifact_names: [],
      expected_revision: 2,
    })
  })

  it('degrades malformed 409 details to a normal error', async () => {
    mockUpdate.mockRejectedValueOnce(
      Object.assign(new Error('HTTP 409'), {
        status: 409,
        detail: { message: 'missing current manifest' },
      })
    )
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    saveManifest()
    expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 409')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('keeps a slow refresh visible and adopts new data when there are no edits', async () => {
    const pending = deferred<WorkspaceReleaseManifest>()
    mockFetch
      .mockResolvedValueOnce(makeReleaseManifest())
      .mockReturnValueOnce(pending.promise)
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(
      await screen.findByText('正在重新获取清单，当前内容与编辑保持不变…')
    ).toBeInTheDocument()
    expect(
      screen.getByTestId('release-manifest-artifact-a.json')
    ).toBeInTheDocument()

    await act(async () => {
      pending.resolve(
        makeReleaseManifest({ revision: 2, artifact_names: ['server.json'] })
      )
      await pending.promise
    })
    expect(
      await screen.findByTestId('release-manifest-artifact-server.json')
    ).toBeInTheDocument()
    expect(
      screen.queryByTestId('release-manifest-artifact-a.json')
    ).not.toBeInTheDocument()
    expect(screen.getByText('revision 2')).toBeInTheDocument()
  })

  it('preserves dirty edits and their original CAS revision through a slow refresh', async () => {
    const pending = deferred<WorkspaceReleaseManifest>()
    mockFetch
      .mockResolvedValueOnce(makeReleaseManifest())
      .mockReturnValueOnce(pending.promise)
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    expect(screen.getByTestId('release-manifest-empty')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '刷新' }))
    expect(
      await screen.findByText('正在重新获取清单，当前内容与编辑保持不变…')
    ).toBeInTheDocument()
    expect(screen.getByTestId('release-manifest-empty')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '保存发布清单' })).toBeDisabled()

    await act(async () => {
      pending.resolve(
        makeReleaseManifest({ revision: 2, artifact_names: ['server.json'] })
      )
      await pending.promise
    })
    expect(
      await screen.findByText(/已获取 revision 2；未保存编辑仍基于 revision 1/)
    ).toBeInTheDocument()
    expect(screen.getByTestId('release-manifest-empty')).toBeInTheDocument()
    expect(
      screen.queryByTestId('release-manifest-artifact-server.json')
    ).not.toBeInTheDocument()

    saveManifest()
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    expect(mockUpdate).toHaveBeenCalledWith('ws1', {
      artifact_names: [],
      expected_revision: 1,
    })
  })

  it('does not issue duplicate writes while a save is pending', async () => {
    const pending = deferred<WorkspaceReleaseManifest>()
    mockUpdate.mockReturnValue(pending.promise)
    renderSection()
    await screen.findByTestId('release-manifest-artifact-a.json')
    fireEvent.click(screen.getByRole('button', { name: '清空' }))
    const save = screen.getByRole('button', { name: '保存发布清单' })
    fireEvent.click(save)
    const confirm = screen.getByRole('button', { name: '保存清单' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)
    await waitFor(() => expect(mockUpdate).toHaveBeenCalledTimes(1))
    fireEvent.click(confirm)
    expect(confirm).toBeDisabled()
    expect(mockUpdate).toHaveBeenCalledTimes(1)

    await act(async () => {
      pending.resolve(makeReleaseManifest({ revision: 2, artifact_names: [] }))
      await pending.promise
    })
    expect(
      await screen.findByRole('button', { name: '保存发布清单' })
    ).toBeDisabled()
  })
})

import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { PackageHistoryDialog } from '../PackageHistoryDialog'
import {
  fetchWorkspacePackages,
  fetchWorkspaces,
  updateWorkspacePackage,
} from '../../api'
import {
  fetchAllReleasePackageItems,
  fetchAllReleasePackageJobs,
  fetchReleasePackage,
} from '../../api/releasePackages'
import { fetchPackageShareTargets } from '../../api/packageShares'
import {
  makePackageSummary,
  makeReleasePackage,
} from '../../testing/releasePackageFixtures'
import { makeWorkspace } from '../../testing/workspaceFixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'

vi.mock('../../api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api')>()),
  fetchWorkspacePackages: vi.fn(),
  fetchWorkspaces: vi.fn(),
  updateWorkspacePackage: vi.fn(),
}))
vi.mock('../../api/releasePackages', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/releasePackages')>()),
  fetchReleasePackage: vi.fn(),
  fetchAllReleasePackageJobs: vi.fn(),
  fetchAllReleasePackageItems: vi.fn(),
}))
vi.mock('../../api/packageShares', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/packageShares')>()),
  fetchPackageShareTargets: vi.fn(),
}))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(fetchWorkspaces).mockResolvedValue({
    workspaces: [makeWorkspace({ id: 'ws1', current_user_role: 'editor' })],
  })
  vi.mocked(fetchAllReleasePackageJobs).mockResolvedValue([])
  vi.mocked(fetchAllReleasePackageItems).mockResolvedValue([])
  vi.mocked(fetchPackageShareTargets).mockResolvedValue({ targets: [] })
})

function renderHistory() {
  return render(
    <TestQueryProvider>
      <PackageHistoryDialog open onClose={vi.fn()} workspaceId="ws1" />
    </TestQueryProvider>
  )
}

describe('package identity in the real history dialog', () => {
  it('renames detail and summary without changing the stable id', async () => {
    let name = '旧名称'
    vi.mocked(fetchWorkspacePackages).mockImplementation(async () => ({
      packages: [makePackageSummary({ kind: 'immutable', name })],
    }))
    vi.mocked(fetchReleasePackage).mockImplementation(async () =>
      makeReleasePackage({ kind: 'immutable', name })
    )
    vi.mocked(updateWorkspacePackage).mockImplementation(
      async (_workspaceId, id, body) => {
        name = body.name ?? ''
        return { id, name }
      }
    )
    renderHistory()
    fireEvent.click(await screen.findByRole('button', { name: /旧名称/ }))
    fireEvent.click(await screen.findByRole('button', { name: '重命名' }))
    fireEvent.change(screen.getByLabelText('发布包 #7 显示名'), {
      target: { value: '  新名称 \u{1F600}  ' },
    })
    fireEvent.click(screen.getByRole('button', { name: '保存名称' }))

    expect(
      await screen.findByRole('heading', { name: '新名称 \u{1F600}' })
    ).toBeInTheDocument()
    expect(updateWorkspacePackage).toHaveBeenCalledWith('ws1', 7, {
      name: '新名称 \u{1F600}',
    })
    fireEvent.click(screen.getByRole('button', { name: '返回包历史' }))
    expect(
      await screen.findByRole('button', { name: /新名称 \u{1F600}/u })
    ).toBeInTheDocument()
    expect(
      screen.getAllByRole('button', { name: '复制发布包编号 #7' }).length
    ).toBeGreaterThan(0)
  })

  it('keeps duplicate names as distinct ids in list and search results', async () => {
    const summaries = [7, 8].map((id) =>
      makePackageSummary({ id, kind: 'immutable', name: '同名批次' })
    )
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({ packages: summaries })
    vi.mocked(fetchReleasePackage).mockImplementation(
      async (_workspaceId, id) =>
        makeReleasePackage({ id, package_id: id, name: '同名批次' })
    )
    renderHistory()

    expect(
      await screen.findByRole('button', { name: '复制发布包编号 #7' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '复制发布包编号 #8' })
    ).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '同名批次' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '同名批次',
        limit: 20,
      })
    )
    expect(
      await screen.findByRole('button', { name: '复制发布包编号 #7' })
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: '复制发布包编号 #8' })
    ).toBeInTheDocument()
    expect(screen.getAllByText('同名批次')).toHaveLength(2)
  })

  it('clears a legacy display name and searches on the server', async () => {
    let currentName = '历史名称'
    vi.mocked(fetchWorkspacePackages).mockImplementation(async () => ({
      packages: [makePackageSummary({ name: currentName })],
    }))
    vi.mocked(fetchReleasePackage).mockImplementation(async () =>
      makeReleasePackage({
        kind: 'legacy',
        status: 'legacy',
        name: currentName,
      })
    )
    vi.mocked(updateWorkspacePackage).mockImplementation(
      async (_ws, id, body) => {
        currentName = body.name ?? ''
        return { id, name: currentName }
      }
    )
    renderHistory()
    fireEvent.click(
      await screen.findByRole('button', { name: '重命名 Legacy 包 #7' })
    )
    fireEvent.click(screen.getByRole('button', { name: '清除显示名' }))
    fireEvent.click(screen.getByRole('button', { name: '保存名称' }))

    expect(await screen.findByText('未命名（历史包）')).toBeInTheDocument()
    expect(updateWorkspacePackage).toHaveBeenCalledWith('ws1', 7, { name: '' })
    vi.mocked(fetchWorkspacePackages).mockResolvedValue({ packages: [] })
    fireEvent.change(screen.getByLabelText('按发布包编号或批次名检索'), {
      target: { value: '历史名称' },
    })
    await waitFor(() =>
      expect(fetchWorkspacePackages).toHaveBeenCalledWith('ws1', {
        q: '历史名称',
        limit: 20,
      })
    )
    expect(await screen.findByText(/没有匹配的发布包/)).toBeInTheDocument()
  })
})
